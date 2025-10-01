import asyncio
import socket
from queue import Queue

from src.comm.jetson_image_receiver import JetsonImageReceiver
from src.comm.rpi_udp_alert_server import start_udp_server
from src.core.button_controller import ButtonController
from src.core.web_linker import WebLinker  # ★ WebLinker 사용

# ===== 설정 =====
# JETSON_IP = 
# JETSON_PORT = 

class App:
    def __init__(self):
        self.image_queue = Queue(maxsize=30)
        self.jetson_receiver = JetsonImageReceiver(image_queue=self.image_queue, port=9999)

        self.alert_queue: asyncio.Queue = asyncio.Queue(maxsize=10)
        self.alert_transport = None

        # ★ Web 연동(디바이스 등록/토큰/퍼블리셔 연결 모두 여기서 처리)
        self.linker = WebLinker()

        # 퍼블리셔
        self.publisher = None
        self.publish_task: asyncio.Task | None = None

        self.running = False  # START 상태 여부

        self._toggle_queue: asyncio.Queue | None = None
        self.button: ButtonController | None = None

        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        # ★ 이미지 수신 로그용 상태
        self._last_qsize = 0
        self._image_heartbeat_task: asyncio.Task | None = None

    def _notify_jetson(self, msg: str):
        try:
            self._udp_sock.sendto(msg.encode("utf-8"), (JETSON_IP, JETSON_PORT))
            print(f"[Main→Jetson] {msg}")
        except Exception as e:
            print(f"[Main][WARN] UDP send failed: {e}")

    # ★ 3초 간격 이미지 수신 현황 로그 (큐를 소비하지 않음)
    async def _image_heartbeat(self, interval_sec: int = 3):
        while True:
            await asyncio.sleep(interval_sec)
            try:
                qs = self.image_queue.qsize()
            except Exception:
                qs = -1
            delta = max(0, qs - self._last_qsize)
            if qs >= 0:
                self._last_qsize = qs
                if delta > 0:
                    print(f"[IMG] +{delta} frames in last {interval_sec}s (qsize={qs})")
                else:
                    print(f"[IMG] no new frames in last {interval_sec}s (qsize={qs})")
            else:
                print(f"[IMG] queue size unavailable")

    # ★ WebLinker로 퍼블리셔 시작
    async def _start_publisher(self):
        # 내부적으로 디바이스/토큰 처리 후 LiveKitPublisher 반환하도록 구현되어 있다고 가정
        self.publisher = await self.linker.connect_publisher(frame_queue=self.image_queue)
        await self.publisher.connect()
        self.publish_task = asyncio.create_task(self.publisher.publish_frames_from_queue())
        print("[Main] Publish task started in the background.")

    # ★ WebLinker로 퍼블리셔 정리
    async def _stop_publisher(self):
        if self.publish_task and not self.publish_task.done():
            self.publish_task.cancel()
        self.publish_task = None
        self.publisher = None

    async def enter_start(self):
        if self.running:
            return
        print("[MODE] ENTER START")
        try:
            await self._start_publisher()
            self._notify_jetson("START")
            if self.button:
                self.button.notify_jetson("START")
                self.button.set_running(True)
            self.running = True
        except Exception as e:
            print(f"[MODE][ERR] start failed: {e}")
            await self._stop_publisher()
            self.running = False

    async def enter_stop(self):
        if not self.running:
            return
        print("[MODE] ENTER STOP")
        await self._stop_publisher()
        self._notify_jetson("STOP")
        if self.button:
            self.button.notify_jetson("STOP")
            self.button.set_running(False)
        self.running = False

    async def _toggle_consumer(self):
        assert self._toggle_queue is not None
        while True:
            _ = await self._toggle_queue.get()
            print("[TOGGLE] event received")
            if not self.running:
                await self.enter_start()
            else:
                await self.enter_stop()

    async def start(self):
        # Jetson 이미지 수신 시작
        self.jetson_receiver.start()
        # ★ 이미지 수신 현황 heartbeat 시작 (버튼/퍼블리셔 로직에 간섭 없음)
        self._image_heartbeat_task = asyncio.create_task(self._image_heartbeat())

        # ★ 디바이스 등록 (실패해도 계속 진행 가능하도록 WebLinker 내부에서 처리)
        try:
            self.linker.init_device()
        except Exception as e:
            print(f"[Warn] device init failed (ok if already registered): {e}")

        # UDP 알림 서버 시작
        self.alert_transport, _ = await start_udp_server(self.alert_queue, host="0.0.0.0", port=6001)
        print("[UDP] UDP server started...")

        # 버튼 토글 큐 & 컨트롤러
        loop = asyncio.get_running_loop()
        self._toggle_queue = asyncio.Queue()

        def on_toggle():
            print("[TOGGLE] button pressed")
            loop.call_soon_threadsafe(self._toggle_queue.put_nowait, "TOGGLE")

        self.button = ButtonController(on_toggle=on_toggle)
        asyncio.create_task(self._toggle_consumer())

        # 알림 처리 루프
        while True:
            payload = await self.alert_queue.get()
            print(f"[UDP] ALERT: {payload}")
            # 알림으로 START/STOP 트리거하고 싶으면 주석 해제
            # if payload == "START":
            #     await self.enter_start()
            # elif payload == "STOP":
            #     await self.enter_stop()
            await asyncio.sleep(1)

    async def close(self):
        print("[Main] Cleaning up resources...")
        try:
            # 이미지 heartbeat 태스크 정리
            if self._image_heartbeat_task:
                self._image_heartbeat_task.cancel()

            await self._stop_publisher()
            if hasattr(self.jetson_receiver, "stop"):
                self.jetson_receiver.stop()
            if self.alert_transport:
                self.alert_transport.close()
            if self.button:
                self.button.close()
            self._udp_sock.close()
        finally:
            print("[Main] Cleanup finished.")

# ===== 엔트리포인트 =====
async def main():
    app = App()
    try:
        await app.start()
    except KeyboardInterrupt:
        print("\n[Main] KeyboardInterrupt received. Exiting...")
    except asyncio.CancelledError:
        print("[Main] Main task cancelled. Exiting...")
    finally:
        await app.close()

if __name__ == "__main__":
    asyncio.run(main())
