"""
tag_manager.py - Quản lý chương và tags kiến thức cho đề thi.

Trích xuất, hiển thị và cho phép người dùng chọn chương hoặc tags
theo đúng thứ tự chuẩn trong file resource/tags_01_v2.md.
Căn lề chuẩn tuyệt đối cho bảng hiển thị kể cả khi nội dung dài.
"""

import os
import re
import unicodedata
from . import config
from . import data_loader


# ============================================================
# Tính độ rộng hiển thị và căn lề bảng
# ============================================================

def display_width(s):
    """
    Tính chiều rộng hiển thị thực tế trên terminal của chuỗi,
    xử lý đúng ký tự Unicode, tiếng Việt và toàn giác.
    """
    if not isinstance(s, str):
        s = str(s)
    w = 0
    for ch in s:
        # East Asian Width: Fullwidth ('F') and Wide ('W') occupy 2 columns
        if unicodedata.east_asian_width(ch) in ("F", "W"):
            w += 2
        else:
            w += 1
    return w


def pad_string(s, target_width, align="left"):
    """
    Pad chuỗi s đạt đúng target_width hiển thị trên terminal.

    Args:
        s: Chuỗi cần căn
        target_width: Chiều rộng cột mục tiêu
        align: 'left', 'right', hoặc 'center'
    """
    if not isinstance(s, str):
        s = str(s)
    cur_w = display_width(s)
    diff = max(0, target_width - cur_w)

    if align == "right":
        return " " * diff + s
    elif align == "center":
        left = diff // 2
        right = diff - left
        return " " * left + s + " " * right
    else:  # left
        return s + " " * diff


def format_table(headers, rows, alignments=None):
    """
    Tạo chuỗi bảng dạng khung box đẹp và thẳng hàng 100%.

    Args:
        headers: List tiêu đề các cột [str, ...]
        rows: List các hàng [[val, ...], ...]
        alignments: List căn lề cho từng cột ['left', 'center', 'right', ...]

    Returns:
        Chuỗi bảng hoàn chỉnh sẵn sàng in ra terminal.
    """
    num_cols = len(headers)
    if alignments is None:
        alignments = ["left"] * num_cols

    # Tính độ rộng lớn nhất cho từng cột dựa trên display_width thực tế
    col_widths = [display_width(h) for h in headers]
    for row in rows:
        for i in range(num_cols):
            val = str(row[i]) if i < len(row) else ""
            col_widths[i] = max(col_widths[i], display_width(val))

    # Khung box
    top = "┌─" + "─┬─".join("─" * w for w in col_widths) + "─┐"
    mid = "├─" + "─┼─".join("─" * w for w in col_widths) + "─┤"
    bot = "└─" + "─┴─".join("─" * w for w in col_widths) + "─┘"

    header_cells = [pad_string(headers[i], col_widths[i], "center") for i in range(num_cols)]
    header_line = "│ " + " │ ".join(header_cells) + " │"

    body_lines = []
    for row in rows:
        cells = []
        for i in range(num_cols):
            val = str(row[i]) if i < len(row) else ""
            cells.append(pad_string(val, col_widths[i], alignments[i]))
        body_lines.append("│ " + " │ ".join(cells) + " │")

    return "\n".join([top, header_line, mid] + body_lines + [bot])


# ============================================================
# Parse thứ tự chương & tags từ resource/tags_01_v2.md
# ============================================================

