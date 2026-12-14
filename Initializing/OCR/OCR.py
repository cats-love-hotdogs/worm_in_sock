"""
OCR.py – Đọc ảnh/PDF trong folder input, gửi cho Gemini kèm prompt từ resource/,
         nhận JSON theo template và lưu vào folder output.

Yêu cầu:
  - Biến môi trường  GEMINI_API_KEY  (hoặc file .env cùng cấp)
  - pip install google-genai python-dotenv

Cách dùng:
  python OCR.py                       # Xử lý mọi file mới trong input/
  python OCR.py --subject "Calculus 1" # Ghi đè subject thay vì để AI tự nhận
"""

from __future__ import annotations

import argparse
import datetime
import json
import mimetypes
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

# ──────────────────────────── Paths ────────────────────────────
SCRIPT_DIR = Path(__file__).resolve().parent          # Initializing/OCR/
INITIALIZING_DIR = SCRIPT_DIR.parent                  # Initializing/
PROJECT_DIR = INITIALIZING_DIR.parent                 # ICSC/
INPUT_DIR = SCRIPT_DIR / "input"
OUTPUT_DIR = SCRIPT_DIR / "output"
RESOURCE_DIR = PROJECT_DIR / "resource"
EXAMPLES_DIR = PROJECT_DIR / "examples"

# ──────────────────────────── Config ───────────────────────────
MODEL_NAME = "gemini-3.8-flash"
SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
SUPPORTED_PDF_EXTS = {".pdf"}
SUPPORTED_EXTS = SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS
PROCESSED_LOG = SCRIPT_DIR / ".processed_files.json"


# ──────────────────────────── Helpers ──────────────────────────
def load_processed() -> set[str]:
    """Đọc danh sách file đã xử lý trước đó."""
    if PROCESSED_LOG.exists():
        try:
            data = json.loads(PROCESSED_LOG.read_text(encoding="utf-8"))
            return set(data)
        except (json.JSONDecodeError, TypeError):
            return set()
    return set()


