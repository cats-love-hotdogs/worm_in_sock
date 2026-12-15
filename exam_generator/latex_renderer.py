"""
latex_renderer.py - Chuyển đổi dữ liệu câu hỏi JSON sang LaTeX.

Module này xử lý việc parse các key trong JSON question format
(line, inline_math, display_math, inline_matrix) và render thành
chuỗi LaTeX hợp lệ, bao gồm xử lý backslash doubling.
"""

import re
from collections import OrderedDict


# ============================================================
# Xử lý backslash
# ============================================================

def fix_backslashes(text):
    """
    Hàm xử lý backslash từ dữ liệu JSON.

    Sau json.load(), dữ liệu đã ở dạng LaTeX hợp lệ:
    - JSON file '\\\\sin' → json.load() → Python string '\\sin' → 1 backslash char + 'sin'
    - JSON file '\\\\\\\\' (line break) → json.load() → '\\\\' → 2 backslash chars = LaTeX \\

    Do đó, KHÔNG CẦN thêm bất kỳ xử lý nào. Hàm này chỉ đảm bảo
    giá trị đầu vào là string.
    """
    if not isinstance(text, str):
        return str(text)
    return text


# ============================================================
# Parse key format
# ============================================================

# Pattern: {optional_prefix_}{content_type}_{row}_{col}
_KEY_PATTERN = re.compile(
    r"^(?:([a-z])_)?(line|inline_math|display_math|inline_matrix|display_matrix|inline_system|display_system)_(\d+)_(\d+)$"
)

_MATH_CMD_RE = re.compile(
    r"\\(?:Rightarrow|Leftrightarrow|Leftarrow|to|rightarrow|leftrightarrow|"
    r"exists|forall|sum|prod|int|frac|sqrt|overline|underline|left|right|"
    r"langle|rangle|cdot|times|cap|cup|in|notin|subset|subseteq|setminus|"
    r"neq|le|ge|leq|geq|approx|equiv|infty|partial|nabla|pm|mp|"
    r"lambda|alpha|beta|gamma|delta|epsilon|varphi|phi|theta|pi|omega|sigma|"
    r"mathbb|mathcal|operatorname|text|vec|hat|bar|tilde|det|"
    r"sin|cos|tan|cot|ln|log|exp|lim|max|min|sup|inf)\b|\\\\\|"
)
_SUB_SUP_RE = re.compile(r"[A-Za-z0-9)\]}]\s*[_^]\s*(?:\{[^}]+\}|[A-Za-z0-9])")
_VIET_ACCENT_RE = re.compile(
    r"[àáảãạăắằẳẵặâấầẩẫậđèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợ"
    r"ùúủũụưứừửữựỳýỷỹỵ"
    r"ÀÁẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÈÉẺẼẸÊẾỀỂỄỆÌÍỈĨỊÒÓỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢ"
    r"ÙÚỦŨỤƯỨỪỬỮỰỲÝỶỸỴ]"
)


def sanitize_text_line(text):
    """
    Làm sạch chuỗi văn bản (type='line') để biên dịch LaTeX an toàn:
    - Nếu là biểu thức toán học bị OCR gán nhầm vào key 'line_*', bọc vào $...$.
    - Nếu là văn bản tiếng Việt thường, thay bullet '•' thành '$\\bullet$' và escape '_' / '^' trần.
    """
    text = fix_backslashes(str(text))

    if re.search(r"(?<!\\)\$", text):
        if "•" not in text:
            return text
        # Chỉ thay bullet ở ngoài vùng $...$
        parts = re.split(r"(\$(?:\\.|[^$])+\$)", text)
        for idx, part in enumerate(parts):
            if not (part.startswith("$") and part.endswith("$")):
                parts[idx] = part.replace("•", r"$\bullet$")
        return "".join(parts)

    if (_MATH_CMD_RE.search(text) or _SUB_SUP_RE.search(text)) and not _VIET_ACCENT_RE.search(text):
        return f"${text}$"

    text = text.replace("•", r"$\bullet$")
    text = re.sub(r"(?<!\\)_", r"\\_", text)
    text = re.sub(r"(?<!\\)\^", r"\\^{}", text)
    return text


