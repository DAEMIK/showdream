from .network.http_protocol import HttpProtocol

class InfoSender:
    def __init__(self, server_url: str):
        self.protocol = HttpProtocol(server_url)

    def get_rpi_serial(self):
        try:
            with open('/proc/cpuinfo', 'r') as f:
                for line in f:
                    if line.strip().startswith('Serial'):
                        return line.strip().split(':')[1].strip()
        except FileNotFoundError:
            return None

    def send_info(self):
        serial = self.get_rpi_serial()
        if not serial:
            print("[Error] Cannot find serial num")
            return None
        payload = {"serial": serial}
        print(payload)
        return self.protocol.send_json(payload)