def _parse_tags_reference():
    """
    Parse file tags_01_v2.md để lấy tất cả các chương và tags chuẩn.
    """
    ref_path = os.path.join(config.BASE_DIR, "resource", "tags_01_v2.md")
    if not os.path.exists(ref_path):
        return {}

    with open(ref_path, "r", encoding="utf-8") as f:
        content = f.read()

    result = {}
    current_subject = None
    current_chapter = None
    current_tags = []

    for line in content.split("\n"):
        line = line.strip()

        if line.startswith("## Part I: Calculus 1"):
            if current_subject and current_chapter:
                result[current_subject].append({
                    "chapter": current_chapter,
                    "tags": current_tags,
                })
            current_subject = "calculus_1"
            result[current_subject] = []
            current_chapter = None
            current_tags = []

        elif line.startswith("## Part II: Algebra"):
            if current_subject and current_chapter:
                result[current_subject].append({
                    "chapter": current_chapter,
                    "tags": current_tags,
                })
            current_subject = "algebra"
            result[current_subject] = []
            current_chapter = None
            current_tags = []

        elif line.startswith("### Chapter"):
            if current_subject and current_chapter:
                result[current_subject].append({
                    "chapter": current_chapter,
                    "tags": current_tags,
                })
                current_tags = []
            current_chapter = line.lstrip("#").strip()

        elif line.startswith("|") and "`c" in line:
            match = re.search(r"`(c\d+_\w+)`", line)
            if match:
                current_tags.append(match.group(1))

    # Flush last chapter
    if current_subject and current_chapter:
        result[current_subject].append({
            "chapter": current_chapter,
            "tags": current_tags,
        })

    return result


_TAGS_REF_CACHE = None


def get_tags_reference():
    """Lấy cấu trúc tham chiếu chapters & tags (cached)."""
    global _TAGS_REF_CACHE
    if _TAGS_REF_CACHE is None:
        _TAGS_REF_CACHE = _parse_tags_reference()
    return _TAGS_REF_CACHE


# ============================================================
# Thống kê câu hỏi theo chương & tag
# ============================================================

def extract_all_tags(questions):
    """Trích xuất danh sách tags duy nhất từ câu hỏi."""
    seen = set()
    tags = []
    for q in questions:
        for tag in q.get("section_tags", []):
            if tag not in seen:
                seen.add(tag)
                tags.append(tag)
    return tags


def count_questions_per_tag(questions):
    """Đếm số câu hỏi có chứa mỗi tag."""
    counts = {}
    for q in questions:
        for tag in q.get("section_tags", []):
            counts[tag] = counts.get(tag, 0) + 1
    return counts


def get_chapters_summary(subject_folder, questions):
    """
    Lấy danh sách TẤT CẢ các chương theo thứ tự tags_01_v2.md,
    kèm số câu hỏi có trong chương đó.

    Returns:
        List các dict:
        [
            {
                "ch_num": 1,
                "title": "Chapter 1: ...",
                "tags": [...],
                "question_count": 36,
                "questions": [...]
            },
            ...
        ]
    """
    ref = get_tags_reference()
    ch_list = ref.get(subject_folder, [])

    summary = []
    for idx, ch in enumerate(ch_list, 1):
        ch_title = ch["chapter"]
        ch_tags = set(ch["tags"])

        # Đếm số câu hỏi trong chương:
        # 1) Thử đọc trực tiếp file chapter_X.json
        file_qs = data_loader.load_chapter(subject_folder, idx)
        if file_qs:
            ch_qs = file_qs
        else:
            # 2) Hoặc lọc từ danh sách questions theo tags của chương đó
            ch_qs = [q for q in questions if any(t in ch_tags for t in q.get("section_tags", []))]

        summary.append({
            "ch_num": idx,
            "title": ch_title,
            "tags": ch["tags"],
            "question_count": len(ch_qs),
            "questions": ch_qs,
        })

    return summary


# ============================================================
# Hiển thị bảng
# ============================================================

def display_chapters_table(subject_folder, questions):
    """
    Hiển thị bảng danh sách TẤT CẢ các chương theo thứ tự tags_01_v2.md,
    bổ sung cột số bài trong chương đó. Căn lề chuẩn tuyệt đối.
    """
    summary = get_chapters_summary(subject_folder, questions)
    if not summary:
        print("  [Cảnh báo] Không tìm thấy dữ liệu chương cho môn học này.")
        return summary

    headers = ["STT", "Tên chương", "Số bài"]
    rows = []
    for ch in summary:
        rows.append([
            str(ch["ch_num"]),
            ch["title"],
            str(ch["question_count"]),
        ])

    table_str = format_table(headers, rows, alignments=["center", "left", "right"])
    print("\n" + table_str)

    total_qs = len(questions)
    print(f"  Tổng số chương: {len(summary)} | Tổng số câu hỏi: {total_qs}\n")
    return summary


