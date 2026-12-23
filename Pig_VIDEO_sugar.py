import os
import time
import threading
import cv2
from flask import Flask, Response, abort

# 強制使用 TCP 拉取 RTSP，避免跨網掉封包破圖
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"

app = Flask(__name__)

# 你的 RTSP 頻道清單 (若目前只有 ch1，留 01 即可，未來可隨時擴充)
RTSP_STREAMS = {
    "01": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch1",
    "02": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch2",
    "03": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch3",
    "04": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch4",
    "05": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch5",
    "06": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch6",
    "07": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch7",
    "08": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch8",
}

class RTSPGrabber:
    def __init__(self, url):
        self.url = url
        self.frame_bytes = None
        self.lock = threading.Lock()
        threading.Thread(target=self._capture_loop, daemon=True).start()

    def _capture_loop(self):
        cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        while True:
            ret, frame = cap.read()
            if not ret:
                cap.release()
                time.sleep(2)
                cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
                continue

            # 縮放至 720p 並以 75% 品質壓縮成 JPG (平衡外網畫質與頻寬)
            frame = cv2.resize(frame, (1280, 720))
            ok, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
            if ok:
                with self.lock:
                    self.frame_bytes = buf.tobytes()
            
            time.sleep(0.03)

    def get_frame(self):
        with self.lock:
            return self.frame_bytes

# 儲存已啟動的擷取器 (預先啟動 ch01)
grabbers = {
    "01": RTSPGrabber(RTSP_STREAMS["01"])
}

def mjpeg_generator(cam_id):
    if cam_id not in grabbers:
        grabbers[cam_id] = RTSPGrabber(RTSP_STREAMS[cam_id])
    
    grabber = grabbers[cam_id]
    while True:
        frame = grabber.get_frame()
        if frame:
            yield (b'--frame\r\n'
                   b'Content-Type: image/jpeg\r\n\r\n' + frame + b'\r\n')
        time.sleep(0.04) # 約 25 FPS

@app.route('/video_feed/ch<cam_id>')
def video_feed(cam_id):
    if cam_id not in RTSP_STREAMS:
        abort(404)
    return Response(mjpeg_generator(cam_id),
                    mimetype='multipart/x-mixed-replace; boundary=frame')

if __name__ == '__main__':
    # 只綁定在本地端 127.0.0.1:5000，讓外部統一透過 Nginx 存取，更安全
    app.run(host='127.0.0.1', port=5000, threaded=True)
