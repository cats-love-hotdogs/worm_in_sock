"""
server.py - Web server thuần thư viện chuẩn cho ICSC Exam Generator.
"""

import argparse
import io
import json
import mimetypes
import os
import re
import shutil
import sys
import threading
import traceback
import urllib.parse
import webbrowser
from contextlib import redirect_stdout
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from exam_generator import (
    config,
    data_loader,
    final_builder,
    midterm_builder,
    practice_builder,
    tag_manager,
)
from webui import bank_service, data_service

STATIC_DIR = Path(__file__).resolve().parent / "static"
GEN_LOCK = threading.Lock()
EXAM_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")
OUTPUT_DIR_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")

EXAM_SPECS = {
    "midterm": "15 câu (10 MCQ_SA + 5 TFQ/MCQ_MA)",
    "final": "Tự luận (tổng 10 điểm)",
    "practice": "Tùy chọn theo chương / tags",
}

DEFAULT_CODES = {
    "midterm": "102",
    "final": "1",
    "practice": None,
}

VALID_SUBJECT_FOLDERS = {folder for _, folder in config.SUBJECTS.values()}
VALID_EXAM_TYPES = {type_key for _, type_key in config.EXAM_TYPES.values()}


def _output_file_url(file_path):
    """Chuyển đường dẫn file trong OUTPUT_DIR thành URL /files/..."""
    rel = Path(file_path).resolve().relative_to(Path(config.OUTPUT_DIR).resolve())
    return "/files/" + "/".join(urllib.parse.quote(part) for part in rel.parts)


def _list_subjects():
    items = []
    for key, (name, folder) in config.SUBJECTS.items():
        chapters = data_loader.get_available_chapters(folder)
        items.append({
            "key": key,
            "name": name,
            "folder": folder,
            "chapters": len(chapters),
            "has_data": bool(chapters),
        })
    return items


def _list_exam_types():
    items = []
    for key, (name, type_key) in config.EXAM_TYPES.items():
        items.append({
            "key": key,
            "name": name,
            "type": type_key,
            "spec": EXAM_SPECS.get(type_key, ""),
            "default_code": DEFAULT_CODES.get(type_key),
        })
    return items


def _get_chapters_payload(subject_folder):
    questions = [q for _, q in bank_service.load_subject_questions(subject_folder)]
    summary = tag_manager.get_chapters_summary(subject_folder, questions)
    tag_counts = tag_manager.count_questions_per_tag(questions)

    chapters = []
    for ch in summary:
        tags = []
        for tag in ch["tags"]:
            cnt = tag_counts.get(tag, 0)
            if cnt > 0:
                tags.append({"tag": tag, "count": cnt})
        chapters.append({
            "ch_num": ch["ch_num"],
            "title": ch["title"],
            "question_count": ch["question_count"],
            "tags": tags,
        })

    return {
        "total_questions": len(questions),
        "chapters": chapters,
    }


def _list_recent_outputs(limit=50):
    output_root = Path(config.OUTPUT_DIR)
    if not output_root.exists():
        return []

    limit = max(1, min(200, int(limit)))
    dirs = [d for d in output_root.iterdir() if d.is_dir()]
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)

    results = []
    for d in dirs[:limit]:
        pdfs = sorted(d.glob("*.pdf"))
        texs = sorted(d.glob("*.tex"))
        mtime_iso = datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec="seconds")
        results.append({
            "name": d.name,
            "modified": mtime_iso,
            "pdf_url": _output_file_url(pdfs[0]) if pdfs else None,
            "tex_url": _output_file_url(texs[0]) if texs else None,
        })
    return results


