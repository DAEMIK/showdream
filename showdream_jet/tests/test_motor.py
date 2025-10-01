"""
test_motor.py: 모터 관련 모듈을 유닛 테스팅합니다.

Author: 김대현
Date: 2025-07-28
"""

import time
import pytest

try:
    from src.core.control.drive_controller import MotorController
except ImportError as e:
    raise ImportError(f"[FATAL] 모듈 로드 실패: {e}")


UNIT_RUN_TIME = 1


@pytest.fixture
def mc():
    mc = MotorController()
    print("테스트 셋업 완료")
    time.sleep(UNIT_RUN_TIME)
    yield mc
    mc.cleanup()
    

def test_forward_runs(mc):
    try:
        mc.forward()
        time.sleep(UNIT_RUN_TIME)
    except Exception as e:
        pytest.fail(f"[INFO] 전진 중 예외 발생: {e}")


def test_backward_runs(mc):
    try:
        mc.backward()
        time.sleep(UNIT_RUN_TIME)
    except Exception as e:
        pytest.fail(f"[INFO] 후진 중 예외 발생: {e}")


def test_left_turn(mc):
    try:
        mc.left(30)
        time.sleep(UNIT_RUN_TIME)
    except Exception as e:
        pytest.fail(f"[INFO] 좌회전 중 예외 발생: {e}")


def test_right_turn(mc):
    try:
        mc.right(30)
        time.sleep(UNIT_RUN_TIME)
    except Exception as e:
        pytest.fail(f"[INFO] 우회전 중 예외 발생: {e}")