def parse_key(key):
    """
    Parse một content key thành (prefix, content_type, row, col).

    Ví dụ:
        'line_01_01'           → (None, 'line', '01', '01')
        'inline_math_01_01'    → (None, 'inline_math', '01', '01')
        'a_inline_math_01_01'  → ('a', 'inline_math', '01', '01')
        'a_line_01_02'         → ('a', 'line', '01', '02')
        'display_math_01_01'   → (None, 'display_math', '01', '01')
        'inline_matrix_01_01'  → (None, 'inline_matrix', '01', '01')

    Returns:
        Tuple (prefix, content_type, row, col) hoặc None nếu không match.
    """
    match = _KEY_PATTERN.match(key)
    if match:
        return match.groups()
    return None


# ============================================================
# Render matrix
# ============================================================

def render_matrix(matrix_data):
    """
    Render inline_matrix / display_matrix dict thành LaTeX.

    Args:
        matrix_data: Dict với 'style' (vd: 'pmatrix'), 'rows' (list of lists)
                     và tùy chọn 'col_spec' (khi style='array').

    Returns:
        LaTeX string dạng \\begin{pmatrix} ... \\end{pmatrix}
    """
    if not isinstance(matrix_data, dict):
        return fix_backslashes(str(matrix_data))
    style = matrix_data.get("style", "pmatrix")
    rows = matrix_data.get("rows", [])
    row_strs = [" & ".join(fix_backslashes(str(cell)) for cell in row) for row in rows]
    inner = " \\\\ ".join(row_strs)
    if style == "array":
        col_spec = matrix_data.get("col_spec", "c")
        return f"\\begin{{array}}{{{col_spec}}} {inner} \\end{{array}}"
    return f"\\begin{{{style}}} {inner} \\end{{{style}}}"


# ============================================================
# Render system of equations
# ============================================================

def render_system(system_data):
    """
    Render inline_system / display_system dict thành LaTeX.

    Args:
        system_data: Dict với 'style' (vd: 'cases') và 'eqs' (list of strings).

    Returns:
        LaTeX string dạng \\begin{cases} ... \\end{cases}
    """
    if not isinstance(system_data, dict):
        return fix_backslashes(str(system_data))
    style = system_data.get("style", "cases")
    eqs = system_data.get("eqs", [])
    eq_strs = [fix_backslashes(str(eq)) for eq in eqs]
    inner = " \\\\ ".join(eq_strs)
    if style == "array":
        col_spec = system_data.get("col_spec", "l")
        return f"\\begin{{array}}{{{col_spec}}} {inner} \\end{{array}}"
    return f"\\begin{{{style}}} {inner} \\end{{{style}}}"


# ============================================================
# Render content block (core function)
# ============================================================

