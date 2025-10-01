from abc import ABC, abstractmethod

class BaseProtocol(ABC):
    @abstractmethod
    def send_json(self, data: dict):
        """json 데이터를 전송하는 공통 메서드"""
        pass

    @abstractmethod
    def receive_json(self)->dict:
        """socket 통신의 경우 json은 수산, http는 구현 필요 없음"""
        pass
