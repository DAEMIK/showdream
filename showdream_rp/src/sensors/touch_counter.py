import threading
import time
import lgpio

class TouchCounter(threading.Thread):
    def __init__(self, pin=17, interval=1.0, callback=None):
        super().__init__()
        self.daemon = True
        self.pin = pin
        self.interval = interval
        self.callback = callback
        self.count = 0
        self._stop_flag = False
        self._last_state = 1  # 기본 상태: 풀업(high)

        # GPIO 초기화
        self.h = lgpio.gpiochip_open(0)
        lgpio.gpio_claim_input(self.h, self.pin)
        lgpio.gpio_set_debounce_micros(self.h, self.pin, 200_000)  # 200ms 디바운스

    def run(self):
        last_time = time.time()
        while not self._stop_flag:
            current_state = lgpio.gpio_read(self.h, self.pin)

            # falling edge (1 → 0): 눌림 감지
            if self._last_state == 1 and current_state == 0:
                self.count += 1
            self._last_state = current_state

            # interval이 지나면 결과 출력 및 콜백
            now = time.time()
            if now - last_time >= self.interval:
                print(f"[*] {self.interval:.1f}s 동안 눌림 횟수: {self.count}")
                if self.callback:
                    self.callback(self.count)
                self.count = 0
                last_time = now

            time.sleep(0.01)  # polling 간격 (디바운싱 보조)

    def stop(self):
        self._stop_flag = True
        lgpio.gpiochip_close(self.h)

