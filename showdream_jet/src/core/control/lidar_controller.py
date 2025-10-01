"""
lidar_controller.py

라이다 센서 제어 모듈입니다.

Author: 김대현
Date: 2025-08-06
"""

try:
    import time
    import math
    
    import numpy as np
    import rclpy
    from rclpy.node import Node
    import Jetson.GPIO as GPIO
    
    from src.sensors import ydlidar
except ImportError as e:
    raise ImportError(f"[FATAL] 모듈 로드 실패: {e}")


class YDLidarNode(Node):
    def __init__(self):
        super().__init__('ydlidar_node')

        # LiDAR 초기화
        self.laser = None
        self.scan = ydlidar.LaserScan()
        self.init_lidar()
    
    def init_lidar(self):
        ydlidar.os_init()
        ports = ydlidar.lidarPortList()
        port = "/dev/ydlidar"
        for _, value in ports.items():
            port = value

        laser = ydlidar.CYdLidar()
        laser.setlidaropt(ydlidar.LidarPropSerialPort, port)
        laser.setlidaropt(ydlidar.LidarPropSerialBaudrate, 128000)
        laser.setlidaropt(ydlidar.LidarPropLidarType, ydlidar.TYPE_TOF)
        laser.setlidaropt(ydlidar.LidarPropDeviceType, ydlidar.YDLIDAR_TYPE_SERIAL)
        laser.setlidaropt(ydlidar.LidarPropScanFrequency, 12.0) 
        laser.setlidaropt(ydlidar.LidarPropSampleRate, 5)
        laser.setlidaropt(ydlidar.LidarPropSingleChannel, True)
        
        if not laser.initialize():
            self.get_logger().error("Failed to initialize YDLIDAR")
            return

        if not laser.turnOn():
            self.get_logger().error("Failed to turn on YDLIDAR")
            return

        self.laser = laser
        self.get_logger().info("YDLIDAR initialized and started")
        
    def get_scan(self):
        """LiDAR 데이터를 한 스텝 처리 후 반환"""
        if self.laser and self.laser.doProcessSimple(self.scan):
            return self.scan
        return None
    
    # def get_scan(self):
    #     """LiDAR 데이터를 한 스텝 처리 후 반환"""
    #     if self.laser and self.laser.doProcessSimple(self.scan):
    #         # ✅ 각도와 거리 출력
    #         self.get_logger().info("[YDLidar] 스캔 포인트 (각도°, 거리m):")
    #         for i, point in enumerate(self.scan.points):
    #             angle_deg = math.degrees(
    #                 self.scan.config.min_angle + i * self.scan.config.angle_increment
    #             )
    #             self.get_logger().info(f"  [{i:03}] angle={angle_deg:.1f}°, range={point.range:.3f} m")

    #         return self.scan
    #     return None
