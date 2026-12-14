#!/usr/bin/env python3
"""
thoth.py - Trình khởi chạy Thoth Terminal UI từ thư mục gốc của dự án.

Cách dùng:
    python thoth.py
    python run.py        (alias)
    python -m exam_generator
"""

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from exam_generator.main import main

if __name__ == "__main__":
    main()
