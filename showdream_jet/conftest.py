# conftest.py
import logging
import datetime

def pytest_configure(config):
    """
    pytest 실행시 가장 먼저 호출되는 훅 함수.
    여기서 로깅 설정을 초기화해 테스트 전체에서 공통 로그를 남길 수 있도록 합니다.
    """
    
    # 현재 시간을 기반으로 로그 파일명 생성 (예: pytest_20250728_153000.log)
    log_filename = datetime.datetime.now().strftime("logs/pytest_%Y%m%d_%H%M%S.log")

    # 로깅 설정 초기화
    logging.basicConfig(
        level=logging.INFO, # INFO 이상 레벨 로그만 기록
        format='%(asctime)s [%(levelname)s] %(message)s', # 로그 출력 포맷
        datefmt='%Y-%m-%d %H:%M:%S', # 시간 포맷
        handlers=[
            logging.FileHandler(log_filename), # 로그를 파일에 저장
            logging.StreamHandler() # 콘솔에도 동시에 출력
        ]
    )    
    