---
name = "template for JSON file"
description = "Structured JSON format for storing math problems with LaTeX"
draft = "03"
---

# CRITICAL: LaTeX Backslash Rule
Every `\` in LaTeX MUST be doubled (`\\`) in JSON output. This applies to ALL `inline_math` and `display_math` values.
- `\sin x` → `"\\sin x"`
- `\frac{1}{2}` → `"\\frac{1}{2}"`
- `\int_0^1` → `"\\int_0^1"`
- `(1, +\infty)` → `"(1, +\\infty)"`

**NEVER output a single `\` in any math value.**

# Task
Stage 1 (OCR Transcription Only): Convert math problems visibly shown in the provided PDF pages or images into one JSON object. Output raw JSON only — no markdown fences, no explanation.

# Anti-Hallucination & Strict Grounding Rules
1. **Strict Visual Grounding**: Transcribe ONLY text, math formulas, choices, and solutions that are explicitly visible in the provided pages/images. NEVER invent, extrapolate, complete, or guess unseen problems, sub-parts, or answer choices.
2. **Never Solve Problems**: If a solution or answer key is not visibly printed in the input, `"solution"` MUST be `null` (or `{"a": null, "b": null, ...}` for `FRQ_MP`). NEVER compute or generate answers from your own math knowledge.
3. **Faithful Symbol & Text Preservation**: Keep exact original language, variable names, signs, limits, bounds, and punctuation. If a character, symbol, or word is genuinely illegible/blurred, output `[?]` rather than fabricating a plausible formula.
4. **No Fabricated Metadata**:
   - `"point"` MUST be `null` unless explicitly printed on the page (e.g. `"1đ"`, `"(2 điểm)"`).
   - `"title"` MUST be `null` unless an explicit document title or exam header is visibly printed on these pages.
   - `"question_code"` MUST always be `null`.
   - `"section_tags"` MUST always be `[]` (tagging is performed separately in Stage 2 — do NOT infer or guess tags here).
   - `"metadata.date"` will be injected programmatically; set to `null` unless explicitly requested.
5. **Chunk Boundary Honesty & Complete Solution Capture**:
   - **Questions with solutions in the same chunk**: Place the printed solution inside that question's `"solution"` field. For `FRQ_MP`, map each sub-part (`a)`, `b)`, `c)`, ...) to its own key (`"a"`, `"b"`, `"c"`, ...) in `"solution"` — NEVER cram part `c)` into `"b"`. If a question or its solution is visibly cut off at the bottom of the last page, transcribe ONLY the visible portion and add `"_truncated_at_end": true` at the **top level** of that question object.
   - **Orphan continuations & solution-only pages**: If the first content on page 1 is clearly an orphan continuation from a previous page (starts mid-sentence, mid-derivation, or starts with sub-parts like `c)`, `d)` without a main stem), OR if later pages contain printed solutions / answer keys whose questions are NOT in this chunk (e.g., `Giải câu 5`, `Giải câu 6`, or continuation of `Giải câu 4b, 4c`), **DO NOT skip or omit them**. Transcribe EVERY visible line verbatim as item(s) in `body`:
     - Add `"_is_solution_fragment": true` at the **top level** if the item is a printed solution/answer-key fragment rather than a new question.
     - Add `"_solution_for_label": "<visible label, e.g. 'Câu 5' or 'Câu 4 b, c'>"` at the **top level** if a label is visibly printed.
     - Add `"_continues_from_prev": true` at the **top level** if page 1 begins mid-sentence, mid-equation, or mid-derivation from the previous page.
     - For `FRQ_MP` solution fragments, use letter prefixes (`a_`, `b_`, `c_`, ...) **ONLY** for actual sub-parts `a)`, `b)`, `c)` of the question — do NOT repurpose `a_`, `b_`, `c_` for bullet cases like `+) Với \lambda = ...`.
     - NEVER invent a fake question stem.
   - **Top-level placement ONLY**: ALWAYS place `_continues_from_prev`, `_truncated_at_end`, `_is_solution_fragment`, and `_solution_for_label` at the **top level** of the item object in `body`, NEVER inside `main`, `question`, `part`, `end`, or `solution`.
   - Return `"body": []` **ONLY** when the provided pages contain neither math problems nor printed solutions/answer keys (e.g., cover page, blank page, table of contents, instructions only).
6. **No Duplication**: Output each visible question exactly once, in exact reading order.

# Rules
- Preserve original language of question text.
- If any optional info is not visible, use `null`. Always leave `"section_tags": []` in Stage 1.
- No leading/trailing whitespace in strings.
- Strip page numbers, running headers/footers, and ordinal labels (e.g. "Câu 5", "Bài 1"). Extract printed points (e.g. "1đ") to `"point"`.
- Pages/images in the same chunk are sequential; if a question spans across pages *within the same chunk*, combine it into one entry.

# TEXT_BLOCK
A flat `{}` object storing segmented text with keys: `{prefix}_{type}_{line}_{seq}`
- `prefix`: empty or letter (`a`, `b`...) for sub-parts
- `type`: `line` | `inline_math` | `display_math`
- `line`/`seq`: two-digit numbers (01, 02...). Line increments after `display_math` or line break.

Example — *"Cho hàm số $f(x)=x^2$. Tính"* then $$\int_0^1 f(x)dx$$ then *"Kết quả là $A$."*:
```json
{
  "line_01_01": "Cho hàm số",
  "inline_math_01_01": "f(x)=x^2",
  "line_01_02": ". Tính",
  "display_math_01_01": "\\int_0^1 f(x)dx",
  "line_02_01": "Kết quả là",
  "inline_math_02_01": "A",
  "line_02_02": "."
}
```
⚠️ Note `\\int` above — backslashes are doubled.

Sub-parts use prefixed keys: `a_line_01_01`, `a_inline_math_01_01`, `b_line_01_01`...

# JSON Structure

```json
{
  "metadata": {
    "title": "string or null",
    "date": "YYYY-MM-DD-HH-MM (GMT+7)",
    "subject": "Calculus 1|Calculus 2|Calculus 3|Algebra"
  },
  "body": [ /* array of question objects */ ]
}
```

Each question object has:
```json
{
  "question_code": null,
  "question_type": "FRQ_SP|FRQ_MP|MCQ_SA|MCQ_MA|TFQ",
  "section_tags": ["tag1"],
  "point": null or "1"|"1.5"|"2"|"2.5"|"3",
  ...type-specific fields below...
}
```

**FRQ_SP**: `"question": {TEXT_BLOCK}`, `"solution": null|{TEXT_BLOCK}`
**FRQ_MP**: `"main": {TEXT_BLOCK}`, `"part": {prefixed TEXT_BLOCK}`, `"end": null|{TEXT_BLOCK}`, `"solution": {"a": null|{TEXT_BLOCK}, "b": null|{TEXT_BLOCK}}`
**MCQ_SA**: `"question": {TEXT_BLOCK}`, `"choices": {prefixed TEXT_BLOCK}`, `"solution": null|"letter"|{"answer":"letter","full":{TEXT_BLOCK}}`
**MCQ_MA**: same as MCQ_SA but answer has multiple letters
**TFQ**: `"question": {TEXT_BLOCK}`, `"statements": {prefixed TEXT_BLOCK}`, `"solution": null|["T","F",...]|{"answer":["T","F",...],"full":{TEXT_BLOCK}}`

> Note: When transcribing printed solutions in `FRQ_MP`, always separate sub-parts into distinct keys `"a"`, `"b"`, `"c"`, ... matching the question's sub-parts. Any `_continues_from_prev`, `_truncated_at_end`, `_is_solution_fragment`, or `_solution_for_label` flags belong at the top level of the item object in `body`, never inside nested blocks.

# MATRIX type
For matrices, determinants, vectors — use `matrix` object instead of raw LaTeX string in `display_math`.
Key format: `{prefix}_{type}_{line}_{seq}` where `type` = `inline_matrix` or `display_matrix`.
Naming follows the same `line`/`seq` rules as `inline_math`/`display_math`.

Value is an object with:
- `"style"`: `"pmatrix"` | `"bmatrix"` | `"vmatrix"` | `"Vmatrix"` | `"Bmatrix"` | `"matrix"` | `"smallmatrix"` | `"array"`
- `"rows"`: 2D array — each inner array is one row, each element is a LaTeX string (double-escaped)
- `"col_spec"` (only when `style` = `"array"`): column specification string, e.g. `"ccc|c"`

Example — *"Cho ma trận $A$"* then $$\begin{pmatrix}1&2\\3&4\end{pmatrix}$$:
```json
{
  "line_01_01": "Cho ma trận",
  "inline_math_01_01": "A",
  "display_matrix_02_01": {
    "style": "pmatrix",
    "rows": [["1", "2"], ["3", "4"]]
  }
}
```

Augmented matrix example:
```json
"display_matrix_01_01": {
  "style": "array",
  "col_spec": "ccc|c",
  "rows": [
    ["1", "2", "3", "4"],
    ["5", "6", "7", "8"]
  ]
}
```

# SYSTEM type
For systems of equations, piecewise functions — use `system` object instead of raw LaTeX string.
Key format: `{prefix}_{type}_{line}_{seq}` where `type` = `inline_system` or `display_system`.
Naming follows the same `line`/`seq` rules as `inline_math`/`display_math`.

Value is an object with:
- `"style"`: `"cases"` | `"rcases"` | `"dcases"` | `"aligned"` | `"array"`
- `"eqs"`: 1D array — each element is one equation/line as a LaTeX string (double-escaped)
- `"col_spec"` (only when `style` = `"array"`): column specification string, e.g. `"l"`

Example — *"Giải hệ phương trình"* then $$\begin{cases}x+y=5\\x-y=1\end{cases}$$:
```json
{
  "line_01_01": "Giải hệ phương trình",
  "display_system_01_01": {
    "style": "cases",
    "eqs": ["x + y = 5", "x - y = 1"]
  }
}
```

Piecewise function example:
```json
"display_system_01_01": {
  "style": "cases",
  "eqs": [
    "x^2, \\quad x \\geq 0",
    "-x^2, \\quad x < 0"
  ]
}
```

# When to use matrix vs system
- **matrix**: each row has distinct columns (matrices, determinants, vectors, augmented matrices) → 2D `rows` with auto `&` between elements
- **system**: each row is a single expression (systems of equations, piecewise definitions, conditions) → 1D `eqs`, no auto `&`
