"""
tagger.py - Giai đoạn 2: Nhận diện ranh giới ghép file/chunk, ghép câu hỏi & lời giải bị tách,
và gắn `section_tags` chuẩn xác bằng gemini-3.5-flash (ThinkingLevel.HIGH).

Đọc JSON đã gom từ Stage 1 (preprocessor.py) kèm metadata ranh giới (`_chunk_meta`,
`_ocr_hints`, `metadata._source_chunks`), chia batch theo đúng từng file nguồn để không
cắt đôi đề thi, dựng bản đồ ranh giới ghép file (`RANH GIỚI GHÉP FILE`), tóm tắt trạng thái
`existing_solution` (giữ cả phần đầu và phần cuối để lộ chỗ bị cắt), rồi để AI phân loại mỗi
mục theo 4 hành động:
  - `keep`: câu hỏi thật → gắn `section_tags` chuẩn từ resource/tags_01_v2.md
  - `merge_question`: phần nối tiếp của câu hỏi bị cắt ngang ranh giới chunk/trang
  - `merge_solution`: lời giải/đáp án hoặc phần nối tiếp của lời giải bị tách chunk/trang
  - `drop`: bản trùng lặp lời giải đã có đủ hoặc mảnh rác không gắn được vào câu hỏi nào

Sau đó thực hiện ghép dữ liệu tất định không làm mất nội dung, kiểm định whitelist tag &
tính hợp lệ của merge (chặn ghép chéo file, chặn vòng lặp), retry có mục tiêu nếu lỗi, và
xoá toàn bộ key nội bộ bắt đầu bằng `_` trước khi trả về JSON sạch.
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
from dataclasses import dataclass, field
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
DEFAULT_SINGLE_FILE_MAX_BATCH = 80
DEFAULT_RPM = max(1, int(os.getenv("GEMINI_RPM_LIMIT", "5")))
VALID_SUBJECTS = {"Calculus 1", "Calculus 2", "Calculus 3", "Algebra"}
VALID_ACTIONS = {"keep", "merge_question", "merge_solution", "drop"}

_KEY_RE = re.compile(
    r"^(?:([a-z])_)?(line|inline_math|display_math|inline_matrix|display_matrix|inline_system|display_system)_(\d+)_(\d+)$"
)
_TAG_CELL_RE = re.compile(r"`(c\d+_\w+)`")
_SINGLE_LETTER_RE = re.compile(r"^[a-z]$")

_LEADING_SOLUTION_HEADER_RE = re.compile(
    r"^\s*(?:(?:lời\s+giải|bài\s+giải|hướng\s+dẫn\s+giải|đáp\s+án|đáp\s+số|"
    r"giải\s+(?:câu|bài|ý|phần)\s*\d*|giải|solution|answer\s*key|proof)\s*(?:\d+\s*)?[:.]?\s*)",
    re.IGNORECASE | re.UNICODE,
)
_POINT_BADGE_RE = re.compile(
    r"^\s*(?:\[\s*\d+(?:[.,]\d+)?\s*(?:đ|điểm|pt|pts|points?)?\s*\]|"
    r"\(\s*\d+(?:[.,]\d+)?\s*(?:đ|điểm|pt|pts|points?)?\s*\)|"
    r"\d+(?:[.,]\d+)?\s*(?:đ|điểm|pt|pts|points?))\s*[:.]?\s*",
    re.IGNORECASE | re.UNICODE,
)

_SOLUTION_HEADER_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "solution_header_vn",
        re.compile(
            r"(?:^|\n)\s*(?:\(R\d+\)\s*)?(?:lời\s+giải|bài\s+giải|hướng\s+dẫn\s+giải|đáp\s+án|đáp\s+số|giải\s+(?:câu|bài|ý|phần)\s*\d*|giải\s*[:.])",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "solution_header_en",
        re.compile(
            r"(?:^|\n)\s*(?:\(R\d+\)\s*)?(?:solution|answer\s*key|proof)\s*(?:\d+\s*)?[:.]",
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
            r"(?:^|\n|[.!?:;])\s*(?:\(R\d+\)\s*)?(?:\([a-z]\)\s*)?(?:[a-z]\)\s*(?:\([0-9.,đ\s]+\)\s*)?)?(?:ta\s+có(?!\s+thể)\b|thật\s+vậy\b|dễ\s+thấy\b|từ\s+đó\b|do\s+đó\b|ta\s+thực\s+hiện\b|ta\s+sẽ\s+chứng\s+minh\b|từ\s+\d+\s+trường\s+hợp\b|mâu\s+thuẫn\s+với\s+giả\s+thiết\b|kết\s+luận\s*:)",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "conclusion_phrase",
        re.compile(
            r"(?:(?:^|\n|[.!?:;])\s*(?:\(R\d+\)\s*)?(?:\([a-z]\)\s*)?(?:vậy\s*[:,\s]|(?<!có\s)suy\s+ra\b|(?:vector|nghiệm|giá\s+trị|hàm\s+số|ma\s+trận|kết\s+quả)\s+cần\s+tìm\s+là\b|đáp\s+số\s*:)|\bvậy\s*:)",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "case_branch_marker",
        re.compile(
            r"(?:^|\n)\s*(?:\(R\d+\)\s*)?(?:\([a-z]\)\s*)?\+\)\s*với\b",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "solve_step_marker",
        re.compile(
            r"(?:^|\n|[.,;])\s*(?:\(R\d+\)\s*)?(?:\([a-z]\)\s*)?xét\s+(?:hệ\s+)?phương\s+trình\s*:",
            re.IGNORECASE | re.UNICODE,
        ),
    ),
    (
        "starts_with_implication",
        re.compile(
            r"^\s*(?:\(R\d+\)\s*)?(?:\\Leftrightarrow|\\Rightarrow|\\iff|\\implies)",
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
class RowSplit:
    """Mô tả 1 đoạn dòng `(from_row..to_row)` được tách và ghép vào lời giải đích."""

    from_row: int
    to_row: int
    target_part: str | None = None
    target_index: int | None = None
    block: str | None = None


@dataclass
class TagResult:
    """Kết quả phân loại & kế hoạch ghép cho một mục trong `body` ở Stage 2."""

    section_tags: list[str] = field(default_factory=list)
    action: str = "keep"  # "keep" | "merge_question" | "merge_solution" | "drop"
    target_index: int | None = None
    target_part: str | None = None
    part_mapping: dict[str, str] | None = None
    row_splits: list[RowSplit] | None = None
    reason: str | None = None

    @property
    def is_solution(self) -> bool:
        return self.action in ("merge_solution", "drop")

    @property
    def solution_for_index(self) -> int | None:
        return self.target_index if self.action == "merge_solution" else None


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
def _is_text_block(obj: Any) -> bool:
    return isinstance(obj, dict) and any(_KEY_RE.match(str(k)) for k in obj)


def _prefixes_of_block(block: Any) -> list[str]:
    if not isinstance(block, dict):
        return []
    found: set[str] = set()
    for key in block:
        m = _KEY_RE.match(str(key))
        if m and m.group(1):
            found.add(m.group(1))
    return sorted(found)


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


def _format_row_segments(items: list[tuple[int, str, Any]]) -> str:
    segs: list[str] = []
    for _col, ctype, val in sorted(items, key=lambda x: x[0]):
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
    return " ".join(s for s in segs if s).strip()


def _render_block_to_text(
    block: Any,
    include_row_numbers: bool = False,
    section_prefix_label: str | None = None,
) -> str:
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

    has_prefixed = any(prefix for prefix, _ in grouped)
    lines_out: list[str] = []
    sorted_keys = sorted(grouped.keys(), key=lambda x: (x[0], x[1]))
    current_prefix: str | None = None

    for prefix, row_num in sorted_keys:
        row_str = _format_row_segments(grouped[(prefix, row_num)])
        if not row_str:
            continue

        if include_row_numbers:
            if has_prefixed and prefix and prefix != current_prefix:
                current_prefix = prefix
                tag = f"[{section_prefix_label} {prefix}]" if section_prefix_label else f"[part {prefix}]"
                lines_out.append(tag)
            lines_out.append(f"(R{row_num:02d}) {row_str}")
        else:
            if prefix and prefix != current_prefix:
                current_prefix = prefix
                lines_out.append(f"({prefix}) {row_str}")
            else:
                lines_out.append(row_str)

    return "\n".join(lines_out)


def _truncate_head_tail(text: str, max_chars: int = 1200) -> str:
    """Giữ cả phần đầu (~40%) và phần cuối (~55%) để luôn thấy dấu hiệu bị cắt dở hay kết luận."""
    if len(text) <= max_chars:
        return text
    marker = "\n... (đã rút gọn) ...\n"
    budget = max(80, max_chars - len(marker))
    head_len = max(40, int(budget * 0.40))
    tail_len = max(40, budget - head_len)
    return f"{text[:head_len].rstrip()}{marker}{text[-tail_len:].lstrip()}"


def _is_non_empty_solution_value(val: Any) -> bool:
    if val is None:
        return False
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, list):
        return any(_is_non_empty_solution_value(v) for v in val)
    if isinstance(val, dict):
        if "answer" in val or "full" in val:
            return _is_non_empty_solution_value(val.get("answer")) or _is_non_empty_solution_value(val.get("full"))
        if _is_text_block(val):
            return any(
                v not in (None, "", [], {})
                for k, v in val.items()
                if _KEY_RE.match(str(k))
            )
        return any(_is_non_empty_solution_value(v) for v in val.values())
    return True


def _render_solution_summary(q: dict[str, Any], max_chars_per_part: int = 1200) -> dict[str, Any]:
    """Tạo bản tóm tắt trạng thái lời giải hiện có để Stage 2 biết rõ phần nào thiếu/bị cắt."""
    q_type = str(q.get("question_type") or "")
    sol = q.get("solution")

    if q_type == "FRQ_MP":
        part_prefixes = _prefixes_of_block(q.get("part"))
        sol_dict = sol if isinstance(sol, dict) else {}
        is_bare_tb = _is_text_block(sol)
        part_keys = list(part_prefixes)
        if not is_bare_tb and isinstance(sol, dict):
            for k in sorted(sol.keys()):
                ks = str(k)
                if not ks.startswith("_") and ks not in part_keys:
                    part_keys.append(ks)

        part_status: dict[str, str] = {}
        preview: dict[str, str] = {}
        for p in part_keys:
            val = sol_dict.get(p) if not is_bare_tb else None
            if _is_non_empty_solution_value(val):
                part_status[p] = "present"
                rendered = _render_block_to_text(val) if isinstance(val, dict) else str(val)
                preview[p] = _truncate_head_tail(rendered, max_chars_per_part)
            else:
                part_status[p] = "missing"

        summary: dict[str, Any] = {
            "parts": part_keys,
            "part_status": part_status,
        }
        if is_bare_tb:
            summary["unassigned_block_preview"] = _truncate_head_tail(
                _render_block_to_text(sol), max_chars_per_part
            )
        if preview:
            summary["preview"] = preview
        return summary

    # FRQ_SP / MCQ_SA / MCQ_MA / TFQ / unknown
    if not _is_non_empty_solution_value(sol):
        return {"status": "missing"}

    if isinstance(sol, str):
        return {"status": "present", "preview": _truncate_head_tail(sol.strip(), max_chars_per_part)}
    if isinstance(sol, list):
        return {"status": "present", "preview": ", ".join(str(x) for x in sol)}
    if isinstance(sol, dict):
        if "answer" in sol or "full" in sol:
            out: dict[str, Any] = {"status": "present"}
            if _is_non_empty_solution_value(sol.get("answer")):
                ans = sol["answer"]
                out["answer"] = ", ".join(str(x) for x in ans) if isinstance(ans, list) else str(ans)
            if _is_non_empty_solution_value(sol.get("full")):
                full_val = sol["full"]
                rendered = _render_block_to_text(full_val) if isinstance(full_val, dict) else str(full_val)
                out["preview"] = _truncate_head_tail(rendered, max_chars_per_part)
            return out
        if _is_text_block(sol):
            return {
                "status": "present",
                "preview": _truncate_head_tail(_render_block_to_text(sol), max_chars_per_part),
            }
        rendered_parts = [
            f"({k}) {_render_block_to_text(v) if isinstance(v, dict) else v}"
            for k, v in sorted(sol.items())
            if _is_non_empty_solution_value(v)
        ]
        return {
            "status": "present",
            "preview": _truncate_head_tail("\n".join(rendered_parts), max_chars_per_part),
        }

    return {"status": "present", "preview": str(sol)}


def _solution_to_plain_text(sol: Any) -> str:
    if not isinstance(sol, dict):
        return str(sol).strip() if sol else ""
    if "full" in sol and isinstance(sol["full"], dict):
        return _render_block_to_text(sol["full"])
    if _is_text_block(sol):
        return _render_block_to_text(sol)
    parts: list[str] = []
    for k, v in sorted(sol.items()):
        if str(k).startswith("_") or not _is_non_empty_solution_value(v):
            continue
        rendered = _render_block_to_text(v) if isinstance(v, dict) else str(v)
        if rendered:
            parts.append(f"({k}) {rendered}")
    return "\n".join(parts)


def detect_solution_signals(
    text: str,
    raw_question: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Sàng lọc sơ bộ bằng regex + tín hiệu cấu trúc + cờ OCR/chunk boundary để phát hiện
    lời giải/đáp án hoặc phần nối tiếp bị tách thành item độc lập ở Stage 1.
    Trả về None nếu không có tín hiệu nào.
    """
    header_signals: list[str] = []
    body_signals: list[str] = []
    struct_signals: list[str] = []

    check_text = text
    if not check_text.strip() and isinstance(raw_question, dict):
        check_text = _solution_to_plain_text(raw_question.get("solution"))

    for name, pat in _SOLUTION_HEADER_PATTERNS:
        m = pat.search(check_text)
        if m:
            header_signals.append(f"{name}: {m.group(0).strip()!r}")

    for name, pat in _SOLUTION_BODY_PATTERNS:
        m = pat.search(check_text)
        if m:
            body_signals.append(f"{name}: {m.group(0).strip()!r}")

    if isinstance(raw_question, dict):
        ocr_hints = raw_question.get("_ocr_hints") if isinstance(raw_question.get("_ocr_hints"), dict) else {}
        chunk_meta = raw_question.get("_chunk_meta") if isinstance(raw_question.get("_chunk_meta"), dict) else {}

        if ocr_hints.get("is_solution_fragment"):
            header_signals.append("ocr_is_solution_fragment")
        if ocr_hints.get("solution_for_label"):
            header_signals.append(f"ocr_solution_for_label: {ocr_hints['solution_for_label']!r}")

        if (
            ocr_hints.get("continues_from_prev")
            or raw_question.get("_continues_from_prev")
            or any(
                isinstance(raw_question.get(f), dict) and raw_question[f].get("_continues_from_prev")
                for f in ("main", "question", "part")
            )
        ):
            struct_signals.append("continues_from_prev")

        if ocr_hints.get("truncated_at_end"):
            struct_signals.append("truncated_at_end")

        if chunk_meta.get("boundary_before"):
            struct_signals.append("chunk_boundary_before")

        if (
            (header_signals or body_signals or struct_signals)
            and raw_question.get("question_type") == "FRQ_MP"
            and not raw_question.get("main")
        ):
            struct_signals.append("missing_main_stem")

    all_signals = header_signals + body_signals + struct_signals
    if not all_signals:
        return None

    has_question_prompt = bool(_QUESTION_PROMPT_RE.search(check_text))
    suspect = bool(
        header_signals
        or len(body_signals) >= 2
        or (len(body_signals) >= 1 and not has_question_prompt)
        or ("continues_from_prev" in struct_signals and not has_question_prompt)
        or ("chunk_boundary_before" in struct_signals and body_signals)
    )
    return {
        "suspect_solution": suspect,
        "signals": all_signals,
        "has_question_prompt": has_question_prompt,
    }


