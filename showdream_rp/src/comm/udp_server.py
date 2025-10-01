# udp_server.py
import asyncio

class SimpleUDP(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport
        addr = transport.get_extra_info("sockname")
        print(f"[SRV] Listening on {addr}")

    def datagram_received(self, data, addr):
        print(f"[SRV] From {addr}: {data.decode('utf-8', 'ignore')}")

async def main(host="0.0.0.0", port=6001):
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: SimpleUDP(),
        local_addr=(host, port),
    )
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        transport.close()

if __name__ == "__main__":
    asyncio.run(main())

