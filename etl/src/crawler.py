# Last Updated : 2026-04-08
# etl/src/crawler.py
from __future__ import annotations

import time
from datetime import date
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests


DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}


def _validate_url(base_url: str) -> None:
    """
    입력 URL의 기본 형식을 검증한다.
    """
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"지원하지 않는 URL scheme 입니다: {base_url}")
    if not parsed.netloc:
        raise ValueError(f"유효하지 않은 base_url 입니다: {base_url}")


def _build_headers(user_agent: str) -> Dict[str, str]:
    """
    요청 헤더를 구성한다.
    """
    headers = DEFAULT_HEADERS.copy()
    headers["User-Agent"] = user_agent
    return headers


def fetch_schedule_page(
    target_date: date,
    base_url: str,
    timeout_seconds: int,
    user_agent: str,
    request_sleep_seconds: float = 0.0,
    session: Optional[requests.Session] = None,
) -> Dict[str, Any]:
    """
    KBO 일정/결과 페이지의 원본 HTML을 수집한다.

    현재 최소 버전의 목적:
        1) base_url로 GET 요청 수행
        2) 응답 HTML 전문을 반환
        3) target_date는 메타데이터로만 함께 반환
        4) parser/transform 단계가 확정되기 전까지 raw 보관 중심으로 운영

    Args:
        target_date: 수집 대상 날짜
        base_url: KBO 일정/결과 페이지 URL
        timeout_seconds: 요청 타임아웃(초)
        user_agent: 요청 User-Agent
        request_sleep_seconds: 요청 전 sleep 시간
        session: 외부에서 주입하는 requests.Session (테스트/재사용용)

    Returns:
        dict:
            {
                "url": str,
                "status_code": int,
                "text": str,
                "target_date": "YYYY-MM-DD",
                "content_type": str | None,
                "encoding": str | None,
            }

    Raises:
        ValueError: URL/timeout 값이 잘못된 경우
        requests.HTTPError: 비정상 HTTP 응답
        requests.RequestException: 네트워크 오류
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds 는 1 이상의 정수여야 합니다.")

    _validate_url(base_url)

    if request_sleep_seconds > 0:
        time.sleep(request_sleep_seconds)

    headers = _build_headers(user_agent=user_agent)
    client = session or requests.Session()

    response = client.get(
        base_url,
        headers=headers,
        timeout=timeout_seconds,
        allow_redirects=True,
    )

    # HTTP 4xx/5xx 시 예외 발생
    response.raise_for_status()

    # requests가 자동 추론한 인코딩을 우선 사용
    if response.encoding is None:
        response.encoding = response.apparent_encoding or "utf-8"

    return {
        "url": response.url,
        "status_code": response.status_code,
        "text": response.text,
        "target_date": target_date.isoformat(),
        "content_type": response.headers.get("Content-Type"),
        "encoding": response.encoding,
    }