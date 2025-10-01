import asyncio
import os
import socket
import time
from queue import Queue
from typing import Optional

from src.comm.jetson_image_receiver import JetsonImageReceiver
from src.comm.rpi_udp_alert_server import start_udp_server
from src.core.web_linker import WebLinker
from src.core.button_controller import ButtonController


class LoggingQueue:
    def __init__(self, maxsize: int = 0, label: str = "FRAMEQ"):
        self._q = Queue(maxsize=maxsize)
        self._label = label
        self._puts = 0
        self._gets = 0
        self._last_report = time.time()

    def put(self, item, block: bool = True, timeout: Optional[float] = None):
        self._q.put(item, block=block, timeout=timeout)
        self._puts += 1

    def put_nowait(self, item):
        self._q.put_nowait(item)
        self._puts += 1

    def get(self, block: bool = True, timeout: Optional[float] = None):
        item = self._q.get(block=block, timeout=timeout)
        self._gets += 1
        return item

    def get_nowait(self):
        item = self._q.get_nowait()
        self._gets += 1
        return item

    def qsize(self) -> int:
        return self._q.qsize()

    def empty(self) -> bool:
        return self._q.empty()

    def full(self) -> bool:
        return self._q.full()

    def task_done(self):
        return self._q.task_done()

    def join(self):
        return self._q.join()

    def report(self, interval: float = 5.0):
        now = time.time()
        if now - self._last_report >= interval:
            puts, gets = self._puts, self._gets
            self._puts = 0
            self._gets = 0
            self._last_report = now
            print(f"[{self._label}] +put={puts}, -get={gets}, qsize={self.qsize()} (last {interval:.0f}s)")


