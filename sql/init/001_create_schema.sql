-- =========================================================
-- 파일명: 001_create_schemas.sql
-- 목적:
--   KBO 프로젝트용 DB 스키마를 초기 생성한다.
--
-- 스키마 설명:
--   ops  : ETL 실행 로그, 에러 로그 등 운영용 메타데이터
--   raw  : 원본 HTML / 원본 응답 저장
--   stg  : 파싱/정규화된 중간 테이블
--   mart : BI 대시보드용 집계/차원/팩트 테이블
--
-- 참고:
--   이 파일은 docker-entrypoint-initdb.d 경로에 두면
--   PostgreSQL 컨테이너가 "최초 초기화 시점"에 실행한다.
-- =========================================================

CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS stg;
CREATE SCHEMA IF NOT EXISTS mart;

-- 스키마 설명(Comment)
COMMENT ON SCHEMA ops  IS '운영 로그 및 ETL 메타데이터';
COMMENT ON SCHEMA raw  IS '원본 수집 데이터 저장 영역';
COMMENT ON SCHEMA stg  IS '정제/정규화 중간 영역';
COMMENT ON SCHEMA mart IS 'BI 대시보드용 데이터 마트';