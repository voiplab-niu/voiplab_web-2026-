# -*- coding: utf-8 -*-
"""
RTSP -> MJPEG 本機 / Nginx 反向代理轉接伺服器 (只需 Python 3 標準函式庫 + ffmpeg)

用法:
    python rtsp_server.py                     # 預設 127.0.0.1:8000
    python rtsp_server.py --host 0.0.0.0 --port 8000
    python rtsp_server.py --port 80           # 若直接本機 80 port

然後用瀏覽器開啟:
    http://localhost:8000/voiplab_pig_dashboard/

路由 (同時支援根路徑與 /voiplab_pig_dashboard/ 子路徑，方便 Nginx 反向代理):
    /voiplab_pig_dashboard/                  -> dashboard_sugar.html
    /voiplab_pig_dashboard/stream/ch01.mjpg  -> 第 1 路即時 MJPEG 串流 (ch01 ~ ch08)
    /voiplab_pig_dashboard/snapshot/ch01.jpg -> 第 1 路最新單張畫面
    /voiplab_pig_dashboard/api/status        -> 讀取同資料夾 dashboard_data.json 回傳即時 AI 判定數據
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

# ===== 預設設定（可用命令列參數覆蓋） =====
DEFAULT_HOST = os.environ.get("RTSP_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("RTSP_PORT", "8000"))

# 串流類型：
#   "sub"    -> 子碼流 H.264 704x480 15fps，約 0.25 Mbps (頻寬不足時建議)
#   "record" -> 主碼流 HEVC 1920x1080，約 3 Mbps (頻寬不足會嚴重掉格)
STREAM_TYPE = os.environ.get("RTSP_STREAM_TYPE", "sub")
RTSP_TEMPLATE = os.environ.get(
    "RTSP_TEMPLATE",
    "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/{stream}/ch{n}",
)
CHANNELS = {f"{n:02d}": RTSP_TEMPLATE.format(stream=STREAM_TYPE, n=n) for n in range(1, 9)}

OUTPUT_WIDTH = 0      # 輸出寬度 (高度依比例)，0 = 維持原始解析度
OUTPUT_FPS = 15       # 輸出影格率 (不要高於來源)
JPEG_QUALITY = 4      # ffmpeg -q:v，2(最好)~31(最差)
IDLE_TIMEOUT = 3      # 無人觀看幾秒後關閉 ffmpeg
STALL_TIMEOUT = 15    # 幾秒沒有新影格就強制重連
FFMPEG = shutil.which("ffmpeg") or r"C:\ffmpeg\bin\ffmpeg.exe"
INDEX_FILE = "dashboard_sugar.html"
DATA_FILE = "dashboard_data.json"
DASHBOARD_PATH = "/voiplab_pig_dashboard"
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))


class Channel:
    """管理單一路 RTSP：有人觀看時才啟動 ffmpeg，斷線自動重連。"""

    def __init__(self, cid, url):
        self.cid = cid
        self.url = url
        self.frame = None
        self.frame_id = 0
        self.cond = threading.Condition()
        self.clients = 0
        self.last_client_time = 0.0
        self.thread = None
        self.proc = None
        self.last_frame_time = 0.0

    def acquire(self):
        with self.cond:
            self.clients += 1
            self.last_client_time = time.time()
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()

    def release(self):
        with self.cond:
            self.clients -= 1
            self.last_client_time = time.time()

    def _idle(self):
        with self.cond:
            return self.clients <= 0 and time.time() - self.last_client_time > IDLE_TIMEOUT

    def _run(self):
        while not self._idle():
            cmd = [
                FFMPEG, "-hide_banner", "-loglevel", "error",
                "-rtsp_transport", "tcp",
                "-fflags", "nobuffer", "-flags", "low_delay",
                "-probesize", "500000", "-analyzeduration", "1000000",
                "-i", self.url,
                "-an",
                *(["-vf", f"scale={OUTPUT_WIDTH}:-2"] if OUTPUT_WIDTH else []),
                "-r", str(OUTPUT_FPS),
                "-q:v", str(JPEG_QUALITY),
                "-f", "image2pipe", "-vcodec", "mjpeg", "-",
            ]
            print(f"[CH{self.cid}] 啟動 ffmpeg", flush=True)
            self.proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            proc = self.proc
            self.last_frame_time = time.time()

            def watchdog():
                while proc.poll() is None:
                    if self._idle() or time.time() - self.last_frame_time > STALL_TIMEOUT:
                        proc.kill()
                        return
                    time.sleep(1)

            threading.Thread(target=watchdog, daemon=True).start()
            buf = b""
            try:
                while True:
                    chunk = self.proc.stdout.read(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while True:
                        start = buf.find(b"\xff\xd8")
                        if start < 0:
                            buf = b""
                            break
                        end = buf.find(b"\xff\xd9", start + 2)
                        if end < 0:
                            buf = buf[start:]
                            break
                        jpg = buf[start:end + 2]
                        buf = buf[end + 2:]
                        self.last_frame_time = time.time()
                        with self.cond:
                            self.frame = jpg
                            self.frame_id += 1
                            self.cond.notify_all()
            finally:
                self.proc.kill()
                self.proc.wait()
                self.proc = None
            if self._idle():
                break
            print(f"[CH{self.cid}] 串流中斷，3 秒後重連", flush=True)
            time.sleep(3)
        with self.cond:
            self.frame = None
        print(f"[CH{self.cid}] 無人觀看，已停止", flush=True)

    def wait_frame(self, last_id, timeout=10):
        with self.cond:
            self.cond.wait_for(lambda: self.frame_id != last_id and self.frame, timeout)
            return self.frame_id, self.frame

    def stop(self):
        if self.proc:
            self.proc.kill()


channels = {cid: Channel(cid, url) for cid, url in CHANNELS.items()}
STREAM_RE = re.compile(r"^(?:/voiplab_pig_dashboard)?/stream/ch(\d{2})\.mjpg$")
SNAP_RE = re.compile(r"^(?:/voiplab_pig_dashboard)?/snapshot/ch(\d{2})\.jpg$")
API_STATUS_PATHS = {"/api/status", f"{DASHBOARD_PATH}/api/status"}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT_DIR, **kwargs)

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/" or path == DASHBOARD_PATH:
            self.send_response(302)
            self.send_header("Location", DASHBOARD_PATH + "/")
            self.end_headers()
            return
        if path == DASHBOARD_PATH + "/":
            self.path = "/" + INDEX_FILE
            return super().do_GET()
        if path in API_STATUS_PATHS:
            return self._api_status()
        m = STREAM_RE.match(path)
        if m:
            return self._stream(m.group(1))
        m = SNAP_RE.match(path)
        if m:
            return self._snapshot(m.group(1))
        if path.startswith(DASHBOARD_PATH + "/"):
            self.path = path[len(DASHBOARD_PATH):]
        return super().do_GET()

    def _api_status(self):
        data_path = os.path.join(ROOT_DIR, DATA_FILE)
        if not os.path.exists(data_path):
            self.send_response(204)
            self.end_headers()
            return
        try:
            with open(data_path, "rb") as f:
                body = f.read()
            json.loads(body.decode("utf-8"))
        except Exception:
            self.send_error(500, "Invalid dashboard_data.json")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache, no-store")
        self.end_headers()
        self.wfile.write(body)

    def _get_channel(self, cid):
        ch = channels.get(cid)
        if ch is None:
            self.send_error(404, "Unknown channel")
        return ch

    def _stream(self, cid):
        ch = self._get_channel(cid)
        if ch is None:
            return
        ch.acquire()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("X-Accel-Buffering", "no")  # 通知 Nginx 關閉緩衝，即時推播
            self.send_header("Connection", "close")
            self.end_headers()
            last_id = 0
            while True:
                last_id, jpg = ch.wait_frame(last_id)
                if not jpg:
                    continue
                self.wfile.write(
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n"
                )
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            ch.release()

    def _snapshot(self, cid):
        ch = self._get_channel(cid)
        if ch is None:
            return
        ch.acquire()
        try:
            _, jpg = ch.wait_frame(0, timeout=10)
            if not jpg:
                self.send_error(503, "No frame yet")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.send_header("Cache-Control", "no-cache, no-store")
            self.end_headers()
            self.wfile.write(jpg)
        finally:
            ch.release()


def main():
    ap = argparse.ArgumentParser(description="台糖智慧母豬分娩警示系統 RTSP->MJPEG 伺服器")
    ap.add_argument("--host", default=DEFAULT_HOST, help=f"監聽位址 (預設 {DEFAULT_HOST})")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"監聽埠號 (預設 {DEFAULT_PORT})")
    ap.add_argument("--stream", choices=["sub", "record"], default=STREAM_TYPE, help="串流碼流 (sub/record)")
    args = ap.parse_args()

    if args.stream != STREAM_TYPE:
        for n in range(1, 9):
            cid = f"{n:02d}"
            channels[cid].url = RTSP_TEMPLATE.format(stream=args.stream, n=n)

    if not os.path.exists(FFMPEG):
        sys.exit(f"找不到 ffmpeg ({FFMPEG})，請安裝後加入 PATH 或修改 FFMPEG 設定")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    print(f"伺服器已啟動： http://{args.host}:{args.port}{DASHBOARD_PATH}/   (Ctrl+C 結束)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for ch in channels.values():
            ch.stop()
        server.server_close()


if __name__ == "__main__":
    main()
