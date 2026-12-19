"""
preprocessor.py - Giai đoạn 1: Lấy thời gian chuẩn, tách file 4-5 trang, OCR song song & merge.

Chức năng chính:
  1. Gọi Time API (timeapi.io / worldtimeapi.org / HTTP Date) để lấy thời gian GMT+7.
  2. Tách file PDF thành các chunk cân bằng 4-5 trang (mặc định 5) và gom ảnh lẻ thành chunk.
  3. Gửi request song song tới `gemini-3.5-flash-lite` với ThinkingLevel.MEDIUM dưới sự điều phối
     của FreeTierRateLimiter (tránh vượt RPM/TPM Free Tier).
  4. Merge các chunk theo đúng thứ tự, nối câu hỏi bị cắt ngang ranh giới trang (nếu có) và
     xuất ra 1 JSON hoàn chỉnh (chưa gắn tag) sẵn sàng cho giai đoạn gắn tag (tagger.py).
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import copy
import datetime
import email.utils
import io
import json
import math
import mimetypes
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pypdf import PdfReader, PdfWriter

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from rate_limiter import FreeTierRateLimiter, call_with_retry  # noqa: E402

# ──────────────────────────── Paths & Constants ────────────────────────────
INITIALIZING_DIR = SCRIPT_DIR.parent
PROJECT_DIR = INITIALIZING_DIR.parent
INPUT_DIR = SCRIPT_DIR / "input"
STAGING_DIR = SCRIPT_DIR / "staging"
CHUNKS_DIR = SCRIPT_DIR / "chunks"
RESOURCE_DIR = PROJECT_DIR / "resource"
EXAMPLES_DIR = PROJECT_DIR / "examples"

DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_CHUNK_SIZE = 5
DEFAULT_RPM = max(1, int(os.getenv("GEMINI_RPM_LIMIT", "5")))
INLINE_BYTES_LIMIT = 15 * 1024 * 1024  # 15 MB

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
SUPPORTED_PDF_EXTS = {".pdf"}
SUPPORTED_EXTS = SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS

VALID_SUBJECTS = {"Calculus 1", "Calculus 2", "Calculus 3", "Algebra"}
VALID_QUESTION_TYPES = {"FRQ_SP", "FRQ_MP", "MCQ_SA", "MCQ_MA", "TFQ"}
GMT7 = datetime.timezone(datetime.timedelta(hours=7))

_TEXT_BLOCK_FIELDS = ("question", "main", "part", "end", "choices", "statements")
_TB_KEY_RE = re.compile(r"^(?:([a-z])_)?([a-z_]+)_(\d+)_(\d+)$")
_CONTROL_LATEX_RE = re.compile(r"([\x08\x09\x0c\x0d])([A-Za-z])")
_CONTROL_MAP = {
    "\x08": "\\b",
    "\x09": "\\t",
    "\x0c": "\\f",
    "\x0d": "\\r",
}


@dataclass
class ChunkTask:
    """Đại diện cho một chunk (4-5 trang PDF hoặc nhóm ảnh) gửi tới Stage 1 OCR."""

    chunk_index: int
    source_name: str
    kind: str  # "pdf" | "images"
    page_range: tuple[int, int]
    total_pages: int
    payloads: list[tuple[bytes, str, str]]  # (raw_bytes, mime_type, display_label)


# ──────────────────────────── Time API ─────────────────────────────
def fetch_gmt7_time(timeout: float = 4.0) -> tuple[str, str]:
    """
    Lấy mốc thời gian GMT+7 (YYYY-MM-DD-HH-MM) từ Time API đáng tin cậy,
    có fallback sang HTTP Date header rồi đồng hồ hệ thống nếu mất mạng.
    """
    # 1. timeapi.io
    try:
        resp = requests.get(
            "https://timeapi.io/api/time/current/zone",
            params={"timeZone": "Asia/Ho_Chi_Minh"},
            timeout=timeout,
        )
        if resp.status_code == 200:
            data = resp.json()
            if all(k in data for k in ("year", "month", "day", "hour", "minute")):
                dt = datetime.datetime(
                    int(data["year"]),
                    int(data["month"]),
                    int(data["day"]),
                    int(data["hour"]),
                    int(data["minute"]),
                    tzinfo=GMT7,
                )
                return dt.strftime("%Y-%m-%d-%H-%M"), "timeapi.io"
            if isinstance(data.get("dateTime"), str):
                dt = datetime.datetime.fromisoformat(data["dateTime"].replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=GMT7)
                return dt.astimezone(GMT7).strftime("%Y-%m-%d-%H-%M"), "timeapi.io"
    except Exception:
        pass

    # 2. worldtimeapi.org
    try:
        resp = requests.get(
            "https://worldtimeapi.org/api/timezone/Asia/Ho_Chi_Minh",
            timeout=timeout,
        )
        if resp.status_code == 200:
            data = resp.json()
            raw_dt = data.get("datetime") or data.get("utc_datetime")
            if isinstance(raw_dt, str):
                dt = datetime.datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
                return dt.astimezone(GMT7).strftime("%Y-%m-%d-%H-%M"), "worldtimeapi.org"
    except Exception:
        pass

    # 3. HTTP Date header từ google.com
    try:
        resp = requests.head("https://www.google.com", timeout=timeout)
        date_hdr = resp.headers.get("Date")
        if date_hdr:
            dt = email.utils.parsedate_to_datetime(date_hdr)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.astimezone(GMT7).strftime("%Y-%m-%d-%H-%M"), "google.com HTTP Date"
    except Exception:
        pass

    # 4. Local clock fallback
    now = datetime.datetime.now(GMT7)
    return now.strftime("%Y-%m-%d-%H-%M"), "local clock (fallback)"


# ──────────────────────────── Chunking ─────────────────────────────
def compute_balanced_page_ranges(total_pages: int, chunk_size: int = DEFAULT_CHUNK_SIZE) -> list[tuple[int, int]]:
    """
    Chia `total_pages` thành các đoạn 1-based cân bằng nhau với tối đa `chunk_size` trang/đoạn.
    Ví dụ: 20 trang, chunk_size=5 -> [(1,5), (6,10), (11,15), (16,20)]
           9 trang, chunk_size=5  -> [(1,5), (6,9)]
           6 trang, chunk_size=5  -> [(1,3), (4,6)]
    """
    if total_pages <= 0:
        return []
    chunk_size = max(1, int(chunk_size))
    if total_pages <= chunk_size:
        return [(1, total_pages)]

    num_chunks = math.ceil(total_pages / chunk_size)
    base, rem = divmod(total_pages, num_chunks)
    ranges: list[tuple[int, int]] = []
    cur = 1
    for i in range(num_chunks):
        size = base + (1 if i < rem else 0)
        end = cur + size - 1
        ranges.append((cur, end))
        cur = end + 1
    return ranges


def split_pdf_to_chunks(
    pdf_path: Path,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    start_index: int = 0,
    save_dir: Path | None = None,
) -> list[ChunkTask]:
    """Tách 1 file PDF thành danh sách ChunkTask có 4-5 trang mỗi chunk."""
    reader = PdfReader(str(pdf_path))
    total_pages = len(reader.pages)
    if total_pages == 0:
        raise ValueError(f"File PDF rỗng (0 trang): {pdf_path.name}")

    ranges = compute_balanced_page_ranges(total_pages, chunk_size=chunk_size)
    tasks: list[ChunkTask] = []

    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)

    for offset, (start_p, end_p) in enumerate(ranges):
        writer = PdfWriter()
        for page_idx in range(start_p - 1, end_p):
            writer.add_page(reader.pages[page_idx])

        buf = io.BytesIO()
        writer.write(buf)
        chunk_bytes = buf.getvalue()

        label = f"{pdf_path.stem}_p{start_p:03d}-{end_p:03d}.pdf"
        if save_dir is not None:
            (save_dir / label).write_bytes(chunk_bytes)

        tasks.append(
            ChunkTask(
                chunk_index=start_index + offset,
                source_name=pdf_path.name,
                kind="pdf",
                page_range=(start_p, end_p),
                total_pages=total_pages,
                payloads=[(chunk_bytes, "application/pdf", label)],
            )
        )
    return tasks


def build_chunks_from_files(
    files: list[Path],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    save_dir: Path | None = None,
) -> list[ChunkTask]:
    """Tạo danh sách ChunkTask theo đúng thứ tự từ hỗn hợp PDF và ảnh rời."""
    chunk_size = max(1, int(chunk_size))
    tasks: list[ChunkTask] = []
    image_buffer: list[Path] = []

    def flush_images() -> None:
        nonlocal image_buffer
        if not image_buffer:
            return
        total_imgs = len(image_buffer)
        ranges = compute_balanced_page_ranges(total_imgs, chunk_size=chunk_size)
        for start_idx, end_idx in ranges:
            group = image_buffer[start_idx - 1 : end_idx]
            payloads: list[tuple[bytes, str, str]] = []
            for img in group:
                mime = mimetypes.guess_type(str(img))[0] or "image/png"
                payloads.append((img.read_bytes(), mime, img.name))
            source_label = group[0].name if len(group) == 1 else f"{group[0].name}..{group[-1].name}"
            tasks.append(
                ChunkTask(
                    chunk_index=len(tasks),
                    source_name=source_label,
                    kind="images",
                    page_range=(start_idx, end_idx),
                    total_pages=total_imgs,
                    payloads=payloads,
                )
            )
        image_buffer = []

    for f in files:
        ext = f.suffix.lower()
        if ext in SUPPORTED_PDF_EXTS:
            flush_images()
            pdf_tasks = split_pdf_to_chunks(
                f,
                chunk_size=chunk_size,
                start_index=len(tasks),
                save_dir=save_dir,
            )
            tasks.extend(pdf_tasks)
        elif ext in SUPPORTED_IMAGE_EXTS:
            image_buffer.append(f)

    flush_images()
    return tasks


# ──────────────────────────── Prompt & Few-Shot ────────────────────────────
def load_ocr_system_prompt() -> str:
    """Đọc riêng skill OCR (resource/template_v3.md), không nạp tags_01_v2.md ở Stage 1."""
    template_path = RESOURCE_DIR / "template_v3.md"
    if not template_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy template OCR: {template_path}")
    return template_path.read_text(encoding="utf-8")


def build_ocr_example_parts() -> tuple[list[types.Part], str | None]:
    """
    Tạo few-shot example cho Stage 1 OCR từ examples/,
    xoá sạch `section_tags` thành `[]` để model không tốn token đoán tag ở Stage 1.
    """
    example_input_dir = EXAMPLES_DIR / "input"
    example_output_dir = EXAMPLES_DIR / "output"

    image_parts: list[types.Part] = []
    expected_json: str | None = None

    if example_input_dir.exists():
        for img_file in sorted(example_input_dir.iterdir()):
            if img_file.is_file() and img_file.suffix.lower() in SUPPORTED_IMAGE_EXTS:
                mime = mimetypes.guess_type(str(img_file))[0] or "image/png"
                image_parts.append(
                    types.Part.from_bytes(data=img_file.read_bytes(), mime_type=mime)
                )

    if example_output_dir.exists():
        for json_file in sorted(example_output_dir.glob("*.json")):
            raw = json_file.read_text(encoding="utf-8-sig")
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    meta = parsed.get("metadata")
                    if isinstance(meta, dict):
                        meta["date"] = None
                    body = parsed.get("body")
                    if isinstance(body, list):
                        for item in body:
                            if isinstance(item, dict):
                                item["section_tags"] = []
                    expected_json = json.dumps(parsed, ensure_ascii=False)
                else:
                    expected_json = raw
            except json.JSONDecodeError:
                expected_json = raw
            break

    return image_parts, expected_json


def clean_json_response(text: str) -> str:
    """Loại bỏ UTF-8 BOM và markdown code fences nếu có."""
    text = text.lstrip("\ufeff").strip()
    if text.startswith("```"):
        nl = text.find("\n")
        if nl != -1:
            text = text[nl + 1 :]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


# ──────────────────────────── Single Chunk OCR ─────────────────────────────
def _prepare_chunk_parts(
    client: genai.Client,
    chunk: ChunkTask,
) -> tuple[list[types.Part], list[str], list[Path]]:
    """
    Chuyển payload của chunk thành `types.Part`.
    Dùng inline bytes nếu tổng kích thước < 15 MB (tiết kiệm Files API calls),
    ngược lại upload qua Files API và trả về danh sách để dọn dẹp sau khi xong.
    """
    total_size = sum(len(data) for data, _, _ in chunk.payloads)
    parts: list[types.Part] = []
    uploaded_names: list[str] = []
    temp_paths: list[Path] = []

    if total_size < INLINE_BYTES_LIMIT:
        for data, mime, _ in chunk.payloads:
            parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        return parts, uploaded_names, temp_paths

    for data, mime, label in chunk.payloads:
        if len(data) < INLINE_BYTES_LIMIT:
            parts.append(types.Part.from_bytes(data=data, mime_type=mime))
            continue

        suffix = Path(label).suffix or ".pdf"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp.write(data)
        tmp.close()
        tmp_path = Path(tmp.name)
        temp_paths.append(tmp_path)

        uploaded = client.files.upload(
            file=tmp_path,
            config=types.UploadFileConfig(mime_type=mime),
        )
        while uploaded.state == "PROCESSING":
            time.sleep(1.5)
            uploaded = client.files.get(name=uploaded.name)
        if uploaded.state == "FAILED":
            raise RuntimeError(f"Upload thất bại cho chunk {label}: {uploaded.state}")
        uploaded_names.append(uploaded.name)
        parts.append(types.Part.from_uri(file_uri=uploaded.uri, mime_type=uploaded.mime_type))

    return parts, uploaded_names, temp_paths


def ocr_single_chunk(
    client: genai.Client,
    chunk: ChunkTask,
    system_prompt: str,
    example_image_parts: list[types.Part],
    example_json: str | None,
    rate_limiter: FreeTierRateLimiter,
    model: str = DEFAULT_MODEL,
    subject_override: str | None = None,
) -> dict[str, Any]:
    """Thực hiện OCR Stage 1 (ThinkingLevel.MEDIUM) cho một chunk duy nhất."""
    input_parts, uploaded_names, temp_paths = _prepare_chunk_parts(client, chunk)
    chunk_label = f"Chunk {chunk.chunk_index + 1} ({chunk.source_name} tr.{chunk.page_range[0]}-{chunk.page_range[1]})"

    try:
        contents: list[types.Content] = []
        if example_image_parts and example_json:
            contents.append(
                types.Content(
                    role="user",
                    parts=[
                        *example_image_parts,
                        types.Part.from_text(
                            text="Đây là các ảnh ví dụ. Hãy chuyển đổi chúng thành JSON "
                            "theo đúng template đã cho (để section_tags = [])."
                        ),
                    ],
                )
            )
            contents.append(
                types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=example_json)],
                )
            )

        scope_desc = (
            f"Tài liệu: {chunk.source_name} — Trang {chunk.page_range[0]} đến {chunk.page_range[1]} / {chunk.total_pages}."
            if chunk.kind == "pdf"
            else f"Nhóm ảnh: {chunk.source_name} (ảnh {chunk.page_range[0]}–{chunk.page_range[1]} / {chunk.total_pages})."
        )
        user_instruction = (
            f"{scope_desc}\n"
            "Nhiệm vụ Stage 1 (chỉ OCR): Hãy chép nguyên văn các câu hỏi VÀ lời giải in sẵn hiển thị trong các trang/ảnh này thành JSON theo đúng template.\n"
            "- KHÔNG tự giải bài; giữ nguyên solution = null nếu đề không in lời giải.\n"
            "- Nếu câu hỏi và lời giải in trong cùng chunk, đặt lời giải vào trường \"solution\" của câu đó. Với FRQ_MP, tách đúng từng ý \"a\", \"b\", \"c\", ... trong \"solution\" (KHÔNG dồn ý c vào b).\n"
            "- Nếu trang chứa lời giải/đáp án hoặc phần nối tiếp của lời giải mà câu hỏi nằm ở chunk trước (vd: phần tiếp theo của Giải câu 4b/4c, Giải câu 5, Giải câu 6), KHÔNG ĐƯỢC bỏ qua — hãy chép nguyên văn thành mục riêng trong \"body\" và gắn \"_is_solution_fragment\": true cùng \"_solution_for_label\" (nếu thấy nhãn như \"Câu 5\" hoặc \"Câu 4 b, c\") ở cấp ngoài cùng (top-level) của item đó.\n"
            "- Với mục lời giải dạng FRQ_MP, chỉ dùng prefix a_, b_, c_, ... cho đúng các ý nhỏ a), b), c) của đề; KHÔNG dùng a_, b_, c_ cho các trường hợp con kiểu \"+) Với \\lambda = ...\".\n"
            "- Để \"section_tags\": [] và \"question_code\": null cho mọi mục.\n"
            "- Chỉ ghi những gì thực sự nhìn thấy; không tự bịa nội dung bị cắt hoặc bị mờ.\n"
            "- Đặt \"_continues_from_prev\": true ở top-level nếu phần đầu trang 1 là phần nối tiếp bị cắt từ trang trước (giữa câu/phép biến đổi/lời giải).\n"
            "- Đặt \"_truncated_at_end\": true ở top-level nếu câu hỏi hoặc lời giải cuối bị cắt dở ở cuối trang cuối.\n"
            "- Chỉ trả về \"body\": [] khi các trang này KHÔNG có cả câu hỏi toán lẫn lời giải/đáp án in sẵn nào."
        )
        if subject_override:
            user_instruction += f'\nSubject: "{subject_override}"'

        contents.append(
            types.Content(
                role="user",
                parts=[*input_parts, types.Part.from_text(text=user_instruction)],
            )
        )

        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.0,
            max_output_tokens=65536,
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(
                thinking_level=types.ThinkingLevel.MEDIUM,
            ),
        )

        last_parse_err: Exception | None = None
        for parse_attempt in range(2):
            def _call() -> Any:
                return client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )

            response = call_with_retry(_call, rate_limiter=rate_limiter, label=chunk_label)
            raw_text = getattr(response, "text", None) or ""
            if not raw_text.strip():
                last_parse_err = ValueError(f"{chunk_label}: Model trả về nội dung rỗng.")
                continue

            cleaned = clean_json_response(raw_text)
            try:
                parsed = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                last_parse_err = exc
                if parse_attempt == 0:
                    print(f"⚠️  [{chunk_label}] JSON lỗi ({exc}), thử OCR lại chunk...", flush=True)
                    continue
                raise ValueError(f"{chunk_label}: JSON không hợp lệ sau 2 lần thử: {exc}") from exc

            if not isinstance(parsed, dict) or not isinstance(parsed.get("body"), list):
                last_parse_err = ValueError(f"{chunk_label}: Cấu trúc JSON thiếu object gốc hoặc mảng 'body'.")
                if parse_attempt == 0:
                    print(f"⚠️  [{chunk_label}] Thiếu 'body' list, thử OCR lại chunk...", flush=True)
                    continue
                raise last_parse_err

            return parsed

        raise last_parse_err or RuntimeError(f"{chunk_label}: Thất bại không rõ nguyên nhân.")
    finally:
        for name in uploaded_names:
            try:
                client.files.delete(name=name)
            except Exception:
                pass
        for tmp_path in temp_paths:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass


# ──────────────────────────── Sanitization & Merge ─────────────────────────
def repair_latex_control_chars(text: str) -> str:
    """
    Khôi phục các ký tự điều khiển (\b, \t, \f, \r) bị sinh ra do model
    nhầm 1 backslash khi sinh JSON (vd: \\frac bị thành \\x0crac -> \\frac).
    """
    if not isinstance(text, str):
        return text
    return _CONTROL_LATEX_RE.sub(lambda m: _CONTROL_MAP[m.group(1)] + m.group(2), text)


def _is_text_block_dict(obj: Any) -> bool:
    """Kiểm tra dict có chứa key dạng TEXT_BLOCK hay không."""
    return isinstance(obj, dict) and any(_TB_KEY_RE.match(str(k)) for k in obj)


def _extract_ocr_hints(q: dict[str, Any]) -> dict[str, Any]:
    """
    Gom các cờ ranh giới từ top-level VÀ từ các dict lồng nhau (phòng trường hợp
    model đặt nhầm `_continues_from_prev` bên trong `main`/`question`/`part`...).
    Chỉ giữ lại các khoá có giá trị thật/khác rỗng.
    """
    continues = False
    truncated = False
    is_sol_frag = False
    sol_label: str | None = None

    def _scan(obj: Any) -> None:
        nonlocal continues, truncated, is_sol_frag, sol_label
        if not isinstance(obj, dict):
            return
        if obj.get("_continues_from_prev"):
            continues = True
        if obj.get("_truncated_at_end"):
            truncated = True
        if obj.get("_is_solution_fragment"):
            is_sol_frag = True
        raw_label = obj.get("_solution_for_label")
        if sol_label is None and isinstance(raw_label, str) and raw_label.strip():
            sol_label = raw_label.strip()

    _scan(q)
    for field in (*_TEXT_BLOCK_FIELDS, "solution"):
        nested = q.get(field)
        if isinstance(nested, dict):
            _scan(nested)

    hints: dict[str, Any] = {}
    if continues:
        hints["continues_from_prev"] = True
    if truncated:
        hints["truncated_at_end"] = True
    if is_sol_frag:
        hints["is_solution_fragment"] = True
    if sol_label is not None:
        hints["solution_for_label"] = sol_label
    return hints


def _sanitize_text_block(block: Any) -> Any:
    if not isinstance(block, dict):
        return block
    cleaned: dict[str, Any] = {}
    for k, v in block.items():
        if str(k).startswith("_"):
            continue
        if isinstance(v, str):
            val = repair_latex_control_chars(v) if "math" in k else v
            cleaned[k] = val.strip()
        elif isinstance(v, dict):
            # matrix or system object
            item = copy.deepcopy(v)
            if isinstance(item.get("rows"), list):
                item["rows"] = [
                    [repair_latex_control_chars(c).strip() if isinstance(c, str) else c for c in row]
                    if isinstance(row, list) else row
                    for row in item["rows"]
                ]
            if isinstance(item.get("eqs"), list):
                item["eqs"] = [
                    repair_latex_control_chars(eq).strip() if isinstance(eq, str) else eq
                    for eq in item["eqs"]
                ]
            cleaned[k] = item
        else:
            cleaned[k] = v
    return cleaned


def _sanitize_solution(sol: Any) -> Any:
    """Làm sạch đệ quy trường `solution` (hỗ trợ FRQ_SP, FRQ_MP và MCQ/TFQ full)."""
    if not isinstance(sol, dict):
        return sol
    if "full" in sol and isinstance(sol.get("full"), dict):
        out = {k: v for k, v in sol.items() if not str(k).startswith("_")}
        out["full"] = _sanitize_text_block(sol["full"])
        return out
    if _is_text_block_dict(sol):
        return _sanitize_text_block(sol)
    out = {}
    for k, v in sol.items():
        if str(k).startswith("_"):
            continue
        out[k] = _sanitize_solution(v) if isinstance(v, dict) else v
    return out


def sanitize_question(q: dict[str, Any], keep_stage_meta: bool = False) -> dict[str, Any]:
    """Làm sạch question object sau OCR: bỏ key nội bộ `_`, chuẩn hoá field Stage 1."""
    clean_q: dict[str, Any] = {}
    for k, v in q.items():
        if str(k).startswith("_"):
            continue
        clean_q[k] = copy.deepcopy(v)

    clean_q["question_code"] = None
    clean_q["section_tags"] = []

    for field in _TEXT_BLOCK_FIELDS:
        if field in clean_q and isinstance(clean_q[field], dict):
            clean_q[field] = _sanitize_text_block(clean_q[field])

    if "solution" in clean_q and isinstance(clean_q.get("solution"), dict):
        clean_q["solution"] = _sanitize_solution(clean_q["solution"])

    if keep_stage_meta:
        if isinstance(q.get("_chunk_meta"), dict):
            clean_q["_chunk_meta"] = copy.deepcopy(q["_chunk_meta"])
        if isinstance(q.get("_ocr_hints"), dict) and q["_ocr_hints"]:
            clean_q["_ocr_hints"] = copy.deepcopy(q["_ocr_hints"])

    return clean_q


def _max_row_number(block: dict[str, Any]) -> int:
    max_row = 0
    for key in block:
        m = _TB_KEY_RE.match(key)
        if m:
            max_row = max(max_row, int(m.group(3)))
    return max_row


def _offset_block_rows(block: dict[str, Any], row_offset: int) -> dict[str, Any]:
    if row_offset <= 0:
        return dict(block)
    shifted: dict[str, Any] = {}
    for key, val in block.items():
        m = _TB_KEY_RE.match(key)
        if not m:
            shifted[key] = val
            continue
        prefix, ctype, row_s, col_s = m.groups()
        new_row = int(row_s) + row_offset
        prefix_part = f"{prefix}_" if prefix else ""
        new_key = f"{prefix_part}{ctype}_{new_row:02d}_{int(col_s):02d}"
        shifted[new_key] = val
    return shifted


def _stitch_boundary_questions(prev_q: dict[str, Any], curr_q: dict[str, Any]) -> bool:
    """
    Ghép phần nối tiếp ở ranh giới 2 chunk liền nhau cùng file nguồn
    chỉ khi `curr_q` được đánh dấu `_continues_from_prev: true`.
    Trả về True nếu ghép thành công, False nếu giữ riêng hai mục.
    """
    if not curr_q.get("_continues_from_prev"):
        return False

    # Case 1: FRQ_MP tiếp nối các ý nhỏ (part)
    if isinstance(prev_q.get("part"), dict) and isinstance(curr_q.get("part"), dict):
        overlap = set(prev_q["part"].keys()) & set(curr_q["part"].keys())
        if not overlap:
            prev_q["part"].update(curr_q["part"])
            if isinstance(prev_q.get("solution"), dict) and isinstance(curr_q.get("solution"), dict):
                prev_q["solution"].update(curr_q["solution"])
            if prev_q.get("end") is None and curr_q.get("end") is not None:
                prev_q["end"] = curr_q["end"]
            return True

    # Case 2: MCQ / TFQ tiếp nối choices hoặc statements
    for dict_field in ("choices", "statements"):
        if isinstance(prev_q.get(dict_field), dict) and isinstance(curr_q.get(dict_field), dict):
            overlap = set(prev_q[dict_field].keys()) & set(curr_q[dict_field].keys())
            if not overlap:
                prev_q[dict_field].update(curr_q[dict_field])
                if prev_q.get("solution") is None and curr_q.get("solution") is not None:
                    prev_q["solution"] = curr_q["solution"]
                return True

    # Case 3: FRQ_SP tiếp nối nội dung trong `question`
    if (
        prev_q.get("question_type") == curr_q.get("question_type")
        and isinstance(prev_q.get("question"), dict)
        and isinstance(curr_q.get("question"), dict)
    ):
        offset = _max_row_number(prev_q["question"])
        shifted = _offset_block_rows(curr_q["question"], offset)
        prev_q["question"].update(shifted)
        if prev_q.get("solution") is None and curr_q.get("solution") is not None:
            prev_q["solution"] = curr_q["solution"]
        return True

    return False


def merge_chunk_results(
    chunk_results: list[tuple[ChunkTask, dict[str, Any]]],
    run_timestamp: str,
    subject_override: str | None = None,
    keep_stage_meta: bool = True,
) -> dict[str, Any]:
    """
    Gộp kết quả OCR từ các chunk theo đúng thứ tự, tổng hợp metadata, giữ lại
    thông tin ranh giới chunk (`_chunk_meta`, `_ocr_hints`, `metadata._source_chunks`)
    và chuyển việc ghép ranh giới (câu hỏi nối tiếp & lời giải tách chunk) sang Stage 2
    để suy luận chính xác bằng thinking=HIGH.
    """
    ordered = sorted(chunk_results, key=lambda pair: pair[0].chunk_index)

    resolved_title: str | None = None
    subject_votes: collections.Counter[str] = collections.Counter()
    subject_first_order: list[str] = []

    merged_body: list[dict[str, Any]] = []
    source_chunks: list[dict[str, Any]] = []

    for pos, (chunk, payload) in enumerate(ordered):
        meta = payload.get("metadata") if isinstance(payload, dict) else {}
        if isinstance(meta, dict):
            if resolved_title is None:
                raw_title = meta.get("title")
                if isinstance(raw_title, str) and raw_title.strip():
                    resolved_title = raw_title.strip()
            raw_subj = meta.get("subject")
            if isinstance(raw_subj, str) and raw_subj.strip() in VALID_SUBJECTS:
                subj = raw_subj.strip()
                subject_votes[subj] += 1
                if subj not in subject_first_order:
                    subject_first_order.append(subj)

        raw_body = payload.get("body") if isinstance(payload, dict) else []
        valid_items = [item for item in raw_body if isinstance(item, dict)] if isinstance(raw_body, list) else []

        same_source_as_prev_chunk = pos > 0 and ordered[pos - 1][0].source_name == chunk.source_name
        same_source_as_next_chunk = (
            pos + 1 < len(ordered) and ordered[pos + 1][0].source_name == chunk.source_name
        )

        chunk_item_count = len(valid_items)
        item_indices: list[int] = []

        for item_in_chunk, raw_q in enumerate(valid_items):
            global_idx = len(merged_body)
            item_indices.append(global_idx)

            ocr_hints = _extract_ocr_hints(raw_q)
            chunk_meta = {
                "source_name": chunk.source_name,
                "chunk_index": chunk.chunk_index,
                "page_range": [chunk.page_range[0], chunk.page_range[1]],
                "total_pages": chunk.total_pages,
                "item_in_chunk": item_in_chunk,
                "chunk_item_count": chunk_item_count,
                "is_chunk_start": item_in_chunk == 0,
                "is_chunk_end": item_in_chunk == chunk_item_count - 1,
                "boundary_before": (item_in_chunk == 0 and same_source_as_prev_chunk),
                "boundary_after": (item_in_chunk == chunk_item_count - 1 and same_source_as_next_chunk),
            }

            item_copy = dict(raw_q)
            item_copy["_chunk_meta"] = chunk_meta
            if ocr_hints:
                item_copy["_ocr_hints"] = ocr_hints
            merged_body.append(item_copy)

        source_chunks.append(
            {
                "chunk_index": chunk.chunk_index,
                "source_name": chunk.source_name,
                "kind": chunk.kind,
                "page_range": [chunk.page_range[0], chunk.page_range[1]],
                "total_pages": chunk.total_pages,
                "item_indices": item_indices,
            }
        )

    # Làm sạch toàn bộ câu hỏi (giữ _chunk_meta / _ocr_hints nếu keep_stage_meta=True)
    clean_body = [sanitize_question(q, keep_stage_meta=keep_stage_meta) for q in merged_body]

    if subject_override and subject_override.strip():
        resolved_subject: str | None = subject_override.strip()
    elif subject_votes:
        # Ưu tiên môn xuất hiện nhiều nhất; nếu bằng nhau thì lấy môn xuất hiện sớm nhất
        top_count = max(subject_votes.values())
        resolved_subject = next(s for s in subject_first_order if subject_votes[s] == top_count)
    else:
        resolved_subject = None

    metadata_out: dict[str, Any] = {
        "title": resolved_title,
        "date": run_timestamp,
        "subject": resolved_subject,
    }
    if keep_stage_meta:
        metadata_out["_source_chunks"] = source_chunks

    return {
        "metadata": metadata_out,
        "body": clean_body,
    }


# ──────────────────────────── Pipeline Orchestrator ────────────────────────
def run_ocr_pipeline(
    client: genai.Client,
    files: list[Path],
    model: str = DEFAULT_MODEL,
    subject_override: str | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    rpm: int = DEFAULT_RPM,
    max_workers: int | None = None,
    rate_limiter: FreeTierRateLimiter | None = None,
    keep_chunks: bool = False,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """
    Chạy trọn vẹn Stage 1:
    Time API -> Split chunks 4-5 trang -> Parallel OCR (LOW thinking) -> Merge JSON.
    """
    t0 = time.perf_counter()
    run_timestamp, time_source = fetch_gmt7_time()
    print(f"🕒 Thời gian (GMT+7): {run_timestamp}  [nguồn: {time_source}]", flush=True)

    save_dir = (CHUNKS_DIR / run_timestamp) if keep_chunks else None
    chunks = build_chunks_from_files(files, chunk_size=chunk_size, save_dir=save_dir)
    if not chunks:
        raise ValueError("Không có trang/ảnh hợp lệ nào để OCR.")

    print(
        f"✂️  Đã tách {len(files)} file đầu vào thành {len(chunks)} chunk "
        f"(tối đa {chunk_size} trang/chunk):",
        flush=True,
    )
    for c in chunks:
        unit = "trang" if c.kind == "pdf" else "ảnh"
        print(
            f"   • Chunk {c.chunk_index + 1}/{len(chunks)}: {c.source_name} "
            f"({unit} {c.page_range[0]}–{c.page_range[1]}/{c.total_pages})",
            flush=True,
        )

    limiter = rate_limiter or FreeTierRateLimiter(rpm=rpm)
    desired_workers = max_workers if max_workers is not None else min(4, limiter.rpm)
    effective_workers = max(1, min(int(desired_workers), len(chunks), limiter.rpm))

    system_prompt = load_ocr_system_prompt()
    example_image_parts, example_json = build_ocr_example_parts()

    print(
        f"\n⚡ [Stage 1 - OCR] Model: {model} (thinking=MEDIUM) | "
        f"Workers: {effective_workers} | Rate limit: {limiter.rpm} RPM",
        flush=True,
    )

    results: list[tuple[ChunkTask, dict[str, Any]]] = []

    def _run_chunk(task: ChunkTask) -> tuple[ChunkTask, dict[str, Any], float]:
        ct0 = time.perf_counter()
        parsed = ocr_single_chunk(
            client=client,
            chunk=task,
            system_prompt=system_prompt,
            example_image_parts=example_image_parts,
            example_json=example_json,
            rate_limiter=limiter,
            model=model,
            subject_override=subject_override,
        )
        return task, parsed, time.perf_counter() - ct0

    with concurrent.futures.ThreadPoolExecutor(max_workers=effective_workers) as executor:
        future_map = {executor.submit(_run_chunk, task): task for task in chunks}
        try:
            for future in concurrent.futures.as_completed(future_map):
                task = future_map[future]
                finished_task, parsed, dt = future.result()
                q_cnt = len(parsed.get("body", []))
                print(
                    f"   ✅ Chunk {finished_task.chunk_index + 1}/{len(chunks)} "
                    f"({finished_task.source_name} {finished_task.page_range[0]}–{finished_task.page_range[1]}): "
                    f"{q_cnt} câu ({dt:.1f}s)",
                    flush=True,
                )
                results.append((finished_task, parsed))
        except Exception:
            for fut in future_map:
                fut.cancel()
            raise

    merged = merge_chunk_results(
        results,
        run_timestamp=run_timestamp,
        subject_override=subject_override,
    )
    elapsed = time.perf_counter() - t0
    stats = {
        "time_source": time_source,
        "chunk_count": len(chunks),
        "workers": effective_workers,
        "question_count": len(merged.get("body", [])),
        "elapsed_seconds": elapsed,
    }
    print(
        f"📦 [Stage 1 hoàn tất] Đã merge {len(chunks)} chunk → "
        f"{stats['question_count']} câu hỏi trong {elapsed:.1f}s.",
        flush=True,
    )
    return merged, run_timestamp, stats


# ──────────────────────────── Standalone CLI ───────────────────────────────
def _collect_cli_inputs(target: Path) -> list[Path]:
    if target.is_file():
        if target.suffix.lower() not in SUPPORTED_EXTS:
            raise ValueError(f"Định dạng không hỗ trợ: {target.name}")
        return [target]
    if target.is_dir():
        files = [
            f for f in sorted(target.iterdir())
            if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
        ]
        if not files:
            raise FileNotFoundError(f"Không tìm thấy ảnh/PDF nào trong: {target}")
        return files
    raise FileNotFoundError(f"Không tìm thấy đường dẫn: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Stage 1: Time API → Chunk 4-5 trang → OCR song song → Merge JSON"
    )
    parser.add_argument(
        "--input",
        type=str,
        default=str(INPUT_DIR),
        help="Đường dẫn tới 1 file (PDF/ảnh) hoặc thư mục chứa file đầu vào",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Đường dẫn file JSON đầu ra (mặc định lưu vào Initializing/OCR/staging/)",
    )
    parser.add_argument("--subject", type=str, default=None, help='Override subject (vd: "Calculus 1")')
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL, help=f"OCR model (default: {DEFAULT_MODEL})")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE, help="Số trang/ảnh mỗi chunk (mặc định: 5)")
    parser.add_argument("--rpm", type=int, default=DEFAULT_RPM, help=f"Giới hạn request/phút Free Tier (mặc định: {DEFAULT_RPM})")
    parser.add_argument("--max-workers", type=int, default=None, help="Số luồng song song tối đa")
    parser.add_argument("--keep-chunks", action="store_true", help="Lưu lại các file PDF chunk tạm trong Initializing/OCR/chunks/")
    args = parser.parse_args()

    load_dotenv(SCRIPT_DIR / ".env")
    load_dotenv(PROJECT_DIR / ".env")
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("❌ Thiếu GEMINI_API_KEY. Đặt trong biến môi trường hoặc file .env")
        sys.exit(1)

    files = _collect_cli_inputs(Path(args.input))
    client = genai.Client(api_key=api_key)

    merged, run_ts, _ = run_ocr_pipeline(
        client=client,
        files=files,
        model=args.model,
        subject_override=args.subject,
        chunk_size=args.chunk_size,
        rpm=args.rpm,
        max_workers=args.max_workers,
        keep_chunks=args.keep_chunks,
    )

    out_path = Path(args.output) if args.output else (STAGING_DIR / f"{run_ts}_merged.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"💾 Đã lưu JSON Stage 1 tại: {out_path}", flush=True)


if __name__ == "__main__":
    main()
