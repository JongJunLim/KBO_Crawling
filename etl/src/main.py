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

이 파일은 "조율자(orchestrator)" 역할에 집중한다.
즉, 실제 HTTP 요청 / HTML 파싱 / DB 적재 상세 로직은
각각 crawler.py / parser.py / transform.py / loader.py / db.py로 분리하는 구조를 전제로 한다.

실행 예시:
    python -m src.main --mode daily
    python -m src.main --mode backfill --date-from 2026-04-01 --date-to 2026-04-07
"""

from __future__ import annotations

# 표준 라이브러리
import argparse
import sys
import traceback
import uuid
from datetime import date, datetime, timedelta
from typing import List, Dict, Any

# 사용자 정의 모듈
# 아래 모듈들은 이후 별도 파일로 구현될 예정.
# 현재 main.py는 "이런 인터페이스로 호출하겠다"는 기준을 잡는 역할이다.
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

# ---------------------------------------------------------
# argparse: CLI 실행 파라미터 정의
# - 파이썬 표준 라이브러리 모듈
# - 커맨드라인에서 전달받은 인자를 구조적으로 파싱하는 기능 제공
# ---------------------------------------------------------


def parse_args() -> argparse.Namespace:
    """
    ETL 실행에 필요한 커맨드라인 인자를 파싱한다.

    사용 모듈:
        argparse.ArgumentParser
        - 파라미터 정의
        - 기본값 지정
        - help 메시지 자동 생성

    Returns:
        argparse.Namespace:
            mode, date_from, date_to 등의 속성을 가진 객체
    """
    parser = argparse.ArgumentParser(
        description="KBO 일정/결과 ETL 파이프라인 실행"
    )

    parser.add_argument(
        "--mode",
        type=str,
        default="daily",
        choices=["daily", "backfill", "manual"],
        help="실행 모드: daily / backfill / manual",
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

    return parser.parse_args()


# ---------------------------------------------------------
# 날짜 관련 유틸 함수
# ---------------------------------------------------------


def parse_date(date_str: str) -> date:
    """
    문자열(YYYY-MM-DD)을 date 객체로 변환한다.

    사용 함수:
        datetime.strptime
        - 특정 포맷의 문자열을 datetime 객체로 변환
        - 여기서는 .date()로 날짜 부분만 사용

    Args:
        date_str (str): 예) "2026-04-07"

    Returns:
        date: 파싱된 date 객체
    """
    return datetime.strptime(date_str, "%Y-%m-%d").date()


def build_target_dates(mode: str, date_from: str | None, date_to: str | None) -> List[date]:
    """
    실행 모드에 따라 수집 대상 날짜 리스트를 생성한다.

    설계 기준:
        - daily:
            기본적으로 오늘 날짜 1일만 수집
            (운영 시에는 "오늘 + 어제" 또는 "어제만"으로 바꾸는 것도 가능)
        - backfill:
            date_from ~ date_to 범위를 모두 생성
        - manual:
            전달받은 날짜 기준으로 수집

    Args:
        mode (str): 실행 모드
        date_from (str | None): 시작일 문자열
        date_to (str | None): 종료일 문자열

    Returns:
        List[date]: 수집할 날짜 목록
    """
    if mode == "daily":
        # 초기 MVP는 "오늘 1일치 수집"으로 단순화
        return [date.today()]

    if mode in {"backfill", "manual"}:
        if not date_from:
            raise ValueError(f"{mode} 모드에서는 --date-from 값이 필요합니다.")

        start_date = parse_date(date_from)
        end_date = parse_date(date_to) if date_to else start_date

        if start_date > end_date:
            raise ValueError("date_from 은 date_to 보다 클 수 없습니다.")

        dates: List[date] = []
        current = start_date

        # timedelta(days=1):
        # - 날짜를 하루씩 증가시키기 위해 사용하는 표준 라이브러리 함수
        while current <= end_date:
            dates.append(current)
            current += timedelta(days=1)

        return dates

    raise ValueError(f"지원하지 않는 mode 입니다: {mode}")


# ---------------------------------------------------------
# ETL 본 처리 함수
# ---------------------------------------------------------


def process_one_date(
    target_date: date,
    run_id: str,
    settings: Settings,
    db_session,
    logger,
) -> Dict[str, int]:
    """
    특정 날짜 1건에 대해 crawl -> raw 저장 -> parse -> transform -> load 를 수행한다.

    처리 순서:
        1) KBO 일정 페이지 요청
        2) 원본 HTML raw 테이블 저장
        3) HTML 파싱
        4) 표준화/정규화
        5) stg.kbo_game 업서트

    Args:
        target_date (date): 수집 대상 날짜
        run_id (str): 이번 ETL 실행의 고유 ID
        settings (Settings): 환경설정 객체
        db_session: DB 세션 객체
        logger: 로거 객체

    Returns:
        Dict[str, int]:
            추출/변환/적재 건수 요약
    """
    logger.info("날짜 처리 시작", extra={"target_date": str(target_date), "run_id": run_id})

    # -----------------------------------------------------
    # 1) crawl
    # fetch_schedule_page():
    # - src.crawler 에서 구현할 예정인 함수
    # - target_date 기준으로 KBO 일정/결과 페이지를 요청
    # - return 예시:
    #   {
    #       "url": "...",
    #       "status_code": 200,
    #       "text": "<html>...</html>"
    #   }
    # -----------------------------------------------------
    response = fetch_schedule_page(
        target_date=target_date,
        base_url=settings.kbo_base_url,
        timeout_seconds=settings.http_timeout_seconds,
        user_agent=settings.user_agent,
    )

    raw_html = response["text"]
    source_url = response["url"]
    http_status_code = response.get("status_code")

    # -----------------------------------------------------
    # 2) raw 저장
    # load_raw_html():
    # - raw.kbo_schedule_html 에 원본 HTML 저장
    # - 추후 파싱 실패 시 재처리 근거가 됨
    # -----------------------------------------------------
    load_raw_html(
        db_session=db_session,
        run_id=run_id,
        target_date=target_date,
        source_url=source_url,
        http_status_code=http_status_code,
        response_text=raw_html,
    )

    # -----------------------------------------------------
    # 3) parse
    # parse_schedule_html():
    # - HTML을 파싱하여 "경기 row list" 형태로 반환
    # - 반환 예시:
    #   [
    #       {
    #           "season_type": "정규시즌",
    #           "game_date": "2026-04-07",
    #           "home_team_name": "LG",
    #           "away_team_name": "두산",
    #           ...
    #       }
    #   ]
    # -----------------------------------------------------
    parsed_rows = parse_schedule_html(
        html_text=raw_html,
        target_date=target_date,
        source_url=source_url,
    )

    # -----------------------------------------------------
    # 4) transform
    # normalize_game_rows():
    # - 상태값 표준화
    # - 점수형 컬럼 정수 변환
    # - game_key 생성
    # - Boolean 플래그 생성
    # -----------------------------------------------------
    normalized_rows = normalize_game_rows(
        parsed_rows=parsed_rows,
        collected_at=datetime.now(),
    )

    # -----------------------------------------------------
    # 5) load
    # upsert_stg_games():
    # - stg.kbo_game 에 대해 game_key 기준 UPSERT 수행
    # - INSERT 신규건수 / UPDATE 건수 정책은 loader.py에서 결정
    # -----------------------------------------------------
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

    리턴값:
        int:
            OS 종료 코드
            - 0: 성공
            - 1: 실패

    설계 포인트:
        - 최상위에서 try/except 를 잡아 프로세스 종료 코드 관리
        - ETL 시작/종료 상태를 ops.etl_run 에 기록
        - 개별 날짜 처리 중 실패한 경우 ops.etl_error 기록
    """
    args = parse_args()
    settings = Settings()
    logger = get_logger(log_level=settings.log_level)

    # UUID 생성
    # uuid.uuid4():
    # - 랜덤 기반 UUID 생성
    # - ETL 실행 단위 ID로 적합
    run_id = str(uuid.uuid4())

    db_engine = None
    db_session = None

    # 집계용 카운터
    total_rows_extracted = 0
    total_rows_transformed = 0
    total_rows_loaded = 0
    total_rows_failed = 0

    try:
        # -------------------------------------------------
        # 1) 날짜 목록 생성
        # -------------------------------------------------
        target_dates = build_target_dates(
            mode=args.mode,
            date_from=args.date_from,
            date_to=args.date_to,
        )

        # -------------------------------------------------
        # 2) DB 연결 생성
        # create_engine_from_settings():
        # - SQLAlchemy Engine 생성 역할
        #
        # create_db_session():
        # - SQLAlchemy Session 또는 연결 객체 생성
        # -------------------------------------------------
        db_engine = create_engine_from_settings(settings)
        db_session = create_db_session(db_engine)

        logger.info(
            "ETL 시작",
            extra={
                "run_id": run_id,
                "mode": args.mode,
                "target_date_count": len(target_dates),
            },
        )

        # -------------------------------------------------
        # 3) 실행 시작 로그 기록
        # -------------------------------------------------
        insert_etl_run_start(
            db_session=db_session,
            run_id=run_id,
            job_name="kbo_schedule_etl",
            run_mode=args.mode,
            target_date_from=min(target_dates),
            target_date_to=max(target_dates),
            source_url=settings.kbo_base_url,
        )

        # -------------------------------------------------
        # 4) 날짜별 처리
        # -------------------------------------------------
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
                # 특정 날짜 처리 실패 시 전체 종료 여부는 정책에 따라 달라질 수 있음.
                # 초기 버전에서는 "실패 기록 후 다음 날짜 진행"으로 설계.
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

        # -------------------------------------------------
        # 5) 최종 종료 상태 기록
        #
        # 단순 정책:
        #   실패 카운트가 0이면 SUCCESS
        #   1개 이상이면 FAILED
        #
        # 추후에는 PARTIAL_SUCCESS 상태를 추가해도 좋음.
        # -------------------------------------------------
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
        # -------------------------------------------------
        # 프로세스 전체 수준의 치명적 실패 처리
        # -------------------------------------------------
        error_message = str(fatal_error)
        stack_trace = traceback.format_exc()

        logger.exception(
            "ETL 치명적 실패",
            extra={
                "run_id": run_id,
                "error_message": error_message,
            },
        )

        # db_session 생성 이후라면 DB에도 실패 로그를 남긴다.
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
                # 치명적 실패 상황에서는 로깅만 하고 추가 예외는 삼킨다.
                logger.exception("치명적 실패 후 DB 로그 기록 중 추가 오류 발생")

        return 1

    finally:
        # -------------------------------------------------
        # DB 세션/엔진 종료
        #
        # close(), dispose():
        # - 세션 종료 및 연결 풀 정리
        # - SQLAlchemy 사용 시 자원 반환을 명시적으로 해두는 것이 안정적
        # -------------------------------------------------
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
    # sys.exit():
    # - 프로그램 종료 코드를 OS에 전달
    # - Docker / cron / shell script 에서 성공/실패 판별 가능
    sys.exit(run_pipeline())