import asyncio
from queue import Queue, Empty
from livekit import rtc
import cv2
import numpy as np

class LiveKitPublisher:
    """
    Jetson/RPi에서 받은 이미지 프레임을 LiveKit 데이터 채널로 발행(Publish)하는 클래스.
    리사이즈, 압축, 전송 속도 제어 기능 포함.
    """
    def __init__(self, identity: str, url: str, token: str, frame_queue: Queue):
        """
        LiveKitPublisher를 초기화합니다.

        :param identity: 참가자 식별자 (보통 deviceId)
        :param url: LiveKit 서버 URL (wss://...)
        :param token: 접속용 JWT 토큰
        :param frame_queue: 이미지 바이트 데이터가 들어오는 동기 큐
        """
        self.identity = identity
        self.url = url
        self.token = token
        self.room = rtc.Room()
        self.frame_queue = frame_queue
        self.is_connected = False
        self._publish_task = None

        # 이벤트 리스너 등록
        self.room.on('connection_state_changed', self._on_connection_state_changed)

    async def connect(self):
        """LiveKit 룸에 비동기적으로 연결합니다."""
        print("[LiveKit] Attempting to connect...")
        await self.room.connect(self.url, self.token)
        self.is_connected = True
        print(f"[LiveKit] Successfully connected to room: {self.room.name}")

    def _on_connection_state_changed(self, state: rtc.ConnectionState):
        """연결 상태 변경 시 호출되는 콜백 함수."""
        print(f"[LK] Connection state changed: {state}")
        if state == rtc.ConnectionState.CONN_DISCONNECTED:
            self.is_connected = False
            if self._publish_task:
                self._publish_task.cancel()

    async def publish_frames_from_queue(self):
        """
        Queue에서 프레임을 지속적으로 가져와, 처리 후 데이터 채널로 전송하는 메인 루프.
        """
        print("[LiveKit] Starting frame publishing loop...")
        frame_counter = 0
        
        # 목표 FPS를 설정하여 전송 속도를 제어합니다.
        target_fps = 15  # 초당 15프레임으로 제한
        min_interval = 1.0 / target_fps

        while self.is_connected:
            start_time = asyncio.get_event_loop().time()
            
            try:
                # 1. 큐에서 원본 이미지 바이트를 가져옵니다.
                original_frame_data = self.frame_queue.get_nowait()
                
                # 2. 바이트를 OpenCV 이미지로 디코딩합니다.
                np_arr = np.frombuffer(original_frame_data, np.uint8)
                img = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
                
                if img is None:
                    print("[WARN] Frame decode failed. Skipping.")
                    continue

                # 3. 이미지를 전송에 적합한 크기로 리사이즈합니다.
                target_width = 640
                height, width, _ = img.shape
                if width > target_width:
                    scale = target_width / width
                    new_width = int(width * scale)
                    new_height = int(height * scale)
                    resized_img = cv2.resize(img, (new_width, new_height))
                else:
                    resized_img = img

                # 4. WebP로 재압축하여 데이터 크기를 크게 줄입니다. (품질 20)
                encode_param = [int(cv2.IMWRITE_WEBP_QUALITY), 20]
                result, encoded_image = cv2.imencode('.webp', resized_img, encode_param)
                
                if not result:
                    print("[WARN] Frame re-encode to WebP failed. Skipping.")
                    continue

                final_payload = encoded_image.tobytes()

                # 5. 최종 데이터를 LiveKit으로 전송합니다.
                # await 대신 create_task를 사용하여 교착 상태를 방지합니다.
                asyncio.create_task(
                    self.room.local_participant.publish_data(final_payload)
                )

                frame_counter += 1
                if frame_counter % 30 == 0: # 30프레임마다 로그 출력
                    print(f"[DEBUG] Frame #{frame_counter}: Sent payload of {len(final_payload)} bytes")

            except Empty:
                # 큐가 비어있으면 짧게 대기하여 CPU 낭비를 막습니다.
                await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                print("[LiveKit] Publish task was cancelled.")
                break
            except Exception as e:
                print(f"[Error] An unexpected error occurred in publish loop: {e}")
            
            # 6. 전송 속도 제어 (Throttling)
            # 현재 프레임 처리에 걸린 시간을 계산하고, 목표 FPS를 맞추기 위해 필요하다면 대기합니다.
            elapsed_time = asyncio.get_event_loop().time() - start_time
            wait_time = min_interval - elapsed_time
            if wait_time > 0:
                await asyncio.sleep(wait_time)

    async def start(self):
        """
        LiveKit 룸에 연결하고, 백그라운드에서 프레임 발행을 시작하는 진입점 메소드.
        """
        await self.connect()
        self._publish_task = asyncio.create_task(self.publish_frames_from_queue())
        print("[Publisher] Start sequence completed. Publishing in background.")
