"""
practice_builder.py - Tạo đề tự luyện.

Đề tự luyện:
- Người dùng chọn tags kiến thức muốn ôn tập
- Có thể chọn số câu cố định hoặc toàn bộ câu thuộc tags đó
- Câu hỏi được chia 2 phần:
  * Phần 1: MCQ_SA → MCQ_MA → TFQ (theo thứ tự)
  * Phần 2: Các câu còn lại (FRQ), sắp xếp theo điểm tăng dần,
            câu point=null đặt ngay sau các câu 1 điểm

Template: sử dụng template_practice (kết hợp macros trắc nghiệm + tự luận).
"""

import os
import shutil
from . import config
from . import data_loader
from . import tag_manager
from . import latex_renderer
from . import exam_log
from . import latex_compiler


# Thứ tự sắp xếp loại câu hỏi trong Phần 1
_PART1_TYPE_ORDER = {"MCQ_SA": 0, "MCQ_MA": 1, "TFQ": 2}


def build_practice(subject_folder):
    """
    Tạo đề tự luyện tương tác.

    Args:
        subject_folder: Tên folder môn học

    Returns:
        Đường dẫn file .tex đã tạo, hoặc None nếu thất bại.
    """
    print("\n" + "=" * 50)
    print("  TẠO ĐỀ TỰ LUYỆN")
    print("=" * 50)

    # 1. Load toàn bộ câu hỏi
    all_questions = data_loader.load_all_chapters(subject_folder)
    if not all_questions:
        print("  [Lỗi] Không tìm thấy câu hỏi nào!")
        return None
    print(f"  Môn: {subject_folder}")
    print(f"  Tổng số câu hỏi: {len(all_questions)}")

    # 2. Trích xuất và hiển thị tags theo chapters
    # 3. Cho người dùng chọn tags
    selected_tags = tag_manager.select_tags_interactive(
        all_questions, subject_folder=subject_folder, questions=all_questions
    )
    if not selected_tags:
        print("  [Lỗi] Không có tag nào được chọn!")
        return None

    # 4. Lọc câu hỏi theo tags
    filtered = tag_manager.filter_questions_by_tags(all_questions, selected_tags)
    print(f"\n  Câu hỏi phù hợp: {len(filtered)}")

    if not filtered:
        print("  [Lỗi] Không có câu hỏi nào thuộc các tags đã chọn!")
        return None

    # 5. Chọn số lượng câu
    selected_questions = _select_question_count(filtered)
    if not selected_questions:
        return None

    return _finalize_practice_build(selected_questions, subject_folder, selected_tags)


def build_practice_from_selection(subject_folder, selected_tags, count=None):
    """
    Tạo đề tự luyện không tương tác từ danh sách tags và số lượng câu đã chọn.

    Args:
        subject_folder: Tên folder môn học
        selected_tags: Danh sách tags kiến thức
        count: Số câu cố định (None hoặc >= số câu phù hợp để lấy toàn bộ)

    Returns:
        Đường dẫn file .tex đã tạo, hoặc None nếu thất bại.
    """
    print("\n" + "=" * 50)
    print("  TẠO ĐỀ TỰ LUYỆN")
    print("=" * 50)

    all_questions = data_loader.load_all_chapters(subject_folder)
    if not all_questions:
        print("  [Lỗi] Không tìm thấy câu hỏi nào!")
        return None
    print(f"  Môn: {subject_folder}")
    print(f"  Tổng số câu hỏi: {len(all_questions)}")

    if not selected_tags:
        print("  [Lỗi] Không có tag nào được chọn!")
        return None

    # 4. Lọc câu hỏi theo tags
    filtered = tag_manager.filter_questions_by_tags(all_questions, selected_tags)
    print(f"\n  Câu hỏi phù hợp: {len(filtered)}")

    if not filtered:
        print("  [Lỗi] Không có câu hỏi nào thuộc các tags đã chọn!")
        return None

    # 5. Chọn số lượng câu
    selected_questions = _pick_questions(filtered, count)
    if not selected_questions:
        return None

    return _finalize_practice_build(selected_questions, subject_folder, selected_tags)


