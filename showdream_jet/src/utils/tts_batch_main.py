#!/usr/bin/env python3
import os
import json
import requests

# ===== 환경설정 =====
OPENAI_TTS_URL = os.getenv(
    "OPENAI_TTS_URL",
    # GMS 프록시 사용 시:
    "https://gms.ssafy.io/gmsapi/api.openai.com/v1/audio/speech"
    # OpenAI 직접 호출 시:
    # "https://api.openai.com/v1/audio/speech"
)
API_KEY = os.getenv("GMS_API_KEY") or os.getenv("OPENAI_API_KEY")
AUTH_SCHEME = os.getenv("OPENAI_AUTH_SCHEME", "Bearer")
MODEL = os.getenv("OPENAI_TTS_MODEL", "gpt-4o-mini-tts")
VOICE = os.getenv("OPENAI_TTS_VOICE", "alloy")
SAMPLE_RATE = int(os.getenv("OPENAI_TTS_SAMPLE_RATE", "24000"))
TIMEOUT = int(os.getenv("OPENAI_TTS_TIMEOUT", "60"))

OUT_DIR = os.getenv("TTS_OUT_DIR", "tts_outputs")

SENTENCES = [
    '전진',
    

]

def tts_to_file(text: str, output_path: str) -> str:
    """text를 MP3로 받아 output_path에 저장"""
    if not API_KEY:
        raise RuntimeError("API 키가 없습니다. GMS_API_KEY 또는 OPENAI_API_KEY를 설정하세요.")

    headers = {
        "Authorization": f"{AUTH_SCHEME} {API_KEY}",
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",  # mp3
    }
    payload = {
        "model": MODEL,
        "voice": VOICE,
        "input": text,
        "format": "mp3",
        "sample_rate": SAMPLE_RATE,
    }

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    tmp_path = output_path + ".partial"

    with requests.post(
        OPENAI_TTS_URL,
        headers=headers,
        data=json.dumps(payload),
        stream=True,
        timeout=TIMEOUT,
    ) as r:
        r.raise_for_status()
        with open(tmp_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
    os.replace(tmp_path, output_path)
    return output_path

def safe_filename(text: str) -> str:
    """간단히 파일명 생성 (UTF-8 한글 파일명도 문제 없음)"""
    # 공백 → _, 슬래시 등 위험 문자 제거
    bad = '/\\:*?"<>|'
    name = text.replace(" ", "_")
    for ch in bad:
        name = name.replace(ch, "")
    return name + ".mp3"

def main():
    print(f"[TTS] 모델={MODEL}, 보이스={VOICE}, 샘플레이트={SAMPLE_RATE}")
    print(f"[TTS] 저장 폴더: {OUT_DIR}")
    successes, failures = 0, 0

    for text in SENTENCES:
        filename = safe_filename(text)
        out_path = os.path.join(OUT_DIR, filename)
        try:
            path = tts_to_file(text, out_path)
            print(f"[OK] {text} -> {path}")
            successes += 1
        except Exception as e:
            print(f"[FAIL] {text} -> {e}")
            failures += 1

    print(f"[DONE] 성공: {successes}, 실패: {failures}")

if __name__ == "__main__":
    main()

