import threading
import time
from typing import List, Dict, Any, Optional
import math
import numpy as np
import cv2
from ultralytics import YOLO
import rclpy

from src.utils.frame_buffer import FrameBuffer
from rclpy.node import Node

# ---- 클래스별 실제 높이(m): testdistance2.py에 있던 값 포함(확장) ----
HREAL = {
    "aircon":      2.00,  # 벽걸이 실내기 대략 높이 25~30cm
    "bag":         0.25,  # 백팩 기준 대략 높이 40~45cm
    "box":         0.35,  # 흔한 택배박스(중형) 세로 높이
    "cabinet":     1.60,  # 사무실 캐비닛 평균 1.5~1.8m
    "chair":       0.90,  # 바닥~등받이 상단
    "desk":        0.75,  # 책상 높이 표준
    "door":        2.15,  # 일반 출입문 높이
    "firehydrant": 0.45,  # 실내 소화기(실린더) 높이
    "laptop":      0.25,  # 화면 펼친 상태 유효 세로(노트북에선 오차 큼)
    "monitor":     0.47,  # 24~27인치 모니터 세로
    "person":      1.70,  # 평균 신장
    "shelf":       1.20,  # 책장 높이 평균
    "sofa":        0.80,  # 좌면~등받이 상단 포함 대략
    "standingtv":  1.20,  # 스탠드형 TV 전체 높이(기종 따라 편차 큼)
    "table":       0.50,  # 식탁/테이블 표준 높이
}

