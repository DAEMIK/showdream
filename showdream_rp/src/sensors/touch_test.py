import lgpio
import time

h = lgpio.gpiochip_open(0)
pin = 17

lgpio.gpio_claim_input(h, pin)

try:
    while True:
        val = lgpio.gpio_read(h, pin)
        print(f"터치센서 상태: {val}")
        time.sleep(0.1)
except KeyboardInterrupt:
    lgpio.gpiochip_close(h)
    print("종료됨")
