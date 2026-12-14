"""
midterm_builder.py - Tạo đề thi giữa kỳ.

Đề giữa kỳ gồm 15 câu:
- Phần I: 10 câu MCQ_SA (câu có 1 đáp án đúng)
- Phần II: 5 câu TFQ hoặc MCQ_MA (câu có nhiều đáp án đúng)

Giới hạn kiến thức: chỉ lấy từ các chapters giữa kỳ (theo config).
Template: sử dụng template_midterm (thoth.sty cho giữa kỳ).
"""

import os
import shutil
from . import config
from . import data_loader
from . import question_selector
from . import latex_renderer
from . import exam_log
from . import latex_compiler


def build_midterm(subject_folder, exam_code="102"):
    """
    Tạo đề thi giữa kỳ.

    Args:
        subject_folder: Tên folder môn học (vd: 'calculus_1')
        exam_code: Mã đề thi (vd: '102')

    Returns:
        Đường dẫn file .tex đã tạo, hoặc None nếu thất bại.
    """
    print("\n" + "=" * 50)
    print("  TẠO ĐỀ THI GIỮA KỲ")
    print("=" * 50)

    # 1. Lấy giới hạn chapters giữa kỳ
    chapters = config.MIDTERM_CHAPTERS.get(subject_folder, [])
    if not chapters:
        print(f"  [Lỗi] Chưa cấu hình chapters giữa kỳ cho '{subject_folder}'.")
        print(f"  Vui lòng cập nhật MIDTERM_CHAPTERS trong config.py")
        return None

    print(f"  Môn: {subject_folder}")
    print(f"  Chapters giữa kỳ: {chapters}")

    # 2. Load câu hỏi từ các chapters giữa kỳ
    all_questions = data_loader.load_chapters(subject_folder, chapters)
    if not all_questions:
        print("  [Lỗi] Không tìm thấy câu hỏi nào!")
        return None
    print(f"  Tổng số câu hỏi: {len(all_questions)}")

    # 3. Tách theo loại
    mcq_sa_pool = data_loader.filter_by_types(all_questions, {"MCQ_SA"})
    part2_pool = data_loader.filter_by_types(all_questions, {"TFQ", "MCQ_MA"})

    print(f"  MCQ_SA: {len(mcq_sa_pool)} câu")
    print(f"  TFQ/MCQ_MA: {len(part2_pool)} câu")

    # 4. Lấy used codes từ log
    used_codes = exam_log.get_used_question_codes(subject_folder)

    # 5. Chọn câu bằng thuật toán greedy
    print(f"\n  Đang chọn câu cho Phần I ({config.MIDTERM_PART1_COUNT} MCQ_SA)...")
    part1_questions = question_selector.select_questions_greedy(
        mcq_sa_pool, config.MIDTERM_PART1_COUNT, subject_folder, used_codes
    )

    print(f"  Đang chọn câu cho Phần II ({config.MIDTERM_PART2_COUNT} TFQ/MCQ_MA)...")
    part2_questions = question_selector.select_questions_greedy(
        part2_pool, config.MIDTERM_PART2_COUNT, subject_folder, used_codes
    )

    # 6. In thống kê tags đã phủ
    all_selected = part1_questions + part2_questions
    if not all_selected:
        print("  [Lỗi] Không có câu hỏi nào phù hợp để tạo đề thi giữa kỳ!")
        return None

    covered_tags = set()
    for q in all_selected:
        covered_tags.update(q.get("section_tags", []))
    print(f"\n  Đã chọn: {len(all_selected)} câu")
    print(f"  Tags phủ được: {len(covered_tags)}")
    for tag in sorted(covered_tags):
        print(f"    • {tag}")

    # 7. Render LaTeX
    print("\n  Đang tạo file LaTeX...")
    latex_content = _build_midterm_latex(
        part1_questions, part2_questions, subject_folder, exam_code
    )

    # 8. Ghi file output
    output_path = _write_output(latex_content, subject_folder, exam_code)

    # 9. Ghi log
    all_codes = [q.get("question_code", "") for q in all_selected]
    entry = exam_log.create_log_entry(subject_folder, "midterm", all_codes)
    exam_log.write_log(entry)
    print(f"  Log đã được cập nhật.")

    # 10. Compile LaTeX → PDF
    pdf_path = latex_compiler.compile_latex(output_path)

    print(f"\n  ✓ Đề thi giữa kỳ đã được tạo: {output_path}")
    if pdf_path:
        print(f"  ✓ File PDF: {pdf_path}")
    return output_path


def _build_midterm_latex(part1, part2, subject_folder, exam_code):
    """Xây dựng nội dung LaTeX cho đề giữa kỳ."""
    subject_name_cmd, subject_code_cmd = config.SUBJECT_LATEX[subject_folder]
    total_count = len(part1) + len(part2)

    # Render Part I items
    content_blocks = []
    if part1:
        part1_items = []
        for q in part1:
            item = latex_renderer.render_mcq_item(q)
            part1_items.append(item)
        part1_content = "\n\n".join(part1_items)
        content_blocks.append(
            f"\\PartOne\n\n\\begin{{danhsachcau}}\n{part1_content}\n\\end{{danhsachcau}}"
        )

    # Render Part II items
    if part2:
        part2_items = []
        for q in part2:
            item = latex_renderer.render_mcq_item(q)
            part2_items.append(item)
        part2_content = "\n\n".join(part2_items)
        part2_start = len(part1) + 1
        start_opt = f"[start={part2_start}]" if part1 else ""
        content_blocks.append(
            f"\\PartTwo\n\n\\begin{{danhsachcau}}{start_opt}\n{part2_content}\n\\end{{danhsachcau}}"
        )

    body_content = "\n\n".join(content_blocks)

    # Build full document
    latex = rf"""\documentclass[11pt,a4paper]{{extarticle}}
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

\pagestyle{{fancy}}
\fancyhf{{}}
\renewcommand{{\headrulewidth}}{{0pt}}
\fancyfoot[R]{{\small Trang \thepage/\pageref{{LastPage}}}}

\begin{{document}}

\Heading{{{subject_name_cmd}}}{{{subject_code_cmd}}}

\Header{{{exam_code}}}{{{total_count}}}

{body_content}

\Ending%

\end{{document}}"""

    return latex


def _write_output(latex_content, subject_folder, exam_code):
    """Ghi file .tex và copy thoth.sty vào thư mục output."""
    # Tạo thư mục output
    output_dir = os.path.join(config.OUTPUT_DIR, f"{subject_folder}_midterm_{exam_code}")
    os.makedirs(output_dir, exist_ok=True)

    # Ghi file .tex
    tex_path = os.path.join(output_dir, f"midterm_{subject_folder}_{exam_code}.tex")
    with open(tex_path, "w", encoding="utf-8") as f:
        f.write(latex_content)

    # Copy thoth.sty từ template_midterm
    sty_src = os.path.join(config.TEMPLATE_MIDTERM_DIR, "thoth.sty")
    sty_dst = os.path.join(output_dir, "thoth.sty")
    if os.path.exists(sty_src):
        shutil.copy2(sty_src, sty_dst)

    return tex_path
