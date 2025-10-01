# src/audio/tts_player.py
import os
import time
import threading
from typing import Dict, Iterable, Optional, Any

class TTSPlayer:
    """
    - 사전 녹음된 MP3를 mpg123로 비동기 재생
    - 키→파일 매핑(AUDIO_MAP), 클래스명 별칭(CLASS_ALIAS), 쿨다운/중복 방지 지원
    - 기본 경로: env TTS_AUDIO_DIR 또는 "src/utils/tts_outputs"
    """

    def __init__(
        self,
        audio_dir: Optional[str] = None,
        audio_map: Optional[Dict[str, str]] = None,
        class_alias: Optional[Dict[str, str]] = None,
        cooldown_sec: float = 2.5,
        allow_overlap: bool = False,
        suppress_output: bool = True,
    ):
        self.audio_dir = audio_dir or os.getenv("TTS_AUDIO_DIR", "src/utils/tts_outputs")
        self.audio_map = audio_map or {
            "tv":"tv.mp3",
            "table":"table.mp3",
            "sofa":"sofa.mp3",
            "shelf":"shelf.mp3",
            "person":"person.mp3",
            "notebook":"notebook.mp3",
            "moniter":"moniter.mp3",  # 'monitor'는 alias로 매핑
            "extinguisher":"extinguisher.mp3",
            "door":"door.mp3",
            "desk":"desk.mp3",
            "chair":"chair.mp3",
            "cabinet":"cabinet.mp3",
            "box":"box.mp3",
            "bag":"bag.mp3",
            "back":"back.mp3",
            "airconditioner":"airconditioner.mp3",
            "object":"object.mp3",
            "go":"go.mp3",
        }
        self.class_alias = class_alias or {
            "monitor": "moniter",
            "laptop": "notebook",
            "aircon": "airconditioner",
            "air_conditioner": "airconditioner",
            "air-conditioner": "airconditioner",
            "fire_extinguisher": "extinguisher",
            "fire-extinguisher": "extinguisher",
        }
        self.cooldown_sec = cooldown_sec
        self.allow_overlap = allow_overlap
        self.suppress_output = suppress_output

        self._busy = False
        self._lock = threading.Lock()
        self._last_play_at: Dict[str, float] = {}

    # ---------- 설정/조회 ----------
    def set_audio_dir(self, path: str) -> None:
        self.audio_dir = path

    def update_map(self, audio_map: Dict[str, str]) -> None:
        self.audio_map.update(audio_map)

    def update_alias(self, class_alias: Dict[str, str]) -> None:
        self.class_alias.update(class_alias)

    def is_busy(self) -> bool:
        with self._lock:
            return self._busy

    # ---------- 내부 유틸 ----------
    def _normalize_key(self, name: Any) -> str:
        """
        음성 키를 문자열로 정규화.
        - str: strip/lower
        - dict: class_name | name | label | type 중 첫 문자열
        - object: .class_name | .name | .label | .type 속성 중 첫 문자열
        - 그 외: str()로 안전 변환
        별칭(class_alias) 적용 후 키 반환.
        """
        key = ""

        # 1) 문자열
        if isinstance(name, str):
            key = name.strip().lower()

        # 2) dict
        elif isinstance(name, dict):
            for k in ("class_name", "name", "label", "type"):
                v = name.get(k)
                if isinstance(v, str):
                    key = v.strip().lower()
                    break
            if not key:
                try:
                    key = str(name).strip().lower()
                except Exception:
                    key = ""

        # 3) 커스텀 객체(NearestInfo 등)
        else:
            for attr in ("class_name", "name", "label", "type"):
                if hasattr(name, attr):
                    v = getattr(name, attr)
                    if isinstance(v, str):
                        key = v.strip().lower()
                        break
            if not key:
                try:
                    key = str(name).strip().lower()
                except Exception:
                    key = ""

        # 별칭 적용
        return self.class_alias.get(key, key)

    def _resolve_path(self, key: str) -> Optional[str]:
        filename = self.audio_map.get(key)
        if not filename:
            return None
        path = os.path.join(self.audio_dir, filename)
        return path if os.path.isfile(path) else None

    def _play_mp3(self, path: str) -> None:
        if self.suppress_output:
            os.system(f'mpg123 "{path}" >/dev/null 2>&1')
        else:
            os.system(f'mpg123 "{path}"')

    # ---------- 공개 API ----------
    def play(self, name: Any) -> bool:
        """
        name: 탐지 class_name / AUDIO_MAP 키 / dict 또는 객체(NearestInfo 등)
        반환: 재생 시작(True) / 스킵(False)
        """
        key = self._normalize_key(name)
        path = self._resolve_path(key)
        if not path:
            return False

        # 쿨다운 체크
        now = time.time()
        last = self._last_play_at.get(key, 0.0)
        if self.cooldown_sec > 0 and (now - last) < self.cooldown_sec:
            return False
        self._last_play_at[key] = now

        # 겹침 방지
        if not self.allow_overlap:
            with self._lock:
                if self._busy:
                    return False
                self._busy = True

        def run():
            try:
                self._play_mp3(path)
            finally:
                if not self.allow_overlap:
                    with self._lock:
                        self._busy = False

        threading.Thread(target=run, daemon=True).start()
        return True

    def play_many(self, name: Any, name2: Any) -> bool:
        """
        name/name2: 탐지 class_name / AUDIO_MAP 키 / dict 또는 객체(NearestInfo 등)
        두 개를 순차 재생. 둘째 키가 없거나 파일이 없으면 자동 스킵.
        반환: 첫 번째 재생 시작(True) / 스킵(False)
        """
        if name2 is None:
            name2 = "object"

        key1 = self._normalize_key(name)
        key2 = self._normalize_key(name2)

        path1 = self._resolve_path(key1)
        if not path1:
            return False
        path2 = self._resolve_path(key2)  # 없으면 스킵

        # 쿨다운 체크 (첫 키 기준)
        now = time.time()
        last = self._last_play_at.get(key1, 0.0)
        if self.cooldown_sec > 0 and (now - last) < self.cooldown_sec:
            return False
        self._last_play_at[key1] = now

        # 겹침 방지
        if not self.allow_overlap:
            with self._lock:
                if self._busy:
                    return False
                self._busy = True

        def run():
            try:
                self._play_mp3(path1)
                if path2:
                    self._play_mp3(path2)
            finally:
                if not self.allow_overlap:
                    with self._lock:
                        self._busy = False

        threading.Thread(target=run, daemon=True).start()
        return True
