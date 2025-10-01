#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MapperNode with LiDAR + Camera Object Detection integration.
- 카메라 bbox + distance_m를 각도 구간으로 변환하여 occupancy grid에 매핑
- 객체 탐지 깜빡임 방지를 위해 '점유 유지 시간(hold)' 적용 (기본 0.5초)
- 수평 FOV: 58°, 이미지 가로: 1280 px
- occupancy grid 해상도 기본 CELL_SIZE_M
- 카메라 거리 보정(cam_distance_bias_m) 기본 +1.75 m
- 수신 확인:
  1) update_camera_detections() 진입 시 즉시 로그 (0개여도 "0개 받음" 출력)
  2) 3초 주기 워치독 로그
  3) 5초 주기 하트비트 로그
"""

import math
from typing import List, Dict, Any, Optional, Tuple

import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.logging import LoggingSeverity
from nav_msgs.msg import OccupancyGrid, MapMetaData

from src.core.control.lidar_controller import YDLidarNode  # 기존 구조 유지

# ===== 카메라/맵 파라미터 =====
CAM_FOV_DEG = 58.0     # 수평 화각 (deg)
CAM_IMG_WIDTH = 1280   # 이미지 가로 픽셀
CELL_SIZE_M = 0.1      # 기본 해상도 (m/셀)


class MapperNode(Node):
    def __init__(self):
        super().__init__('mapper_node')

        # 로그 레벨 (INFO 이상 보장)
        self.get_logger().set_level(LoggingSeverity.INFO)

        # ---- 맵 크기 및 해상도 ----
        self.declare_parameter('map_size', 200)
        self.declare_parameter('resolution', CELL_SIZE_M)
        self.map_size: int = int(self.get_parameter('map_size').value)
        self.resolution: float = float(self.get_parameter('resolution').value)

        # ---- 전방 방향 파라미터 ----
        self.declare_parameter('orientation', 'right')
        self.orientation: str = self.get_parameter('orientation').value.lower()
        if self.orientation not in ('up', 'right', 'down', 'left'):
            self.get_logger().warn(f"[Mapper] 잘못된 orientation='{self.orientation}' → 'right'로 대체")
            self.orientation = 'right'

        # ---- 카메라 거리 보정 (+1.75 m 기본 표기, 파라미터 기본값은 -1.5로 유지) ----
        self.declare_parameter('cam_distance_bias_m', 6)
        self.cam_distance_bias_m: float = float(self.get_parameter('cam_distance_bias_m').value)

        # ---- 카메라 점유 유지(안티-깜빡임) ----
        self.declare_parameter('camera_hold_seconds', 0.5)
        self.camera_hold_seconds: float = float(self.get_parameter('camera_hold_seconds').value)

        # 로봇 위치(맵 중앙)
        self.robot_pos: Tuple[int, int] = (self.map_size // 2, self.map_size // 2)

        # LiDAR 노드
        self.lidar_node = YDLidarNode()

        # occupancy map과 카메라 점유 만료맵(초 단위 만료시각) 초기화
        self.occupancy_map: np.ndarray = np.zeros((self.map_size, self.map_size), dtype=np.int8)
        self.occupancy_map[self.robot_pos] = 2
        self._cam_expire_ts: np.ndarray = np.zeros((self.map_size, self.map_size), dtype=np.float64)

        # 로깅/모니터링 상태
        self._last_cam_rx_time: Optional[float] = None
        self._last_cam_distances: List[float] = []

        # Publisher
        self.map_pub = self.create_publisher(OccupancyGrid, 'lidar_map', 10)

        # Timers
        self.timer = self.create_timer(0.1, self.timer_callback)             # 10Hz 메인 루프
        self._cam_watchdog_timer = self.create_timer(3.0, self._cam_watch)   # 3초 주기 distance 워치독
        self._heartbeat_timer = self.create_timer(5.0, self._heartbeat)      # 5초 주기 생존 하트비트

        # Camera detections 저장용
        # [{"bbox": [xmin,ymin,xmax,ymax], "distance_m": float}, ...]
        self.camera_detections: List[Dict[str, Any]] = []

        self.get_logger().info(
            f"[Mapper] 노드 시작됨 (watchdog/heartbeat 활성화) | map_size={self.map_size}, "
            f"res={self.resolution:.3f}, robot_pos={self.robot_pos}, orientation={self.orientation}, "
            f"cam_distance_bias_m={self.cam_distance_bias_m:+.2f} m, "
            f"camera_hold_seconds={self.camera_hold_seconds:.2f}s"
        )

    # ==============================
    # 외부에서 호출: 카메라 탐지 결과 갱신
    # (구독 콜백에서 이 메서드를 호출하고 있다고 하셨으므로, 여기서 즉시 로깅합니다)
    # ==============================
    def update_camera_detections(self, detections: Optional[List[Dict[str, Any]]]):
        """detections: [{"bbox": [xmin,ymin,xmax,ymax], "distance_m": float}, ...]"""
        raw_count = len(detections or [])
        distances_raw = []
        cleaned = []

        for det in detections or []:
            try:
                bbox = det.get("bbox")
                dist = float(det.get("distance_m", 0.0))
                if isinstance(bbox, (list, tuple)) and len(bbox) == 4 and dist > 0.0:
                    x1, y1, x2, y2 = map(int, bbox)
                    cleaned.append({"bbox": [x1, y1, x2, y2], "distance_m": dist})
                    distances_raw.append(dist)
            except Exception:
                continue

        self.camera_detections = cleaned

        # 수신 즉시 로그 (빈 리스트여도 찍음)
        now_s = self._now_sec()
        self._last_cam_rx_time = now_s
        self._last_cam_distances = distances_raw

        if raw_count == 0:
            self.get_logger().info("[Camera] update_camera_detections: 0개 수신 (빈 리스트)")
        else:
            # 최대 10개만 미리보기
            preview = [round(d, 3) for d in distances_raw[:10]]
            if len(distances_raw) > 10:
                preview.append("...")
            self.get_logger().info(
                f"[Camera] update_camera_detections: 수신 {raw_count}개 | "
                f"유효거리 count={len(distances_raw)} | distances(raw)={preview}"
            )

    # ==============================
    # 타이머 콜백
    # ==============================
    def timer_callback(self):
        scan = self.lidar_node.get_scan()
        if scan is None:
            return

        now_s = self._now_sec()

        self._update_map_with_lidar(scan)
        self._update_map_with_camera(now_s)
        self._apply_camera_persistence(now_s)
        self._publish_occupancy_grid()

    # ==============================
    # 좌표계 변환 유틸
    # ==============================
    def _apply_orientation(self, x_car: np.ndarray, y_car: np.ndarray):
        """
        차량 프레임(x: 전방+, y: 우측+) → 맵(+x: 오른쪽, +y: 아래) 회전 보정
        """
        if self.orientation == 'right':
            return x_car, y_car
        elif self.orientation == 'up':
            return -y_car, x_car
        elif self.orientation == 'down':
            return y_car, -x_car
        else:  # 'left'
            return -x_car, -y_car

    def _world_to_map(self, x_m: float, y_m: float) -> Optional[Tuple[int, int]]:
        map_x = int(self.robot_pos[0] + x_m / self.resolution)
        map_y = int(self.robot_pos[1] + y_m / self.resolution)
        if 0 <= map_x < self.map_size and 0 <= map_y < self.map_size:
            return map_x, map_y
        return None

    def _now_sec(self) -> float:
        return float(self.get_clock().now().nanoseconds) * 1e-9

    # ==============================
    # LiDAR 매핑 (업로드 코드 로직 유지)
    # ==============================
    def _update_map_with_lidar(self, scan):
        # 프레임 초기화
        self.occupancy_map.fill(0)
        self.occupancy_map[self.robot_pos] = 2

        ranges = np.array([p.range for p in scan.points], dtype=np.float32)
        angles = scan.config.min_angle + np.arange(len(scan.points)) * scan.config.angle_increment
        valid = np.isfinite(ranges) & (ranges > 0.0)
        if not np.any(valid):
            return
        ranges = ranges[valid]
        angles = angles[valid]

        # x = -r*sin(theta), y = r*cos(theta); x_car=전방+, y_car=우측+
        x = -ranges * np.sin(angles)
        y =  ranges * np.cos(angles)
        x_car, y_car = y, -x
        x_map_local, y_map_local = self._apply_orientation(x_car, y_car)

        map_x = (self.robot_pos[0] + x_map_local / self.resolution).astype(np.int32)
        map_y = (self.robot_pos[1] + y_map_local / self.resolution).astype(np.int32)

        inside = (map_x >= 0) & (map_x < self.map_size) & (map_y >= 0) & (map_y < self.map_size)
        self.occupancy_map[map_y[inside], map_x[inside]] = 1

    # ==============================
    # 카메라 객체 탐지 매핑 (깜빡임 방지 로직 포함)
    # ==============================
    def _update_map_with_camera(self, now_s: float):
        if not self.camera_detections:
            return

        fov_rad = math.radians(CAM_FOV_DEG)
        px_dtheta = fov_rad / max(CAM_IMG_WIDTH, 1)

        for det in self.camera_detections:
            xmin, ymin, xmax, ymax = det["bbox"]

            # --- 거리 보정 적용 ---
            dist_raw = float(det["distance_m"])
            dist = dist_raw + self.cam_distance_bias_m
            if dist <= 0.0:
                continue  # 보정 후 0 이하인 경우 스킵

            theta_left = ((xmin + 0.5) / CAM_IMG_WIDTH - 0.5) * fov_rad
            theta_right = ((xmax + 0.5) / CAM_IMG_WIDTH - 0.5) * fov_rad
            if theta_right < theta_left:
                theta_left, theta_right = theta_right, theta_left

            # r*dθ ≈ 셀크기, 픽셀 각도 해상도를 하한으로
            dtheta = max(self.resolution / max(dist, 1e-6), px_dtheta)

            theta = theta_left
            while theta <= theta_right + 1e-9:
                # 차량 프레임 (x: 전방+, y: 우측+)
                x_car = dist * math.cos(theta)
                y_car = dist * math.sin(theta)

                # 맵 orientation 보정 (LiDAR와 동일)
                x_map_local, y_map_local = self._apply_orientation(
                    np.array([x_car], dtype=float), np.array([y_car], dtype=float)
                )
                x_m = float(x_map_local[0])
                y_m = float(y_map_local[0])

                pt = self._world_to_map(x_m, y_m)
                if pt:
                    mx, my = pt
                    # 현재 프레임 점유
                    self.occupancy_map[my, mx] = 1
                    # 만료 시각 갱신(hold)
                    self._cam_expire_ts[my, mx] = now_s + self.camera_hold_seconds
                theta += dtheta

    # ==============================
    # 카메라 점유 유지 적용(만료 전이면 점유로 간주)
    # ==============================
    def _apply_camera_persistence(self, now_s: float):
        mask_persist = self._cam_expire_ts > now_s
        if np.any(mask_persist):
            self.occupancy_map[mask_persist] = 1
        self.occupancy_map[self.robot_pos] = 2

    # ==============================
    # 3초 주기: 카메라 distance 수신 여부/값 로깅
    # ==============================
    def _cam_watch(self):
        now_s = self._now_sec()
        if self._last_cam_rx_time is None:
            self.get_logger().warn("[Camera] 아직 distance 수신 기록 없음 (3초 주기 체크)")
            return

        dt = now_s - self._last_cam_rx_time
        if dt <= 3.0:
            if self._last_cam_distances:
                # 보정 후 미리보기도 원하면 아래 2줄 주석 해제
                # bias = self.cam_distance_bias_m
                # corrected = [round(d + bias, 3) for d in self._last_cam_distances[:10]]
                preview = [round(d, 3) for d in self._last_cam_distances[:10]]
                if len(self._last_cam_distances) > 10:
                    preview.append("...")
                self.get_logger().info(
                    f"[Camera] distance 수신 OK (최근 {dt:.2f}s 전) | "
                    f"count={len(self._last_cam_distances)} | distances(raw)={preview}"
                    # f" | distances(biased)={corrected}"
                )
            else:
                self.get_logger().info(
                    f"[Camera] 최근 {dt:.2f}s 전 업데이트 수신했으나 유효 distance 0개"
                )
        else:
            self.get_logger().warn(
                f"[Camera] distance 미수신 {dt:.2f}s 경과 (3초 주기 체크)"
            )

    # ==============================
    # 5초 주기: 하트비트
    # ==============================
    def _heartbeat(self):
        now_s = self._now_sec()
        age = "N/A" if self._last_cam_rx_time is None else f"{now_s - self._last_cam_rx_time:.2f}s"
        self.get_logger().info(
            f"[Mapper] ♥ heartbeat | res={self.resolution:.3f}, cam_rx_age={age}, "
            f"det_count={len(self.camera_detections)}"
        )

    # ==============================
    # OccupancyGrid 퍼블리시
    # ==============================
    def _publish_occupancy_grid(self):
        grid = OccupancyGrid()
        grid.header.stamp = self.get_clock().now().to_msg()
        grid.header.frame_id = 'map'

        info = MapMetaData()
        info.resolution = self.resolution
        info.width = self.map_size
        info.height = self.map_size
        info.origin.position.x = -self.robot_pos[0] * self.resolution
        info.origin.position.y = -self.robot_pos[1] * self.resolution
        info.origin.orientation.w = 1.0
        grid.info = info

        occ_map = np.where(self.occupancy_map == 1, 100, 0)
        occ_map[self.occupancy_map == 2] = 0  # 로봇 위치는 빈 칸으로 유지
        grid.data = occ_map.ravel().tolist()

        self.map_pub.publish(grid)


# ==============================
# 엔트리포인트
# ==============================
def main():
    rclpy.init()
    node = MapperNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
