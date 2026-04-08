# Last Updated : 2026-04-08
# etl/src/transform.py
from __future__ import annotations

import hashlib
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple


TEAM_NAME_MAP = {
    "엘지": "LG",
    "lg": "LG",
    "쓱": "SSG",
    "ssg": "SSG",
    "삼성": "삼성",
    "한화": "한화",
    "엔씨": "NC",
    "nc": "NC",
    "케이티": "KT",
    "kt": "KT",
    "롯데": "롯데",
    "기아": "KIA",
    "kia": "KIA",
    "두산": "두산",
    "키움": "키움",
}


STATUS_MAP = {
    "FINISHED": ["종료", "경기종료", "게임종료", "final"],
    "CANCELED": ["취소", "우천취소", "노게임", "cancel"],
    "POSTPONED": ["연기", "순연", "postponed"],
    "LIVE": ["진행", "회말", "회초", "live"],
    "SCHEDULED": ["예정", "경기전", "scheduled"],
}


def _clean_text(value: Any) -> Optional[str]:
    """
    문자열 정리.
    """
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _normalize_team_name(value: Any) -> Optional[str]:
    """
    팀명을 내부 표준 팀명으로 정규화한다.
    """
    cleaned = _clean_text(value)
    if cleaned is None:
        return None

    key = cleaned.lower()
    return TEAM_NAME_MAP.get(key, cleaned)


def _normalize_game_date(value: Any) -> date:
    """
    game_date를 date 객체로 정규화한다.
    """
    if isinstance(value, date) and not isinstance(value, datetime):
        return value

    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, str):
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()

    raise ValueError(f"game_date 정규화 실패: {value}")


def _normalize_game_time(value: Any) -> Optional[str]:
    """
    game_time을 HH:MM 문자열로 정규화한다.
    """
    cleaned = _clean_text(value)
    if cleaned is None:
        return None

    # 이미 HH:MM 형태라고 가정
    if len(cleaned) == 5 and cleaned[2] == ":":
        return cleaned

    # HHMM 대응
    if len(cleaned) == 4 and cleaned.isdigit():
        return f"{cleaned[:2]}:{cleaned[2:]}"

    raise ValueError(f"game_time 정규화 실패: {value}")


def _normalize_status(status_raw: Any) -> str:
    """
    원본 상태 문자열을 내부 상태 코드로 표준화한다.
    """
    cleaned = (_clean_text(status_raw) or "").lower()

    for normalized, keywords in STATUS_MAP.items():
        for keyword in keywords:
            if keyword.lower() in cleaned:
                return normalized

    # 점수가 있으면 종료로 추정하는 것은 transform 단계 외부에서 판단하지 않고,
    # 명시적 상태가 없을 때는 일단 예정으로 둔다.
    return "SCHEDULED"


def _derive_flags(status_normalized: str) -> Tuple[bool, bool]:
    """
    상태 코드 기반 취소/연기 여부 파생.
    """
    is_canceled = status_normalized == "CANCELED"
    is_postponed = status_normalized == "POSTPONED"
    return is_canceled, is_postponed


def _normalize_score(value: Any) -> Optional[int]:
    """
    점수 컬럼 정규화.
    """
    if value in (None, "", "-", "null", "None"):
        return None
    return int(value)


def _make_game_key(
    season_year: int,
    season_type: str,
    game_date: date,
    away_team_name: str,
    home_team_name: str,
    stadium_name: Optional[str],
    game_time: Optional[str],
) -> str:
    """
    경기 고유키 생성.

    현재는 사람이 읽기 쉬운 문자열 키를 사용한다.
    """
    stadium_part = stadium_name or "UNKNOWN_STADIUM"
    time_part = game_time or "UNKNOWN_TIME"

    raw_key = "|".join(
        [
            str(season_year),
            season_type,
            game_date.isoformat(),
            away_team_name,
            home_team_name,
            stadium_part,
            time_part,
        ]
    )
    return raw_key


def normalize_game_rows(
    parsed_rows: List[Dict[str, Any]],
    collected_at: datetime,
) -> List[Dict[str, Any]]:
    """
    parser 결과 row를 stg.kbo_game 적재용 표준 구조로 변환한다.

    반환 예시:
        [
            {
                "game_key": "...",
                "season_year": 2026,
                "season_type": "정규시즌",
                "game_date": date(2026, 4, 8),
                "game_time": "18:30",
                "home_team_name": "LG",
                "away_team_name": "두산",
                "stadium_name": "잠실",
                "status_raw": "경기종료",
                "status_normalized": "FINISHED",
                "home_score": 5,
                "away_score": 3,
                "is_canceled": False,
                "is_postponed": False,
                "notes": None,
                "source_page_url": "..."
            }
        ]
    """
    normalized_rows: List[Dict[str, Any]] = []

    for row in parsed_rows:
        game_date = _normalize_game_date(row["game_date"])
        season_year = int(row.get("season_year") or game_date.year)
        season_type = _clean_text(row.get("season_type")) or "정규시즌"

        away_team_name = _normalize_team_name(row.get("away_team_name"))
        home_team_name = _normalize_team_name(row.get("home_team_name"))

        if not away_team_name or not home_team_name:
            # 팀명이 없으면 적재 스킵
            continue

        game_time = _normalize_game_time(row.get("game_time")) if row.get("game_time") else None
        stadium_name = _clean_text(row.get("stadium_name"))
        status_raw = _clean_text(row.get("status_raw")) or "정보없음"
        status_normalized = _normalize_status(status_raw)

        away_score = _normalize_score(row.get("away_score"))
        home_score = _normalize_score(row.get("home_score"))

        # 상태가 명시되지 않았지만 점수가 둘 다 있으면 종료로 보정
        if status_normalized == "SCHEDULED" and away_score is not None and home_score is not None:
            status_normalized = "FINISHED"

        is_canceled, is_postponed = _derive_flags(status_normalized)

        notes = _clean_text(row.get("notes"))
        source_page_url = _clean_text(row.get("source_page_url"))

        game_key = _make_game_key(
            season_year=season_year,
            season_type=season_type,
            game_date=game_date,
            away_team_name=away_team_name,
            home_team_name=home_team_name,
            stadium_name=stadium_name,
            game_time=game_time,
        )

        normalized_rows.append(
            {
                "game_key": game_key,
                "season_year": season_year,
                "season_type": season_type,
                "game_date": game_date,
                "game_time": game_time,
                "home_team_name": home_team_name,
                "away_team_name": away_team_name,
                "stadium_name": stadium_name,
                "status_raw": status_raw,
                "status_normalized": status_normalized,
                "home_score": home_score,
                "away_score": away_score,
                "is_canceled": is_canceled,
                "is_postponed": is_postponed,
                "notes": notes,
                "source_page_url": source_page_url,
                "collected_at": collected_at,
            }
        )

    # game_key 기준 중복 제거
    deduped = {}
    for row in normalized_rows:
        deduped[row["game_key"]] = row

    return list(deduped.values())