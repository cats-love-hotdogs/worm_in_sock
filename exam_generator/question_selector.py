"""
question_selector.py - Thuật toán chọn câu hỏi cho đề thi.

Sử dụng thuật toán greedy để tối đa hóa độ phủ tags (kiến thức),
kết hợp với log dedup để tránh trùng lặp với 5 đề gần nhất.
"""

import random
from . import exam_log


def _get_question_tags(question):
    """Lấy set tags của một câu hỏi."""
    return set(question.get("section_tags", []))


def _get_point(question):
    """Lấy điểm của câu hỏi thông qua data_loader.get_question_point."""
    from . import data_loader
    return data_loader.get_question_point(question)


def select_questions_greedy(questions, count, subject_folder,
                            used_codes=None):
    """
    Chọn câu hỏi bằng thuật toán greedy maximize tag coverage.

    Thuật toán:
    1. Chia pool thành fresh (chưa dùng) và stale (đã dùng, sắp xếp
       theo đề cũ nhất → mới nhất).
    2. Greedy: ở mỗi bước, chọn câu có nhiều tags MỚI nhất
       (tags chưa được cover bởi các câu đã chọn).
    3. Nếu hết fresh mà chưa đủ count → fallback sang stale
       (ưu tiên lấy từ đề cũ nhất).

    Args:
        questions: List câu hỏi pool.
        count: Số câu cần chọn.
        subject_folder: Tên folder môn (dùng để tra log).
        used_codes: Dict {code: recency} từ exam_log. Nếu None sẽ tự tra.

    Returns:
        List câu hỏi đã chọn (ordered).
    """
    if not questions:
        return []

    if count >= len(questions):
        # Không đủ câu, trả về toàn bộ
        print(f"  [Cảnh báo] Chỉ có {len(questions)} câu, yêu cầu {count}. "
              f"Sẽ lấy toàn bộ.")
        return questions[:]

    # Lấy danh sách câu đã dùng
    if used_codes is None:
        used_codes = exam_log.get_used_question_codes(subject_folder)

    # Chia thành fresh và stale
    fresh = []
    stale = []
    for q in questions:
        code = q.get("question_code", "")
        if code in used_codes:
            stale.append((q, used_codes[code]))  # (question, recency)
        else:
            fresh.append(q)

    # Sắp xếp stale theo recency giảm dần (đề cũ nhất trước = recency lớn nhất)
    stale.sort(key=lambda x: -x[1])

    # Greedy selection
    selected = []
    covered_tags = set()

    def _greedy_pick(pool):
        """Chọn câu tốt nhất từ pool, trả về index hoặc -1."""
        best_idx = -1
        best_score = -1
        best_extras = set()

        for i, q in enumerate(pool):
            q_tags = _get_question_tags(q)
            new_tags = q_tags - covered_tags
            score = len(new_tags)
            if score > best_score:
                best_score = score
                best_idx = i
                best_extras = new_tags
            elif score == best_score and score > 0:
                # Tie-breaking: random
                if random.random() < 0.5:
                    best_idx = i
                    best_extras = new_tags

        return best_idx, best_extras

    # Phase 1: Chọn từ fresh pool
    remaining_fresh = fresh[:]
    while len(selected) < count and remaining_fresh:
        idx, new_tags = _greedy_pick(remaining_fresh)
        if idx < 0:
            break
        chosen = remaining_fresh.pop(idx)
        selected.append(chosen)
        covered_tags.update(new_tags)

    # Phase 2: Fallback sang stale (từ đề cũ nhất)
    if len(selected) < count and stale:
        print(f"  [Thông báo] Không đủ câu mới, sử dụng {count - len(selected)} "
              f"câu từ các đề cũ.")
        remaining_stale = [q for q, _ in stale]
        while len(selected) < count and remaining_stale:
            idx, new_tags = _greedy_pick(remaining_stale)
            if idx < 0:
                # Không còn câu nào có tag mới, chọn random
                idx = 0
                new_tags = set()
            chosen = remaining_stale.pop(idx)
            selected.append(chosen)
            covered_tags.update(new_tags)

    if len(selected) < count:
        print(f"  [Cảnh báo] Chỉ chọn được {len(selected)}/{count} câu.")

    return selected


def select_questions_by_points(questions, total_points, subject_folder,
                               used_codes=None):
    """
    Chọn câu hỏi sao cho tổng điểm đúng bằng total_points.

    Sử dụng greedy với constraint tổng điểm.
    Thuật toán:
    1. Greedy tag coverage, nhưng chỉ chọn câu có point ≤ remaining.
    2. Tiếp tục cho đến khi remaining = 0.
    3. Fallback sang stale nếu cần.

    Args:
        questions: List câu hỏi pool.
        total_points: Tổng điểm cần đạt.
        subject_folder: Tên folder môn.
        used_codes: Dict used codes (optional).

    Returns:
        List câu hỏi đã chọn.
    """
    if not questions:
        return []

    if used_codes is None:
        used_codes = exam_log.get_used_question_codes(subject_folder)

    # Chia fresh / stale
    fresh = []
    stale = []
    for q in questions:
        code = q.get("question_code", "")
        if code in used_codes:
            stale.append((q, used_codes[code]))
        else:
            fresh.append(q)

    stale.sort(key=lambda x: -x[1])  # Đề cũ nhất trước

    selected = []
    covered_tags = set()
    remaining_points = total_points

    def _greedy_pick_constrained(pool, max_point):
        """Chọn câu tốt nhất có point ≤ max_point."""
        best_idx = -1
        best_score = -1

        for i, q in enumerate(pool):
            qp = _get_point(q)
            if qp > max_point:
                continue
            q_tags = _get_question_tags(q)
            new_tags = q_tags - covered_tags
            score = len(new_tags)
            if score > best_score:
                best_score = score
                best_idx = i
            elif score == best_score and score >= 0:
                if random.random() < 0.5:
                    best_idx = i

        return best_idx

    # Phase 1: Fresh pool
    remaining_fresh = fresh[:]
    while remaining_points > 0 and remaining_fresh:
        idx = _greedy_pick_constrained(remaining_fresh, remaining_points)
        if idx < 0:
            break
        chosen = remaining_fresh.pop(idx)
        selected.append(chosen)
        covered_tags.update(_get_question_tags(chosen))
        remaining_points -= _get_point(chosen)

    # Phase 2: Stale fallback
    if remaining_points > 0 and stale:
        print(f"  [Thông báo] Không đủ câu mới, sử dụng câu từ đề cũ "
              f"(còn thiếu {remaining_points} điểm).")
        remaining_stale = [q for q, _ in stale]
        while remaining_points > 0 and remaining_stale:
            idx = _greedy_pick_constrained(remaining_stale, remaining_points)
            if idx < 0:
                break
            chosen = remaining_stale.pop(idx)
            selected.append(chosen)
            covered_tags.update(_get_question_tags(chosen))
            remaining_points -= _get_point(chosen)

    if remaining_points > 0:
        print(f"  [Cảnh báo] Không đủ câu! Thiếu {remaining_points} điểm "
              f"(đã chọn {sum(_get_point(q) for q in selected)}/{total_points}).")
    elif remaining_points < 0:
        print(f"  [Cảnh báo] Tổng điểm vượt quá {total_points}!")

    return selected
