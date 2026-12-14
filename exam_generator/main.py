"""
main.py - Entry point cho chương trình tạo đề thi ICSC.

Cung cấp giao diện tương tác cho người dùng để:
1. Chọn môn học
2. Chọn loại đề thi
3. Tạo đề thi tự động
"""

import os
import sys

# Cho phép chạy trực tiếp: python exam_generator/main.py
if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from exam_generator import config
from exam_generator import data_loader
from exam_generator import midterm_builder
from exam_generator import final_builder
from exam_generator import practice_builder
from exam_generator.tag_manager import format_table


def print_banner():
    """In banner chương trình."""
    print("\n")
    print("╔══════════════════════════════════════════════════╗")
    print("║         ICSC - HỆ THỐNG TẠO ĐỀ THI               ║")
    print("║       Intelligent Course Support Center          ║")
    print("╚══════════════════════════════════════════════════╝")


def select_subject():
    """
    Cho người dùng chọn môn học.

    Returns:
        Tuple (display_name, folder_name) hoặc None nếu hủy.
    """
    rows = []
    for key, (name, folder) in config.SUBJECTS.items():
        chapters = data_loader.get_available_chapters(folder)
        ch_str = f"{len(chapters)} chapters" if chapters else "Chưa có dữ liệu"
        rows.append([key, name, ch_str])
    rows.append(["0", "Thoát", "-"])

    headers = ["STT", "Môn học", "Trạng thái dữ liệu"]
    print("\n" + format_table(headers, rows, alignments=["center", "left", "left"]))

    while True:
        choice = input("\n  Chọn môn học (0-4): ").strip()
        if choice == "0":
            return None
        if choice in config.SUBJECTS:
            name, folder = config.SUBJECTS[choice]
            chapters = data_loader.get_available_chapters(folder)
            if not chapters:
                print(f"  [Cảnh báo] Môn {name} chưa có dữ liệu câu hỏi!")
                continue
            print(f"  → Đã chọn: {name}")
            return name, folder
        print("  [Lỗi] Lựa chọn không hợp lệ.")


def select_exam_type():
    """
    Cho người dùng chọn loại đề thi.

    Returns:
        Tuple (display_name, type_key) hoặc None nếu hủy.
    """
    exam_specs = {
        "midterm": "15 câu (10 MCQ_SA + 5 TFQ/MCQ_MA)",
        "final": "Tự luận (tổng 10 điểm)",
        "practice": "Tùy chọn theo chương / tags",
    }

    rows = []
    for key, (name, type_key) in config.EXAM_TYPES.items():
        spec = exam_specs.get(type_key, "")
        rows.append([key, name, spec])
    rows.append(["0", "Quay lại", "-"])

    headers = ["STT", "Loại đề thi", "Quy cách"]
    print("\n" + format_table(headers, rows, alignments=["center", "left", "left"]))

    while True:
        choice = input("\n  Chọn loại đề (0-3): ").strip()
        if choice == "0":
            return None
        if choice in config.EXAM_TYPES:
            name, type_key = config.EXAM_TYPES[choice]
            print(f"  → Đã chọn: {name}")
            return name, type_key
        print("  [Lỗi] Lựa chọn không hợp lệ.")


def input_exam_code(exam_type):
    """
    Hỏi người dùng nhập mã đề thi.

    Args:
        exam_type: Loại đề ('midterm', 'final', 'practice')

    Returns:
        Mã đề thi (string).
    """
    if exam_type == "practice":
        return None  # Đề tự luyện không cần mã đề

    default = "102" if exam_type == "midterm" else "1"
    code = input(f"\n  Nhập mã đề thi (Enter = {default}): ").strip()
    if not code:
        code = default
    print(f"  → Mã đề: {code}")
    return code


def main():
    """Hàm chính - vòng lặp tương tác."""
    # Đảm bảo thư mục output tồn tại
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)

    print_banner()

    while True:
        # Bước 1: Chọn môn học
        subject_result = select_subject()
        if subject_result is None:
            print("\n  Tạm biệt! 👋")
            break
        subject_name, subject_folder = subject_result

        # Bước 2: Chọn loại đề
        exam_result = select_exam_type()
        if exam_result is None:
            continue  # Quay lại chọn môn
        exam_type_name, exam_type_key = exam_result

        # Bước 3: Nhập mã đề (nếu cần)
        exam_code = input_exam_code(exam_type_key)

        # Bước 4: Tạo đề
        try:
            if exam_type_key == "midterm":
                result = midterm_builder.build_midterm(subject_folder, exam_code)
            elif exam_type_key == "final":
                result = final_builder.build_final(subject_folder, exam_code)
            elif exam_type_key == "practice":
                result = practice_builder.build_practice(subject_folder)
            else:
                print(f"  [Lỗi] Loại đề không hợp lệ: {exam_type_key}")
                continue

            if result:
                print("\n" + "─" * 50)
                print(f"  File đề thi: {result}")
                print(f"  Để biên dịch LaTeX, chạy:")
                print(f"    cd {os.path.dirname(result)}")
                print(f"    pdflatex {os.path.basename(result)}")
                print("─" * 50)

        except Exception as e:
            print(f"\n  [Lỗi] Có lỗi xảy ra: {e}")
            import traceback
            traceback.print_exc()

        # Hỏi tiếp tục
        print()
        again = input("  Tạo đề khác? (y/n): ").strip().lower()
        if again != "y":
            print("\n  Tạm biệt! 👋")
            break


if __name__ == "__main__":
    main()
