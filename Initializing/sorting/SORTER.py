"""
SORTER.py
=========
Reads JSON files from OCR/output, sorts each question into the appropriate
chapter file inside sorting/sorted/<subject>/ based on section_tags,
and assigns a question_code to every item.

question_code format:  YYYY-MM-DD-HH-mm-order
  - YYYY-MM-DD-HH-mm comes from the source file's metadata.date
  - order is the 1-based index of this question among all questions
    from the same source file that land in the same chapter file.
"""

import json
import os
import sys
from pathlib import Path
from collections import defaultdict

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent          # Initializing/sorting/
INITIALIZING_DIR = SCRIPT_DIR.parent                  # Initializing/
OCR_OUTPUT_DIR = INITIALIZING_DIR / "OCR" / "output"
SORTED_DIR = SCRIPT_DIR / "sorted"
PROCESSED_LOG = SCRIPT_DIR / ".processed_files.json"

# ---------------------------------------------------------------------------
# Subject  →  folder name mapping
# ---------------------------------------------------------------------------
SUBJECT_MAP = {
    "Calculus 1": "calculus_1",
    "Calculus 2": "calculus_2",
    "Calculus 3": "calculus_3",
    "Algebra":    "algebra",
}

# Tag prefix  →  chapter number
TAG_PREFIX_TO_CHAPTER = {
    "c1": 1,
    "c2": 2,
    "c3": 3,
    "c4": 4,
    "c5": 5,
}


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def load_processed_log() -> list[str]:
    """Return the list of filenames that have already been processed."""
    if PROCESSED_LOG.exists():
        with open(PROCESSED_LOG, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    return []


def save_processed_log(processed: list[str]) -> None:
    with open(PROCESSED_LOG, "w", encoding="utf-8") as f:
        json.dump(processed, f, indent=2, ensure_ascii=False)


def load_chapter(path: Path) -> list:
    """Load an existing chapter JSON file (array of questions)."""
    if path.exists():
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    return []


def save_chapter(path: Path, data: list) -> None:
    """Save a chapter JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def get_chapters_from_tags(section_tags: list[str]) -> set[int]:
    """
    Extract the set of chapter numbers a question belongs to,
    based on its section_tags.
    e.g. ["c2_indefinite_integrals", "c2_definite_integrals"] → {2}
         ["c1_derivatives_differentials"] → {1}
         ["c4_eigenvalues_eigenvectors_matrix"] → {4}
         ["c5_quadratic_forms"] → {5}
    """
    chapters = set()
    for tag in section_tags:
        prefix = tag.split("_")[0]          # "c1", "c2", "c3", "c4", "c5"
        if prefix in TAG_PREFIX_TO_CHAPTER:
            chapters.add(TAG_PREFIX_TO_CHAPTER[prefix])
    return chapters


# ---------------------------------------------------------------------------
# Main processing
# ---------------------------------------------------------------------------

def process_file(filepath: Path) -> None:
    """Process a single OCR output JSON file."""
    with open(filepath, "r", encoding="utf-8-sig") as f:
        data = json.load(f)

    metadata = data.get("metadata", {})
    subject = metadata.get("subject")
    date = metadata.get("date")  # e.g. "2026-10-22-21-33"

    if not subject or not date:
        print(f"  [SKIP] Missing subject or date in {filepath.name}")
        return

    folder_name = SUBJECT_MAP.get(subject)
    if folder_name is None:
        print(f"  [SKIP] Unknown subject '{subject}' in {filepath.name}")
        return

    subject_dir = SORTED_DIR / folder_name
    body = data.get("body", [])
    if not body:
        print(f"  [SKIP] Empty body in {filepath.name}")
        return

    # Track per-chapter order counters for question_code generation.
    # order counts how many questions from THIS file go into each chapter.
    chapter_order: dict[int, int] = defaultdict(int)

    for item in body:
        section_tags = item.get("section_tags", [])
        chapters = get_chapters_from_tags(section_tags)

        if not chapters:
            print(f"  [WARN] No recognisable chapter prefix in tags {section_tags}, skipping question.")
            continue

        for ch_num in sorted(chapters):
            chapter_order[ch_num] += 1
            order = chapter_order[ch_num]

            # Build question_code:  YYYY-MM-DD-HH-mm-order
            question_code = f"{date}-{order}"

            # Make a copy so each chapter gets its own independent object
            entry = json.loads(json.dumps(item))
            entry["question_code"] = question_code

            # Load → append → save the chapter file
            chapter_file = subject_dir / f"chapter_{ch_num}.json"
            chapter_data = load_chapter(chapter_file)
            chapter_data.append(entry)
            save_chapter(chapter_file, chapter_data)

            print(f"  [OK] {filepath.name} → {folder_name}/chapter_{ch_num}.json  (code: {question_code})")


def main():
    if not OCR_OUTPUT_DIR.exists():
        print(f"OCR output directory not found: {OCR_OUTPUT_DIR}")
        sys.exit(1)

    processed = load_processed_log()

    # Gather all JSON files in OCR/output
    all_files = sorted(OCR_OUTPUT_DIR.glob("*.json"))
    new_files = [f for f in all_files if f.name not in processed]

    if not new_files:
        print("No new files to process.")
        return

    print(f"Found {len(new_files)} new file(s) to process.\n")

    for filepath in new_files:
        print(f"Processing: {filepath.name}")
        try:
            process_file(filepath)
            processed.append(filepath.name)
        except Exception as e:
            print(f"  [ERROR] {e}")

    save_processed_log(processed)
    print("\nDone.")


if __name__ == "__main__":
    main()
