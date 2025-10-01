
from __future__ import annotations
import math
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Callable, Any


@dataclass
class NearestInfo:
    class_name: str
    distance_m: float
    bbox: List[int]     # [x1, y1, x2, y2]
    ts: float           # unix timestamp (seconds)


class NearestObject:
    """
    - 최신 탐지 리스트에서 '가장 가까운 객체'를 계산해 보관
    - 변화 감지 시 on_change 콜백 호출(예: TTSPlayer.play(class_name))
    - 스레드 세이프
    - distance_m가 None / 문자열 / numpy 숫자 등 다양한 타입일 때도 견고하게 처리
    """
    def __init__(
        self,
        min_distance: float = 0.0,        # 음수/NaN 방지용 하한
        hysteresis_m: float = 0.15,       # 너무 잦은 변경 방지(거리 변화 허용폭)
        on_change: Optional[Callable[[NearestInfo, Optional[NearestInfo]], None]] = None,
        debug: bool = False,              # 디버그 로그 출력 여부
    ):
        self._lock = threading.Lock()
        self._latest: Optional[NearestInfo] = None
        self._min_distance = float(min_distance)
        self._hysteresis_m = float(hysteresis_m)
        self._on_change = on_change
        self._debug = debug

    # ---- 내부 유틸: 숫자 변환(문자열/넘파이 포함) + NaN/inf 필터 ----
    @staticmethod
    def _to_float(x) -> Optional[float]:
        if x is None:
            return None
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) else None

    def update(self, detections: List[Dict[str, Any]]) -> Optional[NearestInfo]:
        """
        detections: [{"bbox":[x1,y1,x2,y2], "distance_m": float, "class_name": str}, ...]
        반환: 새로 선택된 NearestInfo (없으면 None)
        """
        if not detections:
            if self._debug:
                print("[NearestObject][DEBUG] empty detections")
            return None

        valid: List[tuple[float, str, List[int]]] = []
        for d in detections:
            dist = self._to_float(d.get("distance_m"))
            bbox = d.get("bbox")
            cname = d.get("class_name")

            if dist is None:
                if self._debug:
                    print(f"[NearestObject][DEBUG] skip: distance_m invalid ({d.get('distance_m')!r})")
                continue
            if dist < self._min_distance:
                if self._debug:
                    print(f"[NearestObject][DEBUG] skip: distance {dist:.3f} < min {self._min_distance:.3f}")
                continue
            if not (isinstance(bbox, (list, tuple)) and len(bbox) == 4):
                if self._debug:
                    print(f"[NearestObject][DEBUG] skip: bbox invalid ({bbox!r})")
                continue
            if not isinstance(cname, str) or not cname:
                if self._debug:
                    print(f"[NearestObject][DEBUG] skip: class_name invalid ({cname!r})")
                continue

            try:
                bx = [int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])]
            except Exception:
                if self._debug:
                    print(f"[NearestObject][DEBUG] skip: bbox cast failed ({bbox!r})")
                continue

            valid.append((dist, cname, bx))

        if not valid:
            if self._debug:
                print(f"[NearestObject][DEBUG] all invalid. raw={detections!r}")
            return None

        # 가장 가까운 항목 선택
        dist, cname, bx = min(valid, key=lambda t: t[0])
        now = time.time()
        candidate = NearestInfo(
            class_name=cname,
            distance_m=dist,
            bbox=bx,
            ts=now
        )

        changed = False
        prev: Optional[NearestInfo] = None
        with self._lock:
            prev = self._latest
            if prev is None:
                changed = True
            else:
                # 클래스 변경 or 거리 변화가 히스테리시스 초과
                if (candidate.class_name != prev.class_name) or \
                   (abs(candidate.distance_m - prev.distance_m) > self._hysteresis_m):
                    changed = True
            # 최신 스냅샷은 변경 여부와 관계없이 항상 갱신
            self._latest = candidate

        if changed and self._on_change:
            try:
                self._on_change(candidate, prev)
            except Exception as e:
                if self._debug:
                    print(f"[NearestObject][DEBUG] on_change error: {e!r}")

        return candidate

    def get_latest(self) -> Optional[NearestInfo]:
        with self._lock:
            return self._latest

    def clear(self) -> None:
        with self._lock:
            self._latest = None

