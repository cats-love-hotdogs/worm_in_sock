"""
OCR.py – Pipeline 2 giai đoạn đọc ảnh/PDF trong input/, xuất JSON chuẩn vào output/.

Giai đoạn 1 (preprocessor.py):
  - Lấy mốc thời gian GMT+7 từ Time API
  - Tách PDF thành chunk 4-5 trang (mặc định 5) & gom ảnh rời
  - OCR song song bằng `gemini-3.5-flash-lite` (ThinkingLevel.MEDIUM) có giới hạn RPM Free Tier
  - Merge thành 1 JSON hoàn chỉnh (lưu checkpoint vào staging/)

Giai đoạn 2 (tagger.py):
  - Gắn `section_tags` bằng `gemini-3.5-flash` (ThinkingLevel.HIGH)
  - Kiểm định đối chiếu whitelist trong resource/tags_01_v2.md để chống ảo tưởng
  - Xuất kết quả cuối cùng vào Initializing/OCR/output/YYYY-MM-DD-HH-MM.json

Cách dùng:
  python OCR.py                        # Xử lý mọi file mới trong input/
  python OCR.py --subject "Calculus 1" # Ghi đè subject thay vì để AI tự nhận
  python OCR.py --reprocess            # Quét lại toàn bộ file trong input/
  python OCR.py --chunk-size 4 --rpm 5 # Tùy chỉnh số trang/chunk và RPM Free Tier
  python OCR.py --tag-only staging/2026-12-15-15-50_merged.json  # Chạy tiếp Stage 2
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai

# ──────────────────────────── Paths ────────────────────────────
SCRIPT_DIR = Path(__file__).resolve().parent          # Initializing/OCR/
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from preprocessor import (  # noqa: E402
    DEFAULT_CHUNK_SIZE,
    DEFAULT_RPM,
    INPUT_DIR,
    PROJECT_DIR,
    STAGING_DIR,
    SUPPORTED_EXTS,
    run_ocr_pipeline,
)
from rate_limiter import DailyQuotaExhaustedError, FreeTierRateLimiter  # noqa: E402
from tagger import DEFAULT_BATCH_SIZE, tag_merged_document  # noqa: E402

# ──────────────────────────── Config ───────────────────────────
OCR_MODEL_NAME = "gemini-3.5-flash-lite"
TAG_MODEL_NAME = "gemini-3.5-flash"
OUTPUT_DIR = SCRIPT_DIR / "output"
PROCESSED_LOG = SCRIPT_DIR / ".processed_files.json"


# ──────────────────────────── Helpers ──────────────────────────
def load_processed() -> set[str]:
    """Đọc danh sách file đã xử lý trước đó."""
    if PROCESSED_LOG.exists():
        try:
            data = json.loads(PROCESSED_LOG.read_text(encoding="utf-8-sig"))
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


def collect_explicit_inputs(target: Path) -> list[Path]:
    """Thu thập file từ đường dẫn `--input` chỉ định riêng."""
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


def _format_stage2_notes(tag_stats: dict) -> str:
    """Định dạng tóm tắt các thao tác ghép/lọc ở Stage 2 cho log terminal."""
    parts: list[str] = []
    merged_sols = tag_stats.get("merged_solutions", 0)
    merged_qs = tag_stats.get("merged_questions", 0)
    dropped = tag_stats.get("dropped_solutions", tag_stats.get("filtered_solutions", 0))
    if merged_sols:
        parts.append(f"ghép {merged_sols} lời giải")
    if merged_qs:
        parts.append(f"nối {merged_qs} câu hỏi")
    if dropped:
        parts.append(f"lọc {dropped} mục thừa")
    return (", " + ", ".join(parts)) if parts else ""


def resolve_unique_output_path(base_name: str) -> Path:
    """Tạo đường dẫn output JSON không trùng tên trong OUTPUT_DIR."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    candidate = OUTPUT_DIR / f"{base_name}.json"
    counter = 1
    while candidate.exists():
        candidate = OUTPUT_DIR / f"{base_name}_{counter}.json"
        counter += 1
    return candidate