def save_processed(processed: set[str]) -> None:
    """Lưu danh sách file đã xử lý."""
    PROCESSED_LOG.write_text(
        json.dumps(sorted(processed), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def collect_new_files(processed: set[str]) -> list[Path]:
    """Thu thập các file ảnh/PDF mới trong input/ (chưa từng xử lý)."""
    if not INPUT_DIR.exists():
        INPUT_DIR.mkdir(parents=True, exist_ok=True)
        return []

    new_files: list[Path] = []
    for f in sorted(INPUT_DIR.iterdir()):
        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS:
            if f.name not in processed:
                new_files.append(f)
    return new_files


def build_resource_prompt() -> str:
    """Ghép tất cả file markdown trong resource/ thành một system prompt."""
    parts: list[str] = []
    if RESOURCE_DIR.exists():
        for md_file in sorted(RESOURCE_DIR.glob("*.md")):
            content = md_file.read_text(encoding="utf-8")
            parts.append(f"--- {md_file.name} ---\n{content}")
    return "\n\n".join(parts)


def build_example_parts() -> tuple[list[types.Part], str | None]:
    """
    Tạo danh sách Part chứa ảnh ví dụ + nội dung JSON expected output
    để dùng làm few-shot example cho model.
    """
    example_input_dir = EXAMPLES_DIR / "input"
    example_output_dir = EXAMPLES_DIR / "output"

    image_parts: list[types.Part] = []
    expected_json: str | None = None

    # Ảnh ví dụ
    if example_input_dir.exists():
        for img_file in sorted(example_input_dir.iterdir()):
            if img_file.is_file() and img_file.suffix.lower() in SUPPORTED_IMAGE_EXTS:
                mime = mimetypes.guess_type(str(img_file))[0] or "image/png"
                image_data = img_file.read_bytes()
                image_parts.append(
                    types.Part.from_bytes(data=image_data, mime_type=mime)
                )

    # JSON mẫu
    if example_output_dir.exists():
        for json_file in sorted(example_output_dir.glob("*.json")):
            expected_json = json_file.read_text(encoding="utf-8")
            break  # Chỉ lấy file đầu tiên

    return image_parts, expected_json


def upload_file_for_api(client: genai.Client, file_path: Path) -> types.Part:
    """Upload file lên Gemini Files API (dùng cho PDF hoặc ảnh lớn)."""
    mime = mimetypes.guess_type(str(file_path))[0]
    if mime is None:
        mime = "application/octet-stream"

    uploaded = client.files.upload(
        file=file_path,
        config=types.UploadFileConfig(mime_type=mime),
    )

    # Đợi file xử lý xong
    while uploaded.state == "PROCESSING":
        time.sleep(2)
        uploaded = client.files.get(name=uploaded.name)

    if uploaded.state == "FAILED":
        raise RuntimeError(f"File upload failed for {file_path.name}: {uploaded.state}")

    return types.Part.from_uri(file_uri=uploaded.uri, mime_type=uploaded.mime_type)


def prepare_file_parts(
    client: genai.Client, files: list[Path]
) -> list[types.Part]:
    """Chuẩn bị Part cho từng file (inline bytes hoặc upload qua API)."""
    parts: list[types.Part] = []
    for f in files:
        ext = f.suffix.lower()
        if ext in SUPPORTED_PDF_EXTS:
            # PDF phải upload qua Files API
            parts.append(upload_file_for_api(client, f))
        else:
            # Ảnh: inline bytes (< 20 MB)
            mime = mimetypes.guess_type(str(f))[0] or "image/png"
            data = f.read_bytes()
            if len(data) > 20 * 1024 * 1024:
                parts.append(upload_file_for_api(client, f))
            else:
                parts.append(types.Part.from_bytes(data=data, mime_type=mime))
    return parts


def generate_output_filename() -> str:
    """Tạo tên file output dựa trên timestamp."""
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
    return now.strftime("%Y-%m-%d-%H-%M") + ".json"


def clean_json_response(text: str) -> str:
    """Loại bỏ markdown fences nếu model trả về dạng ```json ... ```."""
    # Loại bỏ UTF-8 BOM nếu có
    text = text.lstrip("\ufeff")
    text = text.strip()
    if text.startswith("```"):
        # Bỏ dòng đầu (```json hoặc ```)
        first_newline = text.index("\n")
        text = text[first_newline + 1:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


# ──────────────────────────── Main ─────────────────────────────
def main() -> None:
    parser = argparse.ArgumentParser(
        description="OCR math problems → structured JSON via Gemini"
    )
    parser.add_argument(
        "--subject",
        type=str,
        default=None,
        help='Override subject (e.g. "Calculus 1")',
    )
    parser.add_argument(
        "--reprocess",
        action="store_true",
        help="Bỏ qua log, xử lý lại tất cả file trong input/",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=MODEL_NAME,
        help=f"Model name (default: {MODEL_NAME})",
    )
    args = parser.parse_args()

    # Load .env (chứa GEMINI_API_KEY)
    load_dotenv(SCRIPT_DIR / ".env")
    load_dotenv(PROJECT_DIR / ".env")

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("❌ Thiếu GEMINI_API_KEY. Đặt trong biến môi trường hoặc file .env")
        sys.exit(1)

    # Khởi tạo client
    client = genai.Client(api_key=api_key)

    # Thu thập file mới
    processed = set() if args.reprocess else load_processed()
    new_files = collect_new_files(processed)

    if not new_files:
        print("ℹ️  Không có file mới trong input/. Không có gì để xử lý.")
        return

    print(f"📂 Tìm thấy {len(new_files)} file mới:")
    for f in new_files:
        print(f"   • {f.name}")

    # ──────────── Xây dựng prompt ────────────
    # 1) System instruction từ resource/
    resource_prompt = build_resource_prompt()

    # 2) Few-shot examples
    example_image_parts, example_json = build_example_parts()

    # 3) Chuẩn bị file input
    input_parts = prepare_file_parts(client, new_files)

    # 4) Xây dựng nội dung gửi cho model
    contents: list[types.Content] = []

    # Few-shot: example input → example output
    if example_image_parts and example_json:
        # User turn: ảnh ví dụ + yêu cầu
        contents.append(
            types.Content(
                role="user",
                parts=[
                    *example_image_parts,
                    types.Part.from_text(
                        text="Đây là các ảnh ví dụ. Hãy chuyển đổi chúng thành JSON "
                        "theo đúng template đã cho."
                    ),
                ],
            )
        )
        # Model turn: output mẫu
        contents.append(
            types.Content(
                role="model",
                parts=[types.Part.from_text(text=example_json)],
            )
        )

    # Actual request: ảnh thực tế
    user_instruction = (
        "Hãy chuyển đổi các ảnh/tài liệu sau thành JSON "
        "theo đúng format trong template. "
        "Chỉ output JSON thuần, không kèm giải thích hay markdown fences."
    )
    if args.subject:
        user_instruction += f'\nSubject: "{args.subject}"'

    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
    user_instruction += f'\nDate (GMT+7): {now.strftime("%Y-%m-%d-%H-%M")}'

    contents.append(
        types.Content(
            role="user",
            parts=[
                *input_parts,
                types.Part.from_text(text=user_instruction),
            ],
        )
    )

    # ──────────── Gọi Gemini API ────────────
    print(f"\n🤖 Đang gửi đến {args.model}...")
    try:
        response = client.models.generate_content(
            model=args.model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=resource_prompt,
                temperature=0.1,
                max_output_tokens=65536,
            ),
        )
    except Exception as e:
        print(f"❌ Lỗi khi gọi API: {e}")
        sys.exit(1)

    raw_text = response.text
    if not raw_text:
        print("❌ Model không trả về nội dung.")
        sys.exit(1)

    # ──────────── Parse & lưu JSON ────────────
    cleaned = clean_json_response(raw_text)

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as e:
        print(f"⚠️  JSON parse lỗi: {e}")
        print("   Lưu raw output để debug...")
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        error_file = OUTPUT_DIR / (generate_output_filename().replace(".json", "_raw.txt"))
        error_file.write_text(raw_text, encoding="utf-8")
        print(f"   → {error_file}")
        sys.exit(1)

    # Format lại JSON đẹp và lưu
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_file = OUTPUT_DIR / generate_output_filename()

    # Tránh trùng tên file
    counter = 1
    while output_file.exists():
        stem = output_file.stem.rsplit("_", 1)[0] if "_" in output_file.stem else output_file.stem
        output_file = OUTPUT_DIR / f"{stem}_{counter}.json"
        counter += 1

    output_file.write_text(
        json.dumps(parsed, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n✅ Đã lưu kết quả: {output_file}")

    # Cập nhật log đã xử lý
    for f in new_files:
        processed.add(f.name)
    save_processed(processed)
    print(f"📝 Đã cập nhật log ({len(new_files)} file đã xử lý)")


if __name__ == "__main__":
    main()
