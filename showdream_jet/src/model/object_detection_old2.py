import threading
import time
from typing import List, Dict, Any, Optional
import math
import numpy as np
import cv2
from ultralytics import YOLO

from src.utils.frame_buffer import FrameBuffer

# ==== 클래스별 실제 높이(m) ==== 
HREAL = {
    "aircon":      2.00,
    "bag":         0.25,
    "box":         0.35,
    "cabinet":     1.60,
    "chair":       0.70,
    "desk":        0.75,
    "door":        2.15,
    "firehydrant": 0.45,
    "laptop":      0.35,
    "person":      1.70,
    "shelf":       1.20,
    "shoes":       0.09,
    "sofa":        0.80,
    "standingtv":  1.20,
    "table":       0.50,
}

# 지면 접촉 가능성이 높은 클래스
GROUND_LIKE = {
    "person","chair","desk","table","sofa","shelf","box","cabinet","door","standingtv","shoes"
}

# ===== 유틸 =====
def _to_bgr_uint8(frame) -> Optional[np.ndarray]:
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
    if not npz_path:
        return None
    try:
        d = np.load(npz_path)
        calib = {}
        for k in d.files:
            calib[k] = d[k]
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
    if pixel_h <= 1 or fy <= 0:
        return None
    return float(H_real * fy) / float(pixel_h)

def _z_from_ground_point(y_bottom: float, fy: float, cy: float, cam_h: float, pitch_deg: float) -> Optional[float]:
    theta = math.radians(pitch_deg)
    v = (y_bottom - cy) / fy
    denom = math.sin(theta) + v * math.cos(theta)
    if abs(denom) < 1e-6:
        return None
    Z = cam_h / denom
    if Z < 0:
        return None
    return float(Z)

def _is_partial_crop(box, w, h, tol=2):
    x1,y1,x2,y2 = box
    return (x1 <= tol) or (y1 <= tol) or (x2 >= w - tol) or (y2 >= h - tol)

# === 간단 트래킹 ===
TRACKS = {}
NEXT_ID = 0

def _iou_xyxy(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = iw * ih
    if inter <= 0: return 0.0
    area_a = (ax2-ax1)*(ay2-ay1)
    area_b = (bx2-bx1)*(by2-by1)
    union = area_a + area_b - inter
    return inter/union if union > 0 else 0.0

def assoc_and_smooth(meas_list, iou_thr=0.3, alpha=0.25):
    global NEXT_ID
    used = set()
    out = []
    now = time.time()
    for k in list(TRACKS.keys()):
        tr = TRACKS[k]
        best = (-1.0, None, None)
        for i, m in enumerate(meas_list):
            if i in used: continue
            cls, Zm, box, conf = m
            if cls != tr["cls"]: continue
            iou = _iou_xyxy(box, tr["box"])
            if iou > best[0]:
                best = (iou, i, m)
        if best[0] >= iou_thr:
            _, i, m = best
            used.add(i)
            cls, Zm, box, conf = m
            Zs = alpha*Zm + (1-alpha)*tr["Z"]
            tr.update({"Z":Zs, "box":box, "cls":cls, "t":now})
            out.append((cls, Zs, box, conf))
        else:
            if now - tr["t"] > 1.0:
                del TRACKS[k]
    for i, m in enumerate(meas_list):
        if i in used: continue
        cls, Zm, box, conf = m
        TRACKS[(cls, NEXT_ID)] = {"Z":Zm,"box":box,"cls":cls,"t":now}
        out.append((cls, Zm, box, conf))
        NEXT_ID += 1
    return out

class ObjectDetector:
    def __init__(
        self,
        frame_buffer: FrameBuffer,
        model_path: str = "src/model/old_engine_files/best_2_0_1_0.engine",
        calib_npz: str = "src/model/camera_params.npz",
        device: int = 0,
        imgsz: int = 640,
        conf: float = 0.35,
        iou: float = 0.5,
        distance_mode: str = "auto",  # "ground" 우선, 실패시 height
        cam_h_m: float = 0.56,
        pitch_deg: float = -5.0,
        use_undistort: bool = True,
    ):
        self.frame_buffer = frame_buffer
        self.model = YOLO(model_path)
        self.device = device
        self.imgsz = imgsz
        self.conf = conf
        self.iou = iou
        self.distance_mode = distance_mode
        self.cam_h_m = cam_h_m
        self.pitch_deg = pitch_deg

        self.calib = _load_calib(calib_npz)
        self.use_undistort = use_undistort and self.calib and "map1" in self.calib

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

    def _fetch_latest_frame(self):
        self.frame_buffer.pop_old_but_keep_last()
        raw = self.frame_buffer.get_latest()
        frame = _to_bgr_uint8(raw)
        if frame is None: return None
        if self.use_undistort:
            try:
                frame = _undistort(frame, self.calib["map1"], self.calib["map2"])
            except Exception as e:
                print("[Detector] undistort fail:", e)
        return frame

    def run(self):
        fy = self.calib.get("fy") if self.calib else None
        cy = self.calib.get("cy") if self.calib else None
        while self.running:
            try:
                frame = self._fetch_latest_frame()
                if frame is None:
                    time.sleep(0.01)
                    continue
                H,W = frame.shape[:2]
                if fy is None or fy <= 0:
                    fy = (H/2)/math.tan(math.radians(49)/2)
                if cy is None or cy <= 0:
                    cy = H/2
                res = self.model.predict(frame, imgsz=self.imgsz,
                                         conf=self.conf, iou=self.iou,
                                         device=self.device,
                                         verbose=False, agnostic_nms=True)[0]
                meas=[]
                for b in res.boxes:
                    x1,y1,x2,y2 = b.xyxy[0].tolist()
                    conf=float(b.conf.item())
                    cls_id=int(b.cls.item())
                    label=res.names[cls_id] if cls_id in res.names else str(cls_id)
                    if _is_partial_crop((x1,y1,x2,y2), W,H): continue
                    Z=None
                    if label in GROUND_LIKE:
                        Z=_z_from_ground_point(y2, fy, cy, self.cam_h_m, self.pitch_deg)
                    if Z is None:
                        H_real=HREAL.get(label)
                        if H_real: Z=_z_from_bbox_height(H_real, y2-y1, fy)
                    if Z is None or not np.isfinite(Z) or Z<=0 or Z>20: continue
                    meas.append((label, Z, [int(x1),int(y1),int(x2),int(y2)], conf))
                smoothed=assoc_and_smooth(meas)
                detected=[{"bbox":box,"confidence":conf,"class_name":cls,"distance_m":round(Z,2)}
                          for (cls,Z,box,conf) in smoothed]
                with self.lock:
                    self.detected_info=detected
                    print("[Detector]",detected)
            except Exception as e:
                print("[Detector] ERROR:",e)
                time.sleep(0.05)
        print("[Detector] Stopped.")

