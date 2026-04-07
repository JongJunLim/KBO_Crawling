-- =========================================================
-- 파일명: 002_create_tables.sql
-- 목적:
--   KBO ETL 프로젝트의 핵심 테이블 생성
--
-- 설계 원칙:
--   1) 운영 로그(ops)와 실제 데이터(raw/stg/mart)를 분리
--   2) 재실행 가능하도록 run_id 중심 추적 가능 구조
--   3) 초기 MVP 기준으로 최소 컬럼만 우선 생성
--   4) 추후 game center / 선수기록 / 상세스코어 확장 가능
-- =========================================================


-- =========================================================
-- 1. 운영 로그 테이블
-- =========================================================

CREATE TABLE IF NOT EXISTS ops.etl_run (
    run_id               UUID PRIMARY KEY,                         -- ETL 1회 실행 고유 ID
    job_name             TEXT NOT NULL,                           -- 예: kbo_schedule_daily
    run_mode             TEXT NOT NULL,                           -- 예: daily, backfill
    target_date_from     DATE NULL,                               -- 수집 시작일
    target_date_to       DATE NULL,                               -- 수집 종료일
    source_name          TEXT NOT NULL DEFAULT 'kbo_schedule',    -- 데이터 소스명
    status               TEXT NOT NULL,                           -- RUNNING / SUCCESS / FAILED
    started_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),      -- 실행 시작시각
    ended_at             TIMESTAMPTZ NULL,                        -- 실행 종료시각
    rows_extracted       INTEGER NOT NULL DEFAULT 0,              -- 추출 건수
    rows_transformed     INTEGER NOT NULL DEFAULT 0,              -- 변환 건수
    rows_loaded          INTEGER NOT NULL DEFAULT 0,              -- 적재 건수
    rows_failed          INTEGER NOT NULL DEFAULT 0,              -- 실패 건수
    source_url           TEXT NULL,                               -- 수집 대상 URL
    message              TEXT NULL,                               -- 실행 요약 메시지
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),      -- 생성시각
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()       -- 수정시각
);

COMMENT ON TABLE ops.etl_run IS 'ETL 실행 단위 로그';
COMMENT ON COLUMN ops.etl_run.status IS 'RUNNING / SUCCESS / FAILED';
COMMENT ON COLUMN ops.etl_run.run_mode IS 'daily / backfill / manual 등';


CREATE TABLE IF NOT EXISTS ops.etl_error (
    error_id             BIGSERIAL PRIMARY KEY,                   -- 에러 로그 PK
    run_id               UUID NOT NULL REFERENCES ops.etl_run(run_id),
    step_name            TEXT NOT NULL,                           -- 예: crawl / parse / transform / load
    error_type           TEXT NULL,                               -- 예: ValueError, HTTPError
    error_message        TEXT NOT NULL,                           -- 에러 메시지
    stack_trace          TEXT NULL,                               -- traceback 전체 문자열
    context_json         JSONB NULL,                              -- 날짜, URL 등 추가 컨텍스트
    occurred_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()       -- 에러 발생시각
);

COMMENT ON TABLE ops.etl_error IS 'ETL 단계별 에러 로그';


-- =========================================================
-- 2. 원본(raw) 테이블
-- =========================================================

CREATE TABLE IF NOT EXISTS raw.kbo_schedule_html (
    raw_id               BIGSERIAL PRIMARY KEY,                   -- 원본 수집 레코드 PK
    run_id               UUID NOT NULL REFERENCES ops.etl_run(run_id),
    target_date          DATE NOT NULL,                           -- 어떤 날짜 기준으로 조회한 원본인지
    source_url           TEXT NOT NULL,                           -- 실제 요청 URL
    http_status_code     INTEGER NULL,                            -- HTTP 상태코드
    response_text        TEXT NOT NULL,                           -- 원본 HTML 전문
    response_length      INTEGER NULL,                            -- response_text 길이
    fetched_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),      -- 수집 시각
    content_hash         TEXT NULL                                -- 동일 원본 중복 검사용 해시
);

COMMENT ON TABLE raw.kbo_schedule_html IS 'KBO 일정/결과 페이지 원본 HTML 저장';


-- =========================================================
-- 3. 중간(stg) 테이블
-- =========================================================

