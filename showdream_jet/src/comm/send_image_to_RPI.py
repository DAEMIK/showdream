import threading
import time
from queue import Queue, Empty
import cv2

from .connect_socket_to_RPI import ClientSocket

class ImageSender(threading.Thread):
    def __init__(self, rpi_ip, port, img_queue: Queue = None, log_interval_sec: float = 5.0):
        super().__init__(daemon=True)
        self.client = ClientSocket(rpi_ip, port)
        self.img_queue = img_queue
        self.running = True

        # --- batched logging ---
        self._log_interval = float(log_interval_sec)
        self._last_log_ts = time.monotonic()
        self._stats = {
            "sent": 0,
            "encode_fail": 0,
            "none_frame": 0,
            "empty": 0,
            "errors": 0,
        }

    def _maybe_flush_log(self, force: bool = False):
        now = time.monotonic()
        if force or (now - self._last_log_ts) >= self._log_interval:
            s = self._stats
            # 한 번에 요약 출력
            print(
                "[ImageSender] last {:.1f}s | sent: {} | encode_fail: {} | none_frame: {} | empty: {} | errors: {}".format(
                    now - self._last_log_ts, s["sent"], s["encode_fail"], s["none_frame"], s["empty"], s["errors"]
                )
            )
            # 리셋
            self._stats = {k: 0 for k in self._stats}
            self._last_log_ts = now

    def run(self):
        while self.running:
            try:
                frame = self.img_queue.get(timeout=1)
                if frame is None:
                    self._stats["none_frame"] += 1
                    # 개별 로그 대신 배치 로그로
                    self._maybe_flush_log()
                    continue

                success, img_encoded = cv2.imencode('.jpg', frame)
                if not success:
                    self._stats["encode_fail"] += 1
                    self._maybe_flush_log()
                    continue

                self.client.send_image(img_encoded.tobytes())
                self._stats["sent"] += 1

            except Empty:
                # 스팸 방지: 즉시 프린트하지 말고 카운트만
                self._stats["empty"] += 1
            except Exception as e:
                # 에러 메시지는 가장 최근 것만 가끔 보여주고, 카운트는 누적
                self._stats["errors"] += 1
                # 필요 시 가벼운 디버깅용 한 줄 (너무 자주 안 찍히도록 배치 주기에 맞춰 출력)
                # print(f"[Error] Exception occurred: {e}")
                time.sleep(0.1)
            finally:
                # 주기적으로만 출력
                self._maybe_flush_log()

    def stop(self):
        self.running = False
        try:
            self.client.close()
        except Exception as e:
            # 경고도 배치 로그로 갈 수 있지만 종료 시 한 번은 직접 출력
            print(f"[Warning] Error closing client socket: {e}")
        # 스레드 종료 직전 누락된 통계 플러시
        self._maybe_flush_log(force=True)
