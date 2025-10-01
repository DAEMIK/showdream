"""
analyzer.py

주어진 맵 데이터를 분석해 이동 명령을 산출하는 모듈
- 너무 가까운 장애물(critical) 디바운스/히스테리시스
- 같은 명령 반복 퍼블리시 방지
- (⚠️ 방위 보정은 mapper에서 수행됨)

Author: 김대현
Date: 2025-08-06 (orientation moved to mapper)
"""

try:
    import numpy as np
    import rclpy
    from rclpy.node import Node
    from nav_msgs.msg import OccupancyGrid
    from std_msgs.msg import String
    from src.utils.TTS_announcer import TTSPlayer
    from src.comm.udp_client import send_collision
    from src.core.perception.nearest_object import NearestObject
except ImportError as e:
    raise ImportError(f"[FATAL] 라이브러리 로드 실패: {e}")


def _clip(v, lo, hi):
    return max(lo, min(int(v), hi))


class AnalyzerNode(Node):
    def __init__(self, nearest_obj=None):
        super().__init__('analyzer_node')

        self.occupancy_grid = None
        self.map_info = None
        self.clock = self.get_clock()

        # ================= 파라미터 =================
        # mapper에서 이미 전방이 +x("right")로 정렬된 맵이 들어온다고 가정
        # 영역 크기 (셀 단위: 예 해상도 0.1m이면 25=2.5m)
        self.declare_parameter('front_range', 60)
        self.declare_parameter('width', 10)
        self.front_range = int(self.get_parameter('front_range').value)
        self.width = int(self.get_parameter('width').value)

        # 즉각 전방(충돌 위험) 영역: 전방과의 오프셋/두께
        self.declare_parameter('critical_thickness', 25)
        self.declare_parameter('critical_offset', 1)
        self.critical_thickness = int(self.get_parameter('critical_thickness').value)
        self.critical_offset = int(self.get_parameter('critical_offset').value)

        # 디바운스/히스테리시스 & 임계영역 최소 점유셀 수
        self.declare_parameter('critical_min_cells', 1)
        self.declare_parameter('critical_on_streak', 1)
        self.declare_parameter('critical_off_streak', 2)
        self.critical_min_cells = int(self.get_parameter('critical_min_cells').value)
        self.critical_on_streak = int(self.get_parameter('critical_on_streak').value)
        self.critical_off_streak = int(self.get_parameter('critical_off_streak').value)

        # ===== 후진 모드 시간 기반 파라미터 =====
        # 최소/최대 유지 시간 + 히트 유예시간(최근 임계 히트 없으면 빠르게 해제)
        self.declare_parameter('back_min_hold_sec', 0.6)  # 최소 유지
        self.declare_parameter('back_max_hold_sec', 2.0)  # 최대 유지(세이프티 캡)
        self.declare_parameter('hit_grace_sec', 0.6)      # 최근 히트 유예시간
        self.back_min_hold_sec = float(self.get_parameter('back_min_hold_sec').value)
        self.back_max_hold_sec = float(self.get_parameter('back_max_hold_sec').value)
        self.hit_grace_sec     = float(self.get_parameter('hit_grace_sec').value)

        # 내부 상태
        self._crit_active = False
        self._crit_on_cnt = 0
        self._crit_off_cnt = 0
        self._last_cmd = None
        self._crit_enter_time = None     # 후진 시작 시각
        self._last_hit_time = None       # 마지막 임계 히트 시각

        # ================= ROS I/O =================
        self.map_sub = self.create_subscription(OccupancyGrid, 'lidar_map', self.map_callback, 10)
        self.cmd_pub = self.create_publisher(String, 'move_cmd', 10)
        self.timer = self.create_timer(0.5, self.timer_callback)  # 필요시 0.3으로 조정 가능

        self.get_logger().info(
            "[Analyzer] 시작 | "
            f"front_range={self.front_range}, width={self.width}, "
            f"critical_offset={self.critical_offset}, critical_thickness={self.critical_thickness}, "
            f"crit_min_cells={self.critical_min_cells}, on_streak={self.critical_on_streak}, "
            f"off_streak={self.critical_off_streak}, "
            f"back_min_hold={self.back_min_hold_sec}s, back_max_hold={self.back_max_hold_sec}s, "
            f"hit_grace={self.hit_grace_sec}s "
            "(orientation handled by mapper)"
        )

        # TTS
        self.tts = TTSPlayer()

        # Nearest Object
        self.nearest_obj = nearest_obj

        # Send collision
        self.ip = "192.168.100.2"
        self.port = 5005

    # ================= 콜백 =================
    def map_callback(self, msg: OccupancyGrid):
        h, w = msg.info.height, msg.info.width
        if h == 0 or w == 0:
            self.get_logger().warn("[Analyzer] 빈 맵 수신")
            return
        self.occupancy_grid = np.array(msg.data, dtype=np.int8).reshape(h, w)
        self.map_info = msg.info

    def timer_callback(self):
        if self.occupancy_grid is None or self.map_info is None:
            return

        now = self.clock.now()
        cmd_nominal, critical_area = self._propose_cmd_and_critical_area()

        # ===== 디바운스/히스테리시스 & 시간 기반 래치 =====
        hit = self._critical_hit(critical_area)
        if hit:
            self._last_hit_time = now
            self._crit_on_cnt += 1
            self._crit_off_cnt = 0
            if not self._crit_active and self._crit_on_cnt >= self.critical_on_streak:
                self._crit_active = True
                self._crit_enter_time = now
                self.get_logger().warn("[Analyzer] 너무 가까운 장애물 감지 → 후진 모드 진입")
                
                send = send_collision(target_ip=self.ip, port=self.port)
                self.get_logger().warn(f"[Analyzer] send {send} ")

                nearest = self.nearest_obj.get_latest()
                self.get_logger().warn(f"[Analyzer] nearest object: {nearest}")

                self.tts.play_many("back", nearest)
        else:
            self._crit_off_cnt += 1
            self._crit_on_cnt = 0
            if self._crit_active:
                # 최근 히트가 일정 시간 없으면 즉시 해제(유예 만료)
                no_hit_long_enough = (
                    self._last_hit_time is None or
                    ((now - self._last_hit_time).nanoseconds * 1e-9) >= self.hit_grace_sec
                )
                if no_hit_long_enough:
                    self._crit_active = False
                    self._crit_enter_time = None
                    self.get_logger().info("[Analyzer] 가까운 장애물 해제(시간 유예 만료) → 회피/전진 로직 복귀")

        # 후진 모드 유지시간 클램핑
        if self._crit_active and self._crit_enter_time is not None:
            elapsed = (now - self._crit_enter_time).nanoseconds * 1e-9

            # 최소 유지시간 이전엔 강제 유지
            if elapsed < self.back_min_hold_sec:
                pass
            else:
                # 최대 유지시간 초과 시 강제 해제(세이프티 캡)
                if elapsed >= self.back_max_hold_sec:
                    self._crit_active = False
                    self._crit_enter_time = None
                    self.get_logger().info("[Analyzer] 후진 모드 최대 유지시간 초과 → 강제 해제")
                else:
                    # 최소 유지시간은 지났고, off_streak 충족 시 해제
                    if self._crit_off_cnt >= self.critical_off_streak:
                        self._crit_active = False
                        self._crit_enter_time = None
                        self.get_logger().info("[Analyzer] 가까운 장애물 해제(off_streak 충족) → 회피/전진 로직 복귀")

        final_cmd = "back_and_turn" if self._crit_active else cmd_nominal

        if final_cmd != self._last_cmd:
            self.cmd_pub.publish(String(data=final_cmd))
            self.get_logger().info(f"[Analyzer] 명령 퍼블리시: {final_cmd}")
            self._last_cmd = final_cmd

    # ================= 로직 =================
    def _critical_hit(self, critical_area: np.ndarray) -> bool:
        if critical_area.size == 0:
            return False
        occ = int(np.sum(critical_area == 100))
        return occ >= self.critical_min_cells

    def _density(self, arr: np.ndarray) -> float:
        if arr.size == 0:
            return 1.0
        known = arr[arr != -1]
        if known.size == 0:
            return 0.5
        return float(np.sum(known == 100)) / known.size

    def _propose_cmd_and_critical_area(self):
        grid = self.occupancy_grid
        info = self.map_info
        h, w = grid.shape
        cx = int(info.width / 2)
        cy = int(info.height / 2)

        front_s, left_s, right_s, crit_s = self._make_slices(cx, cy, w, h)

        def _safe(arr, sl):
            try:
                sub = arr[sl]
                return sub if sub.size else np.empty((0,), dtype=arr.dtype)
            except Exception:
                return np.empty((0,), dtype=arr.dtype)

        front_area    = _safe(grid, front_s)
        left_area     = _safe(grid, left_s)
        right_area    = _safe(grid, right_s)
        critical_area = _safe(grid, crit_s)

        # 전방에 점유물이 전혀 없으면 전진
        if not np.any(front_area == 100):
            return "forward", critical_area

        # 좌/우 밀도 비교
        left_density  = self._density(left_area)
        right_density = self._density(right_area)

        if left_density < right_density:
            return "left", critical_area
        elif right_density < left_density:
            return "right", critical_area
        else:
            # 동률이면 자유셀 수로 비교 (동률 편향 줄이기)
            left_free  = int(np.sum(left_area == 0))
            right_free = int(np.sum(right_area == 0))
            return ("left" if left_free >= right_free else "right"), critical_area

    # ================= 지오메트리 =================
    def _make_slices(self, cx, cy, w, h):
        """
        mapper가 이미 전방을 +x로 정렬했다고 가정.
        - front: +x 방향 직사각형
        - left : +x 방향 스트립 중 (min_y..cy)
        - right: +x 방향 스트립 중 (cy..max_y)
        - critical: front 바로 앞 얇은 띠
        """
        fr   = self.front_range
        half = self.width
        crit = self.critical_thickness
        off  = self.critical_offset

        min_x = _clip(cx + 5, 0, w-1)
        max_x = _clip(cx + fr, 0, w-1)
        min_y = _clip(cy - half, 0, h-1)
        max_y = _clip(cy + half, 0, h-1)
        front = (slice(min_y, max_y), slice(min_x, max_x))
        left  = (slice(min_y, cy),    slice(min_x, max_x))  # 좌: -y
        right = (slice(cy,    max_y), slice(min_x, max_x))  # 우: +y

        cminx = _clip(cx + off, 0, w-1)
        cmaxx = _clip(cx + off + crit, 0, w-1)
        cminy = _clip(cy - (half - 5), 0, h-1)
        cmaxy = _clip(cy + (half - 5), 0, h-1)
        critical = (slice(cminy, cmaxy), slice(cminx, cmaxx))

        return front, left, right, critical


def main():
    rclpy.init()
    node = AnalyzerNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