CREATE TABLE IF NOT EXISTS stg.kbo_game (
    game_id              BIGSERIAL PRIMARY KEY,                   -- 내부 PK
    run_id               UUID NOT NULL REFERENCES ops.etl_run(run_id),
    game_key             TEXT NOT NULL,                           -- 경기 고유키(업서트 기준)
    season_year          INTEGER NOT NULL,                        -- 시즌 연도
    season_type          TEXT NOT NULL,                           -- 시범경기 / 정규시즌 / 포스트시즌
    game_date            DATE NOT NULL,                           -- 경기일
    game_time            TIME NULL,                               -- 경기 시작 시각
    home_team_name       TEXT NOT NULL,                           -- 홈팀명
    away_team_name       TEXT NOT NULL,                           -- 원정팀명
    stadium_name         TEXT NULL,                               -- 구장명
    status_raw           TEXT NULL,                               -- 원본 상태값
    status_normalized    TEXT NOT NULL,                           -- SCHEDULED / FINISHED / CANCELED 등
    home_score           INTEGER NULL,                            -- 홈팀 점수
    away_score           INTEGER NULL,                            -- 원정팀 점수
    is_canceled          BOOLEAN NOT NULL DEFAULT FALSE,          -- 취소 여부
    is_postponed         BOOLEAN NOT NULL DEFAULT FALSE,          -- 연기 여부
    notes                TEXT NULL,                               -- 비고 / 취소사유 / 특이사항
    source_page_url      TEXT NULL,                               -- 파생/추적용 URL
    collected_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),      -- 수집시각
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),      -- 생성시각
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),      -- 수정시각
    CONSTRAINT uq_stg_kbo_game_game_key UNIQUE (game_key)         -- 경기 중복 적재 방지
);

COMMENT ON TABLE stg.kbo_game IS '파싱 및 정규화된 경기 단위 데이터';
COMMENT ON COLUMN stg.kbo_game.game_key IS '예: 20260407_REGULAR_잠실_두산_LG 형태의 고유키';
COMMENT ON COLUMN stg.kbo_game.status_normalized IS 'SCHEDULED / LIVE / FINISHED / CANCELED / POSTPONED 등';


-- =========================================================
-- 4. BI용 차원/팩트 테이블(mart)
-- =========================================================

CREATE TABLE IF NOT EXISTS mart.dim_team (
    team_key             BIGSERIAL PRIMARY KEY,                   -- 팀 surrogate key
    team_name            TEXT NOT NULL UNIQUE,                    -- 팀명
    team_short_name      TEXT NULL,                               -- 약칭
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE mart.dim_team IS '팀 차원 테이블';


CREATE TABLE IF NOT EXISTS mart.dim_stadium (
    stadium_key          BIGSERIAL PRIMARY KEY,                   -- 구장 surrogate key
    stadium_name         TEXT NOT NULL UNIQUE,                    -- 구장명
    region_name          TEXT NULL,                               -- 지역명(확장용)
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE mart.dim_stadium IS '구장 차원 테이블';


CREATE TABLE IF NOT EXISTS mart.fact_game_result (
    fact_game_key        BIGSERIAL PRIMARY KEY,                   -- 팩트 PK
    game_key             TEXT NOT NULL UNIQUE,                    -- stg의 game_key와 매핑
    season_year          INTEGER NOT NULL,                        -- 시즌 연도
    season_type          TEXT NOT NULL,                           -- 시즌 구분
    game_date            DATE NOT NULL,                           -- 경기일
    home_team_key        BIGINT NULL REFERENCES mart.dim_team(team_key),
    away_team_key        BIGINT NULL REFERENCES mart.dim_team(team_key),
    stadium_key          BIGINT NULL REFERENCES mart.dim_stadium(stadium_key),
    status_normalized    TEXT NOT NULL,                           -- 경기 상태
    home_score           INTEGER NULL,                            -- 홈 점수
    away_score           INTEGER NULL,                            -- 원정 점수
    winner_team_key      BIGINT NULL REFERENCES mart.dim_team(team_key),
    is_home_win          BOOLEAN NULL,                            -- 홈팀 승리 여부
    is_draw              BOOLEAN NOT NULL DEFAULT FALSE,          -- 무승부 여부
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE mart.fact_game_result IS 'BI 분석용 경기 결과 팩트 테이블';


-- =========================================================
-- 5. 인덱스
-- =========================================================

-- ETL 실행 로그 조회용 인덱스
CREATE INDEX IF NOT EXISTS idx_etl_run_started_at
    ON ops.etl_run (started_at);

CREATE INDEX IF NOT EXISTS idx_etl_run_status
    ON ops.etl_run (status);

CREATE INDEX IF NOT EXISTS idx_etl_error_run_id
    ON ops.etl_error (run_id);

CREATE INDEX IF NOT EXISTS idx_kbo_schedule_html_target_date
    ON raw.kbo_schedule_html (target_date);

CREATE INDEX IF NOT EXISTS idx_kbo_schedule_html_run_id
    ON raw.kbo_schedule_html (run_id);

CREATE INDEX IF NOT EXISTS idx_stg_kbo_game_game_date
    ON stg.kbo_game (game_date);

CREATE INDEX IF NOT EXISTS idx_stg_kbo_game_season_year
    ON stg.kbo_game (season_year);

CREATE INDEX IF NOT EXISTS idx_stg_kbo_game_status_normalized
    ON stg.kbo_game (status_normalized);

CREATE INDEX IF NOT EXISTS idx_fact_game_result_game_date
    ON mart.fact_game_result (game_date);

CREATE INDEX IF NOT EXISTS idx_fact_game_result_season_year
    ON mart.fact_game_result (season_year);