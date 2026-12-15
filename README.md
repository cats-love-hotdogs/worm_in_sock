# ICSC — Intelligent Course Support Center

> **Hệ thống tạo đề thi tự động** cho các môn Toán tại Đại học Bách Khoa.  
> Pipeline khép kín: OCR tài liệu gốc → Phân loại & Đánh mã → Lựa chọn câu hỏi tối ưu độ phủ → Render mã nguồn LaTeX → Biên dịch xuất PDF.

---

## Mục lục

1. [Tổng quan & Kiến trúc hệ thống](#1-tổng-quan--kiến-trúc-hệ-thống)
2. [Cấu trúc thư mục dự án](#2-cấu-trúc-thư-mục-dự-án)
3. [Chi tiết cách chương trình hoạt động (Deep Dive)](#3-chi-tiết-cách-chương-trình-hoạt-động-deep-dive)
   - [Tầng 1: Thu nạp & Tiền xử lý dữ liệu (Upstream Ingestion)](#tầng-1-thu-nạp--tiền-xử-lý-dữ-liệu-upstream-ingestion)
   - [Tầng 2: Động cơ lựa chọn & Sinh đề (Exam Engine)](#tầng-2-động-cơ-lựa-chọn--sinh-đề-exam-engine)
   - [Tầng 3: Dịch mã LaTeX & Biên dịch xuất bản (LaTeX Engine)](#tầng-3-dịch-mã-latex--biên-dịch-xuất-bản-latex-engine)
4. [Hướng dẫn bắt tay vào làm việc ngay (Developer Onboarding)](#4-hướng-dẫn-bắt-tay-vào-làm-việc-ngay-developer-onboarding)
   - [Chuẩn bị môi trường](#bước-1-chuẩn-bị-môi-trường)
   - [Thiết lập biến môi trường](#bước-2-thiết-lập-biến-môi-trường)
   - [Các kịch bản làm việc phổ biến](#bước-3-các-kịch-bản-làm-việc-phổ-biến)
5. [Định dạng dữ liệu JSON chuẩn](#5-định-dạng-dữ-liệu-json-chuẩn)
   - [Quy tắc LaTeX Backslash](#quy-tắc-latex-backslash)
   - [TEXT_BLOCK Format](#text_block)
   - [MATRIX type](#matrix-type)
   - [SYSTEM type (Hệ phương trình & Hàm phân nhánh)](#system-type)
6. [Hệ thống Tags kiến thức](#6-hệ-thống-tags-kiến-thức)
   - [Giải phẫu Tags & Quy tắc phân biệt](#quy-tắc-phân-biệt-disambiguation)
   - [Danh mục Tags Calculus 1 & Algebra](#danh-mục-tags)
7. [Nhật ký và Lịch sử sửa lỗi](#7-nhật-ký-và-lịch-sử-sửa-lỗi)

---

## 1. Tổng quan & Kiến trúc hệ thống

```mermaid
flowchart TD
    subgraph S1["TẦNG 1: THU NẠP DỮ LIỆU (UPSTREAM INGESTION)"]
        A["Tệp đề gốc (PDF / Ảnh)<br/><code>Initializing/OCR/input/</code>"] --> B["Stage 1: Parallel OCR (gemini-3.5-flash-lite, MEDIUM)<br/><code>preprocessor.py</code> + Time API + Chunk 4-5 trang"]
        B --> B2["Stage 2: High-Thinking Tagging (gemini-3.5-flash, HIGH)<br/><code>tagger.py</code> + Whitelist Validation"]
        B2 --> C["JSON Thô có cấu trúc<br/><code>Initializing/OCR/output/*.json</code>"]
        C --> D["Sorter Engine<br/><code>SORTER.py</code> (Map tag c1..c5 & Sinh question_code)"]
        D --> E[("Kho câu hỏi theo chương<br/><code>sorting/sorted/{subject}/chapter_{N}.json</code>")]
    end

    subgraph S2["TẦNG 2: ĐỘNG CƠ TẠO ĐỀ (EXAM ENGINE)"]
        E --> F["Data Loader & Validator<br/><code>data_loader.py</code>"]
        G["Nhật ký đề thi (5 đề gần nhất)<br/><code>logs/exam_history.json</code>"] <--> H["Exam Log Engine<br/><code>exam_log.py</code>"]
        
        UI["Terminal User Interface<br/><code>main.py</code> / <code>run.py</code> / <code>thoth.py</code>"] --> Builders
        
        subgraph Builders["Exam Builders Layer"]
            B_Mid["Midterm Builder<br/><code>midterm_builder.py</code>"]
            B_Fin["Final Builder<br/><code>final_builder.py</code>"]
            B_Pra["Practice Builder<br/><code>practice_builder.py</code>"]
        end
        
        F & H --> QS["Greedy Question Selector<br/><code>question_selector.py</code>"]
        TM["Tag & Chapter Manager<br/><code>tag_manager.py</code>"] -.-> B_Pra
        QS --> Builders

        Builders --> LR["LaTeX Renderer Engine<br/><code>latex_renderer.py</code>"]
        Templates["Thư viện mẫu & Style<br/><code>template_{midterm|final_term|practice}</code>"] --> LR
        
        LR --> LC["LaTeX Compiler Engine<br/><code>latex_compiler.py</code>"]
        LC --> Cleanup["Auto Cleanup Aux Files<br/>(.aux, .fls, .synctex.gz, ...)"]
    end

    subgraph S3["TẦNG 3: XUẤT BẢN KẾT QUẢ (ARTIFACTS)"]
        Cleanup --> OutTeX["Tệp nguồn .tex"]
        Cleanup --> OutPDF["Tệp đề thi hoàn chỉnh .pdf"]
        Cleanup --> OutSty["Gói Macro đính kèm thoth.sty"]
        OutTeX & OutPDF & OutSty --> Dest["Thư mục đầu ra độc lập<br/><code>output/{subject}_{exam_type}_{code}/</code>"]
    end
```

---

## 2. Cấu trúc thư mục dự án

```
ICSC/
├── run.py / thoth.py / thoth.bat    # Entry points chính khởi chạy ứng dụng Terminal UI
├── .gitignore                        # Cấu hình bỏ qua cache, file aux LaTeX, v.v.
├── exam_generator/                   # Package lõi tạo đề thi
│   ├── __init__.py
│   ├── __main__.py                   # Hỗ trợ gọi: python -m exam_generator
│   ├── config.py                     # Cấu hình trung tâm: đường dẫn, môn học, số câu, tổng điểm
│   ├── data_loader.py                # Nạp câu hỏi từ JSON, kiểm định, tính điểm tự động
│   ├── question_selector.py          # Thuật toán Greedy tối đa hóa tag coverage + khử trùng lặp
│   ├── latex_renderer.py             # Parser & Converter chuyển JSON TEXT_BLOCK sang mã nguồn LaTeX
│   ├── latex_compiler.py             # Trình bao gọi pdflatex, retry xóa file rác trên Windows
│   ├── exam_log.py                   # Quản lý lịch sử câu hỏi đã dùng qua 5 đề gần nhất
│   ├── tag_manager.py                # Parser tags_01_v2.md, tính độ rộng Unicode & in bảng TUI
│   ├── midterm_builder.py            # Builder đề giữa kỳ (15 câu trắc nghiệm)
│   ├── final_builder.py              # Builder đề cuối kỳ (10 điểm tự luận)
│   └── practice_builder.py           # Builder đề tự luyện theo tags/chương chọn tương tác
├── Initializing/                     # Pipeline nạp dữ liệu đầu vào
│   ├── initializer.py                # Script điều phối chạy OCR.py -> SORTER.py
│   ├── OCR/
│   │   ├── OCR.py                    # Điều phối pipeline 2 giai đoạn (OCR LOW -> Tagging HIGH)
│   │   ├── preprocessor.py           # Lấy giờ API, tách chunk 4-5 trang, OCR song song & merge
│   │   ├── tagger.py                 # Gắn section_tags (ThinkingLevel.HIGH) & lọc whitelist
│   │   ├── rate_limiter.py           # Giới hạn RPM & backoff 429 cho Google AI Studio Free Tier
│   │   ├── .env                      # Lưu GEMINI_API_KEY (không commit lên git)
│   │   ├── .processed_files.json     # Ghi nhận các file input đã được quét
│   │   ├── input/                    # Thư mục đặt ảnh hoặc PDF đề thi gốc
│   │   ├── staging/                  # Checkpoint JSON đã merge giữa Stage 1 và Stage 2
│   │   └── output/                   # Thư mục lưu JSON chuẩn sau OCR + Tagging
│   └── sorting/
│       ├── SORTER.py                 # Phân bổ câu hỏi vào thư mục môn/chương tương ứng
│       ├── .processed_files.json     # Ghi nhận các file JSON thô đã được sắp xếp
│       └── sorted/                   # Kho câu hỏi chuẩn hóa
│           ├── calculus_1/           # chapter_1.json, chapter_2.json, chapter_3.json
│           ├── calculus_2/
│           ├── calculus_3/
│           └── algebra/              # chapter_1.json -> chapter_5.json
├── resource/
│   ├── tags_01_v2.md                 # Từ điển chuẩn tags kiến thức toán học
│   └── template_v3.md                # Tài liệu quy chuẩn JSON và định dạng TEXT_BLOCK
├── template_midterm/                 # Template đề giữa kỳ + thoth.sty
├── template_final_term/              # Template đề cuối kỳ + thoth.sty
├── template_practice/                # Template đề tự luyện + thoth.sty
├── examples/                         # Dữ liệu ảnh và JSON mẫu tham khảo
├── output/                           # Nơi sinh ra đề thi hoàn chỉnh (.tex, .pdf, thoth.sty)
└── logs/                             # Ghi nhận exam_history.json
```

---

## 3. Chi tiết cách chương trình hoạt động (Deep Dive)

### Tầng 1: Thu nạp & Tiền xử lý dữ liệu (Upstream Ingestion)

#### 1. Động cơ OCR 2 giai đoạn (`Initializing/OCR/OCR.py`)
- **Nhiệm vụ**: Chuyển đổi đề thi dạng hình ảnh (`.png`, `.jpg`, `.jpeg`) hoặc PDF trong thư mục `Initializing/OCR/input/` thành JSON chuẩn xác, giảm ảo tưởng và tối ưu tốc độ trên Google AI Studio Free Tier.
- **Cách thức hoạt động**:
  1. Kiểm tra log `.processed_files.json` để bỏ qua các file đã xử lý trước đó (trừ khi dùng cờ `--reprocess`).
  2. **Giai đoạn 1 (`preprocessor.py` — `gemini-3.5-flash-lite`, `ThinkingLevel.MEDIUM`)**:
     - Gọi Time API (`timeapi.io` / `worldtimeapi.org`) lấy mốc thời gian GMT+7.
     - Tách PDF thành các chunk cân bằng 4–5 trang (mặc định 5 trang) bằng `pypdf` và gom ảnh rời.
     - Chạy song song qua `ThreadPoolExecutor` dưới sự kiểm soát của `FreeTierRateLimiter` (mặc định 5 RPM, tự động backoff khi gặp 429).
     - Chỉ dùng quy chuẩn OCR tại [resource/template_v3.md](file:///d:/Coding/ICSC/resource/template_v3.md) (kèm few-shot không gắn tag), rồi merge theo đúng thứ tự thành 1 JSON checkpoint trong `staging/`.
  3. **Giai đoạn 2 (`tagger.py` — `gemini-3.5-flash`, `ThinkingLevel.HIGH`)**:
     - Đọc JSON đã merge, nạp danh mục chuẩn từ [resource/tags_01_v2.md](file:///d:/Coding/ICSC/resource/tags_01_v2.md), gắn `section_tags` theo từng batch và đối chiếu whitelist để loại bỏ mọi tag ngoài danh mục.
  4. Lưu kết quả hoàn chỉnh vào `Initializing/OCR/output/YYYY-MM-DD-HH-MM.json`.

#### 2. Động cơ Phân loại & Đánh mã (`Initializing/sorting/SORTER.py`)
- **Nhiệm vụ**: Phân loại từng câu hỏi trong JSON thô vào đúng môn học và chương, đồng thời gán mã định danh duy nhất (`question_code`).
- **Cách thức hoạt động**:
  1. Đọc các file JSON trong `Initializing/OCR/output/` chưa có trong `.processed_files.json`.
  2. Xác định môn học từ `metadata.subject` (`Calculus 1`, `Algebra`, v.v.).
  3. Đọc mảng `section_tags` của từng câu hỏi:
     - Các tag có tiền tố `c1_` thuộc Chapter 1.
     - Các tag có tiền tố `c2_` thuộc Chapter 2, tương tự đến `c5_`.
  4. Nếu một câu hỏi có tags thuộc nhiều chương, câu hỏi đó sẽ được sao chép độc lập vào từng file chương tương ứng.
  5. Cấp mã câu hỏi theo cấu trúc: `YYYY-MM-DD-HH-mm-{order}`:
     - `YYYY-MM-DD-HH-mm`: Lấy từ thời điểm nạp file gốc.
     - `{order}`: Số thứ tự 1-based của câu hỏi đó trong chương.
  6. Nạp file đích `sorting/sorted/{subject}/chapter_{N}.json`, nối câu hỏi mới và ghi lại đĩa dạng UTF-8.

---

### Tầng 2: Động cơ lựa chọn & Sinh đề (Exam Engine)

#### 1. Bộ tải & Chuẩn hóa dữ liệu (`exam_generator/data_loader.py`)
- Cung cấp các hàm nạp dữ liệu: `load_chapter()`, `load_chapters()`, `load_all_chapters()`.
- **Cơ chế tính điểm tự động (`get_question_point`)**:
  - Nếu câu hỏi có trường `point` khác `null` trong JSON: Lấy đúng số điểm đó (`int(point)`).
  - Nếu `point` là `null`:
    - Với `FRQ_MP` (câu tự luận nhiều ý): Đếm số lượng tiền tố ý trong khối `part` (ví dụ `a_...`, `b_...`). Nếu có 2 ý $\rightarrow$ tự động tính **2 điểm**.
    - Với `FRQ_SP` (tự luận đơn): Mặc định tính **1 điểm**.
- **Cơ chế lọc câu hỏi theo cấu trúc**:
  - `filter_by_types()` / `filter_exclude_types()`: Phân tách trắc nghiệm (`MCQ_SA`, `MCQ_MA`, `TFQ`) và tự luận (`FRQ_SP`, `FRQ_MP`).
  - `filter_frq_mp_max_parts()`: Giới hạn câu tự luận chỉ lấy tối đa 2 ý (a và b) để vừa vặn định dạng đề thi cuối kỳ.

#### 2. Thuật toán Greedy kết hợp Khử trùng lặp (`exam_generator/question_selector.py`)
Hệ thống sử dụng thuật toán tham lam (Greedy Algorithm) để chọn câu hỏi, đảm bảo đề thi bao quát tối đa các chủ đề kiến thức:

1. **Khử trùng lặp qua Log (`exam_log.py`)**:
   - Tra cứu 5 đề thi gần nhất của cùng môn học từ `logs/exam_history.json`.
   - Phân chia ngân hàng câu hỏi thành:
     - `Fresh pool`: Các câu hỏi chưa từng xuất hiện trong 5 đề gần nhất.
     - `Stale pool`: Các câu hỏi đã từng dùng, xếp theo mức độ ưu tiên từ cũ nhất đến mới nhất.
2. **Greedy Maximize Tag Coverage**:
   - Khởi tạo tập rỗng `covered_tags = set()`.
   - Ở mỗi lượt chọn, duyệt qua các ứng viên còn lại: câu hỏi nào mang lại **nhiều tag mới nhất** (chưa có trong `covered_tags`) sẽ được chọn.
   - Nếu có nhiều câu cùng số tag mới, chọn ngẫu nhiên đồng phân phối.
   - Khi `Fresh pool` cạn hoặc không còn câu vừa vặn với số điểm còn lại, hệ thống mới lấy bổ sung từ `Stale pool` (lấy từ đề cũ nhất).
3. **Ràng buộc điểm số tuyệt đối (Đề cuối kỳ)**:
   - Thuật toán `select_questions_by_points` đảm bảo tổng điểm chọn ra **chính xác bằng 10 điểm**.
   - Ưu tiên câu 1 điểm sao cho số câu 1 điểm luôn $\ge 50\%$ tổng số câu.

#### 3. Quản lý Tags & Bảng tương tác (`exam_generator/tag_manager.py`)
- Phân tích trực tiếp cây thư mục kiến thức từ [resource/tags_01_v2.md](file:///d:/Coding/ICSC/resource/tags_01_v2.md).
- Đo đạc chính xác độ rộng ký tự trên terminal (`unicodedata.east_asian_width`) để căn lề chuẩn tuyệt đối các khung bảng Unicode (box-drawing: `┌─┬─┐`, `│ │`, `└─┴─┘`), không bị xô lệch khi gặp tiếng Việt có dấu.
- Hỗ trợ cú pháp chọn linh hoạt:
  - Chọn đơn: `1`
  - Chọn dải: `1-3`
  - Chọn danh sách: `1,3,5`
  - Chọn kết hợp: `1-2,4`
  - Chọn tất cả: `all`
  - Chuyển chế độ xem tag chi tiết: `tag` hoặc `t`

---

### Tầng 3: Dịch mã LaTeX & Biên dịch xuất bản (LaTeX Engine)

#### 1. Bộ dịch ngữ pháp JSON sang LaTeX (`exam_generator/latex_renderer.py`)
Mọi nội dung đề bài được lưu dưới dạng `TEXT_BLOCK` phẳng với quy ước key `{prefix}_{content_type}_{row}_{col}`. `latex_renderer.py` thực hiện:

- **Phân tách & Sắp xếp**: Regex `_KEY_PATTERN` bóc tách từng phần tử, gom nhóm theo dòng (`row`) và cột (`col`).
- **Xử lý các kiểu dữ liệu**:
  - `line`: Chuỗi văn bản tiếng Việt thông thường.
  - `inline_math`: Bọc trong cặp `$ ... $`.
  - `display_math`: Bọc trong `\[ ... \]` (hoặc `$\displaystyle ...$` nếu nằm trong lựa chọn trắc nghiệm).
  - `inline_matrix`: Chuyển đổi mảng 2D thành `\begin{style} a & b \\ c & d \end{style}`.
  - `display_system`: Chuyển đổi mảng 1D thành môi trường hệ phương trình hoặc hàm phân nhánh `\begin{cases} ... \end{cases}`.
- **Trình bày câu hỏi**:
  - Tự động gắn macro số điểm: 1đ $\rightarrow$ `\OnePointQues{i}`, 2đ $\rightarrow$ `\TwoPointQues{i}`, 3đ $\rightarrow$ `\ThreePointQues{i}`.
  - Tự động đo số phương án trắc nghiệm để gọi macro định dạng cột: $\le 4$ phương án $\rightarrow$ `\haicot{A}{B}{C}{D}`, 5 phương án $\rightarrow$ `\namcot`, 6 phương án $\rightarrow$ `\saucot`.

#### 2. Trình biên dịch & Tự động dọn dẹp (`exam_generator/latex_compiler.py`)
- Tự động dò tìm bộ biên dịch `pdflatex` từ `PATH` hệ thống hoặc các đường dẫn chuẩn của MiKTeX / TeX Live trên Windows.
- Thực thi biên dịch độc lập bên trong thư mục output của đề thi.
- **Cơ chế dọn dẹp an toàn trên Windows**: Sau khi biên dịch, tự động giải phóng file handle và xóa sạch các tệp phụ sinh ra (`.aux`, `.log`, `.synctex.gz`, `.fls`, `.fdb_latexmk`), chỉ giữ lại đúng 3 tệp sản phẩm:
  1. `*.tex`: Mã nguồn hoàn chỉnh.
  2. `*.pdf`: Đề thi PDF in ấn chuẩn.
  3. `thoth.sty`: Gói macro đi kèm giúp file `.tex` có thể biên dịch độc lập ở bất kỳ máy tính nào.

---

## 4. Hướng dẫn bắt tay vào làm việc ngay (Developer Onboarding)

### Bước 1: Chuẩn bị môi trường

1. **Cài đặt Python**: Yêu cầu phiên bản **Python 3.10 trở lên**.
2. **Cài đặt Trình biên dịch LaTeX**:
   - Khuyến nghị cài đặt **MiKTeX** (https://miktex.org/download) hoặc **TeX Live**.
   - Đảm bảo lệnh `pdflatex` đã có trong biến môi trường `PATH`.
3. **Cài đặt thư viện Python**:
   ```bash
   pip install google-genai python-dotenv pypdf requests
   ```

### Bước 2: Thiết lập biến môi trường

Nếu bạn cần chạy tầng OCR thu nạp dữ liệu:
1. Tạo một file `.env` đặt tại đường dẫn: `Initializing/OCR/.env`
2. Thêm API key Gemini của bạn vào:
   ```env
   GEMINI_API_KEY="AIzaSyYourGeminiApiKeyHere..."
   ```

### Bước 3: Các kịch bản làm việc phổ biến

#### Kịch bản A: Chạy chương trình tạo đề thi
Bạn có thể sử dụng bất kỳ cách nào sau đây từ thư mục gốc của dự án:
```bash
# Cách 1: Chạy file run.py
python run.py

# Cách 2: Chạy file thoth.py
python thoth.py

# Cách 3: Chạy qua module
python -m exam_generator

# Cách 4: Trên Windows Command Prompt
thoth.bat
```

##### Giao diện Web (Web UI)
Chạy giao diện web trên trình duyệt tại địa chỉ mặc định `http://127.0.0.1:8000`:
```bash
python thoth_web.py
```
Tùy chọn dòng lệnh:
- `--port <cổng>`: Đổi cổng HTTP (mặc định `8000`).
- `--no-browser`: Không tự động mở trình duyệt khi khởi chạy.

Web UI gồm 4 trang chính:
1. **Tạo đề (`#generate`)**: Chọn môn học, loại đề (`Giữa kỳ`, `Cuối kỳ`, `Tự luyện`), tùy chọn chương/tag và biên dịch file `.tex` / PDF.
2. **Dữ liệu (`#data`)**: Tải lên ảnh/PDF đầu vào, chạy pipeline `OCR → SORTER` theo dõi log trực tiếp, và xem danh sách kết quả OCR JSON.
3. **Kho câu hỏi (`#bank`)**: Duyệt, lọc theo chương/loại/tag/trạng thái sử dụng, tìm kiếm và xem công thức toán học hiển thị bằng KaTeX.
4. **Đề đã tạo (`#outputs`)**: Xem/tải PDF và `.tex`, xoá thư mục đề thi cũ, và kiểm tra lịch sử 5 đề gần nhất kèm liên kết tra cứu câu hỏi.

> **Lưu ý:** Chức năng chạy OCR cần `GEMINI_API_KEY` (trong biến môi trường hoặc `Initializing/OCR/.env`) và kết nối Internet; font **Montagu Slab** và thư viện **KaTeX** được tải từ CDN khi mở trình duyệt.

Giao diện TUI sẽ xuất hiện và hướng dẫn bạn từng bước:
1. Chọn môn học (Calculus 1, Algebra, ...).
2. Chọn loại đề thi (Giữa kỳ, Cuối kỳ, Tự luyện).
3. Nhập mã đề (ví dụ: `101`, `001`).
4. Hệ thống sẽ tự động chọn câu, sinh file `.tex`, gọi `pdflatex` và xuất file PDF tại thư mục `output/{subject}_{exam_type}_{code}/`.

#### Kịch bản B: Bổ sung đề thi mới vào kho dữ liệu (OCR Pipeline)
1. Copy ảnh đề thi (hoặc file PDF) vào thư mục: `Initializing/OCR/input/`
2. Mở terminal tại thư mục gốc và chạy:
   ```bash
   cd Initializing
   python initializer.py
   ```
   *Chương trình sẽ tự động gọi OCR, tạo JSON thô, sau đó SORTER sẽ bóc tách từng câu vào `sorting/sorted/{subject}/chapter_{N}.json`.*

#### Kịch bản C: Chỉnh sửa hoặc thêm câu hỏi thủ công
Nếu bạn muốn sửa nội dung một câu hỏi bị lỗi chính tả hoặc thêm câu hỏi mới:
1. Mở file chương tương ứng trong `Initializing/sorting/sorted/{subject}/chapter_{N}.json`.
2. Định dạng mỗi câu hỏi tuân theo mẫu trong [Mục 5: Định dạng dữ liệu JSON](#5-định-dạng-dữ-liệu-json-chuẩn).
3. Lưu ý quan trọng: Luôn nhân đôi dấu gạch chéo (`\\`) trong các công thức toán LaTeX.

#### Kịch bản D: Tùy biến cấu hình đề thi
Mở file [exam_generator/config.py](file:///d:/Coding/ICSC/exam_generator/config.py) để thay đổi:
- `MIDTERM_PART1_COUNT`, `MIDTERM_PART2_COUNT`: Số câu trắc nghiệm giữa kỳ.
- `FINAL_TOTAL_POINTS`: Tổng điểm đề cuối kỳ.
- `MIDTERM_CHAPTERS`: Phạm vi các chương ôn tập giữa kỳ của từng môn.

---

## 5. Định dạng dữ liệu JSON chuẩn

### Quy tắc LaTeX Backslash

> [!CRITICAL]
> Mọi ký tự `\` trong công thức toán LaTeX **BẮT BUỘC PHẢI VIẾT THÀNH HAI DẤU** `\\` trong file JSON.
> - `\sin x` $\rightarrow$ `"\\sin x"`
> - `\frac{a}{b}` $\rightarrow$ `"\\frac{a}{b}"`
> - `\begin{cases}` $\rightarrow$ `"\\begin{cases}"`
> - Xuống dòng LaTeX `\\` $\rightarrow$ trong JSON phải là `"\\\\"`

### Cấu trúc JSON

```json
{
  "metadata": {
    "title": "Đề thi Giữa kỳ Học kỳ 2024.1",
    "date": "2026-10-24-16-26",
    "subject": "Calculus 1"
  },
  "body": [
    {
      "question_code": "2026-10-24-16-26-1",
      "question_type": "FRQ_MP",
      "section_tags": ["c1_continuous_functions", "c1_derivatives_differentials"],
      "point": "2",
      "main": {
        "line_01_01": "Cho hàm số",
        "inline_math_01_01": "f(x)"
      },
      "part": {
        "a_line_01_01": "Xét tính liên tục của hàm số.",
        "b_line_01_01": "Tính đạo hàm tại",
        "b_inline_math_01_01": "x = 0."
      },
      "end": null,
      "solution": null
    }
  ]
}
```

### TEXT_BLOCK

Mọi trường văn bản chứa công thức được chia nhỏ thành các key theo quy ước:
`{prefix}_{type}_{line}_{seq}`
- `prefix`: Tiền tố ý nhỏ (`a`, `b`, `c`, ...) hoặc để trống cho phần thân chính.
- `type`:
  - `line`: Văn bản thường.
  - `inline_math`: Công thức toán cùng dòng.
  - `display_math`: Công thức toán tách dòng riêng.
  - `inline_matrix`: Ma trận.
  - `display_system`: Hệ phương trình, hàm phân nhánh.
- `line`: Thứ tự dòng (2 chữ số: `01`, `02`, ...). Tăng lên sau một khối display math hoặc ngắt dòng.
- `seq`: Thứ tự đoạn trong cùng một dòng (`01`, `02`, ...).

### MATRIX type

```json
"display_matrix_02_01": {
  "style": "pmatrix",
  "rows": [
    ["1", "2", "3"],
    ["4", "5", "6"]
  ]
}
```
*Các style hỗ trợ: `pmatrix` (ngoặc tròn), `bmatrix` (ngoặc vuông), `vmatrix` (định thức), `array` (ma trận mở rộng có `col_spec`).*

### SYSTEM type

```json
"display_system_01_01": {
  "style": "cases",
  "eqs": [
    "x^2 + 1, & \\text{khi } x > 0",
    "0, & \\text{khi } x \\le 0"
  ]
}
```
*Các style hỗ trợ: `cases` (ngoặc nhọn trái), `rcases` (ngoặc nhọn phải), `aligned` (căn lề bằng `&`), `array`.*

---

## 6. Hệ thống Tags kiến thức

Mỗi câu hỏi được gắn 1 hoặc nhiều tag để bộ chọn lọc tối ưu hóa phạm vi kiểm tra. Chi tiết danh mục:

### Quy tắc phân biệt (Disambiguation)

- **Giới hạn**: Dãy số (`c1_sequences`) $\neq$ Hàm 1 biến (`c1_function_limits`) $\neq$ Nhiều biến (`c3_multivariable_limits`).
- **Taylor/Maclaurin**: Hàm 1 biến (`c1_taylor_maclaurin`) $\neq$ Nhiều biến (`c3_higher_order_derivatives`).
- **Cực trị**: Hàm 1 biến (`c1_single_variable_extrema`) $\neq$ Nhiều biến tự do (`c3_unconstrained_extrema`) $\neq$ Miền đóng (`c3_global_extrema`).
- **Chéo hóa**: Tiêu chuẩn (`c4_matrix_diagonalization`) $\neq$ Trực giao ma trận đối xứng (`c5_orthogonal_diagonalization`).
- **Dạng toàn phương**: Lagrange (`c5_lagrange_reduction`) $\neq$ Jacobi (`c5_jacobi_reduction`) $\neq$ Biến đổi trực giao (`c5_orthogonal_reduction_quadratic_form`).

### Danh mục Tags

#### Calculus 1
- **Chapter 1: Phép tính vi phân hàm 1 biến**: `c1_function_concepts`, `c1_elementary_functions`, `c1_sequences`, `c1_function_limits`, `c1_infinitesimals_infinities`, `c1_continuous_functions`, `c1_derivatives_differentials`, `c1_taylor_maclaurin`, `c1_lhospital_rule`, `c1_monotonic_functions`, `c1_single_variable_extrema`, `c1_curve_sketching`.
- **Chapter 2: Phép tính tích phân hàm 1 biến**: `c2_indefinite_integrals`, `c2_definite_integrals`, `c2_improper_infinite_intervals`, `c2_improper_unbounded_functions`, `c2_improper_absolute_conditional`, `c2_improper_convergence_tests`, `c2_app_plane_area`, `c2_app_arc_length`, `c2_app_solid_volume`, `c2_app_surface_of_revolution`.
- **Chapter 3: Hàm nhiều biến (phục vụ phân loại)**: `c3_multivariable_limits`, `c3_partial_derivatives`, `c3_total_differentials`, `c3_chain_rule`, `c3_higher_order_derivatives`, `c3_implicit_functions`, `c3_unconstrained_extrema`, `c3_global_extrema`.

#### Algebra
- **Chapter 1: Tập hợp, Ánh xạ, Cấu trúc đại số, Số phức**: `c1_logic`, `c1_set_theory`, `c1_mappings`, `c1_injective_surjective_bijective`, `c1_groups`, `c1_rings`, `c1_fields`, `c1_complex_numbers_algebraic`, `c1_complex_numbers_trigonometric`.
- **Chapter 2: Ma trận, Định thức, Hệ phương trình tuyến tính**: `c2_matrix_operations`, `c2_determinants`, `c2_matrix_rank`, `c2_cramer_rule`, `c2_kronecker_capelli`, `c2_gaussian_elimination`.
- **Chapter 3: Không gian vector**: `c3_vector_spaces`, `c3_subspaces`, `c3_linear_combinations_span`, `c3_linear_independence`, `c3_basis_dimension_coordinates`, `c3_rank_of_vector_set`, `c3_change_of_basis`.
- **Chapter 4: Ánh xạ tuyến tính**: `c4_linear_mappings`, `c4_kernel_and_image`, `c4_rank_nullity_theorem`, `c4_matrix_representation`, `c4_matrix_under_change_of_basis`, `c4_eigenvalues_eigenvectors_matrix`, `c4_eigenvalues_eigenvectors_operator`, `c4_matrix_diagonalization`, `c4_minimal_polynomial`, `c4_eigenvalue_properties`, `c4_diagonalization_applications`.
- **Chapter 5: Dạng toàn phương & Không gian Euclid**: `c5_quadratic_forms`, `c5_quadratic_form_definiteness`, `c5_bilinear_forms`, `c5_lagrange_reduction`, `c5_jacobi_reduction`, `c5_canonical_form_inertia`, `c5_inner_product_spaces`, `c5_gram_schmidt_process`, `c5_orthogonal_projection`, `c5_orthogonal_diagonalization`, `c5_orthogonal_reduction_quadratic_form`, `c5_conic_sections`, `c5_quadric_surfaces`, `c5_constrained_extrema`.

---

## 7. Nhật ký và Lịch sử sửa lỗi

### Phiên xử lý hệ thống ngày 24/10/2026:
- **Hiện tượng**: Đề thi `calculus_1_final_004` bị lỗi render rỗng môi trường enumerate, thiếu file PDF và phát sinh nhiều file rác `.aux`, `.log`, `.synctex.gz`. Tổng điểm đề thi bị tính sai do các câu 2 ý bị đè thành 1 điểm.
- **Xử lý triệt để**:
  1. Hỗ trợ toàn diện `display_system` trong `latex_renderer.py`.
  2. Đồng bộ hóa logic tính điểm giữa `data_loader.py`, `question_selector.py` và `latex_renderer.py`. Câu nhiều ý tự động mang 2 điểm (`\TwoPointQues`), đảm bảo tổng điểm đề cuối kỳ luôn chính xác bằng 10.
  3. Bổ sung cơ chế dọn dẹp cưỡng bức file phụ sinh ra trong `latex_compiler.py` kèm retry tránh lock file trên Windows.
- **Kết quả kiểm thử**: 170/170 câu hỏi trong cơ sở dữ liệu đều render chuẩn, biên dịch PDF thành công trên cả 3 loại đề (Giữa kỳ, Cuối kỳ, Tự luyện).
