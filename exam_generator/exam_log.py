"""
exam_log.py - Quản lý log lịch sử các đề thi đã tạo.

Lưu trữ danh sách câu hỏi đã sử dụng trong 5 đề gần nhất
để tránh trùng lặp khi tạo đề mới.
"""

import json
import os
from datetime import datetime
from . import config


LOG_FILE = os.path.join(config.LOG_DIR, "exam_history.json")


def _ensure_dirs():
    """Đảm bảo thư mục logs tồn tại."""
    os.makedirs(config.LOG_DIR, exist_ok=True)


def read_log():
    """
    Đọc toàn bộ log lịch sử đề thi.

    Returns:
        List các exam entries. Mỗi entry là dict chứa:
        - subject: tên folder môn học
        - exam_type: loại đề (midterm/final/practice)
        - question_codes: list mã câu hỏi đã dùng
        - timestamp: thời điểm tạo đề
    """
    if not os.path.exists(LOG_FILE):
        return []
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def write_log(exam_entry):
    """
    Ghi một entry mới vào log và giữ tối đa LOG_HISTORY_SIZE entries.

    Args:
        exam_entry: Dict chứa thông tin đề thi đã tạo.
    """
    _ensure_dirs()
    log = read_log()
    log.append(exam_entry)
    # Chỉ giữ lại LOG_HISTORY_SIZE entries gần nhất
    log = log[-config.LOG_HISTORY_SIZE:]
    with open(LOG_FILE, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)


def get_used_question_codes(subject_folder):
    """
    Lấy dict các mã câu hỏi đã sử dụng với mức độ ưu tiên.

    Trả về dict: question_code → recency
    - recency = 0: dùng trong đề gần nhất (ưu tiên tránh cao nhất)
    - recency = 1: đề gần thứ 2
    - ...
    - recency càng lớn → đề càng cũ → ưu tiên tránh thấp hơn

    Args:
        subject_folder: Tên folder môn học

    Returns:
        Dict {question_code: recency}
    """
    log = read_log()

    # Lọc theo môn học
    subject_entries = [e for e in log if e.get("subject") == subject_folder]

    used = {}
    # Duyệt từ mới nhất → cũ nhất
    for recency, entry in enumerate(reversed(subject_entries)):
        for code in entry.get("question_codes", []):
            if code not in used:
                # Chỉ ghi nhận lần gần nhất câu được sử dụng
                used[code] = recency
    return used


def create_log_entry(subject_folder, exam_type, question_codes):
    """
    Tạo một log entry mới.

    Args:
        subject_folder: Tên folder môn học
        exam_type: Loại đề thi (midterm/final/practice)
        question_codes: List mã câu hỏi đã sử dụng

    Returns:
        Dict log entry.
    """
    return {
        "subject": subject_folder,
        "exam_type": exam_type,
        "question_codes": question_codes,
        "timestamp": datetime.now().isoformat(),
    }
