#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import time
import socket
import signal
import subprocess
import multiprocessing as mp
from contextlib import closing
from pathlib import Path
from typing import Iterable, Optional

# -----------------------
# 포트 설정
# -----------------------
BUTTON_PORT  = int(os.getenv("BUTTON_PORT", "5005"))  # RPi에서 START / (주행 중 MOVE/STOP은 run_drive가 별도로 수신)
CONTROL_PORT = int(os.getenv("CONTROL_PORT", "5006"))  # 모드 종료 STOP (권장)
LISTEN_IP    = os.getenv("LISTEN_IP", "0.0.0.0")

# -----------------------
# 경로/환경 설정
# -----------------------
REPO_ROOT = Path(__file__).resolve().parent.parent  # <-- src/ 상위(프로젝트 루트)
AUDIO_DIR = REPO_ROOT / "src" / "utils" / "tts_outputs"

DEFAULT_ROS_SETUP_CANDIDATES = [
    "/opt/ros/humble/setup.bash",
    "/opt/ros/foxy/setup.bash",
    "/opt/ros/galactic/setup.bash",
]
ROS_SETUP = os.getenv("ROS_SETUP", "")

DEFAULT_VENV_CANDIDATES = [
    str(REPO_ROOT / ".venv" / "bin" / "activate"),
    str(REPO_ROOT / "venv" / "bin" / "activate"),
]
VENV_ACTIVATE = os.getenv("VENV_ACTIVATE", "")

# =======================
# 오디오 재생
# =======================
class AudioPlayer:
    def __init__(self, audio_dir: Path):
        self.audio_dir = audio_dir
        self.proc: Optional[subprocess.Popen] = None

    def _which(self, cmd: str) -> Optional[str]:
        from shutil import which
        return which(cmd)

    def backends(self) -> dict:
        return {
            "ffplay":  bool(self._which("ffplay")),
            "mpg123":  bool(self._which("mpg123")),
            "aplay":   bool(self._which("aplay")),
            "paplay":  bool(self._which("paplay")),
        }

    def _build_cmd(self, path: Path) -> Optional[list]:
        # 1) ffplay
        if self._which("ffplay"):
            return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error", str(path)]
        # 2) mpg123 (MP3 전용)
        if path.suffix.lower() == ".mp3" and self._which("mpg123"):
            return ["mpg123", "-q", str(path)]
        # 3) aplay (WAV 전용)
        if path.suffix.lower() == ".wav" and self._which("aplay"):
            return ["aplay", str(path)]
        # 4) paplay
        if self._which("paplay"):
            return ["paplay", str(path)]
        return None

    def _find_by_stems(self, stems: list[str]) -> Optional[Path]:
        if not self.audio_dir.exists():
            print(f"[AUDIO] dir not found: {self.audio_dir}")
            return None
        exts = ("mp3", "wav", "ogg", "flac", "aac", "m4a")
        # 정확 일치
        for stem in stems:
            for ext in exts:
                p = self.audio_dir / f"{stem}.{ext}"
                if p.exists():
                    return p
        # 접두사 허용
        for stem in stems:
            matches = sorted(self.audio_dir.glob(f"{stem}.*"))
            if matches:
                return matches[0]
        return None

    def play(self, kind: str):
        if kind == "initialization":
            stems = ["service_initialization", "initialization"]
        elif kind == "drive_on":
            stems = ["drive_on"]
        elif kind == "drive_off":
            stems = ["drive_off"]
        else:
            print(f"[AUDIO] unknown kind: {kind}")
            return

        audio = self._find_by_stems(stems)
        if not audio:
            print(f"[AUDIO] file not found for {stems} under {self.audio_dir}")
            return
        cmd = self._build_cmd(audio)
        if not cmd:
            print("[AUDIO][WARN] no backend available (ffplay/mpg123/aplay/paplay).")
            return

        self.stop()
        print(f"[AUDIO] play({kind}): {audio}  via {cmd[0]}")
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            print(f"[AUDIO][ERR] failed to start player: {e}")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=1.0)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None


# =======================
# 환경 주입
# =======================
def _first_existing(paths: Iterable[str]) -> Optional[str]:
    for p in paths:
        if p and Path(p).exists():
            return p
    return None

