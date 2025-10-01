#!/usr/bin/env python3
import json
import time
import threading
from queue import Queue, Empty
from contextlib import suppress

import rclpy
from rclpy.qos import QoSProfile, QoSReliabilityPolicy, QoSDurabilityPolicy
from std_msgs.msg import String

from src.sensors.frame_rename import FrameRename
from src.sensors.camera import CameraCapture
from src.comm.send_image_to_RPI import ImageSender
from src.model.object_detection import ObjectDetector
from src.utils.frame_buffer import FrameBuffer


def make_qos_latest():
    return QoSProfile(
        depth=1,
        reliability=QoSReliabilityPolicy.BEST_EFFORT,
        durability=QoSDurabilityPolicy.VOLATILE,
    )

def filter_for_mapper(dets):
    cleaned = []
    for d in dets or []:
        try:
            bbox = d.get("bbox")
            dist = d.get("distance_m")
            if (
                isinstance(bbox, (list, tuple))
                and len(bbox) == 4
                and dist is not None
                and float(dist) > 0.0
            ):
                x1, y1, x2, y2 = bbox
                cleaned.append({"bbox": [int(x1), int(y1), int(x2), int(y2)], "distance_m": float(dist)})
        except Exception:
            continue
    return cleaned

# --- 추가: 연결 실패 시 큐를 비워주는 더미 송신기 ---
class NullSender:
    """네트워크가 안 될 때 img_queue가 무한히 쌓여 블로킹되는 걸 방지."""
    def __init__(self, img_queue):
        self.img_queue = img_queue
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._run, daemon=True)

    def start(self):
        print("[NullSender] 활성화: 네트워크 송신 대신 큐 드레이닝 모드로 전환합니다.")
        self._th.start()

    def is_alive(self):
        return self._th.is_alive()

    def stop(self):
        self._stop.set()
        self._th.join(timeout=1.0)

    def _run(self):
        # 큐가 block을 유발하지 않도록 지속적으로 비워줌(폐기).
        while not self._stop.is_set():
            try:
                _ = self.img_queue.get(timeout=0.2)
                # 필요하면 여기서 디스크로 떨어뜨리는 등 대체 처리 가능
            except Empty:
                pass

def main():
    # ---- Camera / Buffer / Sender ----
    img_queue = Queue()  # rename_module이 put(block=True) 쓸 수 있어 drainer가 필요
    frame_buffer = FrameBuffer(maxsize=10)

    cam = CameraCapture(
        cam_index=0,
        interval=0.1,
        callback=None,
        frame_buffer=frame_buffer,
    )
    cam.start()

    # ---- Detector ----
    detector = ObjectDetector(frame_buffer=frame_buffer)
    detector.start()

    # ---- ROS2: detection publisher ----
    rclpy.init()
    node = rclpy.create_node("detection_publisher")
    det_pub = node.create_publisher(String, "camera_detections", make_qos_latest())

    # ---- Rename module (원래 흐름 유지) ----
    rename_module = FrameRename(img_queue, frame_buffer)

    # ---- ImageSender 시작(실패 시 NullSender로 폴백) ----
    conn = None
    try:
        conn = ImageSender(
            rpi_ip="192.168.100.2",
            port=9999,
            img_queue=img_queue,
        )
        conn.start()
        print("[ImageSender] 시작됨")
    except Exception as e:
        print(f"[ImageSender] 시작 실패({e!r}) -> NullSender로 전환합니다.")
        conn = NullSender(img_queue)
        conn.start()

    try:
        last_log_time = 0  # 로그 출력 주기 제어용
        LOG_INTERVAL = 10.0  # 1초마다 한 번만 출력

        while cam.is_alive():
            now = time.time()

            # 네트 전송 스레드 헬스체크
            if conn and not conn.is_alive():
                if not isinstance(conn, NullSender):
                    print("[ImageSender] 비정상 종료 감지 -> NullSender로 전환")
                    with suppress(Exception):
                        conn.stop()
                    conn = NullSender(img_queue)
                    conn.start()

            dets = detector.get_latest_result()

            # 기존 저장/전송 흐름 유지
            with suppress(Exception):
                rename_module.rename_and_save(dets)

            # Mapper 최소 JSON 퍼블리시
            payload = filter_for_mapper(dets)
            if payload:
                msg = String()
                msg.data = json.dumps(payload, ensure_ascii=False)
                det_pub.publish(msg)

                # ✅ 추가: run_drive용 경량 'detected' 퍼블리시 (class_name, distance_m)
            try:
                simple = []
                for d in dets or []:
                    cn = d.get("class_name")
                    dist = d.get("distance_m")
                    if isinstance(cn, str) and dist is not None:
                        simple.append({"class_name": cn, "distance_m": float(dist)})
                if simple:
                    s = String()
                    s.data = json.dumps(simple, ensure_ascii=False)
                    det_simple_pub.publish(s)
            except Exception:
                pass
            
            # 로그는 주기적으로만 출력
            if now - last_log_time >= LOG_INTERVAL:
                print(f"[Detection] {len(payload)} objects detected.")
                last_log_time = now

            time.sleep(0.05)


    except KeyboardInterrupt:
        print("종료중")

    finally:
        with suppress(Exception):
            node.destroy_publisher(det_pub)
            node.destroy_publisher(det_simple_pub)
            node.destroy_node()
        with suppress(Exception):
            rclpy.shutdown()

        with suppress(Exception):
            detector.stop()
        with suppress(Exception):
            cam.stop()
            cam.join()
        with suppress(Exception):
            if conn:
                conn.stop()

if __name__ == "__main__":
    main()
