import os
# 加上 nobuffer 與 low_delay 參數，指示底層 FFmpeg 不要囤積舊畫面
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"

import cv2
import time
import threading

STREAM_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "streams")
os.makedirs(STREAM_DIR, exist_ok=True)

stream_configs = {
    "ch01": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch1",
    "ch02": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch2",
    "ch03": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch3",
    "ch04": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch4",
    "ch05": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch5",
    "ch06": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch6",
    "ch07": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch7",
    "ch08": "rtsp://Voip168:Voiplab%40168@116.59.15.205:554/live/video/record/ch8",
}

stop_event = threading.Event()

# 設定每秒輸出幾張圖給網頁 (8 路同時跑時，設為 12~15 FPS 最滑順且不塞爆網路)
TARGET_FPS = 15
SAVE_INTERVAL = 1.0 / TARGET_FPS

def stream_worker(cam_name, rtsp_url):
    final_jpg = os.path.join(STREAM_DIR, f"{cam_name}.jpg")
    temp_jpg = os.path.join(STREAM_DIR, f"{cam_name}_tmp.jpg")

    while not stop_event.is_set():
        cap = cv2.VideoCapture(rtsp_url, cv2.CAP_FFMPEG)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        if not cap.isOpened():
            print(f"[{cam_name}] 無法連接 RTSP，3 秒後重試...")
            time.sleep(3)
            continue

        print(f"[{cam_name}] ⚡ 成功連接 RTSP (高速零延遲模式)")
        last_save_time = 0
        saved_count = 0
        stat_time = time.time()

        while not stop_event.is_set():
            # 關鍵 1：用 grab() 全速抽乾 RTSP 緩衝區 (不解碼，極省 CPU，徹底消除卡頓與延遲)
            if not cap.grab():
                print(f"[{cam_name}] 訊號中斷，重新連線中...")
                break

            now = time.time()
            # 關鍵 2：只有時間到了 (每 1/15 秒)，才真正呼叫 retrieve() 解碼最新那一幀並存檔
            if now - last_save_time >= SAVE_INTERVAL:
                last_save_time = now
                ret, frame = cap.retrieve()
                if ret and frame is not None:
                    # 關鍵 3：改用 960x540 搭配 INTER_NEAREST 快速縮放，圖片僅約 35KB，網頁載入極快
                    frame_small = cv2.resize(frame, (960, 540), interpolation=cv2.INTER_NEAREST)
                    ok = cv2.imwrite(temp_jpg, frame_small, [int(cv2.IMWRITE_JPEG_QUALITY), 65])
                    if ok:
                        os.replace(temp_jpg, final_jpg)
                        saved_count += 1

            # 每 5 秒印一次實際輸出 FPS
            if now - stat_time >= 5.0:
                print(f"[{cam_name}] 輸出速率: {saved_count / (now - stat_time):.1f} FPS")
                saved_count = 0
                stat_time = now

        cap.release()
        time.sleep(1)

threads = []
for name, url in stream_configs.items():
    t = threading.Thread(target=stream_worker, args=(name, url), daemon=True)
    t.start()
    threads.append(t)

try:
    print("==========================================")
    print(" 8 路高速抽幀擷取已啟動！按下 q 然後 Enter 可結束")
    print("==========================================")
    while True:
        if input().strip().lower() == 'q':
            stop_event.set()
            break
except KeyboardInterrupt:
    stop_event.set()

for t in threads:
    t.join(timeout=2)
print("已退出")