def render_content_block(data_dict, prefix=None, row_separator="\\\\\n",
                         display_as_inline=False):
    """
    Render một JSON content dict thành LaTeX string.

    Xử lý các loại key:
    - line_XX_YY         → plain text
    - inline_math_XX_YY  → $...$
    - display_math_XX_YY → \\[...\\] (hoặc $\\displaystyle ...$ nếu display_as_inline)
    - inline_matrix_XX_YY→ $\\begin{style}...\\end{style}$

    Args:
        data_dict: Dict chứa các key theo format trên.
        prefix: Prefix để lọc (vd: 'a' cho choice A). None = không có prefix.
        row_separator: Chuỗi nối giữa các dòng (row) khác nhau.
                       '\\\\\\n' cho MCQ, '\\n' cho FRQ.
        display_as_inline: Nếu True, render display_math dưới dạng
                          $\\displaystyle ...$ thay vì \\[...\\].
                          Dùng cho các choices trong đề trắc nghiệm.

    Returns:
        LaTeX string.
    """
    # 1. Thu thập và lọc items theo prefix, giữ thứ tự dict
    items = []
    for key, value in data_dict.items():
        parsed = parse_key(key)
        if not parsed:
            continue
        p, content_type, row, col = parsed
        # Lọc theo prefix
        if prefix is not None and p != prefix:
            continue
        if prefix is None and p is not None:
            continue
        items.append((row, content_type, value))

    if not items:
        return ""

    # 2. Nhóm theo row, giữ thứ tự dict trong mỗi nhóm
    rows = OrderedDict()
    for row, content_type, value in items:
        if row not in rows:
            rows[row] = []
        rows[row].append((content_type, value))

    # 3. Render từng row
    rendered_rows = []
    for row_key, row_items in rows.items():
        parts = []
        has_display = False

        for content_type, value in row_items:
            if content_type == "line":
                parts.append(sanitize_text_line(value))
            elif content_type == "inline_math":
                parts.append(f"${fix_backslashes(value)}$")
            elif content_type == "display_math":
                fixed = fix_backslashes(value)
                if display_as_inline:
                    parts.append(f"$\\displaystyle {fixed}$")
                else:
                    has_display = True
                    parts.append(f"\\[{fixed}\\]")
            elif content_type == "inline_matrix":
                parts.append(f"${render_matrix(value)}$")
            elif content_type == "display_matrix":
                matrix_tex = render_matrix(value)
                if display_as_inline or prefix is not None:
                    parts.append(f"${matrix_tex}$")
                else:
                    has_display = True
                    parts.append(f"\\[{matrix_tex}\\]")
            elif content_type == "inline_system":
                parts.append(f"${render_system(value)}$")
            elif content_type == "display_system":
                system_tex = render_system(value)
                if display_as_inline or prefix is not None:
                    parts.append(f"${system_tex}$")
                else:
                    has_display = True
                    parts.append(f"\\[{system_tex}\\]")

        rendered_rows.append((" ".join(parts), has_display))

    # 4. Nối các rows với separator phù hợp
    result = []
    for i, (text, has_display) in enumerate(rendered_rows):
        if i == 0:
            result.append(text)
        else:
            # Display math tự tạo block riêng, dùng \\n thay vì \\\\
            if has_display or rendered_rows[i - 1][1]:
                result.append("\n" + text)
            else:
                result.append(row_separator + text)

    return "".join(result)


# ============================================================
# Render question text
# ============================================================

def render_question_text(question_data, question_type="MCQ_SA"):
    """
    Render phần 'question' của một câu hỏi thành LaTeX.

    Args:
        question_data: Dict 'question' của câu hỏi.
        question_type: Loại câu hỏi để chọn row_separator phù hợp.

    Returns:
        LaTeX string cho question text.
    """
    if question_type in ("MCQ_SA", "MCQ_MA", "TFQ"):
        return render_content_block(question_data, row_separator="\\\\\n")
    else:
        return render_content_block(question_data, row_separator="\n")


# ============================================================
# Render choices (MCQ / TFQ)
# ============================================================

def extract_choice_prefixes(choices_dict):
    """
    Trích xuất danh sách prefixes của các lựa chọn (a, b, c, ...).

    Args:
        choices_dict: Dict choices hoặc part.

    Returns:
        List prefixes sorted (vd: ['a', 'b', 'c', 'd']).
    """
    prefixes = set()
    for key in choices_dict:
        parsed = parse_key(key)
        if parsed and parsed[0]:
            prefixes.add(parsed[0])
        else:
            parts = key.split("_")
            if len(parts) >= 2 and len(parts[0]) == 1 and parts[0].isalpha():
                prefixes.add(parts[0])
    return sorted(prefixes)


def render_single_choice(choices_dict, prefix):
    """
    Render nội dung của một choice (vd: choice 'a').

    Args:
        choices_dict: Dict choices.
        prefix: Prefix của choice (vd: 'a').

    Returns:
        LaTeX string cho choice đó.
    """
    return render_content_block(
        choices_dict,
        prefix=prefix,
        row_separator=" ",
        display_as_inline=True,
    )


def render_choices(choices_dict):
    """
    Render tất cả choices thành list (prefix, latex_text).

    Returns:
        List of tuples: [(prefix, rendered_text), ...]
    """
    prefixes = extract_choice_prefixes(choices_dict)
    result = []
    for p in prefixes:
        text = render_single_choice(choices_dict, p)
        result.append((p, text))
    return result


def get_choice_macro(num_choices):
    """
    Xác định macro LaTeX phù hợp dựa trên số lượng choices.

    Returns:
        Tên macro: 'haicot', 'namcot', hoặc 'saucot'.
    """
    if num_choices <= 4:
        return "haicot"
    elif num_choices == 5:
        return "namcot"
    else:  # 6+
        return "saucot"


