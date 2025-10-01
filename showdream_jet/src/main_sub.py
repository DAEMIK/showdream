#!/usr/bin/env python3
"""
Jetson main launcher with proper ROS2 / venv environment injection.

- RPi -> Jetson:
  - BUTTON_PORT(5005): START(대기용, IDLE일 때만), MOVE/STOP(주행 중 run_drive가 수신)
  - CONTROL_PORT(5006): STOP(모드 종료 트리거)
- START 수신 → run_detection, run_drive 각각 별도 프로세스로 기동
- STOP 수신 → 두 프로세스 안전 종료 후 다시 START 대기

중요: rclpy import 실패 방지를 위해 아래 순서로 환경을 주입:
  1) source $ROS_SETUP (default: /opt/ros/humble/setup.bash)
  2) source $VENV_ACTIVATE (default: ./venv/bin/activate or ./.venv/bin/activate)
  3) env -0 로 얻은 환경을 os.environ 에 병합
  4) PYTHONPATH 를 sys.path 에 반영
이렇게 해두면 multiprocessing으로 띄운 자식들도 rclpy 를 정상 import 가능.
"""

import os
import sys
import time
import socket
import signal
import subprocess
import multiprocessing as mp
from contextlib import closing
from pathlib import Path
from typing import Iterable

# -----------------------
# 포트 설정 (고정 써도 되고, 필요하면 환경변수로 바꿔도 됨)
# -----------------------
BUTTON_PORT  = int(os.getenv("BUTTON_PORT", "5005"))
CONTROL_PORT = int(os.getenv("CONTROL_PORT", "5006"))
LISTEN_IP    = os.getenv("LISTEN_IP", "0.0.0.0")

# -----------------------
# ROS/venv 경로 (환경변수로 재정의 가능)
# -----------------------
DEFAULT_ROS_SETUP_CANDIDATES = [
    "/opt/ros/humble/setup.bash",
    "/opt/ros/foxy/setup.bash",
    "/opt/ros/galactic/setup.bash",
]
ROS_SETUP = os.getenv("ROS_SETUP", "")

# venv activate 후보 (repo 루트 기준)
REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_VENV_CANDIDATES = [
    str(REPO_ROOT / ".venv/bin/activate"),
    str(REPO_ROOT / "venv/bin/activate"),
]
VENV_ACTIVATE = os.getenv("VENV_ACTIVATE", "")


def _first_existing(paths: Iterable[str]) -> str | None:
    for p in paths:
        if p and Path(p).exists():
            return p
    return None


