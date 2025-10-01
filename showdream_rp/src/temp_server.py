from fastapi import FastAPI
from fastapi.responses import StreamingResponse
import cv2
import numpy as np
import threading
import time
from queue import Queue
from comm.jetson_image_receiver import JetsonImageReceiver

app = FastAPI()

# 최대 5개까지 저장, 넘어가면 자동으로 가장 오래된 프레임 삭제
image_queue = Queue(maxsize=30)

@app.get("/")
def home():
    return {"status": "ok"}

def mjpeg_streamer():
    while True:
        if image_queue:
            frame_data = image_queue.get()  # 가장 오래된 프레임 꺼냄
            try:
                frame_array = np.frombuffer(frame_data, dtype=np.uint8)
                frame = cv2.imdecode(frame_array, cv2.IMREAD_COLOR)
                _, jpeg = cv2.imencode('.jpg', frame)
                yield (b"--frame\r\n"
                       b"Content-Type: image/jpeg\r\n\r\n" +
                       jpeg.tobytes() + b"\r\n")
            except Exception as e:
                print("[ERROR] Frame decode failed:", e)
        else:
            time.sleep(0.01)

@app.get("/video_feed")
def video_feed():
    return StreamingResponse(mjpeg_streamer(),
                             media_type='multipart/x-mixed-replace; boundary=frame')

def start_receiver():
    receiver = JetsonImageReceiver(image_queue=image_queue, port=9999)
    receiver.start()
    print("[✓] JetsonImageReceiver started")

@app.on_event("startup")
def startup():
    threading.Thread(target=start_receiver, daemon=True).start()

