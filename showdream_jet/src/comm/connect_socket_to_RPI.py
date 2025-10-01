import socket
import struct
import time

class ClientSocket:
    def __init__(self, ip, port, log_interval_sec: float = 5.0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.connect((ip, port))
        print(f"[OK] connect to {ip}:{port}")

        # --- batched logging ---
        self._log_interval = float(log_interval_sec)
        self._last_log_ts = time.monotonic()
        self._stats = {
            "count": 0,
            "bytes": 0,
        }

    def _maybe_flush_log(self, force: bool = False):
        now = time.monotonic()
        if force or (now - self._last_log_ts) >= self._log_interval:
            s = self._stats
            if s["count"] > 0:
                avg = s["bytes"] / s["count"]
            else:
                avg = 0
            print(
                "[ClientSocket] last {:.1f}s | sent: {} frames | total: {} bytes | avg: {:.1f} bytes/frame".format(
                    now - self._last_log_ts, s["count"], s["bytes"], avg
                )
            )
            self._stats = {k: 0 for k in self._stats}
            self._last_log_ts = now

    def send_image(self, image_bytes: bytes):
        self.sock.sendall(struct.pack('>I', len(image_bytes)))
        self.sock.sendall(image_bytes)

        # 개별 로그 대신 통계 누적
        self._stats["count"] += 1
        self._stats["bytes"] += len(image_bytes)
        self._maybe_flush_log()

    def close(self):
        self.sock.close()
        # 종료 시 누락된 로그 한 번 더 출력
        self._maybe_flush_log(force=True)
        print("[OK] connection closed")
