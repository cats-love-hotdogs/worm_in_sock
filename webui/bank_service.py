"""
bank_service.py - Truy vấn kho câu hỏi và lịch sử tạo đề cho Web UI.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
from pathlib import Path

from exam_generator import config, data_loader, exam_log, tag_manager

_SUBJECT_NAME_BY_FOLDER = {folder: name for name, folder in config.SUBJECTS.values()}
_EXAM_TYPE_NAME_BY_KEY = {type_key: name for name, type_key in config.EXAM_TYPES.values()}

BANK_LOCK = threading.Lock()
VALID_SORTS = {"", "default", "point_asc", "point_desc", "created_asc", "created_desc"}

_CODE_TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-(\d{2})-(\d{2})(?:-(\d+))?$")
_CONTENT_KEY_RE = re.compile(
    r"^(?:([a-z])_)?(line|inline_math|display_math|inline_matrix|display_matrix|inline_system|display_system)_(\d+)_(\d+)$"
)


def safe_point(question: dict):
    """Tính điểm hiển thị an toàn cho câu hỏi."""
    return data_loader.get_question_point(question)


def _has_solution_value(val) -> bool:
    """Kiểm tra đệ quy xem giá trị solution có thực sự chứa nội dung không."""
    if val is None:
        return False
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, list):
        return any(_has_solution_value(v) for v in val)
    if isinstance(val, dict):
        if "answer" in val or "full" in val:
            return _has_solution_value(val.get("answer")) or _has_solution_value(val.get("full"))
        if any(_CONTENT_KEY_RE.match(k) for k in val):
            return any(
                v not in (None, "", [], {})
                for k, v in val.items()
                if _CONTENT_KEY_RE.match(k)
            )
        return any(_has_solution_value(v) for v in val.values())
    return True


def has_solution(question: dict) -> bool:
    """Kiểm tra câu hỏi có lời giải khác rỗng hay không."""
    if not isinstance(question, dict):
        return False
    return _has_solution_value(question.get("solution"))


def parse_created_key(question_code: str) -> tuple[bool, tuple[int, int, int, int, int], int]:
    """Tách khóa sắp xếp thời gian tạo từ question_code (YYYY-MM-DD-HH-mm-order)."""
    m = _CODE_TS_RE.match((question_code or "").strip())
    if not m:
        return (False, (0, 0, 0, 0, 0), 0)
    y, mo, d, h, mi, order = m.groups()
    return (
        True,
        (int(y), int(mo), int(d), int(h), int(mi)),
        int(order) if order is not None else 0,
    )


def format_created_time(question_code: str) -> str | None:
    """Định dạng thời gian tạo dễ đọc từ question_code nếu khớp mẫu."""
    has_ts, ts, _ = parse_created_key(question_code)
    if not has_ts:
        return None
    y, mo, d, h, mi = ts
    return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}"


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


def load_subject_questions_indexed(subject_folder: str) -> list[tuple[int, int, dict]]:
    """Đọc toàn bộ câu hỏi của một môn học kèm số chương và chỉ số trong file (không in ra stdout)."""
    chapters = data_loader.get_available_chapters(subject_folder)
    items: list[tuple[int, int, dict]] = []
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
            for idx, q in enumerate(data):
                if isinstance(q, dict):
                    items.append((ch_num, idx, q))
    return items


def load_subject_questions(subject_folder: str) -> list[tuple[int, dict]]:
    """Đọc toàn bộ câu hỏi của một môn học kèm số chương (không in ra stdout)."""
    return [(ch_num, q) for ch_num, _, q in load_subject_questions_indexed(subject_folder)]


def _serialize_bank_item(ch_num: int, idx: int, q: dict, used_map: dict[str, int]) -> dict:
    """Chuyển một câu hỏi thành item chuẩn trả về cho API kho câu hỏi."""
    code = str(q.get("question_code") or "")
    return {
        "chapter": ch_num,
        "index": idx,
        "source_file": f"chapter_{ch_num}.json",
        "question_code": code,
        "created_at": format_created_time(code),
        "question_type": q.get("question_type") or "",
        "section_tags": list(q.get("section_tags") or []),
        "point": q.get("point"),
        "effective_point": safe_point(q),
        "has_solution": has_solution(q),
        "used_recency": used_map.get(code),
        "data": q,
    }


def query_bank(
    subject_folder: str,
    chapter: int | None = None,
    qtype: str | None = None,
    tag: str | None = None,
    text: str | None = None,
    used: str | None = None,
    sort: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """Lọc, sắp xếp, thống kê facets và phân trang câu hỏi trong kho."""
    sort_key = (sort or "").strip()
    if sort_key not in VALID_SORTS:
        raise ValueError("Tham số sắp xếp không hợp lệ.")

    all_triples = load_subject_questions_indexed(subject_folder)
    used_map = exam_log.get_used_question_codes(subject_folder)
    ref = tag_manager.get_tags_reference().get(subject_folder, [])

    # Tính facets trên toàn bộ câu hỏi của môn
    type_counts: dict[str, int] = {}
    chapter_counts: dict[int, int] = {}
    tag_counts: dict[str, int] = {}

    for ch_num, _, q in all_triples:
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

    filtered: list[tuple[int, int, dict]] = []
    for ch_num, idx, q in all_triples:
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

        filtered.append((ch_num, idx, q))

    if sort_key == "point_asc":
        filtered.sort(key=lambda t: (float(safe_point(t[2])), t[0], t[1]))
    elif sort_key == "point_desc":
        filtered.sort(key=lambda t: (-float(safe_point(t[2])), t[0], t[1]))
    elif sort_key == "created_desc":
        def _created_desc_key(t):
            has_ts, ts, order = parse_created_key(str(t[2].get("question_code") or ""))
            return (0 if has_ts else 1, tuple(-x for x in ts), t[0], order, t[1])
        filtered.sort(key=_created_desc_key)
    elif sort_key == "created_asc":
        def _created_asc_key(t):
            has_ts, ts, order = parse_created_key(str(t[2].get("question_code") or ""))
            return (0 if has_ts else 1, ts, t[0], order, t[1])
        filtered.sort(key=_created_asc_key)

    total = len(filtered)
    page_size = max(1, min(100, int(page_size)))
    pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    page = max(1, min(int(page), pages))

    start = (page - 1) * page_size
    end = start + page_size
    page_items = [
        _serialize_bank_item(ch_num, idx, q, used_map)
        for ch_num, idx, q in filtered[start:end]
    ]

    return {
        "total_all": len(all_triples),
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


def update_question(
    subject_folder: str,
    chapter: int,
    index: int,
    original_question_code: str | None,
    new_data: dict,
) -> dict:
    """Cập nhật trực tiếp một câu hỏi trong file chapter_<N>.json và ghi nguyên tử."""
    if subject_folder not in _SUBJECT_NAME_BY_FOLDER:
        raise ValueError("Môn học không hợp lệ.")
    if not isinstance(chapter, int) or isinstance(chapter, bool) or chapter < 1:
        raise ValueError("Chương không hợp lệ.")
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        raise ValueError("Vị trí câu hỏi không hợp lệ.")
    if not isinstance(new_data, dict):
        raise ValueError("Dữ liệu câu hỏi phải là một đối tượng JSON.")

    sorted_root = Path(config.SORTED_DIR).resolve()
    filepath = (sorted_root / subject_folder / f"chapter_{chapter}.json").resolve()
    if not filepath.is_relative_to(sorted_root):
        raise ValueError("Đường dẫn tệp không hợp lệ.")
    if not filepath.is_file():
        raise FileNotFoundError("Không tìm thấy tệp chương tương ứng.")

    with BANK_LOCK:
        questions = json.loads(filepath.read_text(encoding="utf-8-sig"))
        if not isinstance(questions, list):
            raise ValueError("Cấu trúc tệp chương không phải danh sách JSON.")

        expected_code = str(original_question_code or "")
        target_idx = None
        if (
            0 <= index < len(questions)
            and isinstance(questions[index], dict)
            and str(questions[index].get("question_code") or "") == expected_code
        ):
            target_idx = index
        elif expected_code:
            matches = [
                i
                for i, q in enumerate(questions)
                if isinstance(q, dict) and str(q.get("question_code") or "") == expected_code
            ]
            if len(matches) == 1:
                target_idx = matches[0]
            else:
                raise LookupError("Câu hỏi đã thay đổi vị trí trong tệp, vui lòng làm mới trang.")
        else:
            raise LookupError("Không xác định được vị trí câu hỏi trong tệp, vui lòng làm mới trang.")

        questions[target_idx] = new_data

        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=filepath.parent,
                prefix=f".{filepath.stem}_",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_name = tmp.name
                tmp.write(json.dumps(questions, indent=2, ensure_ascii=False) + "\n")
            os.replace(tmp_name, filepath)
            tmp_name = None
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    used_map = exam_log.get_used_question_codes(subject_folder)
    return _serialize_bank_item(chapter, target_idx, new_data, used_map)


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
