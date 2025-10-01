import socket
import threading
import time
from queue import Queue, Empty, Full

from .network.socket_protocol import SocketProtocol

class JetsonImageReceiver(threading.Thread):
    def __init__(self, image_queue: Queue, host='0.0.0.0', port=9999):
        super().__init__(daemon=True)
        self.image_queue = image_queue
        self.host = host
        self.port = port
        self.running = False
        self.server_socket = None
        self.client_conn = None

    def run(self):
        """send image from Jetson"""
        self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_socket.bind((self.host, self.port))
        self.server_socket.listen(1)

        self.running = True

        while self.running:
            try:
                print(f"[*] Waiting for Jetson connection on {self.host}:{self.port}...")
                self.client_conn, addr = self.server_socket.accept()
                print(f"[success] Connected from {addr}")
                receiver = SocketProtocol(self.client_conn)

                while self.running:
                    frame_data = receiver.recv_packet()
                    if not frame_data:
                        print("[fail] Disconnected. Waiting for reconnection...")
                        break
                    # ---- 핵심: 가득 차면 가장 오래된 항목 제거 후 넣기 ----
                    if self.image_queue.full():
                        try:
                            self.image_queue.get_nowait()  # 오래된 것 하나 버림
                        except Empty:
                            pass
                    try:
                        self.image_queue.put_nowait(frame_data)  # 새 프레임 즉시 삽입
                    except Full:
                        # 경쟁적으로 또 꽉 찼다면 그냥 버림(최신 프레임만 유지 목적)
                        pass
                    # -----------------------------------------------------

            except Exception as e:
                print(f"error: {e}")
                time.sleep(1)

        self.cleanup()

    def stop(self):
        """stop receiving and close connections"""
        self.running = False
        # accept()가 막혀 있을 수 있으니 소켓 닫아서 빠져나오게 함
        try:
            if self.server_socket:
                self.server_socket.close()
        except Exception:
            pass

    def cleanup(self):
        try:
            if self.client_conn:
                self.client_conn.close()
        except Exception:
            pass
        try:
            if self.server_socket:
                self.server_socket.close()
        except Exception:
            pass

