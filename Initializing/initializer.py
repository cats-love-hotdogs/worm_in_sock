"""
initializer.py
==============
Runs the full pipeline:
  1. OCR.py  – scan images/PDFs → structured JSON
  2. SORTER.py – sort questions from OCR output into chapter files

Usage:
  python initializer.py                        # Run both steps
  python initializer.py --subject "Calculus 1"  # Pass --subject to OCR.py
  python initializer.py --skip-ocr              # Skip OCR, only sort
  python initializer.py --skip-sort             # Skip sorting, only OCR
"""

import subprocess
import sys
import argparse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent       # Initializing/
OCR_SCRIPT = SCRIPT_DIR / "OCR" / "OCR.py"
SORTER_SCRIPT = SCRIPT_DIR / "sorting" / "SORTER.py"


def run_script(script_path: Path, extra_args: list[str] | None = None) -> int:
    """Run a Python script as a subprocess and return its exit code."""
    cmd = [sys.executable, str(script_path)]
    if extra_args:
        cmd.extend(extra_args)

    print(f"\n{'='*60}")
    print(f"  Running: {script_path.name}")
    print(f"{'='*60}\n")

    result = subprocess.run(cmd, cwd=str(script_path.parent))
    return result.returncode


def main():
    parser = argparse.ArgumentParser(
        description="Run OCR → SORTER pipeline"
    )
    parser.add_argument(
        "--subject",
        type=str,
        default=None,
        help='Override subject for OCR (e.g. "Calculus 1")',
    )
    parser.add_argument(
        "--skip-ocr",
        action="store_true",
        help="Skip the OCR step, only run SORTER",
    )
    parser.add_argument(
        "--skip-sort",
        action="store_true",
        help="Skip the SORTER step, only run OCR",
    )
    parser.add_argument(
        "--reprocess",
        action="store_true",
        help="Pass --reprocess to OCR.py (re-scan all files)",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override model chung cho cả 2 giai đoạn OCR & Tagging",
    )
    parser.add_argument(
        "--ocr-model",
        type=str,
        default=None,
        help="Override model cho Stage 1 (OCR)",
    )
    parser.add_argument(
        "--tag-model",
        type=str,
        default=None,
        help="Override model cho Stage 2 (Tagging)",
    )
    args = parser.parse_args()

    # ── Step 1: OCR ──
    if not args.skip_ocr:
        ocr_args: list[str] = []
        if args.subject:
            ocr_args.extend(["--subject", args.subject])
        if args.reprocess:
            ocr_args.append("--reprocess")
        if args.model:
            ocr_args.extend(["--model", args.model])
        if args.ocr_model:
            ocr_args.extend(["--ocr-model", args.ocr_model])
        if args.tag_model:
            ocr_args.extend(["--tag-model", args.tag_model])

        rc = run_script(OCR_SCRIPT, ocr_args if ocr_args else None)
        if rc != 0:
            print(f"\n⚠️  OCR.py exited with code {rc}")
            if not args.skip_sort:
                print("   Continuing to SORTER anyway...")
    else:
        print("\n⏭️  Skipping OCR step (--skip-ocr)")

    # ── Step 2: SORTER ──
    if not args.skip_sort:
        rc = run_script(SORTER_SCRIPT)
        if rc != 0:
            print(f"\n⚠️  SORTER.py exited with code {rc}")
            sys.exit(rc)
    else:
        print("\n⏭️  Skipping SORTER step (--skip-sort)")

    print(f"\n{'='*60}")
    print("  ✅ Pipeline complete!")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
