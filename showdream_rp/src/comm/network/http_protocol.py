import requests
from .base_protocol import BaseProtocol

class HttpProtocol(BaseProtocol):
    def __init__(self, url: str):
        self.url = url

    def send_json(self, data: dict):
        try:
            response = requests.post(self.url, json=data, timeout=5)
            response.raise_for_status()
            print(f"[OK] response: {response.status_code}")
            return response.json()
        except requests.RequestException as e:
            print(f"[Error] HTTP Error: {e}")
            return None

    def receive_json(self):
        """Not implemented for HTTP client."""
        pass