def load_env_from_shell(ros_setup: Optional[str], venv_activate: Optional[str]) -> None:
    parts = []
    if ros_setup:
        parts.append(f"source '{ros_setup}'")
    if venv_activate:
        parts.append(f"source '{venv_activate}'")
    parts.append("env -0")
    cmd = " && ".join(parts)

    print(f"[ENV] sourcing: {cmd}")
    proc = subprocess.run(
        ["/bin/bash", "-c", cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        sys.stderr.write(f"[ENV][WARN] failed to source. rc={proc.returncode}\n{proc.stderr.decode()}\n")

    for entry in proc.stdout.split(b"\x00"):
        if not entry:
            continue
        k, _, v = entry.partition(b"=")
        try:
            os.environ[k.decode()] = v.decode()
        except Exception:
            pass

    pypp = os.environ.get("PYTHONPATH", "")
    if pypp:
        for p in pypp.split(os.pathsep):
            if p and p not in sys.path:
                sys.path.insert(0, p)


# =======================
# UDP 유틸
# =======================
def _udp_listen_once(ip: str, port: int, wanted_tokens: set[str], timeout: Optional[float] = None) -> Optional[str]:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as sock:
        print(f"[UDP] binding {ip}:{port} (want {wanted_tokens})")
        sock.bind((ip, port))
        if timeout is not None:
            sock.settimeout(timeout)
        while True:
            try:
                data, addr = sock.recvfrom(1024)
            except socket.timeout:
                print(f"[UDP] timeout on {port}")
                return None
            msg = data.decode("utf-8", errors="ignore").strip().lower()
            print(f"[UDP {port}] from {addr}: '{msg}'")
            if not wanted_tokens or msg in wanted_tokens:
                return msg
            print(f"[UDP {port}] ignoring '{msg}'")


# =======================
# 프로세스 관리 & 자식 타깃
# =======================
def _spawn_proc(target, name: str) -> mp.Process:
    p = mp.Process(target=target, name=name, daemon=False)
    p.start()
    print(f"[PROC] started {name} (pid={p.pid})")
    return p

def _term_proc(p: Optional[mp.Process], name: str, grace: float = 5.0):
    if not p or not p.is_alive():
        print(f"[PROC] {name} already stopped")
        return
    print(f"[PROC] stopping {name} (pid={p.pid})")
    try:
        os.kill(p.pid, signal.SIGINT)
    except Exception:
        pass

    t0 = time.time()
    while p.is_alive() and (time.time() - t0) < grace:
        time.sleep(0.1)

    if p.is_alive():
        try:
            p.terminate()
        except Exception:
            pass

    t0 = time.time()
    while p.is_alive() and (time.time() - t0) < 2.0:
        time.sleep(0.1)

    if p.is_alive():
        try:
            os.kill(p.pid, signal.SIGKILL)
        except Exception:
            pass

    print(f"[PROC] {name} stopped")

def _run_detection():
    # 프로젝트 루트 기준 import (scripts/run_detection.py)
    sys.path.insert(0, str(REPO_ROOT))
    from scripts.run_detection import main as det_main
    det_main()

def _run_drive():
    sys.path.insert(0, str(REPO_ROOT))
    from scripts.run_drive import main as drv_main
    drv_main()


# =======================
# 메인
# =======================
def main():
    print(f"[MAIN] Jetson launcher… repo={REPO_ROOT}")
    # ROS/venv 주입 (필요할 경우)
    ros_setup = ROS_SETUP or _first_existing(DEFAULT_ROS_SETUP_CANDIDATES)
    venv_act  = VENV_ACTIVATE or _first_existing(DEFAULT_VENV_CANDIDATES)
    print(f"[ENV] ROS_SETUP={ros_setup}  VENV_ACTIVATE={venv_act}")
    load_env_from_shell(ros_setup, venv_act)

    # 멀티프로세스 시작 방식 고정
    if mp.get_start_method(allow_none=True) != "spawn":
        try:
            mp.set_start_method("spawn")
        except RuntimeError:
            pass

    # 오디오 준비 & 초기화 음성 1회
    player = AudioPlayer(AUDIO_DIR)
    print(f"[AUDIO] dir={AUDIO_DIR} exists={AUDIO_DIR.exists()}")
    print(f"[AUDIO] backends={player.backends()}")
    player.play("initialization")

    det_proc: Optional[mp.Process] = None
    drv_proc: Optional[mp.Process] = None

    try:
        while True:
            # ---------- IDLE ----------
            print(f"[MAIN] Waiting for START on {LISTEN_IP}:{BUTTON_PORT} …")
            msg = _udp_listen_once(LISTEN_IP, BUTTON_PORT, {"start"})
            if msg != "start":
                print(f"[MAIN] unexpected msg in IDLE: {msg}")
                continue

            print("[MAIN] START received → launching run_detection & run_drive")
            det_proc = _spawn_proc(_run_detection, "run_detection")
            drv_proc = _spawn_proc(_run_drive, "run_drive")

            # START 큐 사운드
            player.play("drive_on")

            # ---------- RUNNING ----------
            print(f"[MAIN] RUNNING. Waiting for STOP on {LISTEN_IP}:{CONTROL_PORT} …")
            stop = _udp_listen_once(LISTEN_IP, CONTROL_PORT, {"stop"}, timeout=None)
            if stop != "stop":
                print(f"[MAIN] unexpected stop token: {stop}")

            print("[MAIN] STOP received → terminating pipelines")
            player.play("drive_off")

            _term_proc(det_proc, "run_detection")
            _term_proc(drv_proc, "run_drive")
            det_proc = None
            drv_proc = None
            print("[MAIN] pipelines terminated. Back to IDLE.")

    except KeyboardInterrupt:
        print("\n[MAIN] KeyboardInterrupt: shutting down…")
    finally:
        _term_proc(det_proc, "run_detection")
        _term_proc(drv_proc, "run_drive")
        player.stop()
        print("[MAIN] Cleanup done.")


if __name__ == "__main__":
    main()
