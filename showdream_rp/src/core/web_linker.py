import os
import asyncio
import time
import requests
from typing import Optional
from urllib.parse import urlparse

from src.comm.info_send_to_WS import InfoSender
from src.comm.livekit_publisher import LiveKitPublisher


class _RateLogger:
    """이벤트 카운터를 5초 간격으로 요약 로그."""
    def __init__(self, label: str, interval: float = 5.0):
        self.label = label
        self.interval = interval
        self._cnt = 0
        self._last_ts = time.time()
        self._task: Optional[asyncio.Task] = None

    def incr(self, n: int = 1):
        self._cnt += n

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def _run(self):
        while True:
            await asyncio.sleep(self.interval)
            now = time.time()
            dt = now - self._last_ts
            cnt, self._cnt = self._cnt, 0
            self._last_ts = now
            print(f"[SEND] {self.label}: {cnt} events in {dt:.1f}s ({cnt/dt:.2f}/s)")


class WebLinker:
    """
    디바이스 등록, LiveKit 토큰 발급 재시도, 연결/해제 + 전송 확인 로그.
    """

    def __init__(
        self,
        device_id: Optional[str] = None,
        livekit_url: Optional[str] = None,
        token_api_url: Optional[str] = None,
        device_init_url: Optional[str] = None,
        debug: bool = True,
    ):
        self.device_id = device_id or os.getenv("DEVICE_ID", "b910ff0ba8be2dda")
        self.livekit_url = livekit_url or os.getenv("LIVEKIT_URL", "wss://i13b104.p.ssafy.io/livekit")
        self.token_api_url = token_api_url or os.getenv(
            "TOKEN_API_URL", "https://i13b104.p.ssafy.io/api/livekit/token/publisher"
        )
        self.device_init_url = device_init_url or os.getenv(
            "DEVICE_INIT_URL", "https://i13b104.p.ssafy.io/api/devices/init/raw"
        )
        self.debug = debug
        self._send_logger: Optional[_RateLogger] = None

    def _host(self, url: str) -> str:
        try:
            return urlparse(url).netloc or url
        except Exception:
            return url

    def init_device(self) -> Optional[dict]:
        """디바이스 정보를 서버에 등록/갱신(실패해도 진행)."""
        try:
            if self.debug:
                print(f"[WebLinker] init_device → {self.device_init_url}")
            sender = InfoSender(self.device_init_url)
            resp = sender.send_info()
            print("[WebLinker] Device init response:", resp)
            return resp
        except Exception as e:
            print(f"[WebLinker][WARN] device init failed (ok if already registered): {e}")
            return None

    async def connect_publisher(self, frame_queue) -> LiveKitPublisher:
        """토큰 확보 후 LiveKit 연결을 완료한 퍼블리셔를 반환."""
        if self.debug:
            print(f"[WebLinker] device_id={self.device_id}")
            print(f"[WebLinker] livekit={self._host(self.livekit_url)} token_api={self._host(self.token_api_url)}")

        t0 = time.time()
        token = await self._fetch_publisher_token_forever()
        t1 = time.time()
        if self.debug:
            print(f"[WebLinker] token latency={(t1 - t0):.2f}s, token_len={len(token) if token else 0}")

        publisher = LiveKitPublisher(
            identity=self.device_id,
            url=self.livekit_url,
            token=token,
            frame_queue=frame_queue,
        )

        # 전송 확인용 훅/로거 세팅 (가능한 경우에만)
        self._send_logger = _RateLogger("frames_sent", 5.0)
        self._send_logger.start()

        # 퍼블리셔가 훅을 제공하면 연결
        hook_set = False
        try:
            # 1) set_frame_send_hook(callback) 스타일
            if hasattr(publisher, "set_frame_send_hook"):
                publisher.set_frame_send_hook(lambda: self._send_logger.incr())
                hook_set = True
            # 2) on_frame_sent 속성 콜백 스타일
            elif hasattr(publisher, "on_frame_sent"):
                setattr(publisher, "on_frame_sent", lambda: self._send_logger.incr())
                hook_set = True
        except Exception as e:
            print(f"[WebLinker][WARN] cannot attach frame send hook: {e}")

        if self.debug:
            print(f"[WebLinker] send_hook_attached={hook_set}")

        await publisher.connect()
        print("[WebLinker] LiveKit connected.")

        # 상태 덤프(가능한 속성만)
        try:
            is_conn = getattr(publisher, "is_connected", None)
            room = getattr(publisher, "room", None)
            room_name = getattr(room, "name", None) if room else None
            print(f"[WebLinker] state is_connected={is_conn} room={room_name}")
        except Exception:
            pass

        # 퍼블리시 태스크 크래시 로그 연결(가능 시)
        try:
            pub_task = getattr(publisher, "publish_task", None)
            if asyncio.isfuture(pub_task) or isinstance(pub_task, asyncio.Task):
                pub_task.add_done_callback(self._publish_done_logger)
        except Exception:
            pass

        return publisher

    def _publish_done_logger(self, task: asyncio.Task):
        try:
            task.result()
            print("[WebLinker] publish task finished cleanly.")
        except Exception as e:
            print(f"[WebLinker][ERR] publish task crashed: {e}")

    async def safe_disconnect_publisher(self, publisher: Optional[LiveKitPublisher]) -> None:
        """퍼블리셔를 안전하게 종료."""
        if not publisher:
            return
        try:
            is_conn = getattr(publisher, "is_connected", False)
            if getattr(publisher, "room", None) and is_conn:
                await publisher.room.disconnect()
                print("[WebLinker] LiveKit disconnected.")
        except Exception as e:
            print(f"[WebLinker][WARN] disconnect failed: {e}")

    async def _fetch_publisher_token_forever(self, retry_delay: int = 5, timeout: int = 5) -> str:
        """토큰을 얻을 때까지 무한 재시도."""
        while True:
            try:
                print("[WebLinker] Requesting token...")
                resp = await asyncio.to_thread(
                    requests.post,
                    self.token_api_url,
                    json={"room": self.device_id, "identity": self.device_id},
                    timeout=timeout,
                )
                code = resp.status_code
                ok = 200 <= code < 300
                if self.debug:
                    print(f"[WebLinker] token_resp status={code} ok={ok}")
                resp.raise_for_status()
                token = resp.json().get("token")
                if token:
                    print("[WebLinker] Token received successfully.")
                    return token
                raise RuntimeError("Token not present in response JSON")
            except Exception as e:
                print(f"[WebLinker][WARN] Failed to fetch token, retrying in {retry_delay}s: {e}")
                await asyncio.sleep(retry_delay)