def display_tags_table(subject_folder, questions):
    """
    Hiển thị bảng chi tiết các tags theo từng chương có trong đề,
    kèm số câu hỏi của từng tag. Căn lề chuẩn tuyệt đối.
    """
    summary = get_chapters_summary(subject_folder, questions)
    tag_counts = count_questions_per_tag(questions)

    headers = ["STT", "Chương", "Tag kiến thức", "Số câu"]
    rows = []
    tag_index_map = []  # list of (index, tag, chapter_num)

    global_idx = 0
    for ch in summary:
        ch_label = f"Chương {ch['ch_num']}"
        # Lấy các tags có ít nhất 1 câu hỏi
        active_tags = [t for t in ch["tags"] if tag_counts.get(t, 0) > 0]
        for t in active_tags:
            cnt = tag_counts.get(t, 0)
            rows.append([
                str(global_idx),
                ch_label,
                t,
                str(cnt),
            ])
            tag_index_map.append({
                "index": global_idx,
                "tag": t,
                "chapter_num": ch["ch_num"],
            })
            global_idx += 1

    if not rows:
        print("  [Cảnh báo] Không có tag nào có câu hỏi.")
        return []

    table_str = format_table(headers, rows, alignments=["center", "center", "left", "right"])
    print("\n" + table_str)
    print(f"  Tổng cộng: {len(rows)} tags có câu hỏi\n")
    return tag_index_map


# ============================================================
# Lựa chọn tương tác (Chương hoặc Tags)
# ============================================================

def select_tags_interactive(all_questions, subject_folder=None, questions=None):
    """
    Hàm chọn phạm vi kiến thức cho đề tự luyện:
    1. Hiển thị bảng toàn bộ các chương theo đúng thứ tự file tags_01_v2.md kèm cột Số bài.
    2. Cho phép người dùng:
       - Chọn theo chương: nhập số chương (1, 2), range (1-3), kết hợp (1,3), hoặc 'all'
       - Hoặc gõ 'tag' (hoặc 't') để xem bảng chi tiết từng tag và chọn theo STT tag.

    Returns:
        List các tags được chọn.
    """
    if questions is None:
        questions = all_questions

    # 1. Hiển thị bảng các chương theo chuẩn tags_01_v2.md
    summary = display_chapters_table(subject_folder, questions)
    if not summary:
        # Fallback nếu không có cấu trúc chương
        return extract_all_tags(questions)

    max_ch = len(summary)

    print("Cách chọn phạm vi tự luyện:")
    print("  • Chọn theo chương:   1           (chọn toàn bộ Chương 1)")
    print("  • Chọn range chương:  1-2         (chọn từ Chương 1 đến Chương 2)")
    print("  • Chọn nhiều chương:  1,3         (chọn Chương 1 và Chương 3)")
    print("  • Chọn tất cả:        all         (lấy toàn bộ các chương)")
    print("  • Chọn chi tiết tag:  tag (hoặc t)(mở bảng xem và chọn từng tag)")

    while True:
        choice = input("\nNhập lựa chọn của bạn: ").strip()
        if not choice:
            print("  [Lỗi] Vui lòng nhập lựa chọn.")
            continue

        # Chọn tất cả
        if choice.lower() in ("all", "tat ca", "*"):
            all_tags = []
            for ch in summary:
                all_tags.extend(ch["tags"])
            # Giữ lại các tags có trong pool câu hỏi
            available = set(extract_all_tags(questions))
            selected = [t for t in all_tags if t in available]
            print(f"  → Đã chọn tất cả {len(selected)} tags từ toàn bộ các chương.")
            return selected

        # Chuyển sang chế độ chọn chi tiết theo Tag
        if choice.lower() in ("tag", "t", "tags"):
            return _select_by_tags_interactive(subject_folder, questions)

        # Parse lựa chọn theo chương
        try:
            ch_indices = _parse_range_expression(choice, 1, max_ch)
            if not ch_indices:
                print("  [Lỗi] Không có chương nào được chọn.")
                continue

            # Thu thập tags của các chương được chọn
            selected_tags = []
            selected_chapters_info = []
            for ch_num in sorted(ch_indices):
                ch = summary[ch_num - 1]
                selected_chapters_info.append(f"Chương {ch_num} ({ch['question_count']} câu)")
                selected_tags.extend(ch["tags"])

            # Lọc theo tags thực tế có câu hỏi
            available = set(extract_all_tags(questions))
            final_tags = [t for t in selected_tags if t in available]

            print(f"\n  → Đã chọn các chương: {', '.join(selected_chapters_info)}")
            print(f"  → Tổng số tags tương ứng: {len(final_tags)} tags")

            if not final_tags:
                print("  [Cảnh báo] Các chương được chọn hiện chưa có câu hỏi nào. Vui lòng chọn lại.")
                continue

            return final_tags

        except ValueError as e:
            print(f"  [Lỗi] {e}. Vui lòng nhập lại (ví dụ: 1 hoặc 1-2 hoặc 'tag').")