def _finalize_practice_build(selected_questions, subject_folder, selected_tags):
    """Sắp xếp, render LaTeX, ghi file/log và compile PDF cho đề tự luyện."""
    # 6. Sắp xếp và chia phần
    part1, part2 = _split_and_sort(selected_questions)

    print(f"\n  Phần 1 (Trắc nghiệm): {len(part1)} câu")
    print(f"  Phần 2 (Tự luận):     {len(part2)} câu")

    # 7. Render LaTeX
    print("\n  Đang tạo file LaTeX...")
    latex_content = _build_practice_latex(
        part1, part2, subject_folder, selected_tags
    )

    # 8. Ghi file output
    output_path = _write_output(latex_content, subject_folder)

    # 9. Ghi log (tự luyện cũng ghi log để tránh trùng)
    all_codes = [q.get("question_code", "") for q in selected_questions]
    entry = exam_log.create_log_entry(subject_folder, "practice", all_codes)
    exam_log.write_log(entry)

    # 10. Compile LaTeX → PDF
    pdf_path = latex_compiler.compile_latex(output_path)

    print(f"\n  ✓ Đề tự luyện đã được tạo: {output_path}")
    if pdf_path:
        print(f"  ✓ File PDF: {pdf_path}")
    return output_path


def _pick_questions(questions, count=None):
    """Chọn toàn bộ hoặc cố định số câu hỏi từ danh sách đã lọc."""
    if count is None:
        return questions[:]
    if count <= 0:
        print("  [Lỗi] Số câu phải > 0.")
        return None
    if count >= len(questions):
        if count > len(questions):
            print(f"  Chỉ có {len(questions)} câu, sẽ lấy toàn bộ.")
        return questions[:]
    from . import question_selector
    return question_selector.select_questions_greedy(
        questions, count, "", used_codes={}
    )


def _select_question_count(questions):
    """
    Cho người dùng chọn: lấy toàn bộ hoặc cố định số câu.

    Returns:
        List câu hỏi đã chọn.
    """
    print(f"\n  Tổng số câu phù hợp: {len(questions)}")
    print("  Chọn số lượng câu:")
    print("    1. Lấy toàn bộ câu")
    print("    2. Chọn số câu cố định")

    choice = input("\n  Lựa chọn (1/2): ").strip()

    if choice == "2":
        while True:
            try:
                count = int(input(f"  Nhập số câu (tối đa {len(questions)}): ").strip())
                if count <= 0:
                    print("  Số câu phải > 0.")
                    continue
                return _pick_questions(questions, count)
            except ValueError:
                print("  Vui lòng nhập số hợp lệ.")
    else:
        return _pick_questions(questions, None)


def _split_and_sort(questions):
    """
    Chia câu hỏi thành 2 phần và sắp xếp.

    Phần 1: MCQ_SA → MCQ_MA → TFQ
    Phần 2: Còn lại (FRQ), sắp theo điểm tăng dần,
            câu null point đặt sau các câu 1 điểm.

    Returns:
        (part1, part2): Hai list câu hỏi đã sắp xếp.
    """
    part1 = []  # Trắc nghiệm
    part2 = []  # Tự luận

    for q in questions:
        q_type = q.get("question_type", "")
        if q_type in _PART1_TYPE_ORDER:
            part1.append(q)
        else:
            part2.append(q)

    # Sắp xếp Phần 1 theo thứ tự loại: MCQ_SA → MCQ_MA → TFQ
    part1.sort(key=lambda q: _PART1_TYPE_ORDER.get(q.get("question_type", ""), 99))

    # Sắp xếp Phần 2 theo điểm
    part2 = _sort_part2_by_points(part2)

    return part1, part2


def _sort_part2_by_points(questions):
    """
    Sắp xếp câu tự luận theo điểm tăng dần.

    Thứ tự: [1đ] → [2đ] → [3đ] → ...
    """
    return sorted(questions, key=lambda q: data_loader.get_question_point(q))