def format_question_for_tagging(index: int, q: dict[str, Any]) -> dict[str, Any]:
    """Tạo bản tóm tắt đầy đủ ngữ cảnh ranh giới + lời giải hiện có cho từng mục ở Stage 2."""
    sections: list[str] = []
    for field_name in ("main", "question", "part", "end", "choices", "statements"):
        block = q.get(field_name)
        if isinstance(block, dict):
            prefix_label = field_name if field_name in ("part", "choices", "statements") else None
            rendered = _render_block_to_text(
                block,
                include_row_numbers=True,
                section_prefix_label=prefix_label,
            )
            if rendered:
                if prefix_label and _prefixes_of_block(block):
                    sections.append(rendered)
                else:
                    sections.append(f"[{field_name}]\n{rendered}")

    if not sections and _is_non_empty_solution_value(q.get("solution")):
        sol = q["solution"]
        if isinstance(sol, dict) and "full" in sol and isinstance(sol["full"], dict):
            sol_rendered = _render_block_to_text(sol["full"], include_row_numbers=True)
        elif _is_text_block(sol):
            sol_rendered = _render_block_to_text(sol, include_row_numbers=True)
        else:
            sol_rendered = _solution_to_plain_text(sol)
        if sol_rendered:
            sections.append(f"[solution_block]\n{sol_rendered}")

    text = "\n".join(sections)
    payload: dict[str, Any] = {
        "index": index,
        "question_type": q.get("question_type"),
    }
    if q.get("point") is not None:
        payload["point"] = q.get("point")

    chunk_meta = q.get("_chunk_meta")
    if isinstance(chunk_meta, dict):
        pr = chunk_meta.get("page_range") or []
        total_p = chunk_meta.get("total_pages")
        pages_str = f"{pr[0]}-{pr[1]}/{total_p}" if len(pr) == 2 and total_p else None
        payload["source"] = {
            "file": chunk_meta.get("source_name"),
            "chunk": int(chunk_meta.get("chunk_index", 0)) + 1,
            "pages": pages_str,
            "is_chunk_start": bool(chunk_meta.get("is_chunk_start", False)),
            "is_chunk_end": bool(chunk_meta.get("is_chunk_end", False)),
            "boundary_before": bool(chunk_meta.get("boundary_before", False)),
            "boundary_after": bool(chunk_meta.get("boundary_after", False)),
        }

    ocr_hints = q.get("_ocr_hints")
    if isinstance(ocr_hints, dict) and ocr_hints:
        payload["ocr_hints"] = dict(ocr_hints)

    payload["text"] = text
    payload["existing_solution"] = _render_solution_summary(q)

    hints = detect_solution_signals(text, raw_question=q)
    if hints is not None:
        payload["solution_hints"] = hints
    return payload


# ──────────────────────────── Source-Aware Batching & Seam Map ─────────────
def _item_source_name(q: dict[str, Any]) -> str | None:
    cm = q.get("_chunk_meta")
    if isinstance(cm, dict) and isinstance(cm.get("source_name"), str) and cm["source_name"].strip():
        return cm["source_name"].strip()
    return None


def _item_chunk_index(q: dict[str, Any]) -> int | None:
    cm = q.get("_chunk_meta")
    if isinstance(cm, dict) and cm.get("chunk_index") is not None:
        try:
            return int(cm["chunk_index"])
        except (TypeError, ValueError):
            return None
    return None


