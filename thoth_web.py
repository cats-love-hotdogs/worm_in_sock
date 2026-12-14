#!/usr/bin/env python3
"""
thoth_web.py - Trình khởi chạy giao diện web cho ICSC Exam Generator.

Cách dùng:
    python thoth_web.py
    python thoth_web.py --port 8000 --no-browser
"""

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from webui.server import main

if __name__ == "__main__":
    main()
