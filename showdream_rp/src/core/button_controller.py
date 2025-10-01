# src/core/button_controller.py

import time
import os
import socket
import threading
from typing import Callable, Optional

try:
    from gpiozero import Button  # 라즈베리 GPIO
except Exception:
    Button = None  # type: ignore


class ButtonController:
    """
    라즈베리 물리 버튼 컨트롤러.

    - 3회 연속 눌림(press) 감지해 주행 모드 토글
      * IDLE  -> RUNNING : "START"  → BUTTON_PORT(5005)
      * RUNNING -> IDLE : "STOP"   → CONTROL_PORT(5006)

    - RUNNING 모드에서만 버튼 이벤트를 젯슨에 실시간 전송
      * 누름(press)   : "MOVE" → BUTTON_PORT(5005)
      * 뗌(release)   : "STOP" → BUTTON_PORT(5005)

    - 상태 변화시 on_toggle(bool_is_running) 콜백 호출 (선택)
    """

    def __init__(
        self,
        on_toggle: Optional[Callable[[bool], None]] = None,
        gpio_pin: Optional[int] = None,
        press_window_sec: float = 1.8,
        debounce_sec: float = 0.02,
        jetson_ip: Optional[str] = None,
        button_port: Optional[int] = None,   # 5005
        control_port: Optional[int] = None,  # 5006
    ):
        self.on_toggle = on_toggle
        self.press_window_sec = press_window_sec
        self.debounce_sec = debounce_sec

        self.gpio_pin = gpio_pin if gpio_pin is not None else int(os.getenv("BUTTON_GPIO", "17"))
        self.jetson_ip = jetson_ip or os.getenv("JETSON_IP", "192.168.0.50")
        self.button_port = int(button_port or os.getenv("BUTTON_PORT", "5005"))
        self.control_port = int(control_port or os.getenv("CONTROL_PORT", "5006"))

        self._btn = None
        self._press_times: list[float] = []
        self._lock = threading.Lock()
        self._is_running = False  # 주행 모드 여부

        # UDP 소켓
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        if Button is not None:
            self._btn = Button(self.gpio_pin, pull_up=True, bounce_time=self.debounce_sec)
            self._btn.when_pressed = self._on_pressed
            self._btn.when_released = self._on_released
            print(f"[ButtonController] GPIO{self.gpio_pin} ready (pull_up=True, debounce={self.debounce_sec}s)")
        else:
            print("[ButtonController][WARN] gpiozero 미탑재. 물리 버튼 이벤트는 동작하지 않습니다.")

    # ---------- 내부 유틸 ----------
    def _send_udp(self, msg: str, port: int):
        try:
            self._sock.sendto(msg.encode("utf-8"), (self.jetson_ip, port))
            print(f"[ButtonController][UDP] '{msg}' -> {self.jetson_ip}:{port}")
        except Exception as e:
            print(f"[ButtonController][UDP][ERR] send '{msg}' to {port}: {e}")

    def _trim_old_presses(self, now: float):
        cutoff = now - self.press_window_sec
        while self._press_times and self._press_times[0] < cutoff:
            self._press_times.pop(0)

    def _check_triple_press(self, now: float) -> bool:
        """press_window_sec 내 3회 누름이면 True"""
        self._press_times.append(now)
        self._trim_old_presses(now)
        return len(self._press_times) >= 3

    def _toggle_mode(self):
        """
        IDLE<->RUNNING 전환 + START/STOP 신호 전송.
        - IDLE -> RUNNING : START → BUTTON_PORT(5005)
        - RUNNING -> IDLE : STOP  → CONTROL_PORT(5006)
        """
        self._is_running = not self._is_running
        if self._is_running:
            # START: 메인으로
            self._send_udp("START", self.button_port)
        else:
            # STOP(모드 종료): 메인으로
            self._send_udp("STOP", self.control_port)

        if self.on_toggle:
            try:
                self.on_toggle(self._is_running)
            except Exception as e:
                print(f"[ButtonController][CB][ERR] on_toggle: {e}")

    # ---------- GPIO 콜백 ----------
    def _on_pressed(self):
        now = time.time()
        with self._lock:
            # 1) RUNNING이면 주행 MOVE 신호 즉시 발사
            if self._is_running:
                self._send_udp("MOVE", self.button_port)

            # 2) 3연타 판정 (토글)
            if self._check_triple_press(now):
                print("[ButtonController] triple-press detected → TOGGLE")
                # triple-press 후에는 버퍼를 비워 재중복 방지
                self._press_times.clear()
                self._toggle_mode()

    def _on_released(self):
        with self._lock:
            if self._is_running:
                # RUNNING 에서만 버튼 뗌 → STOP(주행정지) run_drive로
                self._send_udp("STOP", self.button_port)

    # ---------- 수동 테스트/정리 ----------
    def simulate_press(self):
        """테스트용: 프로그램상에서 누름 이벤트 발생"""
        self._on_pressed()

    def simulate_release(self):
        """테스트용: 프로그램상에서 뗌 이벤트 발생"""
        self._on_released()

    def close(self):
        try:
            if self._btn:
                self._btn.close()
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass
        print("[ButtonController] closed")

