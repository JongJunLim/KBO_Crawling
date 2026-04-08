# Last Updated : 2026-04-08
# etl/src/db.py
from __future__ import annotations

import json
from datetime import date
from typing import Any, Dict, Optional

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.config import Settings


def create_engine_from_settings(settings: Settings) -> Engine:
    """
    Settings 객체를 바탕으로 SQLAlchemy Engine을 생성한다.

    주의:
        Engine은 애플리케이션 프로세스 단위로 재사용하는 것이 일반적이다.
    """
    settings.validate()

    engine = create_engine(
        settings.db_url,
        echo=settings.db_echo,
        pool_pre_ping=settings.db_pool_pre_ping,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        future=True,
    )
    return engine


def create_db_session(engine: Engine) -> Session:
    """
    SQLAlchemy Session 객체를 생성한다.
    """
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    return session_factory()


def test_db_connection(db_session: Session) -> None:
    """
    DB 연결이 정상인지 간단히 확인한다.
    """
    db_session.execute(text("SELECT 1"))


def _safe_commit(db_session: Session) -> None:
    """
    commit 실패 시 rollback 수행.
    """
    try:
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def insert_etl_run_start(
    db_session: Session,
    run_id: str,
    job_name: str,
    run_mode: str,
    target_date_from: Optional[date],
    target_date_to: Optional[date],
    source_url: Optional[str],
    source_name: str = "kbo_schedule",
) -> None:
    """
    ops.etl_run 에 ETL 시작 로그를 RUNNING 상태로 기록한다.
    """
    sql = text(
        """
        INSERT INTO ops.etl_run (
            run_id,
            job_name,
            run_mode,
            target_date_from,
            target_date_to,
            source_name,
            status,
            started_at,
            source_url,
            created_at,
            updated_at
        )
        VALUES (
            :run_id,
            :job_name,
            :run_mode,
            :target_date_from,
            :target_date_to,
            :source_name,
            'RUNNING',
            NOW(),
            :source_url,
            NOW(),
            NOW()
        )
        """
    )

    db_session.execute(
        sql,
        {
            "run_id": run_id,
            "job_name": job_name,
            "run_mode": run_mode,
            "target_date_from": target_date_from,
            "target_date_to": target_date_to,
            "source_name": source_name,
            "source_url": source_url,
        },
    )
    _safe_commit(db_session)


def update_etl_run_finish(
    db_session: Session,
    run_id: str,
    status: str,
    rows_extracted: int,
    rows_transformed: int,
    rows_loaded: int,
    rows_failed: int,
    message: Optional[str] = None,
) -> None:
    """
    ops.etl_run 의 종료 상태를 갱신한다.
    """
    sql = text(
        """
        UPDATE ops.etl_run
           SET status = :status,
               ended_at = NOW(),
               rows_extracted = :rows_extracted,
               rows_transformed = :rows_transformed,
               rows_loaded = :rows_loaded,
               rows_failed = :rows_failed,
               message = :message,
               updated_at = NOW()
         WHERE run_id = :run_id
        """
    )

    db_session.execute(
        sql,
        {
            "run_id": run_id,
            "status": status,
            "rows_extracted": rows_extracted,
            "rows_transformed": rows_transformed,
            "rows_loaded": rows_loaded,
            "rows_failed": rows_failed,
            "message": message,
        },
    )
    _safe_commit(db_session)


def insert_etl_error(
    db_session: Session,
    run_id: str,
    step_name: str,
    error_type: Optional[str],
    error_message: str,
    stack_trace: Optional[str] = None,
    context_json: Optional[Dict[str, Any]] = None,
) -> None:
    """
    ops.etl_error 에 에러 로그를 기록한다.

    context_json 은 JSONB 컬럼에 적재된다.
    """
    sql = text(
        """
        INSERT INTO ops.etl_error (
            run_id,
            step_name,
            error_type,
            error_message,
            stack_trace,
            context_json,
            occurred_at
        )
        VALUES (
            :run_id,
            :step_name,
            :error_type,
            :error_message,
            :stack_trace,
            CAST(:context_json AS JSONB),
            NOW()
        )
        """
    )

    context_json_str = json.dumps(context_json, ensure_ascii=False) if context_json else None

    db_session.execute(
        sql,
        {
            "run_id": run_id,
            "step_name": step_name,
            "error_type": error_type,
            "error_message": error_message,
            "stack_trace": stack_trace,
            "context_json": context_json_str,
        },
    )
    _safe_commit(db_session)


def get_etl_run(db_session: Session, run_id: str) -> Optional[Dict[str, Any]]:
    """
    특정 run_id의 etl_run 레코드를 조회한다.
    """
    sql = text(
        """
        SELECT
            run_id,
            job_name,
            run_mode,
            target_date_from,
            target_date_to,
            source_name,
            status,
            started_at,
            ended_at,
            rows_extracted,
            rows_transformed,
            rows_loaded,
            rows_failed,
            source_url,
            message,
            created_at,
            updated_at
        FROM ops.etl_run
        WHERE run_id = :run_id
        """
    )

    row = db_session.execute(sql, {"run_id": run_id}).mappings().first()
    return dict(row) if row else None


def ping_and_get_now(db_session: Session) -> str:
    """
    DB 연결 확인 및 현재 DB 시각 조회.
    디버깅용 보조 함수.
    """
    sql = text("SELECT NOW()::text AS now_text")
    row = db_session.execute(sql).mappings().first()
    return row["now_text"]