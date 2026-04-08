# Last Updated : 2026-04-08
# etl/src/loader.py
from __future__ import annotations

import hashlib
from datetime import date, datetime, time
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session


def _sha256_text(value: str) -> str:
    """
    문자열의 SHA-256 해시를 반환한다.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def load_raw_html(
    db_session: Session,
    run_id: str,
    target_date: date,
    source_url: str,
    http_status_code: Optional[int],
    response_text: str,
) -> None:
    """
    raw.kbo_schedule_html 테이블에 원본 HTML을 저장한다.

    Args:
        db_session: SQLAlchemy Session
        run_id: ETL 실행 ID
        target_date: 수집 대상 날짜
        source_url: 요청 URL
        http_status_code: HTTP 상태코드
        response_text: 원본 HTML 전문
    """
    if not response_text:
        raise ValueError("response_text 가 비어 있습니다.")

    content_hash = _sha256_text(response_text)
    response_length = len(response_text)

    sql = text(
        """
        INSERT INTO raw.kbo_schedule_html (
            run_id,
            target_date,
            source_url,
            http_status_code,
            response_text,
            response_length,
            fetched_at,
            content_hash
        )
        VALUES (
            :run_id,
            :target_date,
            :source_url,
            :http_status_code,
            :response_text,
            :response_length,
            NOW(),
            :content_hash
        )
        """
    )

    try:
        db_session.execute(
            sql,
            {
                "run_id": run_id,
                "target_date": target_date,
                "source_url": source_url,
                "http_status_code": http_status_code,
                "response_text": response_text,
                "response_length": response_length,
                "content_hash": content_hash,
            },
        )
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def _normalize_nullable_int(value: Any) -> Optional[int]:
    """
    int 변환이 가능하면 int, 아니면 None 반환.
    """
    if value in (None, "", "-", "null", "None"):
        return None
    return int(value)


def _normalize_nullable_time(value: Any) -> Optional[time]:
    """
    'HH:MM' 문자열을 time 객체로 변환한다.
    이미 time 객체면 그대로 반환한다.
    """
    if value in (None, "", "-", "null", "None"):
        return None

    if isinstance(value, time):
        return value

    if isinstance(value, datetime):
        return value.time()

    if isinstance(value, str):
        value = value.strip()
        # HH:MM 형식
        return datetime.strptime(value, "%H:%M").time()

    raise ValueError(f"game_time 변환 실패: {value}")


def _normalize_bool(value: Any, default: bool = False) -> bool:
    """
    다양한 입력을 bool로 정규화한다.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)

    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "t", "yes", "y"}:
        return True
    if normalized in {"0", "false", "f", "no", "n"}:
        return False
    return default


def _prepare_stg_row(run_id: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """
    upsert용 입력 row를 DB 컬럼 스키마에 맞게 정리한다.

    기대 입력 예시:
        {
            "game_key": "2026-04-07|정규시즌|잠실|LG|두산",
            "season_year": 2026,
            "season_type": "정규시즌",
            "game_date": date(2026, 4, 7),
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
            "source_page_url": "https://..."
        }
    """
    required_fields = [
        "game_key",
        "season_year",
        "season_type",
        "game_date",
        "home_team_name",
        "away_team_name",
        "status_normalized",
    ]

    missing = [field for field in required_fields if row.get(field) in (None, "")]
    if missing:
        raise ValueError(f"stg.kbo_game 필수값 누락: {', '.join(missing)}")

    prepared = {
        "run_id": run_id,
        "game_key": str(row["game_key"]),
        "season_year": int(row["season_year"]),
        "season_type": str(row["season_type"]),
        "game_date": row["game_date"],
        "game_time": _normalize_nullable_time(row.get("game_time")),
        "home_team_name": str(row["home_team_name"]),
        "away_team_name": str(row["away_team_name"]),
        "stadium_name": row.get("stadium_name"),
        "status_raw": row.get("status_raw"),
        "status_normalized": str(row["status_normalized"]),
        "home_score": _normalize_nullable_int(row.get("home_score")),
        "away_score": _normalize_nullable_int(row.get("away_score")),
        "is_canceled": _normalize_bool(row.get("is_canceled"), default=False),
        "is_postponed": _normalize_bool(row.get("is_postponed"), default=False),
        "notes": row.get("notes"),
        "source_page_url": row.get("source_page_url"),
    }

    return prepared


def upsert_stg_games(
    db_session: Session,
    run_id: str,
    rows: List[Dict[str, Any]],
) -> int:
    """
    stg.kbo_game 에 game_key 기준 UPSERT 수행.

    정책:
        - 신규 row면 INSERT
        - 동일 game_key 존재 시 UPDATE
        - run_id, 스코어, 상태, 비고, updated_at 등을 최신값으로 갱신

    Args:
        db_session: SQLAlchemy Session
        run_id: 이번 ETL 실행 ID
        rows: transform 결과 row list

    Returns:
        int: 처리된 row 수
    """
    if not rows:
        return 0

    sql = text(
        """
        INSERT INTO stg.kbo_game (
            run_id,
            game_key,
            season_year,
            season_type,
            game_date,
            game_time,
            home_team_name,
            away_team_name,
            stadium_name,
            status_raw,
            status_normalized,
            home_score,
            away_score,
            is_canceled,
            is_postponed,
            notes,
            source_page_url,
            collected_at,
            created_at,
            updated_at
        )
        VALUES (
            :run_id,
            :game_key,
            :season_year,
            :season_type,
            :game_date,
            :game_time,
            :home_team_name,
            :away_team_name,
            :stadium_name,
            :status_raw,
            :status_normalized,
            :home_score,
            :away_score,
            :is_canceled,
            :is_postponed,
            :notes,
            :source_page_url,
            NOW(),
            NOW(),
            NOW()
        )
        ON CONFLICT (game_key)
        DO UPDATE SET
            run_id = EXCLUDED.run_id,
            season_year = EXCLUDED.season_year,
            season_type = EXCLUDED.season_type,
            game_date = EXCLUDED.game_date,
            game_time = EXCLUDED.game_time,
            home_team_name = EXCLUDED.home_team_name,
            away_team_name = EXCLUDED.away_team_name,
            stadium_name = EXCLUDED.stadium_name,
            status_raw = EXCLUDED.status_raw,
            status_normalized = EXCLUDED.status_normalized,
            home_score = EXCLUDED.home_score,
            away_score = EXCLUDED.away_score,
            is_canceled = EXCLUDED.is_canceled,
            is_postponed = EXCLUDED.is_postponed,
            notes = EXCLUDED.notes,
            source_page_url = EXCLUDED.source_page_url,
            collected_at = NOW(),
            updated_at = NOW()
        """
    )

    prepared_rows = [_prepare_stg_row(run_id=run_id, row=row) for row in rows]

    try:
        db_session.execute(sql, prepared_rows)
        db_session.commit()
        return len(prepared_rows)
    except Exception:
        db_session.rollback()
        raise