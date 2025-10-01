import socket
import time
from gpiozero import Button

# === 설정값 ===
# JETSON_IP =    # 젯슨의 실제 IP
# JETSON_PORT =    # 포트는 송수신 양쪽 동일해야 함
GPIO_PIN = 17                    # BCM numbering (핀 11)

# 버튼: 내부 풀업 사용 (pull_up=True). 눌림=GPIO LOW, 해제=GPIO HIGH
btn = Button(GPIO_PIN, pull_up=True, bounce_time=0.02)  # 20ms 디바운스

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

def send(msg: str):
    # UDP 전송
    sock.sendto(msg.encode("utf-8"), (JETSON_IP, JETSON_PORT))
    # 터미널 출력
    print(f"[BTN] {msg}")

def on_pressed():
    send("MOVE")

def on_released():
    send("STOP")

btn.when_pressed = on_pressed
btn.when_released = on_released

print(f"[Pi] Sending UDP to {JETSON_IP}:{JETSON_PORT}. Press Ctrl+C to exit.")
try:
    while True:
        time.sleep(1.0)
except KeyboardInterrupt:
    pass
finally:
    sock.close()