# ──────────────────────────── Main ─────────────────────────────
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Two-stage parallel OCR (MEDIUM thinking) + Tagging (HIGH thinking) via Gemini"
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
        default=None,
        help="Override model chung cho cả 2 giai đoạn (mặc định: OCR=gemini-3.5-flash-lite, Tag=gemini-3.5-flash)",
    )
    parser.add_argument(
        "--input",
        type=str,
        default=None,
        help="Đường dẫn tới 1 file hoặc thư mục riêng (không ghi vào .processed_files.json)",
    )
    parser.add_argument(
        "--ocr-model",
        type=str,
        default=None,
        help=f"Override model riêng cho Stage 1 OCR (mặc định: {OCR_MODEL_NAME})",
    )
    parser.add_argument(
        "--tag-model",
        type=str,
        default=None,
        help=f"Override model riêng cho Stage 2 Tagging (mặc định: {TAG_MODEL_NAME})",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help=f"Số trang/ảnh mỗi chunk OCR (1–10, mặc định: {DEFAULT_CHUNK_SIZE})",
    )
    parser.add_argument(
        "--rpm",
        type=int,
        default=DEFAULT_RPM,
        help=f"Giới hạn request/phút của Free Tier (mặc định: {DEFAULT_RPM})",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=None,
        help="Số luồng OCR song song tối đa (mặc định: min(4, rpm))",
    )
    parser.add_argument(
        "--tag-batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Số câu hỏi mỗi batch gắn tag Stage 2 (mặc định: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--skip-tagging",
        action="store_true",
        help="Chỉ chạy Stage 1 (OCR + merge) và lưu kết quả vào staging/",
    )
    parser.add_argument(
        "--tag-only",
        type=str,
        default=None,
        help="Chỉ chạy Stage 2 (Tagging) từ file JSON merged có sẵn và xuất vào output/",
    )
    parser.add_argument(
        "--keep-chunks",
        action="store_true",
        help="Giữ lại các file PDF chunk tạm trong Initializing/OCR/chunks/",
    )
    parser.add_argument(
        "--keep-staging",
        action="store_true",
        help="Giữ lại file JSON checkpoint trong Initializing/OCR/staging/",
    )
    args = parser.parse_args()

    if not 1 <= args.chunk_size <= 10:
        print("❌ --chunk-size phải nằm trong khoảng 1..10 (khuyến nghị 4 hoặc 5).")
        sys.exit(1)
    if args.rpm < 1:
        print("❌ --rpm phải >= 1.")
        sys.exit(1)

    ocr_model = args.ocr_model or args.model or OCR_MODEL_NAME
    tag_model = args.tag_model or args.model or TAG_MODEL_NAME

    # Load .env (chứa GEMINI_API_KEY)
    load_dotenv(SCRIPT_DIR / ".env")
    load_dotenv(PROJECT_DIR / ".env")

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("❌ Thiếu GEMINI_API_KEY. Đặt trong biến môi trường hoặc file .env")
        sys.exit(1)

    client = genai.Client(api_key=api_key)
    shared_limiter = FreeTierRateLimiter(rpm=args.rpm)
    total_t0 = time.perf_counter()

    # ──────────── Chế độ --tag-only ────────────
    if args.tag_only:
        staging_path = Path(args.tag_only)
        if not staging_path.is_file():
            print(f"❌ Không tìm thấy file JSON staging: {staging_path}")
            sys.exit(1)

        print(f"📂 Nạp file merged: {staging_path}", flush=True)
        merged_data = json.loads(staging_path.read_text(encoding="utf-8-sig"))
        try:
            tagged_data, tag_stats = tag_merged_document(
                client=client,
                merged_data=merged_data,
                model=tag_model,
                subject_override=args.subject,
                batch_size=args.tag_batch_size,
                rate_limiter=shared_limiter,
            )
        except DailyQuotaExhaustedError as exc:
            print(f"❌ {exc}")
            sys.exit(1)
        except Exception as exc:
            print(f"❌ Lỗi ở Stage 2 Tagging: {exc}")
            sys.exit(1)

        meta_date = (tagged_data.get("metadata") or {}).get("date") or staging_path.stem.replace("_merged", "")
        output_file = resolve_unique_output_path(str(meta_date))
        output_file.write_text(json.dumps(tagged_data, ensure_ascii=False, indent=2), encoding="utf-8")
        sol_note = _format_stage2_notes(tag_stats)
        print(
            f"\n✅ Đã gắn tag {tag_stats['question_count']} câu ({tag_stats['elapsed_seconds']:.1f}s{sol_note}) "
            f"→ {output_file}",
            flush=True,
        )
        return

    # ──────────── Thu thập file đầu vào ────────────
    using_default_input_dir = args.input is None
    processed: set[str] = set()

    if using_default_input_dir:
        processed = set() if args.reprocess else load_processed()
        input_files = collect_new_files(processed)
        if not input_files:
            print("ℹ️  Không có file mới trong input/. Không có gì để xử lý.")
            return
    else:
        try:
            input_files = collect_explicit_inputs(Path(args.input))
        except Exception as exc:
            print(f"❌ {exc}")
            sys.exit(1)

    print(f"📂 Tìm thấy {len(input_files)} file cần xử lý:", flush=True)
    for f in input_files:
        print(f"   • {f.name}", flush=True)

    # ──────────── Stage 1: Time API + Chunk + Parallel OCR + Merge ────────────
    try:
        merged_data, run_timestamp, ocr_stats = run_ocr_pipeline(
            client=client,
            files=input_files,
            model=ocr_model,
            subject_override=args.subject,
            chunk_size=args.chunk_size,
            rpm=args.rpm,
            max_workers=args.max_workers,
            rate_limiter=shared_limiter,
            keep_chunks=args.keep_chunks,
        )
    except DailyQuotaExhaustedError as exc:
        print(f"\n❌ {exc}")
        sys.exit(1)
    except Exception as exc:
        print(f"\n❌ Lỗi ở Stage 1 OCR: {exc}")
        sys.exit(1)

    # Lưu checkpoint ngay sau Stage 1 để không mất công OCR nếu Stage 2 gặp lỗi
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    staging_file = STAGING_DIR / f"{run_timestamp}_merged.json"
    staging_file.write_text(
        json.dumps(merged_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"💾 Checkpoint Stage 1: {staging_file}", flush=True)

    if args.skip_tagging:
        print(
            f"\n⏭️  Bỏ qua Stage 2 (--skip-tagging). Để chạy tiếp gắn tag:\n"
            f'   python "{Path(__file__).name}" --tag-only "{staging_file}"',
            flush=True,
        )
        return

    # ──────────── Stage 2: High-Thinking Tagging ────────────
    try:
        tagged_data, tag_stats = tag_merged_document(
            client=client,
            merged_data=merged_data,
            model=tag_model,
            subject_override=args.subject,
            batch_size=args.tag_batch_size,
            rate_limiter=shared_limiter,
        )
    except Exception as exc:
        print(
            f"\n❌ Lỗi ở Stage 2 Tagging: {exc}\n"
            f"💡 Dữ liệu Stage 1 đã được giữ an toàn tại: {staging_file}\n"
            f"   Chạy lại Stage 2 không cần OCR lại bằng lệnh:\n"
            f'   python "{Path(__file__)}" --tag-only "{staging_file}"',
            flush=True,
        )
        sys.exit(1)

    # ──────────── Lưu kết quả cuối vào output/ ────────────
    output_file = resolve_unique_output_path(run_timestamp)
    output_file.write_text(
        json.dumps(tagged_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if not args.keep_staging and staging_file.exists():
        try:
            staging_file.unlink()
        except OSError:
            pass

    if using_default_input_dir:
        for f in input_files:
            processed.add(f.name)
        save_processed(processed)
        print(f"📝 Đã cập nhật log ({len(input_files)} file đã xử lý)", flush=True)

    total_elapsed = time.perf_counter() - total_t0
    sol_note = _format_stage2_notes(tag_stats)
    print(
        f"\n✅ Hoàn tất pipeline 2 giai đoạn!\n"
        f"   • Môn học: {(tagged_data.get('metadata') or {}).get('subject')}\n"
        f"   • Tổng câu hỏi: {tag_stats['question_count']}\n"
        f"   • Stage 1 (OCR {ocr_model}, MEDIUM): {ocr_stats['elapsed_seconds']:.1f}s ({ocr_stats['chunk_count']} chunk)\n"
        f"   • Stage 2 (Tag {tag_model}, HIGH): {tag_stats['elapsed_seconds']:.1f}s "
        f"(từ chối {tag_stats['rejected_tags']} tag sai{sol_note})\n"
        f"   • Tổng thời gian: {total_elapsed:.1f}s\n"
        f"   • Kết quả: {output_file}",
        flush=True,
    )


if __name__ == "__main__":
    main()
