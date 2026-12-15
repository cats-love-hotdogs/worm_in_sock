"""
data_service.py - Quản lý tệp đầu vào OCR, kết quả OCR và tiến trình pipeline.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from exam_generator import config

ROOT = Path(__file__).resolve().parent.parent
INIT_DIR = ROOT / "Initializing"
OCR_INPUT_DIR = INIT_DIR / "OCR" / "input"
OCR_OUTPUT_DIR = INIT_DIR / "OCR" / "output"
OCR_PROCESSED_LOG = INIT_DIR / "OCR" / ".processed_files.json"
SORT_PROCESSED_LOG = INIT_DIR / "sorting" / ".processed_files.json"
INITIALIZER = INIT_DIR / "initializer.py"
OCR_SCRIPT = INIT_DIR / "OCR" / "OCR.py"

DEFAULT_OCR_MODEL = "gemini-3.5-flash-lite"
DEFAULT_TAG_MODEL = "gemini-3.5-flash"
FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
    "gemini-3.1-pro-preview",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
]
_EXCLUDED_MODEL_MARKERS = (
    "-tts",
    "-image",
    "nano-banana",
    "transcribe",
    "robotics",
    "computer-use",
    "customtools",
    "omni",
)
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")

_MODELS_CACHE_LOCK = threading.Lock()
_MODELS_CACHE_DATA: list[str] | None = None
_MODELS_CACHE_TS = 0.0
_MODELS_CACHE_TTL = 300.0

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
SUPPORTED_PDF_EXTS = {".pdf"}
SUPPORTED_EXTS = SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_INVALID_NAME_CHARS_RE = re.compile(r'[\\/:*?"<>|]')
_VALID_MODES = {"full", "ocr", "sort"}
_VALID_SUBJECT_NAMES = {name for name, _ in config.SUBJECTS.values()}


def _read_json_list(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, list):
            return {str(item) for item in data}
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return set()


def _get_api_key() -> str:
    """Đọc GEMINI_API_KEY từ biến môi trường hoặc file .env (chỉ dùng nội bộ)."""
    env_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if env_key:
        return env_key

    env_paths = [
        OCR_INPUT_DIR.parent / ".env",
        ROOT / ".env",
    ]
    for env_path in env_paths:
        if not env_path.is_file():
            continue
        try:
            content = env_path.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            if key.strip() == "GEMINI_API_KEY":
                cleaned = val.strip().strip('"').strip("'").strip()
                if cleaned:
                    return cleaned
    return ""


def api_key_status() -> bool:
    """Kiểm tra đã cấu hình GEMINI_API_KEY hay chưa (không trả giá trị key)."""
    return bool(_get_api_key())


def fetch_gemini_models(force_refresh: bool = False) -> tuple[list[str], str]:
    """Lấy danh sách model phù hợp OCR/Tagging trực tiếp từ Gemini API (có cache 5 phút)."""
    global _MODELS_CACHE_DATA, _MODELS_CACHE_TS

    now = time.monotonic()
    with _MODELS_CACHE_LOCK:
        if (
            not force_refresh
            and _MODELS_CACHE_DATA is not None
            and (now - _MODELS_CACHE_TS) < _MODELS_CACHE_TTL
        ):
            return list(_MODELS_CACHE_DATA), "api"
        cached_backup = list(_MODELS_CACHE_DATA) if _MODELS_CACHE_DATA is not None else None

    key = _get_api_key()
    if not key:
        return list(FALLBACK_MODELS), "fallback"

    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
        headers={"x-goog-api-key": key},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        raw_models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            raise ValueError("Invalid models payload")

        filtered: list[str] = []
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            raw_name = str(item.get("name") or "")
            name = raw_name[7:] if raw_name.startswith("models/") else raw_name
            if not (name.startswith("gemini-") or name.startswith("gemma-")):
                continue
            lower_name = name.lower()
            if any(marker in lower_name for marker in _EXCLUDED_MODEL_MARKERS):
                continue
            if name not in filtered:
                filtered.append(name)

        if not filtered:
            raise ValueError("Empty filtered model list")

        with _MODELS_CACHE_LOCK:
            _MODELS_CACHE_DATA = list(filtered)
            _MODELS_CACHE_TS = time.monotonic()
        return filtered, "api"
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
        if cached_backup:
            return cached_backup, "api"
        return list(FALLBACK_MODELS), "fallback"


def model_config(refresh: bool = False) -> dict:
    """Đọc model mặc định từ OCR.py và ghép với danh sách model thật từ Gemini API."""
    default_ocr = DEFAULT_OCR_MODEL
    default_tag = DEFAULT_TAG_MODEL

    if OCR_SCRIPT.is_file():
        try:
            text = OCR_SCRIPT.read_text(encoding="utf-8-sig")
            m_ocr = re.search(r'^OCR_MODEL_NAME\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
            m_tag = re.search(r'^TAG_MODEL_NAME\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
            if m_ocr:
                default_ocr = m_ocr.group(1).strip() or default_ocr
            if m_tag:
                default_tag = m_tag.group(1).strip() or default_tag
        except OSError:
            pass

    api_models, source = fetch_gemini_models(force_refresh=refresh)

    presets: list[str] = []
    for name in [default_ocr, default_tag, *api_models]:
        if name and name not in presets:
            presets.append(name)

    return {
        "default_ocr_model": default_ocr,
        "default_tag_model": default_tag,
        "presets": presets,
        "source": source,
    }


def list_inputs() -> list[dict]:
    """Liệt kê các tệp đầu vào OCR kèm trạng thái đã xử lý."""
    if not OCR_INPUT_DIR.exists():
        return []

    processed = _read_json_list(OCR_PROCESSED_LOG)
    files = [
        p for p in OCR_INPUT_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
    ]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    items = []
    for p in files:
        st = p.stat()
        ext = p.suffix.lower()
        items.append({
            "name": p.name,
            "size": st.st_size,
            "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "processed": p.name in processed,
            "kind": "pdf" if ext in SUPPORTED_PDF_EXTS else "image",
            "url": "/input-files/" + urllib.parse.quote(p.name),
        })
    return items


def sanitize_upload_name(raw_name: str) -> str:
    """Làm sạch tên tệp upload và tránh ghi đè tệp đã tồn tại/đã OCR."""
    decoded = urllib.parse.unquote(raw_name or "").replace("\\", "/")
    name = Path(decoded).name.strip()
    if not name:
        raise ValueError("Tên tệp không được để trống.")
    if name.startswith("."):
        raise ValueError("Tên tệp không được bắt đầu bằng dấu chấm.")
    if len(name) > 150:
        raise ValueError("Tên tệp quá dài (tối đa 150 ký tự).")
    if _INVALID_NAME_CHARS_RE.search(name) or any(ord(ch) < 32 for ch in name):
        raise ValueError("Tên tệp chứa ký tự không hợp lệ.")

    p = Path(name)
    ext = p.suffix.lower()
    if ext not in SUPPORTED_EXTS:
        raise ValueError("Định dạng tệp không được hỗ trợ (chỉ nhận ảnh hoặc PDF).")

    stem = p.stem
    if not stem or stem in (".", ".."):
        raise ValueError("Tên tệp không hợp lệ.")

    processed = _read_json_list(OCR_PROCESSED_LOG)
    candidate = name
    idx = 1
    while (OCR_INPUT_DIR / candidate).exists() or candidate in processed:
        candidate = f"{stem}_{idx}{ext}"
        idx += 1
        if len(candidate) > 160:
            raise ValueError("Không thể tạo tên tệp không trùng.")
    return candidate


def save_upload(raw_name: str, data: bytes) -> dict:
    """Lưu dữ liệu tải lên vào thư mục input một cách an toàn."""
    if not data:
        raise ValueError("Tệp tải lên rỗng.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Kích thước tệp vượt quá giới hạn 50 MB.")

    safe_name = sanitize_upload_name(raw_name)
    OCR_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    final_path = (OCR_INPUT_DIR / safe_name).resolve()
    if final_path.parent != OCR_INPUT_DIR.resolve():
        raise ValueError("Đường dẫn tệp không hợp lệ.")

    part_path = final_path.with_name(final_path.name + ".part")
    try:
        part_path.write_bytes(data)
        os.replace(part_path, final_path)
    finally:
        if part_path.exists():
            try:
                part_path.unlink()
            except OSError:
                pass

    return {"name": safe_name, "size": len(data)}


def delete_input(name: str) -> None:
    """Xoá tệp khỏi thư mục input OCR."""
    if not isinstance(name, str) or not name or Path(name).name != name:
        raise ValueError("Tên tệp không hợp lệ.")
    if any(ord(ch) < 32 for ch in name) or _INVALID_NAME_CHARS_RE.search(name):
        raise ValueError("Tên tệp không hợp lệ.")

    base = OCR_INPUT_DIR.resolve()
    target = (base / name).resolve()
    if not target.is_relative_to(base) or target == base:
        raise ValueError("Đường dẫn tệp không hợp lệ.")
    if not target.is_file():
        raise FileNotFoundError("Không tìm thấy tệp cần xoá.")
    target.unlink()


def list_ocr_outputs() -> list[dict]:
    """Liệt kê kết quả OCR JSON và các tệp lỗi *_raw.txt."""
    if not OCR_OUTPUT_DIR.exists():
        return []

    sorted_log = _read_json_list(SORT_PROCESSED_LOG)
    candidates = [
        p for p in OCR_OUTPUT_DIR.iterdir()
        if p.is_file() and (p.suffix.lower() == ".json" or p.name.endswith("_raw.txt"))
    ]
    candidates.sort(key=lambda p: p.name, reverse=True)

    items = []
    for p in candidates:
        is_raw = p.name.endswith("_raw.txt")
        if is_raw:
            items.append({
                "name": p.name,
                "title": None,
                "subject": None,
                "date": None,
                "question_count": None,
                "sorted": False,
                "is_raw": True,
                "error": True,
                "url": "/ocr-files/" + urllib.parse.quote(p.name),
            })
            continue

        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            meta = data.get("metadata") if isinstance(data, dict) else {}
            if not isinstance(meta, dict):
                meta = {}
            body = data.get("body") if isinstance(data, dict) else None
            q_count = len(body) if isinstance(body, list) else None
            items.append({
                "name": p.name,
                "title": meta.get("title"),
                "subject": meta.get("subject"),
                "date": meta.get("date"),
                "question_count": q_count,
                "sorted": p.name in sorted_log,
                "is_raw": False,
                "error": False,
                "url": "/ocr-files/" + urllib.parse.quote(p.name),
            })
        except (OSError, json.JSONDecodeError, TypeError):
            items.append({
                "name": p.name,
                "title": None,
                "subject": None,
                "date": None,
                "question_count": None,
                "sorted": p.name in sorted_log,
                "is_raw": False,
                "error": True,
                "url": "/ocr-files/" + urllib.parse.quote(p.name),
            })
    return items


class PipelineJob:
    """Quản lý tiến trình chạy pipeline OCR -> SORTER bất đồng bộ."""

    def __init__(self):
        self._lock = threading.Lock()
        self.running = False
        self.returncode = None
        self.started_at = None
        self.finished_at = None
        self.options = {}
        self.lines: list[str] = []
        self.proc: subprocess.Popen | None = None

    def is_running(self) -> bool:
        with self._lock:
            return self.running

    def start(
        self,
        mode: str,
        subject: str = "",
        reprocess: bool = False,
        ocr_model: str = "",
        tag_model: str = "",
    ) -> dict:
        if mode not in _VALID_MODES:
            raise ValueError("Chế độ xử lý không hợp lệ.")
        subject = (subject or "").strip()
        if subject and subject not in _VALID_SUBJECT_NAMES:
            raise ValueError("Môn học không hợp lệ.")
        reprocess = bool(reprocess)

        ocr_model = (ocr_model or "").strip()
        tag_model = (tag_model or "").strip()
        if ocr_model and not _MODEL_NAME_RE.match(ocr_model):
            raise ValueError("Tên model OCR không hợp lệ.")
        if tag_model and not _MODEL_NAME_RE.match(tag_model):
            raise ValueError("Tên model gắn tag không hợp lệ.")

        cmd = [sys.executable, "-u", str(INITIALIZER)]
        if mode == "sort":
            cmd.append("--skip-ocr")
        elif mode == "ocr":
            cmd.append("--skip-sort")
        if subject and mode != "sort":
            cmd.extend(["--subject", subject])
        if reprocess and mode != "sort":
            cmd.append("--reprocess")
        if ocr_model and mode != "sort":
            cmd.extend(["--ocr-model", ocr_model])
        if tag_model and mode != "sort":
            cmd.extend(["--tag-model", tag_model])

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"

        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        cmd_display = " ".join(
            f'"{part}"' if " " in part else part for part in cmd
        )

        with self._lock:
            if self.running:
                raise RuntimeError("Pipeline đang chạy, vui lòng đợi hoàn tất.")

            self.running = True
            self.returncode = None
            self.started_at = datetime.now().isoformat(timespec="seconds")
            self.finished_at = None
            self.options = {
                "mode": mode,
                "subject": subject if mode != "sort" else "",
                "reprocess": reprocess if mode != "sort" else False,
                "ocr_model": ocr_model if mode != "sort" else "",
                "tag_model": tag_model if mode != "sort" else "",
            }
            self.lines = [f"$ {cmd_display}"]

            try:
                self.proc = subprocess.Popen(
                    cmd,
                    cwd=str(INIT_DIR),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    env=env,
                    creationflags=creationflags,
                )
            except OSError as exc:
                self.running = False
                self.returncode = -1
                self.finished_at = datetime.now().isoformat(timespec="seconds")
                self.lines.append(f"[Lỗi khởi chạy] {exc}")
                self.proc = None
                return self._snapshot_locked(0)

            reader = threading.Thread(
                target=self._read_output,
                args=(self.proc,),
                daemon=True,
            )
            reader.start()
            return self._snapshot_locked(0)

    def _append_line(self, line: str) -> None:
        with self._lock:
            self.lines.append(line)
            if len(self.lines) > 20000:
                self.lines = self.lines[-5000:]

    def _read_output(self, proc: subprocess.Popen) -> None:
        try:
            if proc.stdout is not None:
                for raw_line in iter(proc.stdout.readline, b""):
                    text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    self._append_line(text)
                proc.stdout.close()
            rc = proc.wait()
        except Exception as exc:
            self._append_line(f"[Lỗi đọc output] {exc}")
            rc = -1

        with self._lock:
            self.returncode = rc
            self.finished_at = datetime.now().isoformat(timespec="seconds")
            self.running = False
            self.proc = None
            self.lines.append(f"--- Kết thúc với mã thoát: {rc} ---")

    def stop(self) -> bool:
        with self._lock:
            proc = self.proc
            running = self.running
        if not running or proc is None:
            return False

        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
            )
        else:
            proc.terminate()
        self._append_line("[Đã gửi yêu cầu dừng tiến trình]")
        return True

    def _snapshot_locked(self, since: int) -> dict:
        total = len(self.lines)
        start = max(0, min(since, total))
        return {
            "running": self.running,
            "returncode": self.returncode,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "options": dict(self.options),
            "lines": self.lines[start:],
            "next": total,
        }

    def status(self, since: int = 0) -> dict:
        with self._lock:
            return self._snapshot_locked(since)


PIPELINE = PipelineJob()
