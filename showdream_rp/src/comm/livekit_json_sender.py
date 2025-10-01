import asyncio
import json
from typing import Any, Optional

from livekit import rtc
from livekit.rtc.participant import PublishDataError

class LiveKitJsonSender:
    def __init__(self, url: str, token: str, topic: str = "alerts", reliable: bool = True, max_bytes: int = 1_000_000):
        self.url = url
        self.token = token
        self.topic = topic
        self.reliable = reliable
        self.room: Optional[rtc.Room] = None
        self.max_bytes = max_bytes

    async def connect(self):
        if self.room and self.room.connection_state == rtc.ConnectionState.CONNECTED:
            return
        self.room = rtc.Room()
        # 유용한 상태 로그
        @self.room.on("connection_state_changed")
        def _on_state(state: rtc.ConnectionState):
            print("[LK] state:", state)

        await self.room.connect(self.url, self.token)

        @self.room.on("data_received")
        def on_data_received(data: bytes, participant: Optional[rtc.RemoteParticipant], kind: rtc.DataPacketKind, topic: Optional[str]):
            if topic != self.topic:
                return
            try:
                obj = json.loads(data.decode("utf-8"))
                pid = participant.identity if participant else "unknown"
                print(f"[recv topic={topic}] from={pid} data={obj}")
            except Exception as e:
                print("[LiveKitJsonSender] JSON parse failed:", e)

    async def send(self, obj: Any, *, topic: Optional[str] = None, destination_sids: Optional[list[str]] = None, retry_reconnect: bool = True):
        if not self.room or self.room.connection_state != rtc.ConnectionState.CONNECTED:
            raise RuntimeError("Room not connected. Call connect() first.")

        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        data = text.encode("utf-8")

        if len(data) > self.max_bytes:
            raise ValueError(f"payload too large: {len(data)} > {self.max_bytes}")

        try:
            await self.room.local_participant.publish_data(
                data=data,
                reliable=self.reliable,
                destination=destination_sids or [],
                topic=topic or self.topic,
            )
        except PublishDataError as e:
            print("[LiveKitJsonSender] publish_data failed:", e)
            if retry_reconnect:
                # 간단 재연결 시도
                try:
                    await self.disconnect()
                    await self.connect()
                    await self.room.local_participant.publish_data(
                        data=data,
                        reliable=self.reliable,
                        destination=destination_sids or [],
                        topic=topic or self.topic,
                    )
                except Exception as e2:
                    print("[LiveKitJsonSender] retry after reconnect failed:", e2)
                    raise
            else:
                raise

    async def disconnect(self):
        if self.room:
            try:
                await self.room.disconnect()
            finally:
                self.room = None

