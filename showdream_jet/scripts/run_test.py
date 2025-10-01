#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_test.py — 통합 실행 스크립트 (lidar, motor, udp_button, detection 포함)
"""
import sys


def run_lidar():

    # run_move.py
    # LiDAR 매핑만 단독 실행
    
    import rclpy
    from rclpy.executors import MultiThreadedExecutor
    from src.core.perception.mapper import MapperNode
    
    def main():
        rclpy.init()
        mapper = MapperNode()
        executor = MultiThreadedExecutor()
        executor.add_node(mapper)
        try:
            executor.spin()
        except KeyboardInterrupt:
            pass
        finally:
            try:
                mapper.destroy_node()
            finally:
                rclpy.shutdown()
    
    if __name__ == '__main__':
        main()



def run_motor():

    """
    run_motor.py: 디바이스의 모터 구동을 확인할 수 있습니다.
    
    Author: 김대현
    Date: 2025-07-25
    """
    
    try:
        import time
        from src.core.control.drive_controller import MotorController
    except ImportError as e:
        raise ImportError(f"[FATAL] 모듈 로드 실패: {e}")
    
    
    UNIT_RUN_TIME = 1 # 1초씩 메소드 실행
    UNIT_TIME = 3
    mc = MotorController()
    
    import time as _t
    _t.sleep(UNIT_RUN_TIME)
    mc.forward(0.3)
    _t.sleep(UNIT_TIME)
    mc.backward(0.3)
    _t.sleep(UNIT_TIME)
    mc.forward(0.3)
    mc.left(45)
    _t.sleep(UNIT_RUN_TIME)
    mc.right(45)
    _t.sleep(UNIT_RUN_TIME)
    mc.cleanup()



def run_udp_button():

    #!/usr/bin/env python3
    """
    UDP 수신 → MotorController 전/후진/정지
    - 그냥 python 실행하면 됨. 어떤 상황이든 죽지 않고 동작:
      * MotorController import/init 성공: 실제 모터 제어
      * 실패: 자동 DRY-RUN(신호만 로그)
    - 시스템의 /dev/i2c-* 버스를 자동 스캔하여 0x40 장치 시도
    - Ctrl+C/SIGTERM 시 안전 종료
    """
    
    import glob
    import socket
    import sys as _sys
    import signal
    import time
    from typing import Optional
    
    LISTEN_IP = "0.0.0.0"
    LISTEN_PORT = 5005
    DEFAULT_ADDR = 0x40
    BACKWARD_SPEED = 0.35
    ENABLE_ACK = False   # 필요하면 True
    
    # --- 공통 종료 처리 ---
    def cleanup_all(sock: Optional[socket.socket], motor, dry_run: bool, code: int = 0):
        try:
            if (not dry_run) and (motor is not None):
                try:
                    motor.stop()
                except Exception:
                    pass
                try:
                    motor.cleanup()
                    print("[Receiver] MotorController.cleanup() done.")
                except Exception:
                    pass
        finally:
            try:
                if sock:
                    sock.close()
            except Exception:
                pass
            _sys.exit(code)
    
    # --- MotorController 자동 준비 ---
    def init_motor_autoscan():
        """
        MotorController import하고, 가능한 /dev/i2c-* 버스를 자동으로 시도.
        성공 시 (motor, False), 실패 시 (None, True[DRY]) 반환.
        """
        # 1) 지연 import (모듈이 깨져도 여기서만 실패하게)
        try:
            from src.core.control.drive_controller import MotorController
        except Exception as e:
            print(f"[Receiver] MotorController import failed → DRY-RUN: {e}")
            return None, True
    
        # 2) 기본 생성 먼저 시도 (모듈이 내부적으로 버스/주소를 잘 잡는 경우)
        try:
            m = MotorController()
            print("[Receiver] MotorController initialized (default).")
            return m, False
        except Exception as e:
            print(f"[Receiver] default init failed: {e}")
    
        # 3) 시스템에 있는 i2c 버스 자동 스캔
        bus_paths = sorted(glob.glob("/dev/i2c-*"))
        bus_numbers = []
        for p in bus_paths:
            try:
                bus_numbers.append(int(p.split("-")[-1]))
            except Exception:
                pass
    
        # 순차 시도
        last_err = None
        for bus in bus_numbers:
            try:
                m = MotorController(i2c_bus=bus, i2c_addr=DEFAULT_ADDR)
                print(f"[Receiver] MotorController initialized on /dev/i2c-{bus} addr 0x{DEFAULT_ADDR:02x}")
                return m, False
            except Exception as e:
                print(f"[Receiver] try /dev/i2c-{bus} failed: {e}")
                last_err = e
    
        print(f"[Receiver] No I2C device found at 0x{DEFAULT_ADDR:02x} on {bus_numbers} → DRY-RUN")
        return None, True
    
    def main():
        motor, dry_run = init_motor_autoscan()
    
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((LISTEN_IP, LISTEN_PORT))
        print(f"[Receiver] UDP listening on {LISTEN_IP}:{LISTEN_PORT} (dry_run={dry_run})")
    
        def _sig_handler(*_):
            cleanup_all(sock, motor, dry_run, code=0)
    
        signal.signal(signal.SIGINT, _sig_handler)
        signal.signal(signal.SIGTERM, _sig_handler)
    
        try:
            while True:
                data, addr = sock.recvfrom(1024)
                sender_ip, sender_port = addr
                msg = data.decode("utf-8", errors="ignore").strip()
                low = msg.lower()
                print(f"[Receiver] from {addr}: {msg}")
    
                if ENABLE_ACK:
                    try:
                        sock.sendto(f"ACK:{msg}".encode("utf-8"), addr)
                    except Exception:
                        pass
    
                if dry_run:
                    # 모터 없이 신호만 확인
                    if low in ("move", "forward"):
                        print("[Receiver][DRY] -> FORWARD")
                    elif low in ("back", "backward"):
                        print(f"[Receiver][DRY] -> BACKWARD ({BACKWARD_SPEED})")
                    else:
                        print("[Receiver][DRY] -> STOP")
                    continue
    
                # 실제 구동
                try:
                    if low in ("move", "forward"):
                        motor.servo.angle = motor.default_angle
                        motor.forward()
                        print("[Receiver] -> FORWARD")
                    elif low in ("back", "backward"):
                        motor.servo.angle = motor.default_angle
                        motor.backward(BACKWARD_SPEED)
                        print(f"[Receiver] -> BACKWARD ({BACKWARD_SPEED})")
                    else:
                        motor.stop()
                        print("[Receiver] -> STOP")
                except Exception as e:
                    # 실행 중 오류 발생 시 즉시 DRY-RUN으로 다운그레이드
                    print(f"[Receiver] Motor runtime error → switch to DRY-RUN: {e}")
                    dry_run = True
    
        except KeyboardInterrupt:
            pass
        finally:
            cleanup_all(sock, motor, dry_run, code=0)
    
    if __name__ == "__main__":
        main()


def run_detection():
    """
    run_detection.py 내용을 import 없이 인라인하여 동작.
    카메라 캡처 → 객체 탐지 → ROS2 String 퍼블리시(camera_detections) → 이미지 송신(실패 시 NullSender)
    """
    import json
    import time
    import threading
    from queue import Queue, Empty
    from contextlib import suppress

    # 지연 임포트 (외부 의존성 실패 시 다른 메뉴에는 영향 없도록)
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
            while not self._stop.is_set():
                try:
                    _ = self.img_queue.get(timeout=0.2)
                except Empty:
                    pass

    # === 원본 main() 바디를 그대로 실행 ===
    img_queue = Queue()
    frame_buffer = FrameBuffer(maxsize=10)

    cam = CameraCapture(
        cam_index=0,
        interval=0.1,
        callback=None,
        frame_buffer=frame_buffer,
    )
    cam.start()

    detector = ObjectDetector(frame_buffer=frame_buffer)
    detector.start()

    rclpy.init()
    node = rclpy.create_node("detection_publisher")
    det_pub = node.create_publisher(String, "camera_detections", make_qos_latest())

    rename_module = FrameRename(img_queue, frame_buffer)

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
        LOG_INTERVAL = 1.0  # 1초마다 한 번만 출력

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



def main():
    targets = {
        "1": ("lidar", run_lidar),
        "2": ("motor", run_motor),
        "3": ("udp_button", run_udp_button),
        "4": ("detection", run_detection),
    }
    print("=== 실행 가능 대상 목록 ===")
    print("1. lidar")
    print("2. motor")
    print("3. udp_button")
    print("4. detection")
    choice = input("\n어떤 테스트를 하고 싶습니까? (번호 또는 이름 입력): ").strip()
    for num, (name, func) in targets.items():
        if choice == num or choice == name:
            func()
            return
    print("[ERROR] 잘못된 입력입니다.")


if __name__ == '__main__':
    main()
