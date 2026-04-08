# Last Updated : 2026-04-08

"""
파일명: main.py

목적:
    KBO 일정/결과 ETL 파이프라인의 실행 진입점(entry point) 역할을 한다.

주요 기능:
    1) 실행 인자 파싱
    2) ETL 실행 단위(run_id) 생성
    3) 실행 로그(ops.etl_run) 시작/종료 상태 기록
    4) 날짜별 crawl -> parse -> transform -> load 흐름 제어
    5) 에러 발생 시 ops.etl_error 기록

실행 예시:
    python -m src.main --mode daily
    python -m src.main --mode backfill --date-from 2026-04-01 --date-to 2026-04-07
    python -m src.main --mode incremental
    python -m src.main --mode incremental --back-days 14 --forward-days 21
"""

from __future__ import annotations

import argparse
import sys
import traceback
import uuid
from datetime import date, datetime, timedelta
from typing import List, Dict, Any

from src.config import Settings
from src.logger import get_logger
from src.db import (
    create_engine_from_settings,
    create_db_session,
    insert_etl_run_start,
    update_etl_run_finish,
    insert_etl_error,
)
from src.crawler import fetch_schedule_page
from src.parser import parse_schedule_html
from src.transform import normalize_game_rows
from src.loader import (
    load_raw_html,
    upsert_stg_games,
)


def parse_args() -> argparse.Namespace:
    """
    ETL 실행에 필요한 커맨드라인 인자를 파싱한다.
    """
    parser = argparse.ArgumentParser(
        description="KBO 일정/결과 ETL 파이프라인 실행"
    )

    parser.add_argument(
        "--mode",
        type=str,
        default="incremental",
        choices=["daily", "backfill", "manual", "incremental"],
        help="실행 모드: daily / backfill / manual / incremental",
    )

    parser.add_argument(
        "--date-from",
        type=str,
        default=None,
        help="수집 시작일 (YYYY-MM-DD)",
    )

    parser.add_argument(
        "--date-to",
        type=str,
        default=None,
        help="수집 종료일 (YYYY-MM-DD)",
    )

    parser.add_argument(
        "--back-days",
        type=int,
        default=7,
        help="incremental 모드에서 오늘 기준 과거 며칠까지 재조회할지",
    )

    parser.add_argument(
        "--forward-days",
        type=int,
        default=14,
        help="incremental 모드에서 오늘 기준 미래 며칠까지 재조회할지",
    )

    return parser.parse_args()


def parse_date(date_str: str) -> date:
    """
    문자열(YYYY-MM-DD)을 date 객체로 변환한다.
    """
    return datetime.strptime(date_str, "%Y-%m-%d").date()


def build_date_range(start_date: date, end_date: date) -> List[date]:
    """
    시작일~종료일 범위의 날짜 리스트를 생성한다.
    """
    if start_date > end_date:
        raise ValueError("start_date 는 end_date 보다 클 수 없습니다.")

    dates: List[date] = []
    current = start_date

    while current <= end_date:
        dates.append(current)
        current += timedelta(days=1)

    return dates


def build_target_dates(
    mode: str,
    date_from: str | None,
    date_to: str | None,
    back_days: int,
    forward_days: int,
) -> List[date]:
    """
    실행 모드에 따라 수집 대상 날짜 리스트를 생성한다.

    모드 설명:
        - daily:
            오늘 날짜 1일만 수집
        - backfill:
            date_from ~ date_to 범위를 모두 수집
        - manual:
            명시한 단일 날짜 또는 범위 수집
        - incremental:
            오늘 기준 과거 N일 ~ 미래 M일 범위를 재수집
    """
    if mode == "daily":
        return [date.today()]

    if mode == "incremental":
        if back_days < 0:
            raise ValueError("--back-days 는 0 이상이어야 합니다.")
        if forward_days < 0:
            raise ValueError("--forward-days 는 0 이상이어야 합니다.")

        today = date.today()
        start_date = today - timedelta(days=back_days)
        end_date = today + timedelta(days=forward_days)

        return build_date_range(start_date, end_date)

    if mode in {"backfill", "manual"}:
        if not date_from:
            raise ValueError(f"{mode} 모드에서는 --date-from 값이 필요합니다.")

        start_date = parse_date(date_from)
        end_date = parse_date(date_to) if date_to else start_date

        return build_date_range(start_date, end_date)

    raise ValueError(f"지원하지 않는 mode 입니다: {mode}")


def process_one_date(
    target_date: date,
    run_id: str,
    settings: Settings,
    db_session,
    logger,
) -> Dict[str, int]:
    """
    특정 날짜 1건에 대해 crawl -> raw 저장 -> parse -> transform -> load 를 수행한다.
    """
    logger.info("날짜 처리 시작", extra={"target_date": str(target_date), "run_id": run_id})

    response = fetch_schedule_page(
        target_date=target_date,
        base_url=settings.kbo_base_url,
        timeout_seconds=settings.http_timeout_seconds,
        user_agent=settings.user_agent,
        request_sleep_seconds=settings.request_sleep_seconds,
    )

    raw_html = response["text"]
    source_url = response["url"]
    http_status_code = response.get("status_code")

    load_raw_html(
        db_session=db_session,
        run_id=run_id,
        target_date=target_date,
        source_url=source_url,
        http_status_code=http_status_code,
        response_text=raw_html,
    )

    parsed_rows = parse_schedule_html(
        html_text=raw_html,
        target_date=target_date,
        source_url=source_url,
    )

    normalized_rows = normalize_game_rows(
        parsed_rows=parsed_rows,
        collected_at=datetime.now(),
    )

    loaded_count = upsert_stg_games(
        db_session=db_session,
        run_id=run_id,
        rows=normalized_rows,
    )

    result = {
        "rows_extracted": len(parsed_rows),
        "rows_transformed": len(normalized_rows),
        "rows_loaded": loaded_count,
        "rows_failed": 0,
    }

    logger.info(
        "날짜 처리 완료",
        extra={
            "target_date": str(target_date),
            "run_id": run_id,
            **result,
        },
    )

    return result


