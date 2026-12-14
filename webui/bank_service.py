"""
bank_service.py - Truy vấn kho câu hỏi và lịch sử tạo đề cho Web UI.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from exam_generator import config, data_loader, exam_log, tag_manager

_SUBJECT_NAME_BY_FOLDER = {folder: name for name, folder in config.SUBJECTS.values()}
_EXAM_TYPE_NAME_BY_KEY = {type_key: name for name, type_key in config.EXAM_TYPES.values()}


def safe_point(question: dict):
    """Tính điểm hiển thị an toàn cho câu hỏi (hỗ trợ điểm thập phân như '1.5')."""
    point = question.get("point")
    if point is not None:
        try:
            val = float(point)
            if val.is_integer():
                return int(val)
            return val
        except (TypeError, ValueError):
            pass

    if question.get("question_type") == "FRQ_MP":
        parts = data_loader._count_frq_mp_parts(question)
        return parts if parts > 0 else 2

    return config.FINAL_DEFAULT_POINT


def _collect_text(obj) -> str:
    """Gom đệ quy toàn bộ chuỗi trong cấu trúc JSON để phục vụ tìm kiếm."""
    parts: list[str] = []

    def _walk(val):
        if val is None:
            return
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, dict):
            for v in val.values():
                _walk(v)
        elif isinstance(val, list):
            for v in val:
                _walk(v)
        else:
            parts.append(str(val))

    _walk(obj)
    return " ".join(parts).lower()


def load_subject_questions(subject_folder: str) -> list[tuple[int, dict]]:
    """Đọc toàn bộ câu hỏi của một môn học kèm số chương (không in ra stdout)."""
    chapters = data_loader.get_available_chapters(subject_folder)
    items: list[tuple[int, dict]] = []
    subject_dir = Path(config.SORTED_DIR) / subject_folder

    for ch_num in chapters:
        filepath = subject_dir / f"chapter_{ch_num}.json"
        if not filepath.is_file():
            continue
        try:
            data = json.loads(filepath.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, list):
            for q in data:
                if isinstance(q, dict):
                    items.append((ch_num, q))
    return items


def query_bank(
    subject_folder: str,
    chapter: int | None = None,
    qtype: str | None = None,
    tag: str | None = None,
    text: str | None = None,
    used: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """Lọc, thống kê facets và phân trang câu hỏi trong kho."""
    all_pairs = load_subject_questions(subject_folder)
    used_map = exam_log.get_used_question_codes(subject_folder)
    ref = tag_manager.get_tags_reference().get(subject_folder, [])

    # Tính facets trên toàn bộ câu hỏi của môn
    type_counts: dict[str, int] = {}
    chapter_counts: dict[int, int] = {}
    tag_counts: dict[str, int] = {}

    for ch_num, q in all_pairs:
        qt = q.get("question_type") or ""
        if qt:
            type_counts[qt] = type_counts.get(qt, 0) + 1
        chapter_counts[ch_num] = chapter_counts.get(ch_num, 0) + 1
        for t in q.get("section_tags") or []:
            tag_counts[t] = tag_counts.get(t, 0) + 1

    chapter_facets = []
    for ch_num in sorted(chapter_counts):
        if 0 <= ch_num - 1 < len(ref):
            title = ref[ch_num - 1].get("chapter") or f"Chapter {ch_num}"
        else:
            title = f"Chapter {ch_num}"
        chapter_facets.append({
            "ch_num": ch_num,
            "title": title,
            "count": chapter_counts[ch_num],
        })

    tag_facets = [
        {"tag": t, "count": tag_counts[t]}
        for t in sorted(tag_counts)
    ]

    # Lọc câu hỏi theo tham số
    search_q = (text or "").strip().lower()
    qtype_filter = (qtype or "").strip()
    tag_filter = (tag or "").strip()
    used_filter = (used or "").strip()

    filtered: list[tuple[int, dict]] = []
    for ch_num, q in all_pairs:
        if chapter is not None and ch_num != chapter:
            continue
        if qtype_filter and q.get("question_type") != qtype_filter:
            continue
        q_tags = q.get("section_tags") or []
        if tag_filter and tag_filter not in q_tags:
            continue

        code = str(q.get("question_code") or "")
        is_used = code in used_map
        if used_filter == "used" and not is_used:
            continue
        if used_filter == "unused" and is_used:
            continue

        if search_q:
            if search_q not in code.lower() and search_q not in _collect_text(q):
                continue

        filtered.append((ch_num, q))

    total = len(filtered)
    page_size = max(1, min(100, int(page_size)))
    pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    page = max(1, min(int(page), pages))

    start = (page - 1) * page_size
    end = start + page_size
    page_items = []
    for ch_num, q in filtered[start:end]:
        code = str(q.get("question_code") or "")
        page_items.append({
            "chapter": ch_num,
            "question_code": code,
            "question_type": q.get("question_type") or "",
            "section_tags": list(q.get("section_tags") or []),
            "point": q.get("point"),
            "effective_point": safe_point(q),
            "used_recency": used_map.get(code),
            "data": q,
        })

    return {
        "total_all": len(all_pairs),
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "facets": {
            "types": type_counts,
            "chapters": chapter_facets,
            "tags": tag_facets,
        },
        "items": page_items,
    }


def history() -> list[dict]:
    """Trả về lịch sử các đề đã tạo (mới nhất trước)."""
    entries = exam_log.read_log()
    result = []
    for entry in reversed(entries):
        if not isinstance(entry, dict):
            continue
        subj = entry.get("subject") or ""
        etype = entry.get("exam_type") or ""
        codes = entry.get("question_codes") or []
        result.append({
            "subject": subj,
            "subject_name": _SUBJECT_NAME_BY_FOLDER.get(subj, subj),
            "exam_type": etype,
            "exam_type_name": _EXAM_TYPE_NAME_BY_KEY.get(etype, etype),
            "question_codes": codes,
            "question_count": len(codes),
            "timestamp": entry.get("timestamp") or "",
        })
    return result
