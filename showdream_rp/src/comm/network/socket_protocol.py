import json
import struct

from .base_protocol import BaseProtocol

class SocketProtocol(BaseProtocol):
    def __init__(self, conn):
        self.conn = conn

    def send_packet(self, data: bytes):
        length = struct.pack('>I', len(data))
        self.conn.sendall(length + data)

    def recv_exact(self, length: int):
        data = b''
        while len(data) < length:
            packet = self.conn.recv(length - len(data))
            if not packet:
                return None
            data += packet
        return data

    def recv_packet(self):
        len_bytes = self.recv_exact(4)
        if not len_bytes:
            return None
        data_len = struct.unpack('>I', len_bytes)[0]
        return self.recv_exact(data_len)

    def send_json(self, data: dict):
        json_data = json.dumps(data).encode('utf-8')
        self.send_packet(json_data)

    def receive_json(self):
        if data is None:
            return None
        try:
            return json.loads(data.decode('utf-8'))
        except Exception as e:
            print(f"[R_Json] JSON decode error: {e}")
            return None