def run_pipeline() -> int:
    """
    전체 ETL 파이프라인을 실행한다.
    """
    args = parse_args()
    settings = Settings()
    settings.validate()
    settings.ensure_directories()

    logger = get_logger(log_level=settings.log_level)
    run_id = str(uuid.uuid4())

    db_engine = None
    db_session = None

    total_rows_extracted = 0
    total_rows_transformed = 0
    total_rows_loaded = 0
    total_rows_failed = 0

    try:
        target_dates = build_target_dates(
            mode=args.mode,
            date_from=args.date_from,
            date_to=args.date_to,
            back_days=args.back_days,
            forward_days=args.forward_days,
        )

        db_engine = create_engine_from_settings(settings)
        db_session = create_db_session(db_engine)

        logger.info(
            "ETL 시작",
            extra={
                "run_id": run_id,
                "mode": args.mode,
                "target_date_count": len(target_dates),
                "target_date_from": str(min(target_dates)),
                "target_date_to": str(max(target_dates)),
                "back_days": args.back_days,
                "forward_days": args.forward_days,
            },
        )

        insert_etl_run_start(
            db_session=db_session,
            run_id=run_id,
            job_name="kbo_schedule_etl",
            run_mode=args.mode,
            target_date_from=min(target_dates),
            target_date_to=max(target_dates),
            source_url=settings.kbo_base_url,
        )

        for target_date in target_dates:
            try:
                result = process_one_date(
                    target_date=target_date,
                    run_id=run_id,
                    settings=settings,
                    db_session=db_session,
                    logger=logger,
                )

                total_rows_extracted += result["rows_extracted"]
                total_rows_transformed += result["rows_transformed"]
                total_rows_loaded += result["rows_loaded"]
                total_rows_failed += result["rows_failed"]

            except Exception as date_error:
                total_rows_failed += 1

                error_message = str(date_error)
                stack_trace = traceback.format_exc()

                logger.exception(
                    "날짜 처리 실패",
                    extra={
                        "run_id": run_id,
                        "target_date": str(target_date),
                        "error_message": error_message,
                    },
                )

                insert_etl_error(
                    db_session=db_session,
                    run_id=run_id,
                    step_name="process_one_date",
                    error_type=type(date_error).__name__,
                    error_message=error_message,
                    stack_trace=stack_trace,
                    context_json={
                        "target_date": str(target_date),
                        "mode": args.mode,
                    },
                )

        final_status = "SUCCESS" if total_rows_failed == 0 else "FAILED"

        update_etl_run_finish(
            db_session=db_session,
            run_id=run_id,
            status=final_status,
            rows_extracted=total_rows_extracted,
            rows_transformed=total_rows_transformed,
            rows_loaded=total_rows_loaded,
            rows_failed=total_rows_failed,
            message="ETL finished",
        )

        logger.info(
            "ETL 종료",
            extra={
                "run_id": run_id,
                "final_status": final_status,
                "rows_extracted": total_rows_extracted,
                "rows_transformed": total_rows_transformed,
                "rows_loaded": total_rows_loaded,
                "rows_failed": total_rows_failed,
            },
        )

        return 0 if final_status == "SUCCESS" else 1

    except Exception as fatal_error:
        error_message = str(fatal_error)
        stack_trace = traceback.format_exc()

        logger.exception(
            "ETL 치명적 실패",
            extra={
                "run_id": run_id,
                "error_message": error_message,
            },
        )

        if db_session is not None:
            try:
                insert_etl_error(
                    db_session=db_session,
                    run_id=run_id,
                    step_name="run_pipeline",
                    error_type=type(fatal_error).__name__,
                    error_message=error_message,
                    stack_trace=stack_trace,
                    context_json={
                        "mode": getattr(args, "mode", None),
                        "date_from": getattr(args, "date_from", None),
                        "date_to": getattr(args, "date_to", None),
                        "back_days": getattr(args, "back_days", None),
                        "forward_days": getattr(args, "forward_days", None),
                    },
                )

                update_etl_run_finish(
                    db_session=db_session,
                    run_id=run_id,
                    status="FAILED",
                    rows_extracted=total_rows_extracted,
                    rows_transformed=total_rows_transformed,
                    rows_loaded=total_rows_loaded,
                    rows_failed=max(total_rows_failed, 1),
                    message=error_message,
                )
            except Exception:
                logger.exception("치명적 실패 후 DB 로그 기록 중 추가 오류 발생")

        return 1

    finally:
        if db_session is not None:
            try:
                db_session.close()
            except Exception:
                logger.exception("DB 세션 종료 중 오류")

        if db_engine is not None:
            try:
                db_engine.dispose()
            except Exception:
                logger.exception("DB 엔진 dispose 중 오류")


if __name__ == "__main__":
    sys.exit(run_pipeline())