def _handle_generate(payload):
    """Validate payload và thực thi builder tương ứng dưới lock."""
    if data_service.PIPELINE.is_running():
        return HTTPStatus.CONFLICT, {
            "error": "Đang chạy xử lý dữ liệu, vui lòng đợi hoàn tất."
        }

    if not isinstance(payload, dict):
        return HTTPStatus.BAD_REQUEST, {"error": "Dữ liệu JSON không hợp lệ."}

    subject = payload.get("subject")
    exam_type = payload.get("exam_type")
    if subject not in VALID_SUBJECT_FOLDERS:
        return HTTPStatus.BAD_REQUEST, {"error": "Môn học không hợp lệ."}
    if exam_type not in VALID_EXAM_TYPES:
        return HTTPStatus.BAD_REQUEST, {"error": "Loại đề thi không hợp lệ."}

    exam_code = payload.get("exam_code")
    if exam_type in ("midterm", "final"):
        code_str = (
            (exam_code or "").strip()
            if isinstance(exam_code, str) or exam_code is None
            else str(exam_code).strip()
        )
        if not code_str:
            code_str = DEFAULT_CODES[exam_type]
        if not EXAM_CODE_RE.match(code_str):
            return HTTPStatus.BAD_REQUEST, {
                "error": "Mã đề chỉ được chứa chữ, số, '-' hoặc '_' (tối đa 20 ký tự)."
            }
    else:
        code_str = None

    practice_tags = []
    practice_count = None
    if exam_type == "practice":
        practice_cfg = payload.get("practice")
        if not isinstance(practice_cfg, dict):
            return HTTPStatus.BAD_REQUEST, {"error": "Thiếu cấu hình tự luyện."}
        raw_tags = practice_cfg.get("tags")
        if not isinstance(raw_tags, list):
            return HTTPStatus.BAD_REQUEST, {"error": "Danh sách tags không hợp lệ."}
        practice_tags = [str(t).strip() for t in raw_tags if str(t).strip()]
        if not practice_tags:
            return HTTPStatus.BAD_REQUEST, {"error": "Vui lòng chọn ít nhất một tag hoặc chương."}

        raw_count = practice_cfg.get("count")
        if raw_count is not None and raw_count != "":
            try:
                practice_count = int(raw_count)
            except (TypeError, ValueError):
                return HTTPStatus.BAD_REQUEST, {"error": "Số câu cố định phải là số nguyên."}
            if practice_count <= 0:
                return HTTPStatus.BAD_REQUEST, {"error": "Số câu phải lớn hơn 0."}

    buf = io.StringIO()
    tex_path = None
    with GEN_LOCK:
        if data_service.PIPELINE.is_running():
            return HTTPStatus.CONFLICT, {
                "error": "Đang chạy xử lý dữ liệu, vui lòng đợi hoàn tất."
            }
        with redirect_stdout(buf):
            try:
                if exam_type == "midterm":
                    tex_path = midterm_builder.build_midterm(subject, code_str)
                elif exam_type == "final":
                    tex_path = final_builder.build_final(subject, code_str)
                elif exam_type == "practice":
                    tex_path = practice_builder.build_practice_from_selection(
                        subject, practice_tags, practice_count
                    )
            except Exception:
                traceback.print_exc(file=buf)
                tex_path = None

    log_text = buf.getvalue()
    if not tex_path:
        return HTTPStatus.OK, {
            "ok": False,
            "tex_url": None,
            "pdf_url": None,
            "folder": None,
            "log": log_text,
        }

    tex_file = Path(tex_path)
    pdf_file = tex_file.with_suffix(".pdf")
    return HTTPStatus.OK, {
        "ok": True,
        "tex_url": _output_file_url(tex_file),
        "pdf_url": _output_file_url(pdf_file) if pdf_file.is_file() else None,
        "folder": tex_file.parent.name,
        "log": log_text,
    }


def _delete_output_dir(name):
    if not isinstance(name, str) or not OUTPUT_DIR_NAME_RE.match(name) or name in (".", ".."):
        return HTTPStatus.BAD_REQUEST, {"error": "Tên thư mục không hợp lệ."}

    output_root = Path(config.OUTPUT_DIR).resolve()
    target = (output_root / name).resolve()
    if target.parent != output_root:
        return HTTPStatus.BAD_REQUEST, {"error": "Đường dẫn thư mục không hợp lệ."}
    if not target.is_dir():
        return HTTPStatus.NOT_FOUND, {"error": "Không tìm thấy thư mục đề thi."}

    try:
        shutil.rmtree(target)
    except OSError as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Không thể xoá thư mục: {exc}"}
    return HTTPStatus.OK, {"ok": True}