def load_env_from_shell(ros_setup: str | None, venv_activate: str | None) -> None:
    """
    bash를 통해 `source <ros_setup> && source <venv_activate> && env -0`를 실행하고
    그 결과를 현재 프로세스의 os.environ 에 주입한다.
    이후 PYTHONPATH 를 sys.path 에 반영해 rclpy 가 import 되도록 만든다.
    """
    parts = []
    if ros_setup:
        parts.append(f"source '{ros_setup}'")
    if venv_activate:
        parts.append(f"source '{venv_activate}'")
    parts.append("env -0")

    cmd = " && ".join(parts)
    # 쉘에서 실행(로그인 셸X, 비로그인 bash로 충분)
    proc = subprocess.run(
        ["/bin/bash", "-c", cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        sys.stderr.write(f"[ENV][WARN] Failed to source env. rc={proc.returncode}\n{proc.stderr.decode()}\n")

    # env -0 결과 파싱
    out = proc.stdout
    for entry in out.split(b"\x00"):
        if not entry:
            continue
        k, _, v = entry.partition(b"=")
        try:
            os.environ[k.decode()] = v.decode()
        except Exception:
            pass

    # PYTHONPATH -> sys.path 주입
    pypp = os.environ.get("PYTHONPATH", "")
    if pypp:
        for p in pypp.split(os.pathsep):
            if p and p not in sys.path:
                sys.path.insert(0, p)

    # LD_LIBRARY_PATH 같은 것도 자식에게 그대로 상속됨 (multiprocessing은 env 상속)


def _udp_listen_once(ip: str, port: int, wanted_tokens: set[str], timeout: float | None = None) -> str | None:
    """원하는 토큰 중 하나가 올 때까지 블로킹 수신(옵션 타임아웃). 매칭 시 소문자 문자열 반환."""
    with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as sock:
        sock.bind((ip, port))
        if timeout is not None:
            sock.settimeout(timeout)
        while True:
            try:
                data, addr = sock.recvfrom(1024)
            except socket.timeout:
                return None
            msg = data.decode("utf-8", errors="ignore").strip().lower()
            print(f"[MAIN/UDP {port}] {addr} -> '{msg}'")
            if not wanted_tokens or msg in wanted_tokens:
                return msg
            # 다른 메시지는 무시하고 계속 대기


def _spawn_proc(target, name: str) -> mp.Process:
    p = mp.Process(target=target, name=name, daemon=False)
    p.start()
    return p


def _term_proc(p: mp.Process | None, name: str, grace: float = 5.0):
    if not p or not p.is_alive():
        return
    try:
        os.kill(p.pid, signal.SIGINT)  # 우선 SIGINT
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


# ---- 자식 타깃: run_detection / run_drive 를 "임포트해서" main() 실행 ----
def _run_detection():
    from scripts.run_detection import main as det_main
    det_main()

def _run_drive():
    from scripts.run_drive import main as drv_main
    drv_main()


def main():
    print(f"[MAIN] Jetson launcher starting... BUTTON_PORT={BUTTON_PORT}, CONTROL_PORT={CONTROL_PORT}")
    # 1) ROS / venv 경로 해석
    ros_setup = ROS_SETUP or _first_existing(DEFAULT_ROS_SETUP_CANDIDATES)
    venv_act = VENV_ACTIVATE or _first_existing(DEFAULT_VENV_CANDIDATES)
    print(f"[ENV] ROS_SETUP={ros_setup}  VENV_ACTIVATE={venv_act}")

    # 2) 현재 프로세스 환경에 주입 (자식들도 상속)
    load_env_from_shell(ros_setup, venv_act)

    # 3) 멀티프로세스 시작 방식: spawn 권장 (fork는 ROS2에서 드물게 문제)
    if mp.get_start_method(allow_none=True) != "spawn":
        try:
            mp.set_start_method("spawn")
        except RuntimeError:
            pass

    det_proc: mp.Process | None = None
    drv_proc: mp.Process | None = None

    try:
        while True:
            # ---------- IDLE ----------
            print("[MAIN] Waiting for START on BUTTON_PORT...")
            msg = _udp_listen_once(LISTEN_IP, BUTTON_PORT, {"start"})
            if msg != "start":
                continue

            print("[MAIN] START received -> launching run_detection & run_drive")
            det_proc = _spawn_proc(_run_detection, "run_detection")
            drv_proc = _spawn_proc(_run_drive, "run_drive")

            # ---------- RUNNING ----------
            print("[MAIN] RUNNING. Waiting for STOP on CONTROL_PORT...")
            _ = _udp_listen_once(LISTEN_IP, CONTROL_PORT, {"stop"}, timeout=None)
            print("[MAIN] STOP received -> terminating pipelines")

            _term_proc(det_proc, "run_detection")
            _term_proc(drv_proc, "run_drive")
            det_proc = None
            drv_proc = None
            print("[MAIN] pipelines terminated. Back to IDLE.")

    except KeyboardInterrupt:
        print("\n[MAIN] KeyboardInterrupt: shutting down...")
    finally:
        _term_proc(det_proc, "run_detection")
        _term_proc(drv_proc, "run_drive")
        print("[MAIN] Cleanup done.")


if __name__ == "__main__":
    main()
