import threading
import time
from queue import Queue

import cv2

from src.utils.frame_buffer import FrameBuffer

class CameraCapture(threading.Thread):
    def __init__(self, cam_index=0, interval=0.1, callback=None, frame_buffer: FrameBuffer=None):
        """
        cam_index: 사용할 카메라 번호 (보통 0)
        interval: 촬영 주기
        callback: 프레임을 처리할 함수
        """
        super().__init__()
        self.cap = cv2.VideoCapture(cam_index)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)

        self.cap.set(cv2.CAP_PROP_FPS, 20)
        self.interval = interval
        self.callback = callback
        self.running = False
        assert frame_buffer is not None, "raw_img_queue must be provided"
        self.frame_buffer = frame_buffer

    def run(self):
        if not self.cap.isOpened():
            print("[Fail] Cannot open camera")
            return

        self.running = True
        while self.running:
            ret, frame = self.cap.read()
            if not ret:
                print("fail to capture frame")
                time.sleep(self.interval)
                continue
            self.frame_buffer.put(frame)
            if self.callback:
                self.callback(frame)

            time.sleep(self.interval)

    def stop(self):
        self.running = False
        self.cap.release()
        cv2.destroyAllWindows()