class ExamWebHandler(BaseHTTPRequestHandler):
    server_version = "ICSCExamWeb/2.0"

    def log_message(self, format, *args):
        sys.stderr.write(f"[web] {self.address_string()} - {format % args}\n")

    def _send_json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, file_path, content_type=None, inline=False):
        try:
            data = file_path.read_bytes()
        except OSError:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Không tìm thấy tệp."})
            return

        if content_type is None:
            suffix = file_path.suffix.lower()
            guessed, _ = mimetypes.guess_type(str(file_path))
            if suffix == ".css":
                content_type = "text/css; charset=utf-8"
            elif suffix == ".js":
                content_type = "application/javascript; charset=utf-8"
            elif suffix == ".html":
                content_type = "text/html; charset=utf-8"
            elif suffix == ".json":
                content_type = "application/json; charset=utf-8"
            elif suffix == ".pdf":
                content_type = "application/pdf"
            elif suffix in (".tex", ".sty", ".log", ".txt"):
                content_type = "text/plain; charset=utf-8"
            else:
                content_type = guessed or "application/octet-stream"

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if inline:
            self.send_header("Content-Disposition", f'inline; filename="{file_path.name}"')
        self.end_headers()
        self.wfile.write(data)

    def _serve_safe_subpath(self, base_dir, raw_rel_path, inline_pdf=False):
        rel = urllib.parse.unquote(raw_rel_path).lstrip("/")
        if not rel:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Không tìm thấy tệp."})
            return

        base_resolved = base_dir.resolve()
        try:
            target = (base_resolved / rel).resolve()
        except OSError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Đường dẫn không hợp lệ."})
            return

        if not target.is_relative_to(base_resolved):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Truy cập bị từ chối."})
            return
        if not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Không tìm thấy tệp."})
            return

        is_pdf = target.suffix.lower() == ".pdf"
        self._send_file(target, inline=(inline_pdf and is_pdf))

    def _read_body(self, max_bytes):
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Thiếu header Content-Length."})
            return None
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Content-Length không hợp lệ."})
            return None
        if length <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nội dung yêu cầu rỗng."})
            return None
        if length > max_bytes:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "Kích thước yêu cầu vượt quá giới hạn cho phép."},
            )
            return None
        return self.rfile.read(length)

    def _read_json(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"error": "Yêu cầu Content-Type là application/json."},
            )
            return None
        raw_body = self._read_body(1024 * 1024)
        if raw_body is None:
            return None
        try:
            return json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON không hợp lệ."})
            return None

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/":
            self._send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
            return

        if path.startswith("/static/"):
            self._serve_safe_subpath(STATIC_DIR, path[len("/static/"):])
            return

        if path.startswith("/files/"):
            self._serve_safe_subpath(Path(config.OUTPUT_DIR), path[len("/files/"):], inline_pdf=True)
            return

        if path.startswith("/input-files/"):
            self._serve_safe_subpath(data_service.OCR_INPUT_DIR, path[len("/input-files/"):], inline_pdf=True)
            return

        if path.startswith("/ocr-files/"):
            self._serve_safe_subpath(data_service.OCR_OUTPUT_DIR, path[len("/ocr-files/"):])
            return

        if path == "/api/subjects":
            self._send_json(HTTPStatus.OK, _list_subjects())
            return

        if path == "/api/exam-types":
            self._send_json(HTTPStatus.OK, _list_exam_types())
            return

        if path == "/api/chapters":
            subject = (qs.get("subject") or [""])[0]
            if subject not in VALID_SUBJECT_FOLDERS:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Môn học không hợp lệ."})
                return
            self._send_json(HTTPStatus.OK, _get_chapters_payload(subject))
            return

        if path == "/api/outputs":
            raw_limit = (qs.get("limit") or ["50"])[0]
            try:
                limit = int(raw_limit)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Tham số limit không hợp lệ."})
                return
            self._send_json(HTTPStatus.OK, _list_recent_outputs(limit=limit))
            return

        if path == "/api/inputs":
            refresh_models = (qs.get("refresh_models") or ["0"])[0] == "1"
            self._send_json(HTTPStatus.OK, {
                "api_key_configured": data_service.api_key_status(),
                "models": data_service.model_config(refresh=refresh_models),
                "files": data_service.list_inputs(),
                "ocr_outputs": data_service.list_ocr_outputs(),
            })
            return

        if path == "/api/pipeline/status":
            raw_since = (qs.get("since") or ["0"])[0]
            try:
                since = max(0, int(raw_since))
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Tham số since không hợp lệ."})
                return
            self._send_json(HTTPStatus.OK, data_service.PIPELINE.status(since))
            return

        if path == "/api/bank":
            subject = (qs.get("subject") or [""])[0]
            if subject not in VALID_SUBJECT_FOLDERS:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Môn học không hợp lệ."})
                return

            raw_ch = (qs.get("chapter") or [""])[0].strip()
            chapter = None
            if raw_ch:
                try:
                    chapter = int(raw_ch)
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Tham số chapter không hợp lệ."})
                    return

            try:
                page = int((qs.get("page") or ["1"])[0])
                page_size = int((qs.get("page_size") or ["20"])[0])
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Tham số phân trang không hợp lệ."})
                return

            sort = (qs.get("sort") or [""])[0].strip()
            if sort not in bank_service.VALID_SORTS:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Tham số sắp xếp không hợp lệ."})
                return

            result = bank_service.query_bank(
                subject_folder=subject,
                chapter=chapter,
                qtype=(qs.get("type") or [""])[0],
                tag=(qs.get("tag") or [""])[0],
                text=(qs.get("q") or [""])[0],
                used=(qs.get("used") or [""])[0],
                sort=sort,
                page=page,
                page_size=page_size,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/history":
            self._send_json(HTTPStatus.OK, bank_service.history())
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint không tồn tại."})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/generate":
            payload = self._read_json()
            if payload is None:
                return
            status, resp = _handle_generate(payload)
            self._send_json(status, resp)
            return

        if path == "/api/inputs/upload":
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/octet-stream":
                self._send_json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {"error": "Yêu cầu Content-Type là application/octet-stream."},
                )
                return
            raw_name = (qs.get("name") or [""])[0]
            data = self._read_body(data_service.MAX_UPLOAD_BYTES)
            if data is None:
                return
            try:
                info = data_service.save_upload(raw_name, data)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, info)
            return

        if path == "/api/inputs/delete":
            payload = self._read_json()
            if payload is None:
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Dữ liệu JSON không hợp lệ."})
                return
            try:
                data_service.delete_input(payload.get("name", ""))
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path == "/api/pipeline/run":
            payload = self._read_json()
            if payload is None:
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Dữ liệu JSON không hợp lệ."})
                return
            if GEN_LOCK.locked():
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": "Đang tạo đề thi, vui lòng đợi hoàn tất."},
                )
                return
            mode = payload.get("mode", "full")
            subject = payload.get("subject", "")
            reprocess = bool(payload.get("reprocess", False))
            ocr_model = payload.get("ocr_model")
            tag_model = payload.get("tag_model")
            if ocr_model is None:
                ocr_model = ""
            if tag_model is None:
                tag_model = ""
            if not isinstance(ocr_model, str) or not isinstance(tag_model, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Tên model không hợp lệ."})
                return
            try:
                status = data_service.PIPELINE.start(
                    mode,
                    subject,
                    reprocess,
                    ocr_model=ocr_model,
                    tag_model=tag_model,
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, status)
            return

        if path == "/api/pipeline/stop":
            payload = self._read_json()
            if payload is None:
                return
            stopped = data_service.PIPELINE.stop()
            self._send_json(HTTPStatus.OK, {"ok": stopped})
            return

        if path == "/api/outputs/delete":
            payload = self._read_json()
            if payload is None:
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Dữ liệu JSON không hợp lệ."})
                return
            status, resp = _delete_output_dir(payload.get("name", ""))
            self._send_json(status, resp)
            return

        if path == "/api/bank/update":
            payload = self._read_json()
            if payload is None:
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Dữ liệu JSON không hợp lệ."})
                return
            if data_service.PIPELINE.is_running():
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": "Đang chạy xử lý dữ liệu, vui lòng đợi hoàn tất."},
                )
                return
            if GEN_LOCK.locked():
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": "Đang tạo đề thi, vui lòng đợi hoàn tất."},
                )
                return

            subject = payload.get("subject")
            if subject not in VALID_SUBJECT_FOLDERS:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Môn học không hợp lệ."})
                return

            try:
                updated = bank_service.update_question(
                    subject_folder=subject,
                    chapter=payload.get("chapter"),
                    index=payload.get("index"),
                    original_question_code=payload.get("original_question_code"),
                    new_data=payload.get("data"),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except LookupError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            except OSError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Không thể ghi tệp: {exc}"})
                return

            self._send_json(HTTPStatus.OK, {"ok": True, "item": updated})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint không tồn tại."})


def main():
    parser = argparse.ArgumentParser(description="ICSC Exam Generator Web UI")
    parser.add_argument("--host", default="127.0.0.1", help="Địa chỉ lắng nghe (mặc định: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Cổng HTTP (mặc định: 8000)")
    parser.add_argument("--no-browser", action="store_true", help="Không tự mở trình duyệt")
    args = parser.parse_args()

    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    server = ThreadingHTTPServer((args.host, args.port), ExamWebHandler)
    url = f"http://{args.host}:{args.port}/"
    print(f"ICSC Web UI đang chạy tại: {url}")
    print("Nhấn Ctrl+C để dừng.")

    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐã dừng server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
