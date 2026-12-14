"""
final_builder.py - Tạo đề thi cuối kỳ.

Đề cuối kỳ:
- Chỉ gồm các câu KHÔNG phải MCQ_SA, TFQ, MCQ_MA (tức là FRQ_SP, FRQ_MP)
- Tổng điểm các câu = 10
- Câu có "point": null được tính mặc định là 1 điểm
- Giới hạn kiến thức: toàn bộ môn học (tất cả chapters)

Template: sử dụng template_final_term (thoth.sty cho cuối kỳ).
"""

import os
import shutil
from . import config
from . import data_loader
from . import question_selector
from . import latex_renderer
from . import exam_log
from . import latex_compiler


def build_final(subject_folder, exam_code="1"):
    """
    Tạo đề thi cuối kỳ.

    Args:
        subject_folder: Tên folder môn học
        exam_code: Mã đề thi

    Returns:
        Đường dẫn file .tex đã tạo, hoặc None nếu thất bại.
    """
    print("\n" + "=" * 50)
    print("  TẠO ĐỀ THI CUỐI KỲ")
    print("=" * 50)

    # 1. Load toàn bộ câu hỏi của môn
    all_questions = data_loader.load_all_chapters(subject_folder)
    if not all_questions:
        print("  [Lỗi] Không tìm thấy câu hỏi nào!")
        return None
    print(f"  Môn: {subject_folder}")
    print(f"  Tổng số câu hỏi: {len(all_questions)}")

    # 2. Lọc: chỉ lấy câu KHÔNG phải trắc nghiệm
    frq_pool = data_loader.filter_exclude_types(
        all_questions, config.MCQ_TYPES
    )
    print(f"  Câu tự luận (FRQ): {len(frq_pool)} câu")

    # 2b. Giới hạn FRQ_MP: chỉ lấy câu có tối đa 2 ý (a, b)
    frq_pool_before = len(frq_pool)
    frq_pool = data_loader.filter_frq_mp_max_parts(frq_pool, max_parts=2)
    filtered_out = frq_pool_before - len(frq_pool)
    if filtered_out > 0:
        print(f"  Đã loại {filtered_out} câu FRQ_MP có > 2 ý")
    print(f"  Câu FRQ sau lọc: {len(frq_pool)} câu")

    if not frq_pool:
        print("  [Lỗi] Không có câu tự luận nào!")
        return None

    # Thống kê điểm
    total_available = sum(data_loader.get_question_point(q) for q in frq_pool)
    print(f"  Tổng điểm có sẵn: {total_available}")

    if total_available < config.FINAL_TOTAL_POINTS:
        print(f"  [Cảnh báo] Tổng điểm có sẵn ({total_available}) "
              f"< yêu cầu ({config.FINAL_TOTAL_POINTS})!")

    # 3. Lấy used codes từ log
    used_codes = exam_log.get_used_question_codes(subject_folder)

    # 4. Chọn câu bằng thuật toán greedy với constraint điểm
    print(f"\n  Đang chọn câu (tổng {config.FINAL_TOTAL_POINTS} điểm)...")
    selected = question_selector.select_questions_by_points(
        frq_pool, config.FINAL_TOTAL_POINTS, subject_folder, used_codes
    )

    if not selected:
        print("  [Lỗi] Không chọn được câu hỏi nào cho đề cuối kỳ!")
        return None

    # 5. In thống kê
    total_selected_points = sum(data_loader.get_question_point(q) for q in selected)
    covered_tags = set()
    for q in selected:
        covered_tags.update(q.get("section_tags", []))

    print(f"\n  Đã chọn: {len(selected)} câu")
    print(f"  Tổng điểm: {total_selected_points}")
    print(f"  Tags phủ được: {len(covered_tags)}")
    for tag in sorted(covered_tags):
        print(f"    • {tag}")

    # 6. Render LaTeX
    print("\n  Đang tạo file LaTeX...")
    latex_content = _build_final_latex(selected, subject_folder, exam_code)

    # 7. Ghi file output
    output_path = _write_output(latex_content, subject_folder, exam_code)

    # 8. Ghi log
    all_codes = [q.get("question_code", "") for q in selected]
    entry = exam_log.create_log_entry(subject_folder, "final", all_codes)
    exam_log.write_log(entry)
    print(f"  Log đã được cập nhật.")

    # 9. Compile LaTeX → PDF
    pdf_path = latex_compiler.compile_latex(output_path)

    print(f"\n  ✓ Đề thi cuối kỳ đã được tạo: {output_path}")
    if pdf_path:
        print(f"  ✓ File PDF: {pdf_path}")
    return output_path


def _build_final_latex(questions, subject_folder, exam_code):
    """Xây dựng nội dung LaTeX cho đề cuối kỳ."""
    subject_name_cmd, subject_code_cmd = config.SUBJECT_LATEX[subject_folder]

    # Render từng câu hỏi
    question_blocks = []
    for i, q in enumerate(questions, 1):
        block = latex_renderer.render_frq_question(q, i)
        question_blocks.append(block)

    questions_content = "\n".join(question_blocks)

    # Build full document
    latex = rf"""\documentclass[14pt, a4paper]{{extarticle}}
\usepackage[utf8]{{vietnam}}
\usepackage{{graphicx}}
\usepackage{{xcolor}}
\usepackage{{color}}
\usepackage{{mathptmx}}
\usepackage{{amsmath, amssymb, amsfonts}}
\usepackage{{geometry}}
\usepackage{{float}}
\usepackage{{enumitem}}
\usepackage{{indentfirst}}
\usepackage{{fancyhdr}}
\usepackage{{thoth}}

\geometry{{
    left=2cm,
    right=2cm,
    top=1.5cm,
    bottom=2cm
}}

\pagestyle{{empty}}

\begin{{document}}

\Header{{{exam_code}}}

\vspace{{2pt}}
\noindent\rule{{\textwidth}}{{0.5pt}}

\Heading{{{subject_name_cmd}}}{{{subject_code_cmd}}}

{questions_content}

\Ending%

\end{{document}}"""

    return latex


def _write_output(latex_content, subject_folder, exam_code):
    """Ghi file .tex và copy thoth.sty vào thư mục output."""
    output_dir = os.path.join(config.OUTPUT_DIR, f"{subject_folder}_final_{exam_code}")
    os.makedirs(output_dir, exist_ok=True)

    tex_path = os.path.join(output_dir, f"final_{subject_folder}_{exam_code}.tex")
    with open(tex_path, "w", encoding="utf-8") as f:
        f.write(latex_content)

    # Copy thoth.sty từ template_final_term
    sty_src = os.path.join(config.TEMPLATE_FINAL_DIR, "thoth.sty")
    sty_dst = os.path.join(output_dir, "thoth.sty")
    if os.path.exists(sty_src):
        shutil.copy2(sty_src, sty_dst)

    return tex_path
