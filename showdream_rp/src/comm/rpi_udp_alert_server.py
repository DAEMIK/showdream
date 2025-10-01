# rpi_udp_alert_server.py
import asyncio
import json

class CollisionUDPProtocol(asyncio.DatagramProtocol):
    def __init__(self, loop: asyncio.AbstractEventLoop, alert_queue: "asyncio.Queue[dict]"):
        self.loop = loop
        self.alert_queue = alert_queue
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore
        sockname = self.transport.get_extra_info("sockname")
        print(f"[UDP] listening on {sockname}")

    def datagram_received(self, data: bytes, addr) -> None:
        try:
            text = data.decode("utf-8", errors="ignore")
            obj = json.loads(text) if text.strip().startswith("{") else {"message": text}
        except Exception as e:
            print(f"[UDP] invalid data from {addr}: {e}")
            obj = {"message": "충돌됨"}

        # LiveKit로 보낼 알림 형태로 정규화
        payload = {
            "type": obj.get("type", "WARNING"),
            "message": obj.get("message", "충돌됨"),
            "source": obj.get("source", "jetson"),
            "ts": obj.get("ts"),
        }

        # 이벤트루프에 안전하게 enqueue
        def _enqueue():
            try:
                self.alert_queue.put_nowait(payload)
            except asyncio.QueueFull:
                print("[UDP] alert_queue full; dropping alert")

        self.loop.call_soon_threadsafe(_enqueue)

        # ACK 회신 (id가 있으면 그대로 돌려줌)
        if self.transport:
            msg_id = obj.get("id")
            if msg_id:
                ack = json.dumps({"ack": msg_id}).encode("utf-8")
                self.transport.sendto(ack, addr)

    def error_received(self, exc: Exception) -> None:
        print(f"[UDP] error: {exc}")

async def start_udp_server(alert_queue: "asyncio.Queue[dict]",
                           host: str = "0.0.0.0", port: int = 6001):
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        lambda: CollisionUDPProtocol(loop, alert_queue),
        local_addr=(host, port),
    )
    return transport, protocol

