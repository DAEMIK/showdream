# collision_sender.py
# -*- coding: utf-8 -*-
import socket

def send_collision(target_ip: str, port: int, timeout: float = 1.0) -> int:
    """
    UDP로 '충돌됨' 문자열을 전송합니다.
    반환값: 전송한 바이트 수(int)
    """
    msg = "충돌됨".encode("utf-8")
    addr = (target_ip, int(port))

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        return sock.sendto(msg, addr)
    finally:
        sock.close()


# 단독 실행 테스트용 (옵션)
if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        print("usage: python collision_sender.py <TARGET_IP> <PORT>")
        sys.exit(1)
    sent = send_collision(sys.argv[1], int(sys.argv[2]))
    print(f"sent {sent} bytes")