def render_mcq_choices_latex(choices_dict):
    """
    Render choices thành một lệnh macro LaTeX (\\haicot, \\namcot, \\saucot).

    Ví dụ:
        \\haicot{choice A}{choice B}{choice C}{choice D}

    Returns:
        LaTeX string.
    """
    choices = render_choices(choices_dict)
    num = len(choices)
    macro = get_choice_macro(num)
    args = "".join(f"{{{text}}}" for _, text in choices)
    return f"\\{macro}{args}"


# ============================================================
# Render câu hỏi trắc nghiệm (MCQ_SA, MCQ_MA, TFQ)
# ============================================================

def render_mcq_item(question):
    """
    Render một câu trắc nghiệm thành LaTeX item (cho danhsachcau).

    Returns:
        LaTeX string dạng: \\item [question text]\\n\\haicot{...}{...}{...}{...}
    """
    q_type = question["question_type"]
    q_text = render_question_text(question["question"], q_type)
    choices_tex = render_mcq_choices_latex(question["choices"])
    return f"    \\item {q_text}\n    {choices_tex}"


# ============================================================
# Render câu hỏi tự luận (FRQ_SP, FRQ_MP)
# ============================================================

def get_point_header(question_num, point_value):
    """
    Tạo header cho câu tự luận với số điểm tương ứng.

    Args:
        question_num: Số thứ tự câu hỏi.
        point_value: Số điểm (int).

    Returns:
        LaTeX command string.
    """
    if point_value == 1:
        return f"\\OnePointQues{{{question_num}}}"
    elif point_value == 2:
        return f"\\TwoPointQues{{{question_num}}}"
    elif point_value == 3:
        return f"\\ThreePointQues{{{question_num}}}"
    else:
        return f"\\textbf{{Câu {question_num} ({point_value}đ).}}"


def render_frq_sp(question, question_num, point_value):
    """
    Render câu tự luận đơn phần (FRQ_SP).

    Returns:
        LaTeX string.
    """
    header = get_point_header(question_num, point_value)
    q_text = render_question_text(question["question"], "FRQ_SP")

    # Xác định vspace phù hợp sau câu hỏi
    last_key = list(question["question"].keys())[-1] if question["question"] else ""
    if "display_math" in last_key:
        vspace = "\\vspace{0.3cm}"
    else:
        vspace = "\\vspace{0.5cm}"

    return f"{header} {q_text}\n\n{vspace}"


def render_frq_mp(question, question_num, point_value):
    """
    Render câu tự luận nhiều phần (FRQ_MP).

    Returns:
        LaTeX string.
    """
    header = get_point_header(question_num, point_value)

    # Render phần main
    main_text = render_content_block(question.get("main", {}), row_separator="\n")

    # Render các parts (a, b, c, ...)
    part_dict = question.get("part", {})
    part_prefixes = extract_choice_prefixes(part_dict)

    parts_latex = []
    for p in part_prefixes:
        part_text = render_content_block(part_dict, prefix=p, row_separator="\n")
        if part_text.strip():
            parts_latex.append(f"    \\item {part_text}")

    parts_block = ""
    if parts_latex:
        parts_block = (
            f"\\begin{{enumerate}}[label=\\alph*)]\n"
            f"{chr(10).join(parts_latex)}\n"
            f"\\end{{enumerate}}"
        )

    # Render phần end (nếu có)
    end_text = ""
    if question.get("end"):
        end_text = render_content_block(question["end"], row_separator="\n")

    blocks = []
    if main_text.strip():
        blocks.append(f"{header} {main_text}")
    else:
        blocks.append(f"{header}")

    if parts_block:
        blocks.append(parts_block)

    if end_text.strip():
        blocks.append(end_text)

    full_text = "\n".join(blocks)
    return f"{full_text}\n\n\\vspace{{0.3cm}}"


def render_frq_question(question, question_num):
    """
    Render một câu tự luận (FRQ_SP hoặc FRQ_MP).

    Args:
        question: Dict câu hỏi.
        question_num: Số thứ tự câu.

    Returns:
        LaTeX string.
    """
    from . import data_loader
    q_type = question.get("question_type")
    point_value = data_loader.get_question_point(question)

    if q_type == "FRQ_MP":
        return render_frq_mp(question, question_num, point_value)
    else:
        return render_frq_sp(question, question_num, point_value)
