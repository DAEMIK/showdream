#!/usr/bin/env python3
"""
run_drive.py

LiDAR 매핑 + 분석기 + 모터 제어 전체 실행 스크립트
(버튼 눌림 시에만 주행하도록 UDP 버튼 게이트 결합)
+ camera_detections 구독 → MapperNode.update_camera_detections 연동
+ MotorController 실패 시 더미 폴백(프로세스 종료 방지)
"""

import json
import time
import socket
import threading
import os
from contextlib import suppress

import rclpy
from rclpy.node import Node
from rclpy.executors import MultiThreadedExecutor
from rclpy.qos import QoSProfile, QoSReliabilityPolicy, QoSDurabilityPolicy
from std_msgs.msg import String, Bool

from src.core.perception.mapper import MapperNode
from src.core.control.drive_controller import MotorController  # 실제 환경이면 성공
from src.core.perception.analyzer import AnalyzerNode
from src.core.perception.nearest_object import NearestObject
from src.utils.TTS_announcer import TTSPlayer
# ====== 설정 ======
LISTEN_IP = "0.0.0.0"
LISTEN_PORT = 5005
ALLOWED_SENDER = None  # 특정 발신 IP만 허용하려면 "192.168.0.20"
BUTTON_IDLE_TIMEOUT = 300.0  # 초. 이 시간 동안 신호 없으면 False 처리

# 버튼 눌림/뗌으로 해석할 키워드(소문자 기준)
BTN_DOWN_TOKENS = {"down", "press", "pressed", "1", "true", "on", "move", "forward"}
BTN_UP_TOKENS   = {"up", "release", "released", "0", "false", "off", "stop"}
BACKWARD_SPEED = 0.6


def gpio_fallback_cleanup():
    """MotorController 실패 시 GPIO 직접 cleanup 시도."""
    GPIO = None
    with suppress(Exception):
        import Jetson.GPIO as GPIO  # 젯슨
    if GPIO is None:
        with suppress(Exception):
            import RPi.GPIO as GPIO  # 라즈베리
    if GPIO:
        with suppress(Exception):
            GPIO.cleanup()

def _play_mp3(filepath: str):
    os.system(f'mpg123 "{filepath}" >/dev/null 2>&1')

