#!/usr/bin/env python3
"""Serve the X2 board and serialize per-task updates to the project CSV."""
import argparse
import csv
import json
import os
import tempfile
import threading
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HTML = ROOT / "技能看板.html"
PROGRESS = ROOT / "项目进度.csv"
FIELDS = ["编号", "任务", "完成", "更新时间", "阶段"]
STAGES = {"待开始", "进行中", "待验收", "已完成"}
TASKS = json.JSONDecoder().raw_decode(HTML.read_text(encoding="utf-8").split("const tasks = ", 1)[1])[0]
NAMES = {task[0]: task[1] for task in TASKS}
INITIAL = {task[0]: "进行中" if task[2] == "进行中" else
           "待验收" if task[2] in {"已实测", "已有产物"} else "待开始" for task in TASKS}
LOCK = threading.Lock()


def read_rows():
    with PROGRESS.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, [])
        if header not in (FIELDS, FIELDS[:4]):
            raise ValueError("进度文件表头不匹配")
        rows = {}
        for row in reader:
            if len(row) != len(header) or row[0] not in NAMES or row[0] in rows or row[2] not in {"0", "1"}:
                raise ValueError("进度行重复或完成值异常")
            if len(row) == 4:
                row.append(INITIAL[row[0]])
            if row[4] not in STAGES:
                raise ValueError("任务阶段无效")
            if row[2] == "1":
                row[4] = "已完成"
            elif row[4] == "已完成":
                row[4] = "待验收"
            rows[row[0]] = row
        if rows.keys() != NAMES.keys():
            raise ValueError("进度文件的任务编号不完整")
        return rows


def save_rows(rows):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="",
                                     dir=ROOT, delete=False) as stream:
        path = Path(stream.name)
        try:
            writer = csv.writer(stream)
            writer.writerow(FIELDS)
            writer.writerows(rows.values())
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(path, PROGRESS)
        finally:
            path.unlink(missing_ok=True)


class Board(BaseHTTPRequestHandler):
    def reply(self, data, mime="application/json", code=200):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self.reply(HTML.read_bytes(), "text/html")
        elif self.path == "/progress":
            self.progress()
        elif self.path == "/download":
            self.reply(PROGRESS.read_bytes(), "text/csv")
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/progress" or self.headers.get("Origin") != self.server.url:
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size < 512:
                raise ValueError()
            change = json.loads(self.rfile.read(size))
            if change["id"] not in NAMES or type(change["done"]) is not bool:
                raise ValueError()
            stage = change.setdefault("stage", "已完成" if change["done"] else "待验收")
            if stage not in STAGES or (stage == "已完成") != change["done"]:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            self.send_error(400)
            return
        self.progress(change)

    def progress(self, change=None):
        try:
            with LOCK:
                rows = read_rows()
                if change:
                    row = rows[change["id"]]
                    value = str(int(change["done"]))
                    if row[2] != value or row[4] != change["stage"]:
                        row[4] = change["stage"]
                        row[2] = value
                        row[3] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                        save_rows(rows)
            self.reply(list(rows.values()))
        except (OSError, ValueError, csv.Error) as exc:
            self.reply({"error": str(exc)}, code=500)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), Board) as server:
        # One writer per project, even if the launcher is invoked twice.
        with open(__file__, "rb") as lock:
            try:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(1, os.SEEK_END)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SystemExit("看板已启动，请使用原终端中的地址。")
            if not PROGRESS.exists():
                save_rows({key: [key, name, "0", "", INITIAL[key]] for key, name in NAMES.items()})
            read_rows()
            server.url = f"http://127.0.0.1:{server.server_port}"
            print(f"{server.url}/   按 Ctrl+C 停止本地看板", flush=True)
            if not args.no_browser:
                webbrowser.open(server.url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
