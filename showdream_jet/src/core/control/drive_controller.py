"""
drive_controller.py

디바이스의 정지, 전진, 후진, 회전 기능 파일입니다.

Author: 김대현
Date: 2025-07-24
"""

try:
    import os
    import sys
    import board
    import busio
    from adafruit_pca9685 import PCA9685
    from adafruit_motor import servo
except ImportError as e:
    raise ImportError(f"[FATAL] 필수 라이브러리 로드 실패: {e}")

class MotorController:
    """
    정지, 전진, 후진, 회전 메소드를 제공합니다.

    Class Attributes:
        default_speed (float): 모터 기본 속도값.
        default_angle (int): 모터 기본 회전값. 단위 degree(°).

    Instance Attributes:
        motor_pca (Adafruit_PCA9685.PCA9685): 모터 제어에 사용되는 PCA9685 객체.
            'initialize_motor()' 메서드를 통해 초기화됩니다.
        PWMA (adafruit_pca9685.PWMChannel): 모터 속도 제어용 PWM 채널.
        AIN1 (adafruit_pca9685.PWMChannel): 모터 방향 제어용 채널 1.
        AIN2 (adafruit_pca9685.PWMChannel): 모터 방향 제어용 채널 2.
        servo_pca (Adafruit_PCA9685.PCA9685): 서보 제어에 사용되는 PCA9685 객체.
        servo (adafruit_motor.servo.Servo): 서보모터 객체. 회전 각도 설정에 사용됩니다.
        current_angle (int): 현재 서보 모터의 회전 각도. 각도 변경 시 반드시 이 변수에 저장해야 합니다.
    """

    default_speed = 0.3 # 0.1 m/s -> 예측값이기 때문에 실측해서 다시 조정해야 함.
    default_angle = 135 # 모터가 직진 방향으로 정렬되는 값.

    def __init__(self, motor_address=0x40, servo_address=0x60):
        try:
            i2c = busio.I2C(board.SCL, board.SDA)
            
            # DC 모터 설정
            self.motor_pca = PCA9685(i2c, address=motor_address)
            self.motor_pca.frequency = 60 # DC 모터는 60Hz에 최적화
            self.PWMA = self.motor_pca.channels[0]
            self.AIN1 = self.motor_pca.channels[2]
            self.AIN2 = self.motor_pca.channels[1]
            
            # 서보 설정
            self.servo_pca = PCA9685(i2c, address=servo_address)
            self.servo_pca.frequency = 50 # 서보는 50Hz에 최적화
            self.servo = servo.Servo(self.servo_pca.channels[0])
    
            # 상태 초기화
            self.reset()
            self.current_angle = self.default_angle
        
        except Exception as e:
            raise RuntimeError(f"[FATAL] MotorController 초기화 실패: {e}")
            
    def reset(self):
        """
        모터 및 서보 상태를 초기화합니다.
        
        Raises:
            RuntimeError: 초기화 실패 시 예외 발생
        """
        try:
            self.PWMA.duty_cycle = 0
            self.AIN1.duty_cycle = 0
            self.AIN2.duty_cycle = 0
            self.current_angle = self.default_angle
            self.servo.angle = self.current_angle
        except Exception as e:
            raise RuntimeError(f"[ERROR] reset 실패: {e}")

    # 모터 정지
    def stop(self):
        """
        DC 모터를 정지시킵니다.
        """
        try:
            self.PWMA.duty_cycle = 0
            self.AIN1.duty_cycle = 0
            self.AIN2.duty_cycle = 0
        except Exception as e:
            print(f"[WARN] 모터 정지 실패: {e}")

    def forward(self, speed=None):
        """
        DC 모터를 정방향으로 구동합니다.
        
        Args:
            speed (float, optional): 속도 값(0~1). 생략 시 default_speed 사용.
        """
        if speed is None:
            speed = self.default_speed
        try:
            duty = int(0xFFFF * speed)
            self.PWMA.duty_cycle = duty
            self.AIN1.duty_cycle = 0xFFFF
            self.AIN2.duty_cycle = 0x0000
        except Exception as e:
            print(f"[WARN] 전진 실패: {e}")
    
    def backward(self, speed=None):
        """
        DC 모터를 역방향으로 구동합니다.
        
        Args:
            speed (float, optional): 속도 값(0~1). 생략 시 default_speed 사용.
        """
        if speed is None:
            speed = self.default_speed
        try:
            duty = int(0xFFFF * speed)
            self.PWMA.duty_cycle = duty
            self.AIN1.duty_cycle = 0x0000
            self.AIN2.duty_cycle = 0xFFFF
        except Exception as e:
            print(f"[WARN] 후진 실패: {e}")

    def left(self, angle=0):
        """
        서보를 좌측으로 회전시킵니다.
        
        Args:
            angle (int): 회전 각도 변화량
        """
        self.current_angle = self.current_angle - angle
        self.servo.angle = self.current_angle

    def right(self, angle=0):
        """
        서보를 우측으로 회전시킵니다.
        
        Args:
            angle (int): 회전 각도 변화량
        """
        self.current_angle = self.current_angle + angle
        self.servo.angle = self.current_angle

    # I2C 해제
    def cleanup(self):
        """
        사용한 I2C 장치 및 PWM 자원을 해제합니다.
        """
        try:
            self.reset()
            if hasattr(self, "motor_pca"):
                self.motor_pca.deinit()
            if hasattr(self, "servo_pca"):
                self.servo_pca.deinit()
        except Exception as e:
            print(f"[WARN] cleanup 실패: {e}")