# ====== UDP 버튼 수신 노드 ======
class ButtonUDPNode(Node):
    """
    UDP로 버튼 상태를 수신해 'drive_enable' (std_msgs/Bool)로 퍼블리시.
    """
    def __init__(self):
        super().__init__('button_udp_node')

        qos = QoSProfile(
            depth=1,
            reliability=QoSReliabilityPolicy.BEST_EFFORT,
            durability=QoSDurabilityPolicy.VOLATILE
        )
        self.pub = self.create_publisher(Bool, 'drive_enable', qos)

        # UDP 소켓 (논블로킹)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((LISTEN_IP, LISTEN_PORT))
        self.sock.setblocking(False)
        self.get_logger().info(f"[ButtonUDP] listening on {LISTEN_IP}:{LISTEN_PORT}")

        self._drive_enabled = False
        self._last_seen = 0.0

        # 주기적으로 소켓 폴링 + 타임아웃 체크
        self.create_timer(0.02, self._poll_udp)        # 50Hz 폴링
        self.create_timer(0.10, self._check_timeout)   # 10Hz 타임아웃 체크

    def _publish_state(self, enabled: bool):
        if enabled != self._drive_enabled:
            self._drive_enabled = enabled
            msg = Bool(data=enabled)
            self.pub.publish(msg)
            self.get_logger().info(f"[ButtonUDP] drive_enable -> {enabled}")

    def _poll_udp(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(1024)
            except BlockingIOError:
                break
            except Exception as e:
                self.get_logger().warn(f"[ButtonUDP] recv error: {e}")
                break

            sender_ip, _ = addr
            if ALLOWED_SENDER and sender_ip != ALLOWED_SENDER:
                continue

            raw = data.decode("utf-8", errors="ignore").strip().lower()
            self.get_logger().debug(f"[ButtonUDP] from {addr}: {raw}")

            pressed = None
            if raw in BTN_DOWN_TOKENS:
                pressed = True
            elif raw in BTN_UP_TOKENS:
                pressed = False

            if pressed is not None:
                self._last_seen = time.time()
                self._publish_state(pressed)

    def _check_timeout(self):
        # 신호가 끊기면 안전하게 정지(=False)
        if self._drive_enabled and (time.time() - self._last_seen) > BUTTON_IDLE_TIMEOUT:
            self.get_logger().warn("[ButtonUDP] idle timeout; auto STOP")
            self._publish_state(False)

    def destroy_node(self):
        with suppress(Exception):
            self.sock.close()
        super().destroy_node()


# ====== 모터 실행 노드 (더미 폴백 포함) ======
class DummyServo:
    def __init__(self, default_angle=135):
        self.angle = default_angle

class DummyMotor:
    def __init__(self, default_angle=135):
        self.default_angle = default_angle
        self.servo = DummyServo(default_angle)
    def forward(self, speed=1.0):
        pass
    def backward(self, speed=0.5):
        pass
    def stop(self):
        pass
    def cleanup(self):
        pass

class MotorExecutor(Node):
    """
    Analyzer의 move_cmd를 받되 drive_enable이 True일 때만 동작.
    MotorController 초기화 실패 시 DummyMotor로 폴백(프로세스 종료 방지).
    + back_* 계열(back_and_turn, back_left, back_right) 명령은
      엣지 트리거 + 비동기 1회 TTS + 타임박스 방식으로 실행 후 자동 정지.
    """
    def __init__(self):
        super().__init__('motor_executor')

        self.is_dummy = False
        try:
            self.motor = MotorController()
            self.get_logger().info("[Motor] initialized.")
        except Exception as e:
            self.get_logger().error(f"[Motor] init failed, fallback to dummy: {e}")
            gpio_fallback_cleanup()
            self.motor = DummyMotor()
            self.is_dummy = True

        self.latest_cmd = "stop"
        self.drive_enabled = False

        qos_latest = QoSProfile(
            depth=1,
            reliability=QoSReliabilityPolicy.BEST_EFFORT,
            durability=QoSDurabilityPolicy.VOLATILE
        )

        self.create_subscription(String, 'move_cmd', self._cmd_callback, qos_latest)
        self.create_subscription(Bool, 'drive_enable', self._gate_callback, qos_latest)

        # 모터 실행 주기
        self.create_timer(0.05, self._run_motor_command)  # 20Hz

        if self.is_dummy:
            self.get_logger().warn("[Motor] running in DUMMY mode (no GPIO).")


        # --- 추가: 동작/발화 상태 관리 ---
        self._prev_cmd = "stop"
        self._bt_until = 0.0          # back_and_turn 동작 종료 시각(epoch)
        self._next_tts_ok_at = 0.0    # TTS 재발화 가능 시각(epoch)
        self._tts_lock = threading.Lock()
        self._tts_busy = False
        self.tts = TTSPlayer()
    def _cmd_callback(self, msg: String):
        self.latest_cmd = msg.data.strip().lower()
        self.get_logger().info(f"[MOVE_CMD] {self.latest_cmd}")

    def _gate_callback(self, msg: Bool):
        self.drive_enabled = bool(msg.data)
        self.get_logger().info(f"[GATE] drive_enabled = {self.drive_enabled}")

    # --- 비동기 1회 재생 (블로킹 방지) ---
    def _play_once(self, key: str):
        """AUDIO_MAP[key] 파일을 비동기로 1회 재생"""
        if self._tts_busy:
            return
        filename = AUDIO_MAP.get(key)
        if not filename:
            return
        filepath = os.path.join(AUDIO_DIR, filename)

        def run():
            with self._tts_lock:
                self._tts_busy = True
                try:
                    _play_mp3(filepath)
                finally:
                    self._tts_busy = False

        threading.Thread(target=run, daemon=True).start()

    def _run_motor_command(self):
        now = time.time()

        # 게이트 OFF면 무조건 정지
        if not self.drive_enabled:
            self.motor.stop()
            self._prev_cmd = self.latest_cmd
            return

        # 게이트 ON일 때만 Analyzer 명령 수행
        cmd = self.latest_cmd

        if cmd == "forward":
            self.motor.servo.angle = getattr(self.motor, "default_angle", 135)
            self.motor.forward(0.25)
            self.tts.play("go")

        elif cmd == "left":
            default_angle = getattr(self.motor, "default_angle", 135)
            target_angle = max(default_angle - 40, 90)
            self.motor.servo.angle = target_angle
            self.motor.forward(0.5)

        elif cmd == "right":
            default_angle = getattr(self.motor, "default_angle", 135)
            target_angle = min(default_angle + 40, 180)
            self.motor.servo.angle = target_angle
            self.motor.forward(0.5)

        elif cmd == "back_and_turn":

            # 엣지 트리거: 방금 막 back_and_turn으로 바뀐 순간만 1회 실행
            if self._prev_cmd != "back_and_turn":
                self.motor.servo.angle = getattr(self.motor, "default_angle", 135)
                self.motor.backward(BACKWARD_SPEED)
                self._bt_until = now + 2  # 후진 유지 시간(필요시 조정)

                # TTS는 비동기로 1회만, 쿨다운 안에선 재발화 금지
                if now >= self._next_tts_ok_at:
                    self._next_tts_ok_at = now + 2.5  # TTS 쿨다운(필요시 조정)

            # 진행 중이면 후진 유지
            elif now < self._bt_until:
                self.motor.backward(BACKWARD_SPEED)
            else:
                # 동작 끝: 정지하고 명령 초기화
                self.motor.stop()
                self.motor.servo.angle = getattr(self.motor, "default_angle", 135)
                self.latest_cmd = "stop"

        # # === 추가: 좌/우 후진 명령 ===
        # elif cmd == "back_left":
        #     default_angle = getattr(self.motor, "default_angle", 135)
        #     target_angle = max(default_angle - 40, 90)

        #     if self._prev_cmd != "back_left":
        #         self.motor.servo.angle = target_angle
        #         self.motor.backward(BACKWARD_SPEED)
        #         self._bt_until = now + 5  # 필요시 조정
        #         if now >= self._next_tts_ok_at:
        #             self._speak_once_async(self.tts.speak_front_object)
        #             self._next_tts_ok_at = now + 2.5
        #     elif now < self._bt_until:
        #         self.motor.servo.angle = target_angle
        #         self.motor.backward(BACKWARD_SPEED)
        #     else:
        #         self.motor.stop()
        #         self.motor.servo.angle = default_angle
        #         self.latest_cmd = "stop"

        # elif cmd == "back_right":
        #     default_angle = getattr(self.motor, "default_angle", 135)
        #     target_angle = min(default_angle + 40, 180)

        #     if self._prev_cmd != "back_right":
        #         self.motor.servo.angle = target_angle
        #         self.motor.backward(BACKWARD_SPEED)
        #         self._bt_until = now + 5  # 필요시 조정
        #         if now >= self._next_tts_ok_at:
        #             self._speak_once_async(self.tts.speak_front_object)
        #             self._next_tts_ok_at = now + 2.5
        #     elif now < self._bt_until:
        #         self.motor.servo.angle = target_angle
        #         self.motor.backward(BACKWARD_SPEED)
        #     # 진행 중이면 후진 유지
        #     elif now < self._bt_until:
        #         self.motor.backward(BACKWARD_SPEED)
        else:
            # 동작 끝: 정지하고 명령 초기화
            self.motor.stop()
            self.motor.servo.angle = getattr(self.motor, "default_angle", 135)
            self.latest_cmd = "stop"


        # 마지막에 이전 명령 갱신
        self._prev_cmd = cmd

    def shutdown(self):
        with suppress(Exception):
            self.motor.stop()
        with suppress(Exception):
            self.motor.cleanup()
            self.get_logger().info("[Motor] cleanup done.")


# ====== 카메라 탐지 구독 → Mapper 연결 브리지 ======
class CameraDetSubscriber(Node):
    """
    std_msgs/String(JSON) 형태의 'camera_detections' 토픽을 구독하여
    MapperNode.update_camera_detections()로 전달.
    허용 스키마:
      A) {"bbox":[x1,y1,x2,y2], "distance_m": float, "class_name": str?}
      B) {"x1":..,"y1":..,"x2":..,"y2":.., "distance_m": float, "class_name": str?}
      C) {"bbox":{"xmin":..,"ymin":..,"xmax":..,"ymax":..}, "distance": float, ...}
    """
    def __init__(self, mapper_node: MapperNode, nearest_obj):
        super().__init__('camera_det_sub')
        self.mapper_node = mapper_node
        self.nearest_obj = nearest_obj

        qos_latest = QoSProfile(
            depth=1,
            reliability=QoSReliabilityPolicy.BEST_EFFORT,
            durability=QoSDurabilityPolicy.VOLATILE
        )
        self.create_subscription(String, 'camera_detections', self._cb, qos_latest)
        self.get_logger().info("[CameraDetSubscriber] Subscribed to 'camera_detections'")

    def _parse_one(self, d):
        """들어오는 dict 한 개를 (bbox[4], distance_m, class_name?)으로 정규화.
        실패 시 (None, None, None) 반환."""
        if not isinstance(d, dict):
            return None, None, None

        # 1) distance 키들 탐색
        dist = d.get("distance_m", d.get("distance", d.get("dist")))
        try:
            dist = float(dist)
        except Exception:
            dist = None

        # 2) bbox 여러 형태 지원
        bbox = None
        if isinstance(d.get("bbox"), (list, tuple)) and len(d["bbox"]) == 4:
            bbox = d["bbox"]
        elif isinstance(d.get("bbox"), dict):
            bx = d["bbox"]
            keys = ("xmin","ymin","xmax","ymax")
            if all(k in bx for k in keys):
                bbox = [bx["xmin"], bx["ymin"], bx["xmax"], bx["ymax"]]
        else:
            # 평평한 키 셋
            keys = ("x1","y1","x2","y2")
            if all(k in d for k in keys):
                bbox = [d["x1"], d["y1"], d["x2"], d["y2"]]

        # 3) class_name은 있으면 유지, 없어도 통과
        cls_name = d.get("class_name") if isinstance(d.get("class_name"), str) else None

        # 4) 정규화/검증
        if bbox is None or dist is None or dist <= 0:
            return None, None, None
        try:
            x1, y1, x2, y2 = map(int, bbox)
            return [x1, y1, x2, y2], float(dist), cls_name
        except Exception:
            return None, None, None

    def _cb(self, msg: String):
        drop_missing_bbox = 0
        drop_bad_dist = 0
        cleaned = []

        try:
            data = json.loads(msg.data)
            if not isinstance(data, list):
                self.get_logger().warn("[CameraDetSubscriber] payload가 list가 아님")
                return

            for d in data:
                bbox, dist, cls = self._parse_one(d)
                if bbox is None or dist is None:
                    # 드롭 이유 추적
                    if isinstance(d, dict):
                        # bbox 판단
                        has_bbox = (
                            (isinstance(d.get("bbox"), (list, tuple)) and len(d["bbox"]) == 4) or
                            (isinstance(d.get("bbox"), dict) and all(k in d["bbox"] for k in ("xmin","ymin","xmax","ymax"))) or
                            all(k in d for k in ("x1","y1","x2","y2"))
                        )
                        if not has_bbox:
                            drop_missing_bbox += 1
                        else:
                            drop_bad_dist += 1
                    continue

                cleaned.append({
                    "bbox": bbox,
                    "distance_m": dist,
                    # Mapper는 class_name이 없어도 동작하므로 필요 시만 사용
                    "class_name": cls if cls is not None else "unknown",
                })

            # 전달
            self.mapper_node.update_camera_detections(cleaned)
            self.get_logger().info(
                f"[CameraDetSubscriber] parsed {len(cleaned)} objs "
                f"(drop_bbox={drop_missing_bbox}, drop_dist={drop_bad_dist})"
            )
            # NearestObject에도 전달
            self.nearest_obj.update(cleaned)

            # 디버그: 최초 항목 미리보기
            if data:
                with suppress(Exception):
                    self.get_logger().debug(f"[CameraDetSubscriber] sample raw: {json.dumps(data[0])[:300]}")

        except Exception as e:
            self.get_logger().warn(f"[CameraDetSubscriber] parse error: {e}")

class DetectedSubscriber(Node):
    """
    std_msgs/String(JSON) 형태의 'detected' 토픽을 구독하여
    run_drive 측에서 경량 탐지 이벤트를 활용할 수 있게 한다.
    JSON 예: [{"class_name":"person","distance_m":1.9}, ...]
    """
    def __init__(self):
        super().__init__('detected_subscriber')
        qos_latest = QoSProfile(
            depth=1,
            reliability=QoSReliabilityPolicy.BEST_EFFORT,
            durability=QoSDurabilityPolicy.VOLATILE
        )
        self.create_subscription(String, 'detected', self._cb, qos_latest)
        self.get_logger().info("[DetectedSubscriber] Subscribed to 'detected'")

    def _cb(self, msg: String):
        try:
            arr = json.loads(msg.data)
            if not isinstance(arr, list):
                return
            # 여기서 원하는 후처리를 연결하세요.
            # 예: 가장 가까운 위험 객체가 일정 임계 이하이면 Analyzer나 TTS 트리거 등
            nearest = None
            for d in arr:
                if not isinstance(d, dict):
                    continue
                dist = d.get("distance_m")
                if dist is None:
                    continue
                nearest = d if nearest is None or dist < nearest.get("distance_m", 1e9) else nearest
            if nearest:
                self.get_logger().info(
                    f"[Detected] nearest: {nearest.get('class_name')} @ {nearest.get('distance_m')} m")
        except Exception as e:
            self.get_logger().warn(f"[DetectedSubscriber] parse error: {e}")
    
def main():
    rclpy.init()
    
    tts = TTSPlayer(cooldown_sec=2.5, allow_overlap=False)
    nearest = NearestObject(on_change=lambda now, prev: None)

    # 노드 초기화
    mapper_node = MapperNode()
    analyzer_node = AnalyzerNode(nearest_obj=nearest)
    button_node = ButtonUDPNode()
    motor_node = MotorExecutor()
    cam_sub_node = CameraDetSubscriber(mapper_node, nearest)
    detected_sub_node = DetectedSubscriber()
    
    executor = MultiThreadedExecutor()
    executor.add_node(mapper_node)
    executor.add_node(analyzer_node)
    executor.add_node(button_node)
    executor.add_node(motor_node)
    executor.add_node(cam_sub_node)
    executor.add_node(detected_sub_node)

    try:
        executor.spin()
    except KeyboardInterrupt:
        print("\n[INFO] 전체 노드 종료됨 (KeyboardInterrupt)")
    finally:
        motor_node.shutdown()
        for n in (mapper_node, analyzer_node, button_node, motor_node, cam_sub_node, detected_sub_node):
            with suppress(Exception):
                n.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
