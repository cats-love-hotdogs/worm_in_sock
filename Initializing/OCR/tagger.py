"""
tagger.py - Giai đoạn 2: Gắn section_tags chuẩn xác bằng gemini-3.5-flash (ThinkingLevel.HIGH).

Đọc JSON đã merge từ Stage 1 (preprocessor.py), sàng lọc sơ bộ bằng regex để phát hiện
dấu hiệu lời giải/đáp án bị lẫn vào `body`, gửi phần nội dung câu hỏi rút gọn kèm
`solution_hints` (nếu có) và danh mục tag chuẩn (resource/tags_01_v2.md) để AI suy luận
phân biệt câu hỏi thật với lời giải rò rỉ, kiểm định whitelist để loại bỏ mọi tag ảo tưởng,
retry có mục tiêu nếu thiếu/sai tag và ghép lại vào JSON gốc.
"""

from __future__ import annotations

import argparse
import collections
import copy
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import types

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from rate_limiter import FreeTierRateLimiter, call_with_retry  # noqa: E402

# ──────────────────────────── Paths & Constants ────────────────────────────
INITIALIZING_DIR = SCRIPT_DIR.parent
PROJECT_DIR = INITIALIZING_DIR.parent
TAGS_MD_PATH = PROJECT_DIR / "resource" / "tags_01_v2.md"

DEFAULT_MODEL = "gemini-3.5-flash"
DEFAULT_BATCH_SIZE = 50
DEFAULT_RPM = max(1, int(os.getenv("GEMINI_RPM_LIMIT", "5")))
VALID_SUBJECTS = {"Calculus 1", "Calculus 2", "Calculus 3", "Algebra"}

_KEY_RE = re.compile(
    r"^(?:([a-z])_)?(line|inline_math|display_math|inline_matrix|display_matrix|inline_system|display_system)_(\d+)_(\d+)$"
)
_TAG_CELL_RE = re.compile(r"`(c\d+_\w+)`")