def _to_bgr_uint8(frame) -> Optional[np.ndarray]:
    """입력 데이터를 BGR uint8 OpenCV 이미지로 변환"""
    if isinstance(frame, (bytes, bytearray, memoryview)):
        arr = np.frombuffer(frame, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if frame is None:
            return None
    try:
        from PIL import Image
        if isinstance(frame, Image.Image):
            frame = cv2.cvtColor(np.array(frame), cv2.COLOR_RGB2BGR)
    except Exception:
        pass

    if isinstance(frame, np.ndarray):
        if frame.ndim == 2:
            frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        elif frame.ndim == 3 and frame.shape[2] == 4:
            frame = cv2.cvtColor(frame, cv2.COLOR_RGBA2BGR)

        if frame.dtype != np.uint8:
            if np.issubdtype(frame.dtype, np.floating):
                if frame.max() <= 1.0:
                    frame = (frame * 255.0).round().astype(np.uint8)
                else:
                    frame = np.clip(frame, 0, 255).round().astype(np.uint8)
            else:
                frame = frame.astype(np.uint8, copy=False)

        if not frame.flags["C_CONTIGUOUS"]:
            frame = np.ascontiguousarray(frame)

    return frame if isinstance(frame, np.ndarray) and frame.ndim == 3 else None

def _load_calib(npz_path: Optional[str]):
    """camera_params.npz 로드: mtx, dist, newcameramtx, map1, map2, roi, fx, fy, cx, cy 등"""
    if not npz_path:
        return None
    try:
        d = np.load(npz_path)
        calib = {}
        for k in d.files:
            calib[k] = d[k]
        # 편의 키 보장
        if "newcameramtx" in calib:
            newK = calib["newcameramtx"]
            calib.setdefault("fx", float(newK[0, 0]))
            calib.setdefault("fy", float(newK[1, 1]))
            calib.setdefault("cx", float(newK[0, 2]))
            calib.setdefault("cy", float(newK[1, 2]))
        elif "mtx" in calib:
            K = calib["mtx"]
            calib.setdefault("fx", float(K[0, 0]))
            calib.setdefault("fy", float(K[1, 1]))
            calib.setdefault("cx", float(K[0, 2]))
            calib.setdefault("cy", float(K[1, 2]))
        return calib
    except Exception as e:
        print(f"[DistanceDetector] calib load failed: {e}")
        return None

def _undistort(frame: np.ndarray, map1, map2) -> np.ndarray:
    return cv2.remap(frame, map1, map2, interpolation=cv2.INTER_LINEAR)

def _z_from_bbox_height(H_real: float, pixel_h: float, fy: float) -> Optional[float]:
    """핀홀: Z = (H_real * fy) / pixel_h"""
    if pixel_h <= 1 or fy <= 0:
        return None
    return float(H_real * fy) / float(pixel_h)

def _z_from_ground_point(y_bottom: float, fy: float, cy: float, cam_h: float, pitch_rad: float) -> Optional[float]:
    """
    바닥 기반: alpha = atan((v - cy)/fy), Z ≈ cam_h / tan(alpha + pitch)
    - v: bbox 바닥 y좌표
    """
    if fy <= 0:
        return None
    alpha = math.atan((y_bottom - cy) / fy)
    denom = math.tan(alpha + pitch_rad)
    if abs(denom) < 1e-6:
        return None
    Z = cam_h / denom
    if Z < 0:
        return None
    return float(Z)

class ObjectDetector:
    """
    FrameBuffer + TensorRT YOLO + 카메라 내부 파라미터 기반 거리 추정
    - distance_mode: "object_height"(기본) | "ground_plane"
    - calib_npz에서 fx, fy, cx, cy 및 undistort map 사용(있다면)
    """
    def __init__(
        self,
        frame_buffer: FrameBuffer,
        model_path: str = "src/model/best_2_0_1_1.engine",
        calib_npz: str = "src/model/camera_params.npz",
        device: int = 0,
        imgsz: int = 640,
        conf: float = 0.3,
        iou: float = 0.2,
        distance_mode: str = "object_height",  # 또는 "ground_plane"
        # ground-plane 모드용 파라미터
        cam_h_m: float = 0.56,
        pitch_deg: float = 0.0,
        use_undistort: bool = True,
    ):
        self.frame_buffer = frame_buffer
        self.model = YOLO(model_path)   # TensorRT 엔진 로드
        self.device = device
        self.imgsz = imgsz
        self.conf = conf
        self.iou = iou
        self.distance_mode = distance_mode
        self.cam_h_m = cam_h_m
        self.pitch_rad = math.radians(pitch_deg)

        self.calib = _load_calib(calib_npz)
        self.use_undistort = use_undistort and (self.calib is not None and "map1" in self.calib and "map2" in self.calib)

        # 공유 데이터
        self.detected_info: List[Dict[str, Any]] = []
        self.lock = threading.Lock()

        self.thread = threading.Thread(target=self.run, daemon=True)
        self.running = False

    def start(self):
        if not self.running:
            self.running = True
            self.thread.start()

    def stop(self):
        self.running = False
        if self.thread.is_alive():
            self.thread.join(timeout=2.0)

    def get_latest_result(self) -> List[Dict[str, Any]]:
        with self.lock:
            return list(self.detected_info)

    def _fetch_latest_frame(self) -> Optional[np.ndarray]:
        self.frame_buffer.pop_old_but_keep_last()
        raw = self.frame_buffer.get_latest()
        if raw is None:
            return None
        frame = _to_bgr_uint8(raw)
        if frame is None:
            return None
        if self.use_undistort:
            try:
                frame = _undistort(frame, self.calib["map1"], self.calib["map2"])
            except Exception as e:
                # print("[DistanceDetector] undistort skipped:", e)
                pass
        return frame

    def run(self):
        # 내부 파라미터 확보(fx, fy, cx, cy)
        fy = None
        cy = None
        if self.calib is not None:
            fy = float(self.calib.get("fy", 0.0))
            cy = float(self.calib.get("cy", 0.0))

        while self.running:
            try:
                frame = self._fetch_latest_frame()
                if frame is None:
                    time.sleep(0.01)
                    continue

                H, W = frame.shape[:2]
                # 보정 파일이 없어서 fy/cy가 비었으면 이미지 중앙 근사
                if fy is None or fy <= 0:
                    # 최소 안전 장치(근사값): 수직 FOV를 모른다면 대략 49도 가정
                    fy = (H / 2.0) / math.tan(math.radians(49.0) / 2.0)
                if cy is None or cy <= 0:
                    cy = H / 2.0

                results = self.model.predict(
                    frame,
                    imgsz=self.imgsz,
                    conf=self.conf,
                    iou=self.iou,
                    device=self.device,
                    verbose=False,
                    agnostic_nms=True
                )

                detected: List[Dict[str, Any]] = []
                if results and len(results[0].boxes) > 0:
                    names = results[0].names
                    for b in results[0].boxes:
                        x1, y1, x2, y2 = b.xyxy[0].tolist()
                        conf = float(b.conf[0])
                        cls_id = int(b.cls[0])
                        label = names[cls_id] if cls_id in names else str(cls_id)

                        pixel_h = max(1.0, float(y2 - y1))
                        y_bottom = float(y2)

                        Z = None
                        if self.distance_mode == "object_height":
                            # 클래스별 실제 높이가 정의돼 있을 때만
                            H_real = HREAL.get(label)
                            if H_real is not None:
                                Z = _z_from_bbox_height(H_real, pixel_h, fy)
                        elif self.distance_mode == "ground_plane":
                            Z = _z_from_ground_point(y_bottom, fy, cy, self.cam_h_m, self.pitch_rad)

                        detected.append({
                            "bbox": [int(x1), int(y1), int(x2), int(y2)],
                            "confidence": conf,
                            "class_id": cls_id,
                            "class_name": label,
                            "distance_m": None if Z is None else float(round(Z, 2)),
                            "mode": self.distance_mode,
                            "intrinsics": {"fy": float(round(fy, 3)), "cy": float(round(cy, 3))},
                        })

                with self.lock:
                    self.detected_info = detected
                    # print(f"[DistanceDetector] {self.detected_info}")

            except Exception as e:
                print(f"[DistanceDetector] ERROR: {e}")
                time.sleep(0.05)

        print("[DistanceDetector] Stopped.")

# ================= ROS2 퍼블리셔 노드 =================

class ObjectDetectorNode(Node):
    def __init__(self):
        super().__init__('object_detector_node')

        # FrameBuffer 준비
        self.frame_buffer = FrameBuffer(maxlen=5)

        # 객체 탐지기 초기화
        self.detector = ObjectDetector(self.frame_buffer)
        self.detector.start()

        # 퍼블리셔
        self.pub = self.create_publisher(String, 'camera_detections', 10)

        # 타이머 (주기적으로 결과 발행)
        self.timer = self.create_timer(0.1, self.publish_detections)

    def publish_detections(self):
        results = self.detector.get_latest_result()
        self.get_logger().info(f"[DEBUG] Raw detection results: {results}")  # 👈 추가
        msg = String()
        msg.data = str(results)
        self.pub.publish(msg)

    def destroy_node(self):
        self.detector.stop()
        super().destroy_node()


def main(args=None):
    rclpy.init(args=args)
    node = ObjectDetectorNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
