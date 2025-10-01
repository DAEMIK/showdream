# jetson_send_collision.py
import socket
import json
import time
import uuid

def send_collision_udp(rpi_ip: str, port: int = 6001,
                       message: str = "충돌됨",
                       include_ack: bool = True,
                       retries: int = 3,
                       timeout: float = 0.3) -> bool:
    """
    Jetson에서 RPi로 '충돌됨' 알림을 UDP로 전송.
    - include_ack=True면 RPi의 ACK를 기다림(최대 retries회 재시도)
    - 성공 시 True, 실패 시 False
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)

    msg_id = str(uuid.uuid4())
    payload = {
        "id": msg_id,
        "type": "COLLISION",          # 프론트/서버에서 구분하기 쉬운 타입
        "message": message,           # "충돌됨" 등
        "ts": time.time(),            # epoch seconds
        "source": "jetson",           # (선택) 출처
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    for attempt in range(1, retries + 1):
        try:
            sock.sendto(data, (rpi_ip, port))
            if not include_ack:
                return True  # fire-and-forget 모드

            # ACK 대기
            resp, addr = sock.recvfrom(1024)
            ack = json.loads(resp.decode("utf-8"))
            if ack.get("ack") == msg_id:
                print(f"[Jetson] ACK from {addr} on attempt {attempt}")
                return True

        except socket.timeout:
            print(f"[Jetson] No ACK, retry {attempt}/{retries}...")
        except Exception as e:
            print(f"[Jetson] Send failed: {e}")
            break

    return False

