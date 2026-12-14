"""
latex_compiler.py - Compile file LaTeX thành PDF.

Tự động tìm pdflatex trên hệ thống (PATH hoặc các vị trí phổ biến)
và thực hiện compile, trả lại file PDF trong cùng thư mục.
"""

import os
import subprocess
import shutil


# Các vị trí phổ biến của pdflatex trên Windows
_COMMON_PATHS = [
    os.path.join(os.environ.get("PROGRAMFILES", ""), "MiKTeX", "miktex", "bin", "x64", "pdflatex.exe"),
    os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "MiKTeX", "miktex", "bin", "x64", "pdflatex.exe"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "MiKTeX", "miktex", "bin", "x64", "pdflatex.exe"),
    # TeX Live paths
    os.path.join("C:/", "texlive", "2024", "bin", "windows", "pdflatex.exe"),
    os.path.join("C:/", "texlive", "2025", "bin", "windows", "pdflatex.exe"),
    os.path.join("C:/", "texlive", "2026", "bin", "windows", "pdflatex.exe"),
]


def find_pdflatex():
    """
    Tìm đường dẫn tới pdflatex.

    Tìm theo thứ tự:
    1. Trong PATH (shutil.which)
    2. Các vị trí cài đặt phổ biến trên Windows

    Returns:
        Đường dẫn tuyệt đối tới pdflatex, hoặc None nếu không tìm thấy.
    """
    # Thử tìm trong PATH
    path = shutil.which("pdflatex")
    if path:
        return path

    # Thử các vị trí phổ biến
    for p in _COMMON_PATHS:
        if os.path.isfile(p):
            return p

    return None


def compile_latex(tex_path, runs=2):
    """
    Compile file .tex thành PDF bằng pdflatex.

    Chạy pdflatex nhiều lần (mặc định 2) để đảm bảo các tham chiếu
    (page numbers, cross-references) được resolve đúng.

    Args:
        tex_path: Đường dẫn tuyệt đối tới file .tex
        runs: Số lần chạy pdflatex (2 cho lastpage/pageref)

    Returns:
        Đường dẫn tới file PDF nếu thành công, None nếu thất bại.
    """
    pdflatex = find_pdflatex()
    if not pdflatex:
        print("  [Lỗi] Không tìm thấy pdflatex!")
        print("  Vui lòng cài đặt MiKTeX hoặc TeX Live và thêm vào PATH.")
        return None

    tex_dir = os.path.dirname(tex_path)
    tex_file = os.path.basename(tex_path)
    pdf_file = tex_file.replace(".tex", ".pdf")
    pdf_path = os.path.join(tex_dir, pdf_file)

    print(f"  Đang compile LaTeX ({runs} lần)...")
    print(f"  pdflatex: {pdflatex}")

    for i in range(1, runs + 1):
        print(f"    Lần {i}/{runs}...", end=" ", flush=True)

        try:
            result = subprocess.run(
                [
                    pdflatex,
                    "-interaction=nonstopmode",  # Không dừng khi gặp lỗi
                    "-halt-on-error",            # Dừng khi lỗi nghiêm trọng
                    tex_file,
                ],
                cwd=tex_dir,
                capture_output=True,
                timeout=120,  # Timeout 2 phút
            )
            # Decode output, bỏ qua lỗi encoding (pdflatex output có thể chứa non-UTF8)
            result.stdout = result.stdout.decode("utf-8", errors="replace") if isinstance(result.stdout, bytes) else result.stdout

            if result.returncode == 0:
                print("OK")
            else:
                print("Lỗi!")
                # Trích xuất dòng lỗi từ output
                _print_latex_errors(result.stdout)
                if i == runs:
                    # Lần cuối vẫn lỗi - dọn dẹp các file rác, giữ lại file .log để tra cứu
                    _cleanup_aux_files(tex_dir, tex_file, keep_log=True)
                    if os.path.isfile(pdf_path):
                        try:
                            os.remove(pdf_path)
                        except OSError:
                            pass
                    return None

        except subprocess.TimeoutExpired:
            print("Timeout!")
            _cleanup_aux_files(tex_dir, tex_file, keep_log=True)
            return None
        except FileNotFoundError:
            print(f"Không tìm thấy pdflatex tại: {pdflatex}")
            return None

    # Kiểm tra file PDF đã tạo
    if os.path.isfile(pdf_path):
        print(f"  ✓ PDF đã tạo: {pdf_path}")
        # Dọn dẹp tất cả file phụ bao gồm .log khi thành công
        _cleanup_aux_files(tex_dir, tex_file, keep_log=False)
        return pdf_path
    else:
        print(f"  [Lỗi] Không tìm thấy file PDF: {pdf_path}")
        _cleanup_aux_files(tex_dir, tex_file, keep_log=True)
        return None


def _print_latex_errors(log_output):
    """Trích xuất và in các dòng lỗi từ pdflatex output."""
    error_lines = []
    for line in log_output.split("\n"):
        line = line.strip()
        if line.startswith("!") or "Error" in line or "Fatal" in line:
            error_lines.append(line)

    if error_lines:
        print("  Lỗi LaTeX:")
        for line in error_lines[:10]:  # Giới hạn 10 dòng lỗi
            print(f"    {line}")
    else:
        print("  (Không trích xuất được chi tiết lỗi. Xem file .log để debug.)")


def _cleanup_aux_files(tex_dir, tex_file, keep_log=False):
    """Xóa các file phụ sinh ra trong quá trình compile."""
    import time
    time.sleep(0.3)  # Đợi giải phóng file handle trên Windows
    base = tex_file.replace(".tex", "")
    aux_extensions = [".aux", ".out", ".toc", ".fls", ".fdb_latexmk", ".synctex.gz"]
    if not keep_log:
        aux_extensions.append(".log")

    for ext in aux_extensions:
        aux_path = os.path.join(tex_dir, base + ext)
        for _ in range(3):
            if os.path.isfile(aux_path):
                try:
                    os.remove(aux_path)
                    break
                except OSError:
                    time.sleep(0.2)
