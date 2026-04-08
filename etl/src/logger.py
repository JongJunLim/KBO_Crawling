# Last Updated : 2026-04-08
# etl/src/logger.py
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional


# logging.LogRecord에 기본적으로 들어있는 표준 속성들
# extra 로 전달된 사용자 정의 필드를 분리할 때 사용
_STANDARD_LOG_RECORD_ATTRS = {
    "name",
    "msg",
    "args",
    "levelname",
    "levelno",
    "pathname",
    "filename",
    "module",
    "exc_info",
    "exc_text",
    "stack_info",
    "lineno",
    "funcName",
    "created",
    "msecs",
    "relativeCreated",
    "thread",
    "threadName",
    "processName",
    "process",
    "message",
    "asctime",
}


class JsonFormatter(logging.Formatter):
    """
    로그를 JSON 문자열로 직렬화하는 Formatter.

    특징:
        - 표준 로그 필드 + extra 필드를 함께 출력
        - logger.info(..., extra={...}) 패턴 지원
        - logger.exception(...)의 traceback 포함 가능
    """

    def format(self, record: logging.LogRecord) -> str:
        base_payload: Dict[str, Any] = {
            "timestamp": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
            "process": record.process,
            "thread": record.threadName,
        }

        # extra 필드 분리
        extra_payload = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _STANDARD_LOG_RECORD_ATTRS
        }

        if extra_payload:
            base_payload["extra"] = self._make_json_safe(extra_payload)

        if record.exc_info:
            base_payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(base_payload, ensure_ascii=False, default=str)

    @staticmethod
    def _make_json_safe(value: Any) -> Any:
        """
        JSON 직렬화가 어려운 객체를 안전한 형태로 변환한다.
        """
        if isinstance(value, dict):
            return {str(k): JsonFormatter._make_json_safe(v) for k, v in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [JsonFormatter._make_json_safe(v) for v in value]
        if isinstance(value, Path):
            return str(value)
        return value


def _resolve_log_level(log_level: str) -> int:
    """
    문자열 로그 레벨을 logging 상수로 변환한다.
    """
    normalized = (log_level or "INFO").upper()
    return getattr(logging, normalized, logging.INFO)


def _build_stream_handler(log_level: str) -> logging.Handler:
    """
    stdout 출력용 핸들러 생성.
    Docker 환경에서 가장 기본이 되는 핸들러.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(_resolve_log_level(log_level))
    handler.setFormatter(JsonFormatter())
    return handler


def _build_file_handler(log_level: str, log_dir: Optional[str] = None) -> Optional[logging.Handler]:
    """
    파일 출력용 핸들러 생성.
    APP_LOG_DIR 또는 전달된 log_dir 하위에 app.log 파일을 생성한다.
    """
    target_dir = log_dir or os.getenv("APP_LOG_DIR")
    if not target_dir:
        return None

    path = Path(target_dir)
    path.mkdir(parents=True, exist_ok=True)

    file_path = path / "app.log"

    handler = logging.FileHandler(file_path, encoding="utf-8")
    handler.setLevel(_resolve_log_level(log_level))
    handler.setFormatter(JsonFormatter())
    return handler


def get_logger(name: str = "kbo-etl", log_level: str = "INFO") -> logging.Logger:
    """
    애플리케이션 로거를 반환한다.

    특징:
        - 중복 핸들러 추가 방지
        - stdout + 선택적 파일 로그 동시 지원
        - JSON 로그 포맷 사용
    """
    logger = logging.getLogger(name)
    logger.setLevel(_resolve_log_level(log_level))
    logger.propagate = False

    # 이미 핸들러가 붙어 있으면 재사용
    if logger.handlers:
        return logger

    logger.addHandler(_build_stream_handler(log_level))

    file_handler = _build_file_handler(log_level)
    if file_handler is not None:
        logger.addHandler(file_handler)

    return logger


def get_child_logger(parent_name: str, child_name: str, log_level: str = "INFO") -> logging.Logger:
    """
    하위 로거를 생성한다.
    예: kbo-etl.crawler, kbo-etl.loader
    """
    full_name = f"{parent_name}.{child_name}"
    return get_logger(name=full_name, log_level=log_level)