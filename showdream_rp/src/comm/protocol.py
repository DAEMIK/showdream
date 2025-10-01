import struct

class PacketReceiver:
    def __init__(self, conn):
        self.conn = conn

    def recv_exact(self, length):
        """<length> byte receive"""
        data = b''
        while len(data) < length:
            packet = self.conn.recv(length - len(data))
            if not packet:
                return None
            data += packet
        return data

    def recv_packet(self):
        """
        length data receive -> receive data while length
        """
        # length data
        len_bytes = self.recv_exact(4)
        if not len_bytes:
            return None
        data_len = struct.unpack('>I', len_bytes)[0]

        # receive image data
        data = self.recv_exact(data_len)
        return data
