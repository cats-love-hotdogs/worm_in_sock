"""
config.py - Cấu hình chung cho chương trình tạo đề thi.

Chứa các đường dẫn, mapping môn học, giới hạn kiến thức giữa kỳ,
và các hằng số cấu hình khác.
"""

from pathlib import Path

# ============================================================
# Đường dẫn gốc
# ============================================================
BASE_DIR = Path(__file__).resolve().parent.parent
SORTED_DIR = BASE_DIR / "Initializing" / "sorting" / "sorted"
OUTPUT_DIR = BASE_DIR / "output"
LOG_DIR = BASE_DIR / "logs"

# ============================================================
# Mapping môn học: key hiển thị → (display_name, folder_name)
# ============================================================
SUBJECTS = {
    "1": ("Calculus 1", "calculus_1"),
    "2": ("Calculus 2", "calculus_2"),
    "3": ("Calculus 3", "calculus_3"),
    "4": ("Algebra", "algebra"),
}

# ============================================================
# Mapping môn học → (LaTeX command tên môn, LaTeX command mã học phần)
# Các command này được định nghĩa trong thoth.sty
# ============================================================
SUBJECT_LATEX = {
    "calculus_1": ("\\CalOne", "\\CalOneCode"),
    "calculus_2": ("\\CalTwo", "\\CalTwoCode"),
    "calculus_3": ("\\CalThree", "\\CalThreeCode"),
    "algebra": ("\\Algebra", "\\AlgebraCode"),
}

# ============================================================
# Giới hạn kiến thức cho đề giữa kỳ (chỉ lấy chapters này)
# ============================================================
MIDTERM_CHAPTERS = {
    "calculus_1": [1, 2],
    "calculus_2": [],
    "calculus_3": [],
    "algebra": [1, 2, 3],
}

# ============================================================
# Loại đề thi
# ============================================================
EXAM_TYPES = {
    "1": ("Giữa kỳ", "midterm"),
    "2": ("Cuối kỳ", "final"),
    "3": ("Tự luyện", "practice"),
}

# ============================================================
# Đường dẫn templates
# ============================================================
TEMPLATE_MIDTERM_DIR = BASE_DIR / "template_midterm"
TEMPLATE_FINAL_DIR = BASE_DIR / "template_final_term"
TEMPLATE_PRACTICE_DIR = BASE_DIR / "template_practice"

# ============================================================
# Cấu hình đề thi giữa kỳ
# ============================================================
MIDTERM_PART1_COUNT = 10    # Số câu MCQ_SA ở phần 1
MIDTERM_PART2_COUNT = 5     # Số câu TFQ/MCQ_MA ở phần 2
MIDTERM_TOTAL = MIDTERM_PART1_COUNT + MIDTERM_PART2_COUNT  # 15 câu

# ============================================================
# Cấu hình đề thi cuối kỳ
# ============================================================
FINAL_TOTAL_POINTS = 10     # Tổng điểm đề cuối kỳ
FINAL_DEFAULT_POINT = 1     # Điểm mặc định cho câu có point=null

# ============================================================
# Cấu hình log
# ============================================================
LOG_HISTORY_SIZE = 5        # Số đề gần nhất được lưu trong log

# ============================================================
# Các loại câu hỏi
# ============================================================
MCQ_TYPES = {"MCQ_SA", "MCQ_MA", "TFQ"}  # Loại trắc nghiệm
FRQ_TYPES = {"FRQ_SP", "FRQ_MP"}         # Loại tự luận