def _select_by_tags_interactive(subject_folder, questions):
    """Chọn chi tiết theo từng tag từ bảng tags."""
    tag_map = display_tags_table(subject_folder, questions)
    if not tag_map:
        return extract_all_tags(questions)

    max_idx = len(tag_map) - 1
    print("Cách chọn tags:")
    print("  • Chọn số đơn:   0,2,5")
    print("  • Chọn range:    0-5   (lấy toàn bộ tags từ 0 đến 5)")
    print("  • Kết hợp:       0-3,7,9-11")
    print("  • Chọn tất cả:   all")

    while True:
        sel = input("\nChọn STT tags: ").strip()
        if not sel:
            print("  [Lỗi] Vui lòng nhập STT tags.")
            continue

        if sel.lower() in ("all", "tat ca", "*"):
            selected = [item["tag"] for item in tag_map]
            print(f"  → Đã chọn tất cả {len(selected)} tags.")
            return selected

        try:
            indices = _parse_range_expression(sel, 0, max_idx)
            idx_to_tag = {item["index"]: item["tag"] for item in tag_map}
            chosen = [idx_to_tag[i] for i in sorted(indices) if i in idx_to_tag]

            if not chosen:
                print("  [Lỗi] Không có tag nào hợp lệ.")
                continue

            print(f"\n  → Đã chọn {len(chosen)} tags:")
            for t in chosen:
                print(f"     • {t}")
            return chosen

        except ValueError as e:
            print(f"  [Lỗi] {e}. Vui lòng nhập lại.")


def _parse_range_expression(expr, min_val, max_val):
    """
    Parse chuỗi dạng '1', '1-3', '1,3,5', '1-2,4' thành set các số nguyên.
    Kiểm tra biên [min_val, max_val].
    """
    selected = set()
    parts = expr.split(",")

    for part in parts:
        part = part.strip()
        if not part:
            continue

        if "-" in part:
            tokens = part.split("-")
            if len(tokens) != 2:
                raise ValueError(f"Format range không hợp lệ: '{part}'")
            start = int(tokens[0].strip())
            end = int(tokens[1].strip())
            if start > end:
                start, end = end, start
            if start < min_val or end > max_val:
                raise ValueError(f"Giá trị '{part}' ngoài phạm vi cho phép ({min_val} đến {max_val})")
            for val in range(start, end + 1):
                selected.add(val)
        else:
            val = int(part)
            if val < min_val or val > max_val:
                raise ValueError(f"Giá trị '{val}' ngoài phạm vi cho phép ({min_val} đến {max_val})")
            selected.add(val)

    return selected


def filter_questions_by_tags(questions, selected_tags):
    """Lọc câu hỏi có ít nhất một tag trong selected_tags."""
    tag_set = set(selected_tags)
    return [
        q for q in questions
        if tag_set.intersection(q.get("section_tags", []))
    ]
