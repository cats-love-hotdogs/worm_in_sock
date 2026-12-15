"""
data_loader.py - Load dữ liệu câu hỏi từ các file JSON đã sorted.

Cung cấp các hàm để đọc câu hỏi theo chapter, theo môn học,
và filter theo loại câu hỏi hoặc tags.
"""

import json
import os
import glob
import re
from . import config


def load_chapter(subject_folder, chapter_num):
    """
    Load câu hỏi từ một chapter cụ thể.

    Args:
        subject_folder: Tên folder môn học (vd: 'calculus_1')
        chapter_num: Số chapter (vd: 1, 2, 3)

    Returns:
        List các câu hỏi (dict).
    """
    filepath = os.path.join(
        config.SORTED_DIR, subject_folder, f"chapter_{chapter_num}.json"
    )
    if not os.path.exists(filepath):
        print(f"  [Cảnh báo] Không tìm thấy file: {filepath}")
        return []
    with open(filepath, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data


def load_chapters(subject_folder, chapter_nums):
    """
    Load câu hỏi từ nhiều chapters.

    Args:
        subject_folder: Tên folder môn học
        chapter_nums: List số chapter cần load

    Returns:
        List tất cả câu hỏi từ các chapters đã chỉ định.
    """
    questions = []
    for num in chapter_nums:
        questions.extend(load_chapter(subject_folder, num))
    return questions


def load_all_chapters(subject_folder):
    """
    Load toàn bộ câu hỏi của một môn học (tất cả chapters).

    Args:
        subject_folder: Tên folder môn học

    Returns:
        List tất cả câu hỏi.
    """
    folder = os.path.join(config.SORTED_DIR, subject_folder)
    if not os.path.exists(folder):
        print(f"  [Lỗi] Không tìm thấy folder: {folder}")
        return []

    questions = []
    for filepath in sorted(glob.glob(os.path.join(folder, "chapter_*.json"))):
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            questions.extend(data)
    return questions


def get_available_chapters(subject_folder):
    """
    Lấy danh sách các chapter có sẵn cho một môn học.

    Args:
        subject_folder: Tên folder môn học

    Returns:
        List số chapter có sẵn (sorted).
    """
    folder = os.path.join(config.SORTED_DIR, subject_folder)
    chapters = []
    for filepath in sorted(glob.glob(os.path.join(folder, "chapter_*.json"))):
        basename = os.path.basename(filepath)
        num = int(basename.replace("chapter_", "").replace(".json", ""))
        chapters.append(num)
    return chapters


def filter_by_types(questions, types):
    """
    Lọc câu hỏi theo loại (question_type).

    Args:
        questions: List câu hỏi
        types: Set/list các loại cần giữ lại (vd: {'MCQ_SA', 'MCQ_MA'})

    Returns:
        List câu hỏi đã lọc.
    """
    type_set = set(types)
    return [q for q in questions if q.get("question_type") in type_set]


def filter_exclude_types(questions, types):
    """
    Lọc câu hỏi bằng cách loại bỏ các loại chỉ định.

    Args:
        questions: List câu hỏi
        types: Set/list các loại cần loại bỏ

    Returns:
        List câu hỏi đã lọc.
    """
    type_set = set(types)
    return [q for q in questions if q.get("question_type") not in type_set]


def filter_by_tags(questions, tags):
    """
    Lọc câu hỏi có ít nhất một tag nằm trong danh sách tags cho trước.

    Args:
        questions: List câu hỏi
        tags: List/set tags cần lọc

    Returns:
        List câu hỏi đã lọc.
    """
    tag_set = set(tags)
    return [
        q for q in questions
        if tag_set.intersection(q.get("section_tags", []))
    ]


def _count_frq_mp_parts(question):
    """
    Đếm số ý (parts) của câu hỏi FRQ_MP.

    Trích xuất các prefix (a, b, c, ...) từ dict 'part' của câu hỏi.

    Args:
        question: Dict câu hỏi loại FRQ_MP.

    Returns:
        Số lượng ý (int).
    """
    part_dict = question.get("part", {})
    prefixes = set()
    for key in part_dict:
        parts = key.split("_")
        if len(parts) >= 2 and len(parts[0]) == 1 and parts[0].isalpha():
            prefixes.add(parts[0])
    return len(prefixes)


def filter_frq_mp_max_parts(questions, max_parts=2):
    """
    Lọc câu hỏi FRQ_MP: chỉ giữ lại những câu có số ý ≤ max_parts.

    Các câu hỏi không phải FRQ_MP sẽ được giữ nguyên (không bị lọc).

    Args:
        questions: List câu hỏi.
        max_parts: Số ý tối đa cho phép (mặc định 2, tức chỉ a và b).

    Returns:
        List câu hỏi đã lọc.
    """
    result = []
    for q in questions:
        if q.get("question_type") == "FRQ_MP":
            if _count_frq_mp_parts(q) <= max_parts:
                result.append(q)
        else:
            result.append(q)
    return result


def get_question_point(question):
    """
    Lấy số điểm của câu hỏi.
    - Nếu có trường point trong JSON: trích xuất số (hỗ trợ '1', '1.5', '1đ', '2 điểm'...).
    - Nếu point là null/None hoặc không trích được số:
      + Nếu là FRQ_MP: số điểm bằng số ý (mặc định 2 nếu có 2 ý a, b).
      + Nếu là FRQ_SP (hoặc loại khác): số điểm mặc định là config.FINAL_DEFAULT_POINT (1).

    Args:
        question: Dict câu hỏi

    Returns:
        Số điểm (int hoặc float).
    """
    point = question.get("point")
    if point is not None:
        match = re.search(r"\d+(?:\.\d+)?", str(point))
        if match:
            val = float(match.group(0))
            return int(val) if val.is_integer() else val
    if question.get("question_type") == "FRQ_MP":
        parts = _count_frq_mp_parts(question)
        return parts if parts > 0 else 2
    return config.FINAL_DEFAULT_POINT
