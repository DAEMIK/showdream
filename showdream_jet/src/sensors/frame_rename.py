from queue import Queue
from typing import List, Dict, Any, Optional
import time

import cv2
import numpy as np
from contextlib import suppress
from src.utils.frame_buffer import FrameBuffer
from src.utils.FPS_counter import FPSCounter

class FrameRename:
    def __init__(self, img_queue: Queue = None, frame_buffer: FrameBuffer = None):
        self.img_queue = img_queue
        self.frame_buffer = frame_buffer
        self._last_warn = 0.0  # 로그 스팸 방지
        self._fps_counter = FPSCounter()
    @staticmethod
    def _color_for_band(band: str):
        # BGR
        if band == "NEAR":
            return (0, 0, 255)
        if band == "MID":
            return (0, 165, 255)
        return (0, 255, 0)  # FAR or unknown

    def rename_and_save(self, detected_info: List[Dict[str, Any]]):
        # 최신 프레임 확보
        image = self.frame_buffer.get_latest()
        if image is None:
            now = time.time()
            if now - self._last_warn > 1.0:
                print("[Fali] rename failed (no frame)")
                self._last_warn = now
            return
        fps = self._fps_counter.update()

        # bytes로 들어왔을 가능성 방지(일반적으로는 ndarray일 것)
        if isinstance(image, (bytes, bytearray, memoryview)):
            arr = np.frombuffer(image, dtype=np.uint8)
            image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if image is None:
                return

        out = image.copy()

        # 검출 없으면 원본 그대로 전달
        if not detected_info:
            if self.img_queue is not None:
                self.img_queue.put(out)
            return

        # 그리기
        for obj in detected_info:
            x1, y1, x2, y2 = obj["bbox"]
            class_name = obj.get("class_name", "unknown")
            conf = obj.get("confidence", 0.0)

            band = obj.get("distance_band", "FAR")
            color = self._color_for_band(band)

            # 상대 거리 지표 (카메라 기준)
            diag_norm = obj.get("diag_norm", None)              # bbox_diag / frame_width
            cam_depth = obj.get("distance_m", None)        # 1 / diag_norm (클수록 멀리)
            ttc = obj.get("ttc_sec", None)                      # 추적 사용 시만 존재
            track_id = obj.get("track_id", None)

            # 박스 & 중심점
            cv2.rectangle(out, (x1, y1), (x2, y2), color, 2)
            cx, cy = obj.get("center", [(x1 + x2) // 2, (y1 + y2) // 2])
            cv2.circle(out, (int(cx), int(cy)), 3, color, -1)

            # 라벨 텍스트 구성
            # cam_depth는 "상대값"이므로 그대로 표기 + 밴딩 표시
            label_parts = [f"{class_name} {conf:.2f}", band]
            if cam_depth is not None:
                label_parts.insert(1, f"Distance: {cam_depth:.2f}")
            if ttc is not None:
                label_parts.append(f"TTC~{ttc:.1f}s")
            if track_id is not None:
                label_parts.append(f"ID:{track_id}")

            label = "  ".join(label_parts)

            # 바탕 박스(가독성)
            (tw, th), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
            y_text = max(0, y1 - 8)
            cv2.rectangle(out, (x1, y_text - th - 4), (x1 + tw + 6, y_text + baseline), (0, 0, 0), -1)
            cv2.putText(out, label, (x1 + 3, y_text), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)

        # 하단 가이드(필요 시)
        H, W = out.shape[:2]
        guide = "Camera-centric: Depth~1/(bbox_diag/W). NEAR/MID/FAR based on diag_norm thresholds."
        cv2.putText(out, guide, (10, H - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220, 220, 220), 1)
        cv2.putText(out, f"FPS: {fps:.1f}", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0,255,255), 2)
        if self.img_queue is not None:
            self.img_queue.put(out)