def build_source_aware_batches(
    compact_items: list[dict[str, Any]],
    body: list[dict[str, Any]],
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> list[list[dict[str, Any]]]:
    """
    Gom nhóm các mục liên tiếp cùng `source_name` để giữ trọn vẹn 1 đề thi trong cùng 1 batch
    (tránh cắt đôi câu hỏi và lời giải qua 2 batch khác nhau). Nếu 1 file đơn lẻ vượt ngưỡng
    `max(batch_size, DEFAULT_SINGLE_FILE_MAX_BATCH)`, tách sạch theo ranh giới chunk.
    """
    batch_size = max(1, int(batch_size))
    single_file_cap = max(batch_size, DEFAULT_SINGLE_FILE_MAX_BATCH)

    # Nhóm các item liên tiếp theo source_name (hoặc None nếu JSON cũ không có _chunk_meta)
    file_groups: list[tuple[str | None, list[dict[str, Any]]]] = []
    for item in compact_items:
        src = _item_source_name(body[item["index"]])
        if not file_groups or file_groups[-1][0] != src:
            file_groups.append((src, [item]))
        else:
            file_groups[-1][1].append(item)

    batches: list[list[dict[str, Any]]] = []
    current_batch: list[dict[str, Any]] = []

    def _flush() -> None:
        nonlocal current_batch
        if current_batch:
            batches.append(current_batch)
            current_batch = []

    for src, group in file_groups:
        if len(group) <= batch_size:
            if current_batch and len(current_batch) + len(group) > batch_size:
                _flush()
            current_batch.extend(group)
            continue

        # File đơn lẻ lớn hơn batch_size
        _flush()
        if src is not None and len(group) <= single_file_cap:
            batches.append(group)
            continue

        # File quá lớn -> chia theo ranh giới chunk (hoặc batch_size nếu không có chunk_index)
        if src is not None:
            print(
                f"   ⚠️  File '{src}' có {len(group)} mục (> {single_file_cap}), "
                f"tách batch theo ranh giới chunk.",
                flush=True,
            )
            chunk_groups: list[list[dict[str, Any]]] = []
            last_cidx: int | None = None
            for it in group:
                cidx = _item_chunk_index(body[it["index"]])
                if not chunk_groups or cidx != last_cidx:
                    chunk_groups.append([it])
                    last_cidx = cidx
                else:
                    chunk_groups[-1].append(it)
            sub_batch: list[dict[str, Any]] = []
            for cg in chunk_groups:
                if sub_batch and len(sub_batch) + len(cg) > batch_size:
                    batches.append(sub_batch)
                    sub_batch = []
                if len(cg) > batch_size:
                    if sub_batch:
                        batches.append(sub_batch)
                        sub_batch = []
                    for i in range(0, len(cg), batch_size):
                        batches.append(cg[i : i + batch_size])
                else:
                    sub_batch.extend(cg)
            if sub_batch:
                batches.append(sub_batch)
        else:
            for i in range(0, len(group), batch_size):
                batches.append(group[i : i + batch_size])

    _flush()
    return batches


def build_chunk_seam_summary(
    batch_items: list[dict[str, Any]],
    body: list[dict[str, Any]],
) -> str:
    """Xây dựng bản đồ các ranh giới ghép file/chunk trong batch để model chú ý đặc biệt."""
    per_file: dict[str, dict[int, dict[str, Any]]] = collections.OrderedDict()
    for item in batch_items:
        idx = item["index"]
        cm = body[idx].get("_chunk_meta")
        if not isinstance(cm, dict):
            continue
        src = str(cm.get("source_name") or "").strip()
        if not src:
            continue
        cidx = int(cm.get("chunk_index", 0))
        file_map = per_file.setdefault(src, {})
        entry = file_map.get(cidx)
        if entry is None:
            file_map[cidx] = {
                "chunk_index": cidx,
                "page_range": cm.get("page_range") or [],
                "total_pages": cm.get("total_pages"),
                "indices": [idx],
            }
        else:
            entry["indices"].append(idx)

    lines: list[str] = []
    for src, chunks_map in per_file.items():
        if len(chunks_map) < 2:
            continue
        ordered_chunks = sorted(chunks_map.values(), key=lambda c: c["chunk_index"])
        lines.append(f"• File \"{src}\" ({len(ordered_chunks)} chunk):")
        for pos, info in enumerate(ordered_chunks):
            pr = info["page_range"]
            tp = info["total_pages"]
            page_txt = f"trang {pr[0]}-{pr[1]}/{tp}" if len(pr) == 2 and tp else f"trang {pr}"
            idxs = info["indices"]
            idx_txt = f"indices [{idxs[0]}..{idxs[-1]}]" if len(idxs) > 1 else f"index [{idxs[0]}]"
            lines.append(f"  - Chunk {info['chunk_index'] + 1} ({page_txt}): {idx_txt}")
            if pos + 1 < len(ordered_chunks):
                next_pr = ordered_chunks[pos + 1]["page_range"]
                end_p = pr[1] if len(pr) == 2 else "?"
                start_next = next_pr[0] if len(next_pr) == 2 else "?"
                lines.append(
                    f"  --- RANH GIỚI GHÉP FILE (trang {end_p} → trang {start_next}) --- "
                    f"Kiểm tra kỹ xem mục đầu Chunk {ordered_chunks[pos + 1]['chunk_index'] + 1} "
                    f"là phần nối tiếp câu hỏi hay lời giải bị cắt của các mục ở Chunk trước!"
                )
    return "\n".join(lines)


# ──────────────────────────── Prompt & Response Parse ──────────────────────
def build_tagger_system_prompt(tags_md_path: Path = TAGS_MD_PATH) -> str:
    """Xây dựng system prompt cho Stage 2 từ resource/tags_01_v2.md."""
    if not tags_md_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file tags: {tags_md_path}")

    tags_doc = tags_md_path.read_text(encoding="utf-8")
    return (
        f"{tags_doc}\n\n"
        "# Stage 2 Task: Chunk-Boundary Stitching, Complete Solution Merging & Strict Topic Tagging\n"
        "You will receive a JSON array of extracted math items from Stage 1 OCR, each identified by its integer `index`.\n"
        "Each item may include:\n"
        "- `source`: `{file, chunk, pages, is_chunk_start, is_chunk_end, boundary_before, boundary_after}`\n"
        "- `ocr_hints`: flags from Stage 1 (`continues_from_prev`, `truncated_at_end`, `is_solution_fragment`, `solution_for_label`)\n"
        "- `text`: extracted content with block headers (`[main]`, `[question]`, `[part a]`, `[end]`, `[solution_block]`) and exact row markers `(R01)`, `(R02)`, ...\n"
        "- `existing_solution`: status & head+tail preview of the solution already stored inside the item (`missing` vs `present`, per sub-part for `FRQ_MP`)\n"
        "- `solution_hints`: clues from the regex/structure pre-screener\n\n"
        "For EVERY item, assign EXACTLY ONE `action`:\n\n"
        "1. `\"action\": \"keep\"` — Genuine exam question.\n"
        "   - Assign 1–2 exact `section_tags` (3+ only if it genuinely tests 3+ distinct topics) from the Tag List table above for the resolved `subject`.\n"
        "   - Tags must cover ALL parts of the question, including any continuation items merged into it via `merge_question`.\n"
        "   - NEVER invent, abbreviate, or modify tag names.\n\n"
        "2. `\"action\": \"merge_question\"` — Continuation of an earlier question split across a chunk/page boundary **within the SAME `source.file`**.\n"
        "   - Set `\"section_tags\": []` and `\"target_index\": <earlier genuine question index>`.\n"
        "   - Optional `\"target_part\"`: set to a sub-part letter (e.g. `\"b\"`) if continuing that specific sub-part, or `\"main\"` / `\"end\"` if continuing the stem/closing line; omit/null if it adds new sub-parts or continues a flat `FRQ_SP`.\n\n"
        "3. `\"action\": \"merge_solution\"` — Printed solution / answer-key fragment OR continuation of a truncated solution across a chunk/page boundary **belonging to an earlier question in the SAME `source.file`**.\n"
        "   - **CRITICAL RULE**: NEVER use `\"drop\"` for a solution fragment whose matching question exists in the batch! ALWAYS merge it completely into the right `target_index` so NO solution content is cut off or lost!\n"
        "   - Pay special attention to `existing_solution` of earlier questions in the same file: check which parts are `\"missing\"` or end abruptly right before a `RANH GIỚI GHÉP FILE` (chunk boundary)!\n"
        "   - Set `\"section_tags\": []` and `\"target_index\": <matching question index>`, plus the most precise destination spec:\n"
        "     a) **Single-part target (`FRQ_SP`, `MCQ_SA`, `MCQ_MA`, `TFQ`)**: just set `\"target_index\": N` (leave `target_part`, `part_mapping`, `row_splits` null).\n"
        "     b) **Whole item belongs to ONE sub-part of an `FRQ_MP` target** (e.g. continuation of `c)`, even if Stage 1 mistakenly used `[part a]`, `[part b]`, `[part c]` for sub-cases like `+) Với \\lambda = ...`): set `\"target_index\": N, \"target_part\": \"c\"`.\n"
        "     c) **Structured blocks/prefixes map to specific sub-parts of an `FRQ_MP` target** (e.g. `[main]` continues part `b` and `[part c]` is part `c`, or `[part a..d]` map to `a..d`): set `\"target_index\": N, \"part_mapping\": {\"main\": \"b\", \"c\": \"c\"}`. Keys may be `\"main\"`, `\"question\"`, `\"end\"`, or single-letter prefixes `\"a\"`, `\"b\"`, ...; values are target sub-part letters `\"a\"`, `\"b\"`, ...\n"
        "     d) **Flat block (`[question]` or `[main]`) contains rows belonging to multiple sub-parts or multiple questions** (using exact `(Rxx)` row markers shown in `text`): set `\"row_splits\": [{\"from_row\": 1, \"to_row\": 4, \"target_index\": 3, \"target_part\": \"b\"}, {\"from_row\": 5, \"to_row\": 14, \"target_index\": 3, \"target_part\": \"c\"}]` (optional `\"block\": \"question\"|\"main\"`).\n\n"
        "4. `\"action\": \"drop\"` — ONLY when the item is:\n"
        "   - An exact duplicate of a solution already completely present in `existing_solution`, OR\n"
        "   - An orphan solution fragment whose question does NOT appear anywhere in the batch/file, OR\n"
        "   - Non-question junk (cover note, header-only noise, etc.).\n\n"
        "Strict rules:\n"
        "- NEVER merge across two different `source.file` documents!\n"
        "- NEVER alter, rewrite, or echo back question or solution texts.\n"
        "- Provide a brief `\"reason\"` for every `merge_question`, `merge_solution`, or `drop` entry.\n"
        "- Determine or confirm the document `subject` (`\"Calculus 1\"` or `\"Algebra\"`, or respect the provided Subject).\n"
        "- Output valid JSON ONLY in the exact schema below:\n"
        "{\n"
        '  "subject": "Algebra",\n'
        '  "results": [\n'
        '    {"index": 0, "action": "keep", "section_tags": ["c1_mappings"]},\n'
        '    {"index": 3, "action": "keep", "section_tags": ["c4_matrix_representation", "c4_kernel_and_image", "c4_eigenvalues_eigenvectors_matrix"]},\n'
        '    {"index": 6, "action": "merge_solution", "section_tags": [], "target_index": 3, "part_mapping": {"main": "b"}, "reason": "Continuation of Câu 4b solution after chunk boundary"},\n'
        '    {"index": 7, "action": "merge_solution", "section_tags": [], "target_index": 3, "target_part": "c", "reason": "Full Câu 4c solution (a_, b_, c_ are eigenvalue cases, not sub-parts)"},\n'
        '    {"index": 8, "action": "merge_solution", "section_tags": [], "target_index": 4, "part_mapping": {"a": "a", "b": "b", "c": "c", "d": "d"}, "reason": "Solutions for Câu 5 a-d"},\n'
        '    {"index": 9, "action": "merge_question", "section_tags": [], "target_index": 5, "reason": "Continuation of Câu 6 question stem"}\n'
        "  ]\n"
        "}\n"
        "Every input `index` you are asked to classify MUST appear once in `results`."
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


def _parse_optional_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _parse_entry_to_result(entry: dict[str, Any]) -> tuple[int, TagResult] | None:
    if "index" not in entry:
        return None
    q_idx = _parse_optional_int(entry.get("index"))
    if q_idx is None:
        return None

    raw_action = entry.get("action")
    action: str
    target_index: int | None = None

    if isinstance(raw_action, str) and raw_action.strip().lower() in VALID_ACTIONS:
        action = raw_action.strip().lower()
        target_index = _parse_optional_int(entry.get("target_index"))
        if target_index is None:
            target_index = _parse_optional_int(entry.get("solution_for_index"))
    elif entry.get("is_solution"):
        # Legacy response compatibility
        sol_ref = _parse_optional_int(entry.get("solution_for_index"))
        if sol_ref is None:
            sol_ref = _parse_optional_int(entry.get("target_index"))
        if sol_ref is not None:
            action = "merge_solution"
            target_index = sol_ref
        else:
            action = "drop"
    else:
        action = "keep"

    raw_target_part = entry.get("target_part")
    target_part: str | None = None
    if isinstance(raw_target_part, str) and raw_target_part.strip():
        target_part = raw_target_part.strip().lower()

    part_mapping: dict[str, str] | None = None
    raw_pm = entry.get("part_mapping")
    if isinstance(raw_pm, dict):
        cleaned_pm: dict[str, str] = {}
        for k, v in raw_pm.items():
            ks = str(k).strip().lower()
            vs = str(v).strip().lower() if v is not None else ""
            if ks and vs:
                cleaned_pm[ks] = vs
        if cleaned_pm:
            part_mapping = cleaned_pm

    row_splits: list[RowSplit] | None = None
    raw_rs = entry.get("row_splits")
    if isinstance(raw_rs, list):
        parsed_rs: list[RowSplit] = []
        for sp in raw_rs:
            if not isinstance(sp, dict):
                continue
            fr = _parse_optional_int(sp.get("from_row"))
            tr = _parse_optional_int(sp.get("to_row"))
            if fr is None or tr is None or tr < fr:
                continue
            sp_part_raw = sp.get("target_part")
            sp_part = sp_part_raw.strip().lower() if isinstance(sp_part_raw, str) and sp_part_raw.strip() else None
            sp_tidx = _parse_optional_int(sp.get("target_index"))
            sp_blk_raw = sp.get("block")
            sp_blk = sp_blk_raw.strip().lower() if isinstance(sp_blk_raw, str) and sp_blk_raw.strip() else None
            parsed_rs.append(
                RowSplit(
                    from_row=fr,
                    to_row=tr,
                    target_part=sp_part,
                    target_index=sp_tidx,
                    block=sp_blk,
                )
            )
        if parsed_rs:
            row_splits = parsed_rs

    raw_reason = entry.get("reason")
    reason = raw_reason.strip() if isinstance(raw_reason, str) and raw_reason.strip() else None

    if action == "keep":
        raw_tags = entry.get("section_tags")
        tags = (
            [str(t).strip() for t in raw_tags if str(t).strip()]
            if isinstance(raw_tags, list)
            else []
        )
    else:
        tags = []

    return q_idx, TagResult(
        section_tags=tags,
        action=action,
        target_index=target_index,
        target_part=target_part,
        part_mapping=part_mapping,
        row_splits=row_splits,
        reason=reason,
    )


def tag_batch(
    client: genai.Client,
    items: list[dict[str, Any]],
    system_prompt: str,
    rate_limiter: FreeTierRateLimiter,
    model: str = DEFAULT_MODEL,
    subject_hint: str | None = None,
    rejected_feedback: dict[int, list[str]] | None = None,
    merge_feedback: dict[int, str] | None = None,
    seam_summary: str | None = None,
    retry_target_indices: set[int] | None = None,
    label: str = "Tagging",
) -> tuple[str | None, dict[int, TagResult]]:
    """Gọi `gemini-3.5-flash` với ThinkingLevel.HIGH cho 1 batch câu hỏi/lời giải."""
    prompt_lines = [
        "Hãy kiểm tra ranh giới ghép file/chunk, xác định hành động (`keep`, `merge_question`, `merge_solution`, `drop`) "
        "và gắn `section_tags` chính xác cho từng mục trong danh sách JSON sau. "
        "TUYỆT ĐỐI không bỏ sót lời giải hay phần nối tiếp của câu hỏi bị cắt qua ranh giới chunk.",
    ]
    if subject_hint:
        prompt_lines.append(f'Subject bắt buộc: "{subject_hint}". Chỉ dùng tag thuộc môn này.')
    if seam_summary:
        prompt_lines.append("\n=== BẢN ĐỒ RANH GIỚI GHÉP FILE/CHUNK TRONG BATCH ===")
        prompt_lines.append(seam_summary)
        prompt_lines.append("=== HẾT BẢN ĐỒ RANH GIỚI ===\n")
    if retry_target_indices is not None:
        prompt_lines.append(
            f"LƯU Ý RETRY: Chỉ bắt buộc trả kết quả sửa lỗi cho các index sau: {sorted(retry_target_indices)}. "
            "Các mục khác trong danh sách JSON chỉ là ngữ cảnh để đối chiếu `source.file` và `existing_solution`."
        )
    if rejected_feedback:
        prompt_lines.append(
            "LƯU Ý SỬA LỖI TAG: Ở lần trước, các tag sau không hợp lệ hoặc bị thiếu. "
            "Hãy chọn lại đúng tag có trong bảng cho các index dưới đây "
            '(hoặc trả về `"action": "merge_solution"` / `"merge_question"` / `"drop"` nếu phù hợp):'
        )
        for idx, bad_tags in sorted(rejected_feedback.items()):
            if bad_tags:
                prompt_lines.append(f"  - index {idx}: các tag bị từ chối = {bad_tags}")
            else:
                prompt_lines.append(f"  - index {idx}: bị thiếu hoặc rỗng section_tags")
    if merge_feedback:
        prompt_lines.append(
            "LƯU Ý SỬA LỖI GHÉP (merge_question / merge_solution): "
            "Các quyết định ghép sau không hợp lệ, hãy sửa lại `target_index` (cùng `source.file`, trỏ tới câu `keep` hợp lệ) hoặc chọn action phù hợp:"
        )
        for idx, msg in sorted(merge_feedback.items()):
            prompt_lines.append(f"  - index {idx}: {msg}")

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
            if not isinstance(entry, dict):
                continue
            parsed_item = _parse_entry_to_result(entry)
            if parsed_item is not None:
                q_idx, res = parsed_item
                mapping[q_idx] = res

        return detected_subject, mapping

    raise last_err or RuntimeError(f"{label}: Gắn tag thất bại.")


# ──────────────────────────── Deterministic Merge Helpers ──────────────────
def _format_row_num(row: int) -> str:
    return f"{row:02d}" if row < 100 else str(row)


def _max_row_number(block: dict[str, Any], prefix: str | None = None) -> int:
    max_row = 0
    for key in block:
        m = _KEY_RE.match(str(key))
        if not m:
            continue
        p, _ctype, row_s, _col_s = m.groups()
        if prefix is not None and (p or "") != prefix:
            continue
        if prefix is None and p:
            continue
        max_row = max(max_row, int(row_s))
    return max_row


def _offset_block_rows(
    block: dict[str, Any],
    row_offset: int,
    strip_prefix: bool = False,
    add_prefix: str | None = None,
) -> dict[str, Any]:
    shifted: dict[str, Any] = {}
    for key, val in block.items():
        m = _KEY_RE.match(str(key))
        if not m:
            continue
        prefix, ctype, row_s, col_s = m.groups()
        new_row = int(row_s) + max(0, row_offset)
        if add_prefix:
            new_prefix = f"{add_prefix}_"
        elif strip_prefix:
            new_prefix = ""
        else:
            new_prefix = f"{prefix}_" if prefix else ""
        new_key = f"{new_prefix}{ctype}_{_format_row_num(new_row)}_{int(col_s):02d}"
        shifted[new_key] = copy.deepcopy(val)
    return shifted


def _normalize_block_rows(block: dict[str, Any], strip_prefix: bool = True, add_prefix: str | None = None) -> dict[str, Any]:
    """Chuẩn hoá lại số dòng bắt đầu từ 01 theo đúng thứ tự xuất hiện."""
    entries: list[tuple[str, int, int, str, Any]] = []
    for key, val in block.items():
        m = _KEY_RE.match(str(key))
        if not m:
            continue
        prefix, ctype, row_s, col_s = m.groups()
        entries.append((prefix or "", int(row_s), int(col_s), ctype, val))
    if not entries:
        return {}

    if strip_prefix or add_prefix:
        # Giữ nguyên thứ tự theo (prefix, row) rồi đánh lại số dòng liên tục 1..N
        row_map: dict[tuple[str, int], int] = {}
        out: dict[str, Any] = {}
        next_row = 1
        col_counter: dict[tuple[int, str], int] = collections.Counter()
        for prefix, row_num, col_num, ctype, val in sorted(entries, key=lambda x: (x[0], x[1], x[2])):
            rk = (prefix, row_num)
            if rk not in row_map:
                row_map[rk] = next_row
                next_row += 1
            new_row = row_map[rk]
            col_counter[(new_row, ctype)] += 1
            new_col = col_counter[(new_row, ctype)]
            p_str = f"{add_prefix}_" if add_prefix else ""
            out[f"{p_str}{ctype}_{_format_row_num(new_row)}_{new_col:02d}"] = copy.deepcopy(val)
        return out

    # Giữ nguyên prefix, chuẩn hoá row theo từng prefix
    row_map_p: dict[tuple[str, int], int] = {}
    next_row_p: dict[str, int] = collections.Counter()
    out_p: dict[str, Any] = {}
    col_counter_p: dict[tuple[str, int, str], int] = collections.Counter()
    for prefix, row_num, col_num, ctype, val in sorted(entries, key=lambda x: (x[0], x[1], x[2])):
        rk = (prefix, row_num)
        if rk not in row_map_p:
            next_row_p[prefix] += 1
            row_map_p[rk] = next_row_p[prefix]
        new_row = row_map_p[rk]
        col_counter_p[(prefix, new_row, ctype)] += 1
        new_col = col_counter_p[(prefix, new_row, ctype)]
        p_str = f"{prefix}_" if prefix else ""
        out_p[f"{p_str}{ctype}_{_format_row_num(new_row)}_{new_col:02d}"] = copy.deepcopy(val)
    return out_p


def _strip_point_badges(text: str) -> str:
    cur = text
    while True:
        new_cur = _POINT_BADGE_RE.sub("", cur, count=1)
        if new_cur == cur:
            return cur
        cur = new_cur


def _strip_leading_solution_header(block: dict[str, Any]) -> dict[str, Any]:
    """Loại bỏ tiêu đề 'Giải câu N.' / 'Lời giải:' / '[2đ]' ở đầu block nếu có."""
    if not isinstance(block, dict):
        return {}
    keys_sorted = sorted(
        (k for k in block if _KEY_RE.match(str(k))),
        key=lambda k: (
            _KEY_RE.match(str(k)).group(1) or "",
            int(_KEY_RE.match(str(k)).group(3)),
            int(_KEY_RE.match(str(k)).group(4)),
        ),
    )
    if not keys_sorted:
        return {}

    out = copy.deepcopy(block)
    first_key = keys_sorted[0]
    m0 = _KEY_RE.match(str(first_key))
    if m0 and m0.group(2) == "line" and isinstance(out.get(first_key), str):
        stripped = _LEADING_SOLUTION_HEADER_RE.sub("", out[first_key], count=1)
        if stripped != out[first_key]:
            stripped = _strip_point_badges(stripped).strip()
            if stripped:
                out[first_key] = stripped
            else:
                del out[first_key]
                # Nếu key kế tiếp cùng dòng chỉ là badge điểm ("2", "điểm", "[2đ]"), kiểm tra để bỏ luôn
                rem_first_row = [
                    k for k in keys_sorted[1:]
                    if (
                        (_KEY_RE.match(str(k)).group(1) or "") == (m0.group(1) or "")
                        and int(_KEY_RE.match(str(k)).group(3)) == int(m0.group(3))
                    )
                ]
                rem_text = _format_row_segments(
                    [
                        (
                            int(_KEY_RE.match(str(k)).group(4)),
                            _KEY_RE.match(str(k)).group(2),
                            out[k],
                        )
                        for k in rem_first_row
                        if k in out
                    ]
                )
                cleaned_rem = _strip_point_badges(rem_text.replace("$", "")).strip()
                if rem_first_row and not cleaned_rem:
                    for k in rem_first_row:
                        out.pop(k, None)
    return out


def _strip_leading_part_label(block: dict[str, Any], part_letter: str | None) -> dict[str, Any]:
    """Loại bỏ nhãn đầu dòng kiểu 'a) (0.5)' / 'b.' khi tách/ghép vào solution['a']/['b']."""
    if not isinstance(block, dict) or not part_letter or not _SINGLE_LETTER_RE.match(part_letter):
        return copy.deepcopy(block) if isinstance(block, dict) else {}

    keys_sorted = sorted(
        (k for k in block if _KEY_RE.match(str(k))),
        key=lambda k: (
            _KEY_RE.match(str(k)).group(1) or "",
            int(_KEY_RE.match(str(k)).group(3)),
            int(_KEY_RE.match(str(k)).group(4)),
        ),
    )
    if not keys_sorted:
        return {}

    out = copy.deepcopy(block)
    first_key = keys_sorted[0]
    m0 = _KEY_RE.match(str(first_key))
    label_re = re.compile(
        rf"^\s*(?:\(\s*{re.escape(part_letter)}\s*\)|{re.escape(part_letter)}\s*[).:])\s*",
        re.IGNORECASE,
    )
    if m0 and m0.group(2) == "line" and isinstance(out.get(first_key), str):
        stripped = label_re.sub("", out[first_key], count=1)
        if stripped != out[first_key]:
            stripped = _strip_point_badges(stripped).strip()
            if stripped:
                out[first_key] = stripped
            else:
                del out[first_key]
    return out


def _is_header_only_block(block: Any) -> bool:
    """Kiểm tra block sau khi bỏ 'Giải câu N.' và điểm số có còn nội dung thực sự không."""
    if not isinstance(block, dict) or not _is_text_block(block):
        return True
    stripped = _strip_leading_solution_header(block)
    text = _render_block_to_text(stripped).strip()
    if not text:
        return True
    cleaned = _strip_point_badges(text.replace("$", "")).strip()
    return len(cleaned) == 0


def _extract_prefixed_subblock(part_block: dict[str, Any], prefix: str, strip_label: bool = True) -> dict[str, Any]:
    sub: dict[str, Any] = {}
    for k, v in part_block.items():
        m = _KEY_RE.match(str(k))
        if m and (m.group(1) or "") == prefix:
            sub[k] = copy.deepcopy(v)
    norm = _normalize_block_rows(sub, strip_prefix=True)
    if strip_label:
        norm = _strip_leading_part_label(norm, prefix)
        norm = _normalize_block_rows(norm, strip_prefix=True)
    return norm


def _slice_block_by_rows(block: dict[str, Any], from_row: int, to_row: int) -> dict[str, Any]:
    sliced: dict[str, Any] = {}
    for k, v in block.items():
        m = _KEY_RE.match(str(k))
        if not m:
            continue
        row_num = int(m.group(3))
        if from_row <= row_num <= to_row:
            sliced[k] = copy.deepcopy(v)
    return _normalize_block_rows(sliced, strip_prefix=True)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _append_text_block(dst: dict[str, Any] | None, src: dict[str, Any] | None) -> dict[str, Any] | None:
    """Nối `src` vào cuối `dst` với row offset an toàn và chống nhân đôi đoạn trùng hệt."""
    src_norm = _normalize_block_rows(src, strip_prefix=True) if isinstance(src, dict) and _is_text_block(src) else {}
    dst_norm = copy.deepcopy(dst) if isinstance(dst, dict) and _is_text_block(dst) else {}

    if not src_norm:
        return dst_norm if dst_norm else (copy.deepcopy(dst) if dst is not None else None)
    if not dst_norm:
        return src_norm

    src_plain = _norm_ws(_render_block_to_text(src_norm))
    dst_plain = _norm_ws(_render_block_to_text(dst_norm))
    if src_plain and len(src_plain) >= 12 and src_plain in dst_plain:
        return dst_norm

    offset = _max_row_number(dst_norm)
    shifted = _offset_block_rows(src_norm, offset, strip_prefix=True)
    dst_norm.update(shifted)
    return dst_norm


def _append_prefixed_block(dst: dict[str, Any] | None, src: dict[str, Any] | None, prefix: str) -> dict[str, Any]:
    """Nối `src` (được unprefix trước) vào `dst` dưới prefix `f'{prefix}_'` với offset theo prefix đó."""
    dst_out = copy.deepcopy(dst) if isinstance(dst, dict) else {}
    if not isinstance(src, dict) or not _is_text_block(src):
        return dst_out
    src_norm = _normalize_block_rows(src, strip_prefix=True)
    if not src_norm:
        return dst_out
    offset = _max_row_number(dst_out, prefix=prefix)
    shifted = _offset_block_rows(src_norm, offset, add_prefix=prefix)
    dst_out.update(shifted)
    return dst_out


def _extract_solution_as_text_block(sol: Any) -> dict[str, Any]:
    if not isinstance(sol, dict):
        return {}
    if "full" in sol and isinstance(sol["full"], dict):
        return _normalize_block_rows(sol["full"], strip_prefix=True)
    if _is_text_block(sol):
        return _normalize_block_rows(sol, strip_prefix=True)
    combined: dict[str, Any] = {}
    for k, v in sorted(sol.items()):
        if str(k).startswith("_"):
            continue
        if isinstance(v, dict) and _is_text_block(v):
            combined = _append_text_block(combined, v) or combined
    return combined


def _flatten_item_to_text_block(
    item: dict[str, Any],
    strip_header: bool = True,
    strip_part_label: str | None = None,
) -> dict[str, Any]:
    """
    Gom toàn bộ nội dung của một item (`main`, `question`, mọi prefix của `part`, `end`,
    hoặc fallback `solution` nếu thân rỗng) thành 1 TEXT_BLOCK phẳng không mất chữ nào.
    """
    combined: dict[str, Any] = {}

    for field_name in ("main", "question"):
        blk = item.get(field_name)
        if isinstance(blk, dict) and _is_text_block(blk):
            candidate = _strip_leading_solution_header(blk) if strip_header else copy.deepcopy(blk)
            if strip_header and _is_header_only_block(blk):
                continue
            combined = _append_text_block(combined, candidate) or combined

    part_blk = item.get("part")
    if isinstance(part_blk, dict) and _is_text_block(part_blk):
        prefixes = _prefixes_of_block(part_blk)
        if prefixes:
            for p in prefixes:
                # KHÔNG strip nhãn ở các case con (vd: +) Với ...), chỉ strip nếu khớp strip_part_label ở đầu
                sub = _extract_prefixed_subblock(part_blk, p, strip_label=False)
                if strip_header and not combined:
                    sub = _strip_leading_solution_header(sub)
                combined = _append_text_block(combined, sub) or combined
        else:
            candidate = _strip_leading_solution_header(part_blk) if (strip_header and not combined) else part_blk
            combined = _append_text_block(combined, candidate) or combined

    end_blk = item.get("end")
    if isinstance(end_blk, dict) and _is_text_block(end_blk):
        combined = _append_text_block(combined, end_blk) or combined

    if not combined and _is_non_empty_solution_value(item.get("solution")):
        combined = _extract_solution_as_text_block(item.get("solution"))
        if strip_header and combined:
            combined = _strip_leading_solution_header(combined)

    if strip_part_label and combined:
        combined = _strip_leading_part_label(combined, strip_part_label)

    return _normalize_block_rows(combined, strip_prefix=True) if combined else {}


def _ensure_frq_mp_solution_dict(target_q: dict[str, Any]) -> dict[str, Any]:
    part_prefixes = _prefixes_of_block(target_q.get("part"))
    cur_sol = target_q.get("solution")
    if isinstance(cur_sol, dict) and not _is_text_block(cur_sol):
        sol_dict = cur_sol
    else:
        sol_dict = {}
    for p in part_prefixes:
        sol_dict.setdefault(p, None)
    target_q["solution"] = sol_dict
    return sol_dict


def _attach_block_to_target_solution(
    dst_q: dict[str, Any],
    block: dict[str, Any] | None,
    target_part: str | None = None,
) -> bool:
    if not isinstance(block, dict) or not _is_text_block(block):
        return False

    q_type = str(dst_q.get("question_type") or "")
    if q_type == "FRQ_MP":
        sol_dict = _ensure_frq_mp_solution_dict(dst_q)
        if target_part and target_part not in ("full", "main", "question", "end"):
            existing = sol_dict.get(target_part)
            sol_dict[target_part] = _append_text_block(existing if isinstance(existing, dict) else None, block)
            return True
        # Nếu target_part không rõ, gắn vào ý duy nhất còn thiếu hoặc gắn key _unassigned/full
        missing = [p for p in _prefixes_of_block(dst_q.get("part")) if not _is_non_empty_solution_value(sol_dict.get(p))]
        if len(missing) == 1:
            sol_dict[missing[0]] = _append_text_block(None, block)
            return True
        sol_dict["full"] = _append_text_block(
            sol_dict.get("full") if isinstance(sol_dict.get("full"), dict) else None,
            block,
        )
        return True

    if q_type in ("MCQ_SA", "MCQ_MA", "TFQ"):
        cur_sol = dst_q.get("solution")
        if isinstance(cur_sol, dict) and ("answer" in cur_sol or "full" in cur_sol):
            cur_sol["full"] = _append_text_block(
                cur_sol.get("full") if isinstance(cur_sol.get("full"), dict) else None,
                block,
            )
        elif isinstance(cur_sol, (str, list)):
            dst_q["solution"] = {
                "answer": copy.deepcopy(cur_sol),
                "full": _normalize_block_rows(block, strip_prefix=True),
            }
        elif _is_text_block(cur_sol):
            dst_q["solution"] = {
                "answer": None,
                "full": _append_text_block(cur_sol, block),
            }
        else:
            dst_q["solution"] = {
                "answer": None,
                "full": _normalize_block_rows(block, strip_prefix=True),
            }
        return True

    # FRQ_SP hoặc mặc định
    cur_sol = dst_q.get("solution")
    dst_q["solution"] = _append_text_block(cur_sol if isinstance(cur_sol, dict) and _is_text_block(cur_sol) else None, block)
    return True


def _merge_solution_value(dst_q: dict[str, Any], src_sol: Any) -> None:
    """Ghép thêm `curr_q["solution"]` (nếu có) vào `dst_q["solution"]` khi chạy merge_question."""
    if not _is_non_empty_solution_value(src_sol):
        return
    if dst_q.get("question_type") == "FRQ_MP" and isinstance(src_sol, dict) and not _is_text_block(src_sol):
        sol_dict = _ensure_frq_mp_solution_dict(dst_q)
        for k, v in src_sol.items():
            if str(k).startswith("_") or not _is_non_empty_solution_value(v):
                continue
            if isinstance(v, dict) and _is_text_block(v):
                sol_dict[k] = _append_text_block(
                    sol_dict.get(k) if isinstance(sol_dict.get(k), dict) else None,
                    v,
                )
            elif sol_dict.get(k) is None:
                sol_dict[k] = copy.deepcopy(v)
        return

    src_blk = _extract_solution_as_text_block(src_sol)
    if src_blk:
        _attach_block_to_target_solution(dst_q, src_blk)
    elif dst_q.get("solution") is None:
        dst_q["solution"] = copy.deepcopy(src_sol)


def _apply_merge_question(
    target_q: dict[str, Any],
    curr_q: dict[str, Any],
    target_part: str | None = None,
) -> list[str]:
    """Ghép phần nối tiếp của câu hỏi vào `target_q`."""
    notes: list[str] = []
    t_type = str(target_q.get("question_type") or "")
    has_curr_part = isinstance(curr_q.get("part"), dict) and _is_text_block(curr_q["part"])
    has_target_part = isinstance(target_q.get("part"), dict) and _is_text_block(target_q["part"])

    # Trường hợp đặc biệt: FRQ_SP được bổ sung các ý a, b, c -> nâng cấp thành FRQ_MP
    if t_type == "FRQ_SP" and has_curr_part and not has_target_part:
        target_q["question_type"] = "FRQ_MP"
        target_q["main"] = copy.deepcopy(target_q.pop("question", {}))
        target_q["part"] = copy.deepcopy(curr_q["part"])
        target_q["end"] = copy.deepcopy(curr_q.get("end"))
        old_sol = target_q.get("solution")
        part_prefixes = _prefixes_of_block(target_q["part"])
        target_q["solution"] = {p: None for p in part_prefixes}
        if _is_non_empty_solution_value(old_sol) and part_prefixes:
            _attach_block_to_target_solution(target_q, _extract_solution_as_text_block(old_sol), part_prefixes[0])
        _merge_solution_value(target_q, curr_q.get("solution"))
        return ["promote FRQ_SP->FRQ_MP"]

    if t_type == "FRQ_MP" or has_target_part:
        if target_part == "main":
            flat = _flatten_item_to_text_block(curr_q, strip_header=False)
            target_q["main"] = _append_text_block(target_q.get("main"), flat)
            notes.append("main")
        elif target_part == "end":
            flat = _flatten_item_to_text_block(curr_q, strip_header=False)
            target_q["end"] = _append_text_block(target_q.get("end"), flat)
            notes.append("end")
        elif target_part and _SINGLE_LETTER_RE.match(target_part):
            flat = _flatten_item_to_text_block(curr_q, strip_header=False, strip_part_label=target_part)
            target_q["part"] = _append_prefixed_block(target_q.get("part"), flat, target_part)
            notes.append(f"part {target_part}")
        else:
            if has_curr_part:
                dst_part = copy.deepcopy(target_q.get("part")) if isinstance(target_q.get("part"), dict) else {}
                for p in _prefixes_of_block(curr_q["part"]):
                    sub = _extract_prefixed_subblock(curr_q["part"], p, strip_label=False)
                    dst_part = _append_prefixed_block(dst_part, sub, p)
                    notes.append(f"part {p}")
                if not _prefixes_of_block(curr_q["part"]):
                    # part không có prefix -> bỏ vào main
                    target_q["main"] = _append_text_block(target_q.get("main"), curr_q["part"])
                    notes.append("main")
                else:
                    target_q["part"] = dst_part
            for field_name in ("main", "question"):
                blk = curr_q.get(field_name)
                if isinstance(blk, dict) and _is_text_block(blk):
                    target_q["main"] = _append_text_block(target_q.get("main"), blk)
                    notes.append("main")
            if isinstance(curr_q.get("end"), dict) and _is_text_block(curr_q["end"]):
                target_q["end"] = _append_text_block(target_q.get("end"), curr_q["end"])
                notes.append("end")

        _ensure_frq_mp_solution_dict(target_q)
        _merge_solution_value(target_q, curr_q.get("solution"))
        return notes or ["part"]

    if t_type in ("MCQ_SA", "MCQ_MA", "TFQ"):
        dict_field = "statements" if t_type == "TFQ" else "choices"
        if isinstance(curr_q.get(dict_field), dict) and _is_text_block(curr_q[dict_field]):
            dst_blk = copy.deepcopy(target_q.get(dict_field)) if isinstance(target_q.get(dict_field), dict) else {}
            prefixes = _prefixes_of_block(curr_q[dict_field])
            if prefixes:
                for p in prefixes:
                    sub = _extract_prefixed_subblock(curr_q[dict_field], p, strip_label=False)
                    dst_blk = _append_prefixed_block(dst_blk, sub, p)
                target_q[dict_field] = dst_blk
            else:
                target_q[dict_field] = _append_text_block(dst_blk, curr_q[dict_field])
            notes.append(dict_field)
        if isinstance(curr_q.get("question"), dict) and _is_text_block(curr_q["question"]):
            target_q["question"] = _append_text_block(target_q.get("question"), curr_q["question"])
            notes.append("question")
        _merge_solution_value(target_q, curr_q.get("solution"))
        return notes or [dict_field]

    # FRQ_SP mặc định
    flat = _flatten_item_to_text_block(curr_q, strip_header=False)
    target_q["question"] = _append_text_block(target_q.get("question"), flat)
    _merge_solution_value(target_q, curr_q.get("solution"))
    return ["question"]


def _resolve_root_index(idx: int, raw_assignments: dict[int, TagResult], max_steps: int = 32) -> int:
    cur = idx
    seen: set[int] = set()
    for _ in range(max_steps):
        if cur in seen:
            break
        seen.add(cur)
        res = raw_assignments.get(cur)
        if res is None or res.action not in ("merge_question", "merge_solution") or res.target_index is None:
            return cur
        cur = res.target_index
    return cur


def _apply_merge_solution(
    target_q: dict[str, Any],
    curr_q: dict[str, Any],
    res: TagResult,
    body: list[dict[str, Any]],
    raw_assignments: dict[int, TagResult],
    source_idx: int,
) -> list[str]:
    """
    Ghép lời giải từ `curr_q` vào `target_q` (hoặc nhiều target nếu dùng `row_splits`).
    Thứ tự ưu tiên:
      1. `row_splits`
      2. `part_mapping`
      3. `target_part`
      4. Tự động map theo cấu trúc của `curr_q` và `target_q`
    """
    notes: list[str] = []

    # 1. row_splits
    if res.row_splits:
        used_rows: dict[str, set[int]] = collections.defaultdict(set)
        for sp in res.row_splits:
            dst_idx = sp.target_index if sp.target_index is not None else res.target_index
            if dst_idx is None:
                continue
            dst_root = _resolve_root_index(dst_idx, raw_assignments)
            if not (0 <= dst_root < len(body)):
                continue
            dst_q = body[dst_root]

            src_blk_name = sp.block
            src_blk: dict[str, Any] | None = None
            if src_blk_name and isinstance(curr_q.get(src_blk_name), dict) and _is_text_block(curr_q[src_blk_name]):
                src_blk = curr_q[src_blk_name]
            else:
                for cand in ("question", "main", "part", "end"):
                    if isinstance(curr_q.get(cand), dict) and _is_text_block(curr_q[cand]):
                        src_blk_name = cand
                        src_blk = curr_q[cand]
                        break
                if src_blk is None and _is_non_empty_solution_value(curr_q.get("solution")):
                    src_blk_name = "solution"
                    src_blk = _extract_solution_as_text_block(curr_q["solution"])

            if not src_blk:
                continue
            sliced = _slice_block_by_rows(src_blk, sp.from_row, sp.to_row)
            sliced = _strip_leading_solution_header(sliced)
            if sp.target_part:
                sliced = _strip_leading_part_label(sliced, sp.target_part)
            sliced = _normalize_block_rows(sliced, strip_prefix=True)
            if _attach_block_to_target_solution(dst_q, sliced, sp.target_part):
                for r in range(sp.from_row, sp.to_row + 1):
                    used_rows[str(src_blk_name)].add(r)
                part_lbl = f".{sp.target_part}" if sp.target_part else ""
                notes.append(f"rows {sp.from_row}-{sp.to_row}->#{dst_root + 1}{part_lbl}")

        # Cảnh báo nếu còn dòng có nội dung không nằm trong bất kỳ row_split nào
        for blk_name, covered in used_rows.items():
            blk = (
                _extract_solution_as_text_block(curr_q.get("solution"))
                if blk_name == "solution"
                else curr_q.get(blk_name)
            )
            if not isinstance(blk, dict):
                continue
            all_rows = {
                int(_KEY_RE.match(str(k)).group(3))
                for k in blk
                if _KEY_RE.match(str(k))
            }
            uncovered = sorted(all_rows - covered)
            if uncovered:
                print(
                    f"   ⚠️  [Merge warning] Mục #{source_idx + 1} ({blk_name}): "
                    f"các dòng {uncovered} chưa nằm trong row_splits!",
                    flush=True,
                )
        return notes

    # 2. part_mapping
    if res.part_mapping:
        for src_key, dst_part in res.part_mapping.items():
            dst_p = None if dst_part in ("", "full") else dst_part
            blk: dict[str, Any] = {}
            if src_key in ("main", "question", "end"):
                raw_blk = curr_q.get(src_key)
                if isinstance(raw_blk, dict) and _is_text_block(raw_blk):
                    if _is_header_only_block(raw_blk):
                        continue
                    blk = _strip_leading_solution_header(raw_blk)
                    if dst_p:
                        blk = _strip_leading_part_label(blk, dst_p)
                    blk = _normalize_block_rows(blk, strip_prefix=True)
            elif src_key == "solution":
                blk = _extract_solution_as_text_block(curr_q.get("solution"))
                blk = _strip_leading_solution_header(blk)
                if dst_p:
                    blk = _strip_leading_part_label(blk, dst_p)
                blk = _normalize_block_rows(blk, strip_prefix=True)
            elif _SINGLE_LETTER_RE.match(src_key):
                part_blk = curr_q.get("part")
                if isinstance(part_blk, dict) and _is_text_block(part_blk) and src_key in _prefixes_of_block(part_blk):
                    blk = _extract_prefixed_subblock(part_blk, src_key, strip_label=True)
                elif isinstance(curr_q.get("solution"), dict) and isinstance(curr_q["solution"].get(src_key), dict):
                    blk = _normalize_block_rows(curr_q["solution"][src_key], strip_prefix=True)
                    blk = _strip_leading_part_label(blk, src_key)

            if blk and _attach_block_to_target_solution(target_q, blk, dst_p):
                lbl = f"{src_key}->{dst_p or 'full'}"
                notes.append(lbl)
        return notes

    # 3. target_part (ép phẳng toàn bộ item, kể cả khi Stage 1 dùng nhầm prefix a_, b_, c_ cho các case con!)
    if res.target_part:
        dst_p = None if res.target_part in ("full", "main", "question", "end") else res.target_part
        flat = _flatten_item_to_text_block(curr_q, strip_header=True, strip_part_label=dst_p)
        if flat and _attach_block_to_target_solution(target_q, flat, dst_p):
            notes.append(f"flat->{dst_p or 'full'}")
        return notes

    # 4. Tự động map mặc định
    if target_q.get("question_type") == "FRQ_MP":
        part_blk = curr_q.get("part")
        sol_dict = _ensure_frq_mp_solution_dict(target_q)
        target_parts = _prefixes_of_block(target_q.get("part"))
        main_blk = curr_q.get("main")
        non_header_main = (
            _normalize_block_rows(_strip_leading_solution_header(main_blk), strip_prefix=True)
            if isinstance(main_blk, dict) and _is_text_block(main_blk) and not _is_header_only_block(main_blk)
            else {}
        )

        if isinstance(part_blk, dict) and _prefixes_of_block(part_blk):
            prefixes = _prefixes_of_block(part_blk)
            if non_header_main:
                first_p = prefixes[0]
                _attach_block_to_target_solution(target_q, non_header_main, first_p)
                notes.append(f"main->{first_p}")
            for p in prefixes:
                sub = _extract_prefixed_subblock(part_blk, p, strip_label=True)
                if sub and _attach_block_to_target_solution(target_q, sub, p):
                    notes.append(f"{p}->{p}")
            return notes

        if isinstance(curr_q.get("solution"), dict) and not _is_text_block(curr_q["solution"]):
            for k, v in sorted(curr_q["solution"].items()):
                if str(k).startswith("_") or not isinstance(v, dict) or not _is_text_block(v):
                    continue
                sub = _strip_leading_part_label(_normalize_block_rows(v, strip_prefix=True), k)
                if sub and _attach_block_to_target_solution(target_q, sub, k):
                    notes.append(f"sol.{k}->{k}")
            if notes:
                return notes

        flat = _flatten_item_to_text_block(curr_q, strip_header=True)
        if flat:
            missing = [p for p in target_parts if not _is_non_empty_solution_value(sol_dict.get(p))]
            if len(missing) == 1:
                _attach_block_to_target_solution(target_q, flat, missing[0])
                notes.append(f"auto->{missing[0]}")
            else:
                populated = [p for p in target_parts if _is_non_empty_solution_value(sol_dict.get(p))]
                chosen = populated[-1] if populated else (missing[0] if missing else "full")
                if len(missing) > 1 or not populated:
                    print(
                        f"   ⚠️  [Merge warning] Mục #{source_idx + 1} ghép vào FRQ_MP không có "
                        f"`target_part`/`part_mapping` rõ ràng -> tạm đặt vào '{chosen}'.",
                        flush=True,
                    )
                _attach_block_to_target_solution(target_q, flat, chosen)
                notes.append(f"auto->{chosen}")
        return notes

    flat = _flatten_item_to_text_block(curr_q, strip_header=True)
    if flat and _attach_block_to_target_solution(target_q, flat):
        notes.append("full")
    return notes


def _strip_internal_meta(obj: Any) -> Any:
    """Xoá đệ quy mọi key nội bộ bắt đầu bằng `_` trước khi xuất JSON cuối cùng."""
    if isinstance(obj, dict):
        return {
            k: _strip_internal_meta(v)
            for k, v in obj.items()
            if not str(k).startswith("_")
        }
    if isinstance(obj, list):
        return [_strip_internal_meta(item) for item in obj]
    return obj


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
    Nhận diện ranh giới ghép file/chunk, ghép câu hỏi nối tiếp & lời giải bị tách,
    gắn `section_tags` chuẩn xác cho toàn bộ câu hỏi trong `merged_data`, kiểm định
    whitelist từ resource/tags_01_v2.md + kiểm định tính hợp lệ của merge (cùng file nguồn,
    không vòng lặp) và retry có mục tiêu nếu phát hiện sai/thiếu.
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
        tagged["metadata"] = _strip_internal_meta(meta)
        stats = {
            "question_count": 0,
            "input_item_count": 0,
            "batches": 0,
            "rejected_tags": 0,
            "validation_retries": 0,
            "merged_questions": 0,
            "merged_solutions": 0,
            "dropped_solutions": 0,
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

    batches = build_source_aware_batches(compact_items, body, batch_size=batch_size)
    seam_count = sum(
        1 for q in body if isinstance(q.get("_chunk_meta"), dict) and q["_chunk_meta"].get("boundary_before")
    )

    print(
        f"\n🏷️  [Stage 2 - Tagging & Boundary Stitching] Model: {model} (thinking=HIGH) | "
        f"{len(compact_items)} mục / {len(batches)} batch | Rate limit: {limiter.rpm} RPM",
        flush=True,
    )
    if seam_count:
        print(f"   🧩 Phát hiện {seam_count} ranh giới ghép file/chunk từ Stage 1.", flush=True)
    if regex_suspect_indices:
        print(
            f"   🔎 Phát hiện {len(regex_suspect_indices)} mục có tín hiệu lời giải/nối tiếp "
            f"(vị trí: {[i + 1 for i in regex_suspect_indices]}), chuyển AI xác minh & ghép...",
            flush=True,
        )

    raw_assignments: dict[int, TagResult] = {}
    for b_idx, batch in enumerate(batches):
        bt0 = time.perf_counter()
        label = f"Tag batch {b_idx + 1}/{len(batches)}"
        seam_summary = build_chunk_seam_summary(batch, body)
        detected_subj, batch_map = tag_batch(
            client=client,
            items=batch,
            system_prompt=system_prompt,
            rate_limiter=limiter,
            model=model,
            subject_hint=resolved_subject,
            seam_summary=seam_summary or None,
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

    def _check_merge_target(src_idx: int, dst_idx: int | None) -> str | None:
        if dst_idx is None:
            return "thiếu `target_index`"
        if not (0 <= dst_idx < len(body)):
            return f"`target_index={dst_idx}` nằm ngoài phạm vi 0..{len(body) - 1}"
        if dst_idx == src_idx:
            return "`target_index` không được tự trỏ về chính nó"

        src_file = _item_source_name(body[src_idx])
        dst_file = _item_source_name(body[dst_idx])
        if src_file is not None and dst_file is not None and src_file != dst_file:
            return f"không được ghép chéo file nguồn ('{src_file}' -> '{dst_file}')"

        # Dò vòng lặp và kiểm tra root có phải action == 'keep' không
        cur = dst_idx
        visited = {src_idx}
        while True:
            if cur in visited:
                return f"phát hiện vòng lặp ghép qua index {cur}"
            visited.add(cur)
            cur_file = _item_source_name(body[cur])
            if src_file is not None and cur_file is not None and src_file != cur_file:
                return f"chuỗi ghép đi chéo file nguồn ('{src_file}' -> '{cur_file}')"
            cur_res = raw_assignments.get(cur)
            if cur_res is None:
                return f"`target_index={cur}` chưa có phân loại"
            if cur_res.action == "drop":
                return f"`target_index={cur}` đang bị đánh dấu `drop`"
            if cur_res.action == "keep":
                return None
            if cur_res.target_index is None or not (0 <= cur_res.target_index < len(body)):
                return f"chuỗi ghép tại index {cur} không có đích hợp lệ"
            cur = cur_res.target_index

    def _validate_all() -> tuple[
        dict[int, list[str]],
        dict[int, list[str]],
        dict[int, str],
        list[int],
        list[int],
        list[int],
        int,
    ]:
        valid_out: dict[int, list[str]] = {}
        tag_issues: dict[int, list[str]] = {}
        merge_issues: dict[int, str] = {}
        merge_q_indices: list[int] = []
        merge_s_indices: list[int] = []
        drop_indices: list[int] = []
        rejected_total = 0

        for idx in range(len(body)):
            res = raw_assignments.get(idx)
            if res is None:
                tag_issues[idx] = []
                continue

            if res.action == "drop":
                drop_indices.append(idx)
                continue

            if res.action == "merge_question":
                err = _check_merge_target(idx, res.target_index)
                if err:
                    merge_issues[idx] = err
                else:
                    merge_q_indices.append(idx)
                continue

            if res.action == "merge_solution":
                if res.row_splits:
                    split_err: str | None = None
                    for sp in res.row_splits:
                        t_idx = sp.target_index if sp.target_index is not None else res.target_index
                        err = _check_merge_target(idx, t_idx)
                        if err:
                            split_err = f"row_splits ({sp.from_row}-{sp.to_row}): {err}"
                            break
                    if split_err:
                        merge_issues[idx] = split_err
                    else:
                        merge_s_indices.append(idx)
                else:
                    err = _check_merge_target(idx, res.target_index)
                    if err:
                        merge_issues[idx] = err
                    else:
                        merge_s_indices.append(idx)
                continue

            # action == "keep"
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
                        f"   ⚠️  Mục #{idx + 1}: loại bỏ tag ngoài danh mục {bad}, giữ {deduped}",
                        flush=True,
                    )
            else:
                tag_issues[idx] = bad

        return valid_out, tag_issues, merge_issues, merge_q_indices, merge_s_indices, drop_indices, rejected_total

    (
        validated_tags,
        tag_issues,
        merge_issues,
        merge_q_indices,
        merge_s_indices,
        drop_indices,
        total_rejected,
    ) = _validate_all()
    validation_retries_used = 0

    for retry_idx in range(max_validation_retries):
        all_issue_indices = sorted(set(tag_issues.keys()) | set(merge_issues.keys()))
        if not all_issue_indices:
            break
        validation_retries_used += 1

        retry_set = set(all_issue_indices)
        # Nếu có lỗi merge, đính kèm các mục cùng file nguồn làm ngữ cảnh đối chiếu
        if merge_issues:
            issue_files = {_item_source_name(body[i]) for i in merge_issues}
            context_indices = {
                i for i in range(len(body))
                if i in retry_set or (_item_source_name(body[i]) in issue_files)
            }
            send_indices = sorted(context_indices)
        else:
            send_indices = all_issue_indices

        retry_items = [compact_items[i] for i in send_indices]
        seam_summary = build_chunk_seam_summary(retry_items, body) if merge_issues else None
        print(
            f"   🔁 [Validation Retry {retry_idx + 1}/{max_validation_retries}] "
            f"Gửi lại {len(all_issue_indices)} mục lỗi: {[i + 1 for i in all_issue_indices]}",
            flush=True,
        )
        _, retry_map = tag_batch(
            client=client,
            items=retry_items,
            system_prompt=system_prompt,
            rate_limiter=limiter,
            model=model,
            subject_hint=resolved_subject,
            rejected_feedback=tag_issues or None,
            merge_feedback=merge_issues or None,
            seam_summary=seam_summary or None,
            retry_target_indices=retry_set if len(send_indices) > len(all_issue_indices) else None,
            label=f"Tag retry {retry_idx + 1}",
        )
        for idx, res in retry_map.items():
            if idx in retry_set:
                raw_assignments[idx] = res

        (
            validated_tags,
            tag_issues,
            merge_issues,
            merge_q_indices,
            merge_s_indices,
            drop_indices,
            extra_rej,
        ) = _validate_all()
        total_rejected += extra_rej

    if tag_issues:
        print(
            f"   ⚠️  Cảnh báo: {len(tag_issues)} câu vẫn chưa có tag hợp lệ sau retry "
            f"(indices: {sorted(tag_issues.keys())}).",
            flush=True,
        )
    if merge_issues:
        print(
            f"   ⚠️  Cảnh báo: {len(merge_issues)} mục merge không hợp lệ sau retry "
            f"(indices: {sorted(merge_issues.keys())}) — giữ nguyên để tránh mất dữ liệu.",
            flush=True,
        )

    # Thực hiện merge_question trước, sau đó merge_solution (theo thứ tự index tăng dần)
    merged_q_count = 0
    for src_idx in sorted(merge_q_indices):
        res = raw_assignments[src_idx]
        if res.target_index is None:
            continue
        root_idx = _resolve_root_index(res.target_index, raw_assignments)
        notes = _apply_merge_question(body[root_idx], body[src_idx], target_part=res.target_part)
        merged_q_count += 1
        reason_txt = f" — {res.reason}" if res.reason else ""
        print(
            f"   🔗 Mục #{src_idx + 1} -> nối câu hỏi vào mục #{root_idx + 1} ({', '.join(notes)}){reason_txt}",
            flush=True,
        )

    merged_s_count = 0
    for src_idx in sorted(merge_s_indices):
        res = raw_assignments[src_idx]
        target_root = (
            _resolve_root_index(res.target_index, raw_assignments)
            if res.target_index is not None
            else _resolve_root_index(res.row_splits[0].target_index or 0, raw_assignments)
        )
        notes = _apply_merge_solution(
            body[target_root],
            body[src_idx],
            res=res,
            body=body,
            raw_assignments=raw_assignments,
            source_idx=src_idx,
        )
        merged_s_count += 1
        reason_txt = f" — {res.reason}" if res.reason else ""
        dest_txt = (
            ", ".join(notes)
            if notes
            else f"#{target_root + 1}"
        )
        print(
            f"   🧩 Mục #{src_idx + 1} -> ghép lời giải vào mục #{target_root + 1} ({dest_txt}){reason_txt}",
            flush=True,
        )

    drop_set = set(drop_indices)
    merged_set = set(merge_q_indices) | set(merge_s_indices)
    for drop_idx in sorted(drop_indices):
        res = raw_assignments[drop_idx]
        reason_txt = f": {res.reason}" if res.reason else ""
        action_txt = "Loại bỏ" if drop_solutions else "Giữ lại với section_tags=[]"
        print(
            f"   🧹 Mục #{drop_idx + 1} được đánh dấu drop -> {action_txt}{reason_txt}",
            flush=True,
        )

    final_body: list[dict[str, Any]] = []
    for idx, q in enumerate(body):
        if idx in merged_set:
            continue
        if idx in drop_set:
            if not drop_solutions:
                q["section_tags"] = []
                final_body.append(_strip_internal_meta(q))
            continue
        q["section_tags"] = validated_tags.get(idx, [])
        final_body.append(_strip_internal_meta(q))

    tagged["body"] = final_body
    meta["subject"] = resolved_subject
    tagged["metadata"] = _strip_internal_meta(meta)

    elapsed = time.perf_counter() - t0
    dropped_count = len(drop_indices) if drop_solutions else 0
    all_sol_indices = sorted(set(merge_s_indices) | drop_set)
    stats = {
        "question_count": len(final_body),
        "input_item_count": len(body),
        "batches": len(batches),
        "rejected_tags": total_rejected,
        "validation_retries": validation_retries_used,
        "merged_questions": merged_q_count,
        "merged_solutions": merged_s_count,
        "dropped_solutions": dropped_count,
        "filtered_solutions": dropped_count,
        "solution_indices": all_sol_indices,
        "regex_suspects": len(regex_suspect_indices),
        "unresolved_questions": len(tag_issues) + len(merge_issues),
        "elapsed_seconds": elapsed,
    }
    extras: list[str] = []
    if merged_s_count:
        extras.append(f"ghép {merged_s_count} lời giải")
    if merged_q_count:
        extras.append(f"nối {merged_q_count} câu hỏi")
    if dropped_count:
        extras.append(f"lọc {dropped_count} mục thừa")
    extra_note = f", {', '.join(extras)}" if extras else ""
    print(
        f"🏷️  [Stage 2 hoàn tất] Đã gắn tag {len(validated_tags)}/{len(final_body)} câu hỏi "
        f"(từ chối {total_rejected} tag sai, retry {validation_retries_used} lần{extra_note}) trong {elapsed:.1f}s.",
        flush=True,
    )
    return tagged, stats


# ──────────────────────────── Standalone CLI ───────────────────────────────
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Stage 2: Ghép ranh giới câu hỏi/lời giải và gắn section_tags bằng gemini-3.5-flash (Thinking HIGH)"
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
        help="Giữ lại các mục bị đánh dấu drop trong body (với section_tags=[]) thay vì xoá",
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