class App:
    def __init__(self):
        # 이미지 큐 & 수신기
        self.image_queue = LoggingQueue(maxsize=30, label="FRAMEQ")
        self.jetson_receiver = JetsonImageReceiver(image_queue=self.image_queue, port=9999)

        # UDP 경보 수신 서버
        self.alert_queue: asyncio.Queue = asyncio.Queue(maxsize=10)
        self.alert_transport = None

        # Web 연동
        self.linker = WebLinker()

        # 퍼블리셔
        self.publisher = None
        self.publish_task = None

        # 상태
        self.is_running = False  # START 모드 여부

        # 젯슨 알림용 UDP
        self.jetson_ip = os.getenv("JETSON_IP", "192.168.137.188")
        self.jetson_port = int(os.getenv("JETSON_PORT", "5005"))
        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        # 버튼/토글 큐는 루프 실행 후(start) 생성
        self._mode_toggle_queue: asyncio.Queue | None = None
        self.button: ButtonController | None = None

        # 로깅 태스크
        self._imglog_task: Optional[asyncio.Task] = None

        self.on_alert = None

    async def start(self):
        # Jetson 이미지 수신 시작
        self.jetson_receiver.start()
        print("[IMAGE] Jetson image receiver started...")

        # 디바이스 등록(실패해도 계속)
        self.linker.init_device()

        # UDP 알림 서버 시작
        self.alert_transport, _ = await start_udp_server(
            self.alert_queue, host="0.0.0.0", port=6001
        )
        print("[UDP] UDP server started...")

        # 현재 이벤트 루프에 바인딩
        loop = asyncio.get_running_loop()
        self._mode_toggle_queue = asyncio.Queue()

        def _toggle():
            loop.call_soon_threadsafe(self._mode_toggle_queue.put_nowait, "TOGGLE")

        # 버튼 컨트롤러 생성 (버튼부 그대로)
        self.button = ButtonController(on_toggle=_toggle)

        # 모드 토글 이벤트 소비 태스크
        asyncio.create_task(self._mode_toggle_consumer())

        # 5초 주기 이미지/퍼블리시 상태 로거
        self._imglog_task = asyncio.create_task(self._image_logger())

        # 자동 START 진입
        await self._enter_start_mode()

        # 메인 루프: UDP 경보 처리
        try:
            while True:
                msg = await self.alert_queue.get()
                now = time.strftime("%Y-%m-%d %H:%M:%S")
                print(f"[UDP][{now}] ALERT: {msg}")
                await asyncio.sleep(1)
                if self.on_alert:
                    try:
                        if asyncio.iscoroutinefunction(self.on_alert):
                            await self.on_alert(msg)
                        else:
                            await loop.run_in_executor(None, self.on_alert, msg)
                    except Exception as cb_err:
                        print(f"[WARN] on_alert callback error: {cb_err}")
        except asyncio.CancelledError:
            pass

    async def _image_logger(self):
        last_q = self.image_queue.qsize()
        grow_streak = 0
        while True:
            await asyncio.sleep(5)
            self.image_queue.report(interval=5.0)

            # 퍼블리셔 상태
            pub_state = "NONE"
            if self.publish_task is None:
                pub_state = "NOT_STARTED"
            elif self.publish_task.done():
                try:
                    self.publish_task.result()
                    pub_state = "DONE_OK"
                except asyncio.CancelledError:
                    pub_state = "CANCELLED"
                except Exception as e:
                    pub_state = f"DONE_ERR: {e}"
            else:
                pub_state = "RUNNING"

            is_conn = getattr(self.publisher, "is_connected", None) if self.publisher else None
            print(f"[PUBLISH] task={pub_state} is_connected={is_conn}")

            q = self.image_queue.qsize()
            if q > last_q:
                grow_streak += 1
            else:
                grow_streak = 0
            last_q = q
            if grow_streak >= 3:
                print("[IMAGE][WARN] qsize rising for >=15s. Publisher likely not draining (web send stalled?).")

    async def _mode_toggle_consumer(self):
        """버튼 3연타 토글 이벤트 처리."""
        assert self._mode_toggle_queue is not None
        while True:
            _ = await self._mode_toggle_queue.get()
            if not self.is_running:
                await self._enter_start_mode()
            else:
                await self._enter_stop_mode()

    async def _enter_start_mode(self):
        """START: LiveKit 연결 + 젯슨 START + 버튼 신호 활성화."""
        if self.is_running:
            return
        print("[MODE] ENTER START")
        try:
            # LiveKit 연결
            self.publisher = await self.linker.connect_publisher(frame_queue=self.image_queue)
            print("[PUBLISH] publisher connected, starting queue->web task...")

            # 퍼블리셔 발행 루프 시작
            self.publish_task = asyncio.create_task(self.publisher.publish_frames_from_queue())
            self.publish_task.add_done_callback(self._publish_done_logger)
            print("[PUBLISH] publish task started.")

            # 젯슨 통지
            self._notify_jetson("START")

            # 버튼부는 존재하는 메서드만 안전 호출
            if self.button:
                if hasattr(self.button, "set_running"):
                    self.button.set_running(True)

            self.is_running = True
        except Exception as e:
            print(f"[MODE][ERR] start failed: {e}")
            await self.linker.safe_disconnect_publisher(self.publisher)
            self.publisher = None
            if self.publish_task:
                self.publish_task.cancel()
                self.publish_task = None

    def _publish_done_logger(self, task: asyncio.Task):
        try:
            task.result()
            print("[PUBLISH] publish task finished cleanly.")
        except asyncio.CancelledError:
            print("[PUBLISH] publish task cancelled.")
        except Exception as e:
            print(f"[PUBLISH][ERR] publish task crashed: {e}")

    async def _enter_stop_mode(self):
        """STOP: 퍼블리셔 종료 + 젯슨 STOP + 버튼 신호 비활성."""
        if not self.is_running:
            return
        print("[MODE] ENTER STOP")
        try:
            if self.publish_task and not self.publish_task.done():
                self.publish_task.cancel()
            self.publish_task = None
            await self.linker.safe_disconnect_publisher(self.publisher)
            self.publisher = None

            # 젯슨 통지
            self._notify_jetson("STOP")

            # 버튼부는 존재하는 메서드만 안전 호출
            if self.button and hasattr(self.button, "set_running"):
                self.button.set_running(False)
        finally:
            self.is_running = False

    def _notify_jetson(self, msg: str):
        try:
            self._udp_sock.sendto(msg.encode("utf-8"), (self.jetson_ip, self.jetson_port))
            print(f"[Main→Jetson] {msg}")
        except Exception as e:
            print(f"[Main][WARN] UDP send failed: {e}")

    async def close(self):
        print("[Main] Cleaning up resources...")
        try:
            if self.publish_task and not self.publish_task.done():
                self.publish_task.cancel()
            await self.linker.safe_disconnect_publisher(self.publisher)
            self.publisher = None

            if hasattr(self.jetson_receiver, "stop"):
                self.jetson_receiver.stop()

            if self.alert_transport:
                self.alert_transport.close()

            if self.button and hasattr(self.button, "close"):
                self.button.close()
            self._udp_sock.close()

            if self._imglog_task and not self._imglog_task.done():
                self._imglog_task.cancel()
        finally:
            print("[Main] Cleanup finished.")


async def main():
    app = App()

    async def handle_alert_in_main(msg: str):
        print(f"[MAIN] got alert: {msg}")
        if msg == "충돌됨":
            print("[MAIN] 충돌 대응 로직 수행!")

    app.on_alert = handle_alert_in_main

    try:
        await app.start()
    except KeyboardInterrupt:
        print("\n[Main] KeyboardInterrupt received. Exiting...")
    finally:
        await app.close()


if __name__ == "__main__":
    asyncio.run(main())