_SOLUTION_HEADER_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "solution_header_vn",
        re.compile(
            r"(?:^|\n)\s*(?:lời\s+giải|bài\s+giải|hướng\s+dẫn\s+giải|đáp\s+án|đáp\s+số|giải\s+(?:câu|bài|ý|phần)\s*\d*|giải\s*[:.])",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "solution_header_en",
        re.compile(
            r"(?:^|\n)\s*(?:solution|answer\s*key|proof)\s*(?:\d+\s*)?[:.]",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
]

_SOLUTION_BODY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "qed_marker",
        re.compile(
            r"(?:\bđpcm\b|điều\s+phải\s+chứng\s+minh|\bq\.?e\.?d\.?\b|\\blacksquare|\\square)",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "derivation_phrase",
        re.compile(
            r"(?:^|\n|[.!?:;])\s*(?:\([a-z]\)\s*)?(?:[a-z]\)\s*(?:\([0-9.,đ\s]+\)\s*)?)?(?:ta\s+có(?!\s+thể)\b|thật\s+vậy\b|dễ\s+thấy\b|từ\s+đó\b|do\s+đó\b|ta\s+thực\s+hiện\b|ta\s+sẽ\s+chứng\s+minh\b|từ\s+\d+\s+trường\s+hợp\b|mâu\s+thuẫn\s+với\s+giả\s+thiết\b|kết\s+luận\s*:)",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "conclusion_phrase",
        re.compile(
            r"(?:(?:^|\n|[.!?:;])\s*(?:\([a-z]\)\s*)?(?:vậy\s*[:,\s]|(?<!có\s)suy\s+ra\b|(?:vector|nghiệm|giá\s+trị|hàm\s+số|ma\s+trận|kết\s+quả)\s+cần\s+tìm\s+là\b|đáp\s+số\s*:)|\bvậy\s*:)",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "case_branch_marker",
        re.compile(
            r"(?:^|\n)\s*(?:\([a-z]\)\s*)?\+\)\s*với\b",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "solve_step_marker",
        re.compile(
            r"(?:^|\n|[.,;])\s*(?:\([a-z]\)\s*)?xét\s+(?:hệ\s+)?phương\s+trình\s*:",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "starts_with_implication",
        re.compile(
            r"^\s*(?:\\Leftrightarrow|\\Rightarrow|\\iff|\\implies)",
            re.UNICODE,
        ),
    ),
]

_QUESTION_PROMPT_RE = re.compile(
    r"(?:\?|chứng\s+minh\s+rằng|(?<!tuyến\s)(?<!thuộc\s)\btính\b|(?<!cần\s)\btìm\b|\bxác\s+định\b|\bkhảo\s+sát\b|"
    r"\bkhai\s+triển\b|\bgiải\s+(?:hệ\s+)?(?:phương\s+trình|bất\s+phương\s+trình)\b|\bxét\s+tính\b|\bhãy\b|"
    r"\bcho\s+(?:ánh\s+xạ|hàm\s+số|ma\s+trận|tập\s+hợp|không\s+gian|toán\s+tử|hệ|dãy|phương\s+trình|biểu\s+thức|dạng\s+toàn\s+phương)\b|"
    r"\btrong\s+không\s+gian\b|\b(?:find|compute|calculate|prove|show\s+that|determine|evaluate|solve)\b)",
    re.IGNORECASE | re.UNICODE,
)


@dataclass
class TagResult:
    """Kết quả phân loại cho một mục trong `body` ở Stage 2."""

    section_tags: list[str]
    is_solution: bool = False
    solution_for_index: int | None = None
    reason: str | None = None


# ──────────────────────────── Tag Whitelist Parser ─────────────────────────
def parse_allowed_tags(tags_md_path: Path = TAGS_MD_PATH) -> dict[str, set[str]]:
    """
    Parse resource/tags_01_v2.md để lấy tập hợp tag hợp lệ theo từng môn học.
    Khớp hoàn toàn với parser của exam_generator/tag_manager.py.
    """
    if not tags_md_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file tags: {tags_md_path}")

    content = tags_md_path.read_text(encoding="utf-8")
    allowed: dict[str, set[str]] = {}
    current_subject: str | None = None

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if line.startswith("## Part I: Calculus 1"):
            current_subject = "Calculus 1"
            allowed.setdefault(current_subject, set())
        elif line.startswith("## Part II: Algebra"):
            current_subject = "Algebra"
            allowed.setdefault(current_subject, set())
        elif current_subject and line.startswith("|") and "`c" in line:
            match = _TAG_CELL_RE.search(line)
            if match:
                allowed[current_subject].add(match.group(1))

    return allowed


# ──────────────────────────── Compact Serializer ───────────────────────────
def _matrix_to_str(val: Any) -> str:
    if isinstance(val, str):
        return val
    if not isinstance(val, dict):
        return str(val or "")
    style = val.get("style", "pmatrix")
    rows = val.get("rows") or []
    inner = " \\\\ ".join(" & ".join(str(c) for c in r) if isinstance(r, list) else str(r) for r in rows)
    return f"\\begin{{{style}}} {inner} \\end{{{style}}}"


def _system_to_str(val: Any) -> str:
    if isinstance(val, str):
        return val
    if not isinstance(val, dict):
        return str(val or "")
    style = val.get("style", "cases")
    eqs = val.get("eqs") or []
    inner = " \\\\ ".join(str(eq) for eq in eqs)
    return f"\\begin{{{style}}} {inner} \\end{{{style}}}"


def _render_block_to_text(block: Any) -> str:
    """Chuyển TEXT_BLOCK dict thành chuỗi văn bản + LaTeX gọn nhẹ cho model phân loại."""
    if not isinstance(block, dict):
        return ""

    grouped: dict[tuple[str, int], list[tuple[int, str, Any]]] = collections.defaultdict(list)
    for key, val in block.items():
        m = _KEY_RE.match(str(key))
        if not m:
            continue
        prefix, ctype, row_s, col_s = m.groups()
        grouped[(prefix or "", int(row_s))].append((int(col_s), ctype, val))

    if not grouped:
        return ""

    # Nhóm theo prefix để giữ thứ tự a), b), c) rõ ràng
    lines_out: list[str] = []
    sorted_keys = sorted(grouped.keys(), key=lambda x: (x[0], x[1]))
    current_prefix: str | None = None

    for prefix, _row in sorted_keys:
        items = sorted(grouped[(prefix, _row)], key=lambda x: x[0])
        segs: list[str] = []
        for _col, ctype, val in items:
            if ctype == "line":
                segs.append(str(val or ""))
            elif ctype == "inline_math":
                segs.append(f"${val}$")
            elif ctype == "display_math":
                segs.append(f"$${val}$$")
            elif ctype in ("inline_matrix", "display_matrix"):
                segs.append(f"${_matrix_to_str(val)}$")
            elif ctype in ("inline_system", "display_system"):
                segs.append(f"$${_system_to_str(val)}$$")

        row_str = " ".join(s for s in segs if s).strip()
        if not row_str:
            continue
        if prefix and prefix != current_prefix:
            current_prefix = prefix
            lines_out.append(f"({prefix}) {row_str}")
        else:
            lines_out.append(row_str)

    return "\n".join(lines_out)


def detect_solution_signals(
    text: str,
    raw_question: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Sàng lọc sơ bộ bằng regex + tín hiệu cấu trúc để phát hiện dấu hiệu
    lời giải/đáp án bị OCR nhận nhầm thành một câu hỏi độc lập.
    Trả về None nếu không có tín hiệu nào.
    """
    header_signals: list[str] = []
    body_signals: list[str] = []
    struct_signals: list[str] = []

    for name, pat in _SOLUTION_HEADER_PATTERNS:
        m = pat.search(text)
        if m:
            header_signals.append(f"{name}: {m.group(0).strip()!r}")

    for name, pat in _SOLUTION_BODY_PATTERNS:
        m = pat.search(text)
        if m:
            body_signals.append(f"{name}: {m.group(0).strip()!r}")

    if isinstance(raw_question, dict):
        if raw_question.get("_continues_from_prev") or any(
            isinstance(raw_question.get(f), dict) and raw_question[f].get("_continues_from_prev")
            for f in ("main", "question", "part")
        ):
            struct_signals.append("continues_from_prev")

        if (
            (header_signals or body_signals or struct_signals)
            and raw_question.get("question_type") == "FRQ_MP"
            and not raw_question.get("main")
        ):
            struct_signals.append("missing_main_stem")

    all_signals = header_signals + body_signals + struct_signals
    if not all_signals:
        return None

    has_question_prompt = bool(_QUESTION_PROMPT_RE.search(text))
    suspect = bool(
        header_signals
        or len(body_signals) >= 2
        or (len(body_signals) >= 1 and not has_question_prompt)
        or ("continues_from_prev" in struct_signals and not has_question_prompt)
    )
    return {
        "suspect_solution": suspect,
        "signals": all_signals,
        "has_question_prompt": has_question_prompt,
    }


def format_question_for_tagging(index: int, q: dict[str, Any]) -> dict[str, Any]:
    """Tạo bản tóm tắt gọn sạch cho từng câu hỏi để gửi cho Stage 2."""
    sections: list[str] = []
    for field in ("main", "question", "part", "end", "choices", "statements"):
        block = q.get(field)
        if isinstance(block, dict):
            rendered = _render_block_to_text(block)
            if rendered:
                sections.append(rendered)

    text = "\n".join(sections)
    payload: dict[str, Any] = {
        "index": index,
        "question_type": q.get("question_type"),
        "text": text,
    }
    hints = detect_solution_signals(text, raw_question=q)
    if hints is not None:
        payload["solution_hints"] = hints
    return payload


# ──────────────────────────── Prompt & Response Parse ──────────────────────
def build_tagger_system_prompt(tags_md_path: Path = TAGS_MD_PATH) -> str:
    """Xây dựng system prompt cho Stage 2 từ resource/tags_01_v2.md."""
    if not tags_md_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file tags: {tags_md_path}")

    tags_doc = tags_md_path.read_text(encoding="utf-8")
    return (
        f"{tags_doc}\n\n"
        "# Stage 2 Task: Strict Mathematical Topic Tagging & Solution Leak Filtering\n"
        "You will receive a JSON array of extracted math items, each identified by its integer `index`.\n"
        "Some items may include an optional `solution_hints` object from a basic regex pre-screener.\n"
        "For EVERY item:\n"
        "1. Determine or confirm the document `subject` (`\"Calculus 1\"` or `\"Algebra\"`, or respect the provided Subject).\n"
        "2. Decide whether the item is a genuine exam question OR a leaked solution / answer-key fragment.\n"
        "   - Use `solution_hints` (if present) as a starting clue, then inspect the full `text` and earlier items in the batch to reason.\n"
        "   - If the item is a leaked solution/answer-key fragment: set `\"is_solution\": true`, `\"section_tags\": []`, `\"solution_for_index\": <matching question index or null>`, and `\"reason\": \"<brief explanation>\"`.\n"
        "   - Do NOT tag leaked solutions as questions.\n"
        "3. If the item is a genuine question (`\"is_solution\": false`): assign 1–2 exact `section_tags` (only use 3+ if the question genuinely tests 3+ distinct topics) from the Tag List table above for that `subject`.\n"
        "4. NEVER invent, abbreviate, or modify tag names. Use ONLY verbatim tag strings from the table.\n"
        "5. NEVER alter, rewrite, or echo back question texts.\n"
        "6. Output valid JSON ONLY in the exact schema below:\n"
        "{\n"
        '  "subject": "Calculus 1",\n'
        '  "results": [\n'
        '    {"index": 0, "is_solution": false, "section_tags": ["c1_function_concepts"]},\n'
        '    {"index": 1, "is_solution": false, "section_tags": ["c1_derivatives_differentials", "c1_taylor_maclaurin"]},\n'
        '    {"index": 2, "is_solution": true, "section_tags": [], "solution_for_index": 0, "reason": "Worked solution for question 0"}\n'
        "  ]\n"
        "}\n"
        "Every input `index` MUST appear once in `results`."
    )


def _clean_json_response(text: str) -> str:
    text = text.lstrip("\ufeff").strip()
    if text.startswith("```"):
        nl = text.find("\n")
        if nl != -1:
            text = text[nl + 1 :]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def tag_batch(
    client: genai.Client,
    items: list[dict[str, Any]],
    system_prompt: str,
    rate_limiter: FreeTierRateLimiter,
    model: str = DEFAULT_MODEL,
    subject_hint: str | None = None,
    rejected_feedback: dict[int, list[str]] | None = None,
    label: str = "Tagging",
) -> tuple[str | None, dict[int, TagResult]]:
    """Gọi `gemini-3.5-flash` với ThinkingLevel.HIGH cho 1 batch câu hỏi."""
    prompt_lines = [
        "Hãy kiểm tra và gắn `section_tags` chính xác cho từng mục trong danh sách JSON sau. "
        "Lưu ý kiểm tra xem có mục nào thực chất là lời giải/đáp án bị lẫn vào đề không "
        "(dựa vào `solution_hints` nếu có và tự suy luận từ ngữ cảnh/nội dung).",
    ]
    if subject_hint:
        prompt_lines.append(f'Subject bắt buộc: "{subject_hint}". Chỉ dùng tag thuộc môn này.')
    if rejected_feedback:
        prompt_lines.append(
            "LƯU Ý SỬA LỖI: Ở lần trước, các tag sau không hợp lệ hoặc bị thiếu. "
            "Hãy chọn lại đúng tag có trong bảng cho các index dưới đây "
            '(hoặc trả về `"is_solution": true, "section_tags": []` nếu mục đó thực chất là lời giải bị lẫn):'
        )
        for idx, bad_tags in sorted(rejected_feedback.items()):
            if bad_tags:
                prompt_lines.append(f"  - index {idx}: các tag bị từ chối = {bad_tags}")
            else:
                prompt_lines.append(f"  - index {idx}: bị thiếu hoặc rỗng section_tags")

    prompt_lines.append(json.dumps(items, ensure_ascii=False))
    user_text = "\n".join(prompt_lines)

    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        temperature=0.0,
        max_output_tokens=32768,
        response_mime_type="application/json",
        thinking_config=types.ThinkingConfig(
            thinking_level=types.ThinkingLevel.HIGH,
        ),
    )

    last_err: Exception | None = None
    for parse_attempt in range(2):
        def _call() -> Any:
            return client.models.generate_content(
                model=model,
                contents=[types.Content(role="user", parts=[types.Part.from_text(text=user_text)])],
                config=config,
            )

        response = call_with_retry(_call, rate_limiter=rate_limiter, label=label)
        raw_text = getattr(response, "text", None) or ""
        if not raw_text.strip():
            last_err = ValueError(f"{label}: Model trả về nội dung rỗng.")
            continue

        try:
            parsed = json.loads(_clean_json_response(raw_text))
        except json.JSONDecodeError as exc:
            last_err = exc
            if parse_attempt == 0:
                print(f"⚠️  [{label}] JSON lỗi ({exc}), thử gắn tag lại batch...", flush=True)
                continue
            raise ValueError(f"{label}: JSON không hợp lệ: {exc}") from exc

        if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
            last_err = ValueError(f"{label}: Thiếu trường 'results' dạng list.")
            if parse_attempt == 0:
                continue
            raise last_err

        detected_subject = parsed.get("subject")
        if isinstance(detected_subject, str):
            detected_subject = detected_subject.strip() or None
        else:
            detected_subject = None

        mapping: dict[int, TagResult] = {}
        for entry in parsed["results"]:
            if not isinstance(entry, dict) or "index" not in entry:
                continue
            try:
                q_idx = int(entry["index"])
            except (TypeError, ValueError):
                continue

            is_sol = bool(entry.get("is_solution", False))
            raw_ref = entry.get("solution_for_index")
            sol_ref: int | None = None
            if raw_ref is not None:
                try:
                    sol_ref = int(raw_ref)
                except (TypeError, ValueError):
                    sol_ref = None

            raw_reason = entry.get("reason")
            reason = raw_reason.strip() if isinstance(raw_reason, str) and raw_reason.strip() else None

            if is_sol:
                tags: list[str] = []
            else:
                raw_tags = entry.get("section_tags")
                tags = (
                    [str(t).strip() for t in raw_tags if str(t).strip()]
                    if isinstance(raw_tags, list)
                    else []
                )

            mapping[q_idx] = TagResult(
                section_tags=tags,
                is_solution=is_sol,
                solution_for_index=sol_ref,
                reason=reason,
            )

        return detected_subject, mapping

    raise last_err or RuntimeError(f"{label}: Gắn tag thất bại.")


# ──────────────────────────── Main Stage 2 Orchestrator ────────────────────
def tag_merged_document(
    client: genai.Client,
    merged_data: dict[str, Any],
    model: str = DEFAULT_MODEL,
    subject_override: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    rate_limiter: FreeTierRateLimiter | None = None,
    max_validation_retries: int = 2,
    drop_solutions: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Gắn `section_tags` cho toàn bộ câu hỏi trong `merged_data` (không chạm vào nội dung OCR),
    phát hiện & lọc các lời giải/đáp án bị lẫn vào `body` (kết hợp regex + AI),
    kiểm định đối chiếu whitelist từ tags_01_v2.md và retry riêng các câu bị sai/thiếu tag.
    """
    t0 = time.perf_counter()
    tagged = copy.deepcopy(merged_data)
    meta = tagged.setdefault("metadata", {})
    body = tagged.get("body")
    if not isinstance(body, list):
        raise ValueError("Dữ liệu Stage 1 thiếu mảng 'body'.")

    if not body:
        if subject_override and subject_override.strip():
            meta["subject"] = subject_override.strip()
        stats = {
            "question_count": 0,
            "input_item_count": 0,
            "batches": 0,
            "rejected_tags": 0,
            "validation_retries": 0,
            "filtered_solutions": 0,
            "solution_indices": [],
            "regex_suspects": 0,
            "unresolved_questions": 0,
            "elapsed_seconds": time.perf_counter() - t0,
        }
        return tagged, stats

    allowed_map = parse_allowed_tags(TAGS_MD_PATH)
    system_prompt = build_tagger_system_prompt(TAGS_MD_PATH)
    limiter = rate_limiter or FreeTierRateLimiter(rpm=DEFAULT_RPM)

    # Xác định subject ban đầu nếu có sẵn
    resolved_subject: str | None = None
    if subject_override and subject_override.strip():
        resolved_subject = subject_override.strip()
    elif isinstance(meta.get("subject"), str) and meta["subject"].strip() in VALID_SUBJECTS:
        resolved_subject = meta["subject"].strip()

    compact_items = [format_question_for_tagging(i, q) for i, q in enumerate(body)]
    regex_suspect_indices = [
        item["index"]
        for item in compact_items
        if (item.get("solution_hints") or {}).get("suspect_solution")
    ]

    batch_size = max(1, int(batch_size))
    batches = [
        compact_items[i : i + batch_size]
        for i in range(0, len(compact_items), batch_size)
    ]

    print(
        f"\n🏷️  [Stage 2 - Tagging] Model: {model} (thinking=HIGH) | "
        f"{len(compact_items)} mục / {len(batches)} batch | Rate limit: {limiter.rpm} RPM",
        flush=True,
    )
    if regex_suspect_indices:
        print(
            f"   🔎 Regex phát hiện {len(regex_suspect_indices)} mục nghi ngờ là lời giải lẫn "
            f"(vị trí: {[i + 1 for i in regex_suspect_indices]}), chuyển AI xác minh...",
            flush=True,
        )

    raw_assignments: dict[int, TagResult] = {}
    for b_idx, batch in enumerate(batches):
        bt0 = time.perf_counter()
        label = f"Tag batch {b_idx + 1}/{len(batches)}"
        detected_subj, batch_map = tag_batch(
            client=client,
            items=batch,
            system_prompt=system_prompt,
            rate_limiter=limiter,
            model=model,
            subject_hint=resolved_subject,
            label=label,
        )
        if resolved_subject is None and detected_subj in VALID_SUBJECTS:
            resolved_subject = detected_subj
            print(f"   📌 Tự nhận diện môn học: {resolved_subject}", flush=True)

        raw_assignments.update(batch_map)
        print(
            f"   ✅ {label}: đã nhận phân loại cho {len(batch_map)}/{len(batch)} mục "
            f"({time.perf_counter() - bt0:.1f}s)",
            flush=True,
        )

    allowed_set = allowed_map.get(resolved_subject) if resolved_subject else None

    def _validate_all() -> tuple[dict[int, list[str]], dict[int, list[str]], set[int], int]:
        valid_out: dict[int, list[str]] = {}
        issues: dict[int, list[str]] = {}
        solution_indices: set[int] = set()
        rejected_total = 0

        for idx in range(len(body)):
            res = raw_assignments.get(idx)
            if res is None:
                issues[idx] = []
                continue
            if res.is_solution:
                solution_indices.add(idx)
                continue

            candidates = res.section_tags
            deduped: list[str] = []
            seen: set[str] = set()
            bad: list[str] = []

            for t in candidates:
                if allowed_set is not None and t not in allowed_set:
                    bad.append(t)
                    rejected_total += 1
                    continue
                if t not in seen:
                    seen.add(t)
                    deduped.append(t)

            if deduped:
                valid_out[idx] = deduped
                if bad:
                    print(
                        f"   ⚠️  Câu #{idx + 1}: loại bỏ tag ngoài danh mục {bad}, giữ {deduped}",
                        flush=True,
                    )
            else:
                issues[idx] = bad

        return valid_out, issues, solution_indices, rejected_total

    validated_tags, invalid_or_missing, solution_indices, total_rejected = _validate_all()
    validation_retries_used = 0

    for retry_idx in range(max_validation_retries):
        if not invalid_or_missing:
            break
        validation_retries_used += 1
        retry_indices = sorted(invalid_or_missing.keys())
        retry_items = [compact_items[i] for i in retry_indices]
        print(
            f"   🔁 [Validation Retry {retry_idx + 1}/{max_validation_retries}] "
            f"Gửi lại {len(retry_items)} câu thiếu/sai tag: {[i + 1 for i in retry_indices]}",
            flush=True,
        )
        _, retry_map = tag_batch(
            client=client,
            items=retry_items,
            system_prompt=system_prompt,
            rate_limiter=limiter,
            model=model,
            subject_hint=resolved_subject,
            rejected_feedback=invalid_or_missing,
            label=f"Tag retry {retry_idx + 1}",
        )
        for idx, res in retry_map.items():
            raw_assignments[idx] = res

        validated_tags, invalid_or_missing, solution_indices, extra_rej = _validate_all()
        total_rejected += extra_rej

    if invalid_or_missing:
        print(
            f"   ⚠️  Cảnh báo: {len(invalid_or_missing)} câu vẫn chưa có tag hợp lệ sau retry "
            f"(indices: {sorted(invalid_or_missing.keys())}).",
            flush=True,
        )

    sorted_sol_indices = sorted(solution_indices)
    for sol_idx in sorted_sol_indices:
        res = raw_assignments[sol_idx]
        ref_txt = f" (lời giải cho mục #{res.solution_for_index + 1})" if res.solution_for_index is not None else ""
        reason_txt = f": {res.reason}" if res.reason else ""
        action_txt = "Loại bỏ" if drop_solutions else "Giữ lại với section_tags=[]"
        print(
            f"   🧹 Mục #{sol_idx + 1}{ref_txt} được xác nhận là lời giải lẫn -> {action_txt}{reason_txt}",
            flush=True,
        )

    # Ghi section_tags đã kiểm định trở lại câu hỏi gốc (và lọc lời giải nếu drop_solutions=True)
    if drop_solutions:
        filtered_body: list[dict[str, Any]] = []
        for idx, q in enumerate(body):
            if idx in solution_indices:
                continue
            q["section_tags"] = validated_tags.get(idx, [])
            filtered_body.append(q)
        tagged["body"] = filtered_body
    else:
        for idx, q in enumerate(body):
            q["section_tags"] = [] if idx in solution_indices else validated_tags.get(idx, [])

    meta["subject"] = resolved_subject

    elapsed = time.perf_counter() - t0
    kept_count = len(tagged["body"])
    filtered_count = len(sorted_sol_indices) if drop_solutions else 0
    stats = {
        "question_count": kept_count,
        "input_item_count": len(body),
        "batches": len(batches),
        "rejected_tags": total_rejected,
        "validation_retries": validation_retries_used,
        "filtered_solutions": filtered_count,
        "solution_indices": sorted_sol_indices,
        "regex_suspects": len(regex_suspect_indices),
        "unresolved_questions": len(invalid_or_missing),
        "elapsed_seconds": elapsed,
    }
    sol_note = f", lọc {len(sorted_sol_indices)} lời giải lẫn" if sorted_sol_indices else ""
    print(
        f"🏷️  [Stage 2 hoàn tất] Đã gắn tag {len(validated_tags)}/{len(body) - len(sorted_sol_indices)} câu hỏi "
        f"(từ chối {total_rejected} tag sai, retry {validation_retries_used} lần{sol_note}) trong {elapsed:.1f}s.",
        flush=True,
    )
    return tagged, stats


# ──────────────────────────── Standalone CLI ───────────────────────────────
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Stage 2: Gắn section_tags cho JSON đã merge bằng gemini-3.5-flash (Thinking HIGH)"
    )
    parser.add_argument("--input", required=True, type=str, help="Đường dẫn JSON đầu vào từ Stage 1")
    parser.add_argument("--output", required=True, type=str, help="Đường dẫn JSON đầu ra sau khi gắn tag")
    parser.add_argument("--subject", type=str, default=None, help='Override subject (vd: "Calculus 1")')
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL, help=f"Tagging model (default: {DEFAULT_MODEL})")
    parser.add_argument("--rpm", type=int, default=DEFAULT_RPM, help=f"Giới hạn request/phút Free Tier (mặc định: {DEFAULT_RPM})")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help=f"Số câu mỗi batch (mặc định: {DEFAULT_BATCH_SIZE})")
    parser.add_argument(
        "--keep-solutions",
        action="store_true",
        help="Giữ lại các mục bị phát hiện là lời giải lẫn trong body (với section_tags=[]) thay vì xoá",
    )
    args = parser.parse_args()

    load_dotenv(SCRIPT_DIR / ".env")
    load_dotenv(PROJECT_DIR / ".env")
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("❌ Thiếu GEMINI_API_KEY. Đặt trong biến môi trường hoặc file .env")
        sys.exit(1)

    in_path = Path(args.input)
    if not in_path.is_file():
        print(f"❌ Không tìm thấy file đầu vào: {in_path}")
        sys.exit(1)

    merged_data = json.loads(in_path.read_text(encoding="utf-8-sig"))
    client = genai.Client(api_key=api_key)
    limiter = FreeTierRateLimiter(rpm=args.rpm)

    tagged_data, _ = tag_merged_document(
        client=client,
        merged_data=merged_data,
        model=args.model,
        subject_override=args.subject,
        batch_size=args.batch_size,
        rate_limiter=limiter,
        drop_solutions=not args.keep_solutions,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(tagged_data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✅ Đã lưu kết quả Stage 2 tại: {out_path}", flush=True)


if __name__ == "__main__":
    main()
