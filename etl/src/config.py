# Last Updated : 2026-04-08

# etl/src/config.py
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


# .env 로드
# - 현재 작업 디렉토리 기준
# - compose 환경에서는 env_file로 이미 주입되더라도, 로컬 개발 시 .env 로드가 편함
load_dotenv()


def _to_int(value: Optional[str], default: int) -> int:
    """
    환경변수 문자열을 int로 안전하게 변환한다.
    값이 없거나 변환 실패 시 default를 반환한다.
    """
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _to_bool(value: Optional[str], default: bool = False) -> bool:
    """
    환경변수 문자열을 bool로 변환한다.
    """
    if value is None:
        return default

    normalized = value.strip().lower()
    return normalized in {"1", "true", "t", "yes", "y", "on"}


@dataclass(slots=True)
class Settings:
    """
    ETL 애플리케이션 환경설정 객체.

    사용 방식:
        settings = Settings()
        print(settings.db_url)

    설계 원칙:
        - 실행에 꼭 필요한 값은 기본값 또는 검증 로직 제공
        - DB 접속 문자열은 property로 조합
        - 로컬 개발 / Docker Compose 환경 둘 다 대응
    """

    # -----------------------------
    # 일반 앱 설정
    # -----------------------------
    app_name: str = os.getenv("APP_NAME", "kbo-etl")
    app_env: str = os.getenv("APP_ENV", "dev")
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    timezone: str = os.getenv("TZ", "Asia/Seoul")

    # -----------------------------
    # KBO 수집 설정
    # -----------------------------
    kbo_base_url: str = os.getenv(
        "KBO_BASE_URL",
        "https://www.koreabaseball.com/schedule/schedule.aspx",
    )
    http_timeout_seconds: int = _to_int(os.getenv("HTTP_TIMEOUT_SECONDS"), 30)
    request_sleep_seconds: float = float(os.getenv("REQUEST_SLEEP_SECONDS", "0"))
    user_agent: str = os.getenv(
        "USER_AGENT",
        "Mozilla/5.0 (compatible; KBO-ETL/1.0; +https://www.koreabaseball.com/)",
    )

    # -----------------------------
    # DB 설정
    # -----------------------------
    db_host: str = os.getenv("DB_HOST", "localhost")
    db_port: int = _to_int(os.getenv("DB_PORT"), 5432)
    db_name: str = os.getenv("DB_NAME", os.getenv("POSTGRES_DB", "kbo"))
    db_user: str = os.getenv("DB_USER", os.getenv("POSTGRES_USER", "kbo_user"))
    db_password: str = os.getenv(
        "DB_PASSWORD", os.getenv("POSTGRES_PASSWORD", "change_me")
    )
    db_echo: bool = _to_bool(os.getenv("DB_ECHO"), False)
    db_pool_size: int = _to_int(os.getenv("DB_POOL_SIZE"), 5)
    db_max_overflow: int = _to_int(os.getenv("DB_MAX_OVERFLOW"), 10)
    db_pool_pre_ping: bool = _to_bool(os.getenv("DB_POOL_PRE_PING"), True)

    # -----------------------------
    # 경로 설정
    # -----------------------------
    raw_html_dir: str = os.getenv("RAW_HTML_DIR", "/app/data/raw")
    app_log_dir: str = os.getenv("APP_LOG_DIR", "/app/logs")

    @property
    def db_url(self) -> str:
        """
        SQLAlchemy용 PostgreSQL 접속 문자열.
        psycopg v3 드라이버 기준 dialect 사용.
        """
        return (
            f"postgresql+psycopg://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def raw_html_path(self) -> Path:
        """
        raw HTML 저장 디렉토리를 Path 객체로 반환.
        """
        return Path(self.raw_html_dir)

    @property
    def app_log_path(self) -> Path:
        """
        앱 로그 디렉토리를 Path 객체로 반환.
        """
        return Path(self.app_log_dir)

    def validate(self) -> None:
        """
        필수 설정값 검증.
        """
        required_fields = {
            "db_host": self.db_host,
            "db_name": self.db_name,
            "db_user": self.db_user,
            "db_password": self.db_password,
            "kbo_base_url": self.kbo_base_url,
        }

        missing = [key for key, value in required_fields.items() if not value]
        if missing:
            raise ValueError(f"필수 설정값이 비어 있습니다: {', '.join(missing)}")

        if self.db_port <= 0:
            raise ValueError("DB_PORT는 1 이상의 정수여야 합니다.")

        if self.http_timeout_seconds <= 0:
            raise ValueError("HTTP_TIMEOUT_SECONDS는 1 이상의 정수여야 합니다.")

    def ensure_directories(self) -> None:
        """
        앱 실행에 필요한 디렉토리를 생성한다.
        """
        self.raw_html_path.mkdir(parents=True, exist_ok=True)
        self.app_log_path.mkdir(parents=True, exist_ok=True)