def _build_practice_latex(part1, part2, subject_folder, selected_tags):
    """Xây dựng nội dung LaTeX cho đề tự luyện."""
    subject_name_cmd, subject_code_cmd = config.SUBJECT_LATEX[subject_folder]

    # Header: hiển thị tags đã chọn (escape _ cho LaTeX)
    tags_escaped = [t.replace("_", "\\_") for t in selected_tags]
    tags_display = ", ".join(tags_escaped)
    total_count = len(part1) + len(part2)

    # Build content blocks
    content_blocks = []

    # Phần 1: Trắc nghiệm
    if part1:
        content_blocks.append("\\noindent\\textbf{PHẦN I. TRẮC NGHIỆM}\\par\\vspace{6pt}")

        mcq_items = []
        for q in part1:
            item = latex_renderer.render_mcq_item(q)
            mcq_items.append(item)

        mcq_content = "\n\n".join(mcq_items)
        content_blocks.append(
            f"\\begin{{danhsachcau}}\n{mcq_content}\n\\end{{danhsachcau}}"
        )

    # Phần 2: Tự luận
    if part2:
        start_num = len(part1) + 1
        content_blocks.append(
            "\\vspace{0.5cm}\n\\noindent\\textbf{PHẦN II. TỰ LUẬN}\\par\\vspace{6pt}"
        )

        frq_items = []
        for i, q in enumerate(part2, start_num):
            block = latex_renderer.render_frq_question(q, i)
            frq_items.append(block)

        content_blocks.append("\n".join(frq_items))

    questions_content = "\n\n".join(content_blocks)

    # Build full document (template practice riêng, kết hợp TN + TL)
    latex = rf"""\documentclass[11pt, a4paper]{{extarticle}}
\usepackage[utf8]{{vietnam}}
\usepackage{{graphicx}}
\usepackage{{xcolor}}
\usepackage{{amsmath, amssymb, amsfonts}}
\usepackage{{geometry}}
\usepackage{{enumitem}}
\usepackage{{fancyhdr}}
\usepackage{{array}}
\usepackage{{tabularx}}
\usepackage{{lastpage}}
\usepackage{{thoth}}

\geometry{{
    a4paper,
    left=1.45cm,
    right=1.45cm,
    top=1.4cm,
    bottom=1.6cm,
    headheight=15pt,
    headsep=10pt,
    footskip=20pt
}}

% Header và Footer với số trang
\pagestyle{{fancy}}
\fancyhf{{}}
\renewcommand{{\headrulewidth}}{{0pt}}
\fancyfoot[R]{{\small Trang \thepage/\pageref{{LastPage}}}}

\begin{{document}}

\begin{{center}}
    \textbf{{ĐỀ TỰ LUYỆN MÔN {subject_name_cmd}}}\\
    \textbf{{Mã học phần: {subject_code_cmd}}}\\[6pt]
    \textit{{Tổng số câu: {total_count}}}\\[3pt]
    \small\textit{{Tags: {tags_display}}}
\end{{center}}

\vspace{{0.3cm}}
\noindent\rule{{\textwidth}}{{0.5pt}}
\vspace{{0.3cm}}

{questions_content}

\Ending%

\end{{document}}"""

    return latex


def _write_output(latex_content, subject_folder):
    """Ghi file .tex và copy thoth.sty vào thư mục output."""
    import time

    timestamp = time.strftime("%Y%m%d_%H%M%S")
    output_dir = os.path.join(
        config.OUTPUT_DIR, f"{subject_folder}_practice_{timestamp}"
    )
    os.makedirs(output_dir, exist_ok=True)

    tex_path = os.path.join(output_dir, f"practice_{subject_folder}.tex")
    with open(tex_path, "w", encoding="utf-8") as f:
        f.write(latex_content)

    # Copy thoth.sty từ template_practice (template riêng cho tự luyện)
    sty_src = os.path.join(config.TEMPLATE_PRACTICE_DIR, "thoth.sty")
    sty_dst = os.path.join(output_dir, "thoth.sty")
    if os.path.exists(sty_src):
        shutil.copy2(sty_src, sty_dst)

    return tex_path
