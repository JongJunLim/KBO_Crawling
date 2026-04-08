# Last Updated : 2026-04-08
# etl/src/parser.py
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from bs4 import BeautifulSoup


TEAM_NAMES = ["LG", "한화", "SSG", "삼성", "NC", "KT", "롯데", "KIA", "두산", "키움"]


def _clean_text(value: Optional[str]) -> str:
    """
    공백/개행을 정리한 텍스트를 반환한다.
    """
    if value is None:
        return ""
    return re.sub(r"\s+", " ", value).strip()


def _page_text(soup: BeautifulSoup) -> str:
    """
    문서 전체 텍스트를 공백 정리해서 반환한다.
    """
    return _clean_text(soup.get_text(" ", strip=True))


def _infer_season_type(page_text: str) -> str:
    """
    페이지 전체 텍스트에서 시즌 구분을 추정한다.
    기본값은 정규시즌.
    """
    if "포스트시즌" in page_text:
        return "포스트시즌"
    if "시범경기" in page_text:
        return "시범경기"
    return "정규시즌"


def _try_parse_time(value: str) -> Optional[str]:
    """
    텍스트에서 HH:MM 형식 시간을 찾아 반환한다.
    없으면 None.
    """
    match = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", value)
    if not match:
        return None
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _extract_scores(text: str) -> tuple[Optional[int], Optional[int]]:
    """
    점수 텍스트에서 원정/홈 점수를 추출한다.

    예:
        '3 : 5'
        '3:5'
        '3 vs 5'
    """
    if not text:
        return None, None

    patterns = [
        r"(\d+)\s*:\s*(\d+)",
        r"(\d+)\s*vs\.?\s*(\d+)",
        r"(\d+)\s*-\s*(\d+)",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return int(match.group(1)), int(match.group(2))

    return None, None


def _extract_teams(text: str) -> tuple[Optional[str], Optional[str]]:
    """
    경기 텍스트에서 원정팀/홈팀을 추정한다.

    기대 패턴 예:
        '두산 vs LG'
        '두산 : LG'
        '두산 LG'
    """
    cleaned = _clean_text(text)

    # 명시적 구분자가 있는 경우 우선
    explicit_patterns = [
        r"(" + "|".join(map(re.escape, TEAM_NAMES)) + r")\s*vs\.?\s*(" + "|".join(map(re.escape, TEAM_NAMES)) + r")",
        r"(" + "|".join(map(re.escape, TEAM_NAMES)) + r")\s*:\s*(" + "|".join(map(re.escape, TEAM_NAMES)) + r")",
        r"(" + "|".join(map(re.escape, TEAM_NAMES)) + r")\s*-\s*(" + "|".join(map(re.escape, TEAM_NAMES)) + r")",
    ]
    for pattern in explicit_patterns:
        match = re.search(pattern, cleaned, re.IGNORECASE)
        if match:
            return match.group(1), match.group(2)

    # 텍스트에서 팀명이 2개 발견되면 순서대로 원정/홈팀 가정
    found = []
    for team in TEAM_NAMES:
        if re.search(rf"(?<![가-힣A-Za-z]){re.escape(team)}(?![가-힣A-Za-z])", cleaned):
            found.append(team)

    if len(found) >= 2:
        return found[0], found[1]

    return None, None


def _normalize_status_raw(text: str) -> str:
    """
    원본 상태 텍스트 추정.
    """
    cleaned = _clean_text(text)

    if not cleaned:
        return "정보없음"

    if any(keyword in cleaned for keyword in ["취소", "우천", "노게임"]):
        return cleaned
    if any(keyword in cleaned for keyword in ["종료", "경기종료", "게임종료"]):
        return cleaned
    if any(keyword in cleaned for keyword in ["예정", "경기전"]):
        return cleaned
    if any(keyword in cleaned for keyword in ["진행", "회말", "회초", "LIVE", "live"]):
        return cleaned

    return cleaned


def _parse_row_from_cells(
    cells: List[str],
    target_date: date,
    source_url: str,
    season_type: str,
) -> Optional[Dict[str, Any]]:
    """
    테이블 셀 리스트를 경기 row dict로 변환한다.

    기대 컬럼(유연하게 처리):
        날짜 / 시간 / 경기 / 게임센터 / 하이라이트 / TV / 라디오 / 구장 / 비고
    """
    if not cells:
        return None

    joined = " | ".join(cells)
    game_time = None
    stadium_name = None
    status_raw = None
    away_score = None
    home_score = None

    # 시간 후보
    for cell in cells:
        game_time = _try_parse_time(cell)
        if game_time:
            break

    # 팀명 후보
    away_team_name = None
    home_team_name = None
    for cell in cells:
        away_team_name, home_team_name = _extract_teams(cell)
        if away_team_name and home_team_name:
            away_score, home_score = _extract_scores(cell)
            break

    # 구장 후보: 컬럼 순서 기반으로 후반부 텍스트를 우선 사용
    # 지금은 보수적으로, 팀명이 없는 짧은 텍스트 중 하나를 구장으로 추정하지 않고
    # 마지막 2개 셀 중 팀명/시간/점수가 없는 텍스트를 구장 후보로 둔다.
    candidate_cells = cells[-3:]
    for cell in candidate_cells:
        cleaned = _clean_text(cell)
        if not cleaned:
            continue
        if _try_parse_time(cleaned):
            continue
        if any(team in cleaned for team in TEAM_NAMES):
            continue
        if re.search(r"\d+\s*:\s*\d+", cleaned):
            continue
        if cleaned in {"게임센터", "하이라이트", "TV", "라디오"}:
            continue
        stadium_name = cleaned
        break

    status_raw = _normalize_status_raw(joined)

    # 팀명이 없는 row는 경기 데이터로 보지 않음
    if not away_team_name or not home_team_name:
        return None

    return {
        "season_type": season_type,
        "game_date": target_date,
        "game_time": game_time,
        "away_team_name": away_team_name,
        "home_team_name": home_team_name,
        "stadium_name": stadium_name,
        "status_raw": status_raw,
        "away_score": away_score,
        "home_score": home_score,
        "notes": None,
        "source_page_url": source_url,
        "raw_text": joined,
    }


def _parse_from_tables(
    soup: BeautifulSoup,
    target_date: date,
    source_url: str,
    season_type: str,
) -> List[Dict[str, Any]]:
    """
    HTML 테이블 기준 1차 파싱.
    """
    parsed_rows: List[Dict[str, Any]] = []

    tables = soup.find_all("table")
    for table in tables:
        rows = table.find_all("tr")
        for tr in rows:
            cells = tr.find_all(["td", "th"])
            cell_texts = [_clean_text(cell.get_text(" ", strip=True)) for cell in cells]
            cell_texts = [text for text in cell_texts if text]

            row = _parse_row_from_cells(
                cells=cell_texts,
                target_date=target_date,
                source_url=source_url,
                season_type=season_type,
            )
            if row:
                parsed_rows.append(row)

    return parsed_rows


def _parse_from_text_fallback(
    html_text: str,
    target_date: date,
    source_url: str,
    season_type: str,
) -> List[Dict[str, Any]]:
    """
    테이블 파싱이 실패했을 때 사용하는 텍스트 기반 fallback.

    현재는 매우 보수적으로 동작한다.
    - 팀명 2개가 같은 줄/문장에 같이 있는 경우만 경기 row 후보로 본다.
    - 실제 HTML 구조가 확정되기 전까지 오탐을 줄이는 데 목적이 있다.
    """
    parsed_rows: List[Dict[str, Any]] = []

    # 태그 제거 + 줄 단위 후보 생성
    text_only = re.sub(r"<[^>]+>", "\n", html_text)
    lines = [line.strip() for line in text_only.splitlines()]
    lines = [_clean_text(line) for line in lines if _clean_text(line)]

    for line in lines:
        away_team_name, home_team_name = _extract_teams(line)
        if not away_team_name or not home_team_name:
            continue

        away_score, home_score = _extract_scores(line)
        game_time = _try_parse_time(line)
        status_raw = _normalize_status_raw(line)

        parsed_rows.append(
            {
                "season_type": season_type,
                "game_date": target_date,
                "game_time": game_time,
                "away_team_name": away_team_name,
                "home_team_name": home_team_name,
                "stadium_name": None,
                "status_raw": status_raw,
                "away_score": away_score,
                "home_score": home_score,
                "notes": None,
                "source_page_url": source_url,
                "raw_text": line,
            }
        )

    return parsed_rows


def _deduplicate_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    중복 row 제거.
    """
    seen = set()
    deduped: List[Dict[str, Any]] = []

    for row in rows:
        key = (
            row.get("game_date"),
            row.get("game_time"),
            row.get("away_team_name"),
            row.get("home_team_name"),
            row.get("stadium_name"),
            row.get("away_score"),
            row.get("home_score"),
            row.get("status_raw"),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)

    return deduped


def parse_schedule_html(
    html_text: str,
    target_date: date,
    source_url: str,
) -> List[Dict[str, Any]]:
    """
    KBO 일정/결과 HTML을 경기 row 리스트로 파싱한다.

    반환 예시:
        [
            {
                "season_type": "정규시즌",
                "game_date": date(2026, 4, 8),
                "game_time": "18:30",
                "away_team_name": "두산",
                "home_team_name": "LG",
                "stadium_name": "잠실",
                "status_raw": "경기종료",
                "away_score": 3,
                "home_score": 5,
                "notes": None,
                "source_page_url": "...",
                "raw_text": "..."
            }
        ]

    주의:
        현재 페이지 공개 텍스트에서는 실제 경기 행이 바로 드러나지 않을 수 있으므로,
        못 찾으면 빈 리스트를 반환한다.
    """
    if not html_text:
        return []

    soup = BeautifulSoup(html_text, "lxml")
    page_text = _page_text(soup)
    season_type = _infer_season_type(page_text)

    rows = _parse_from_tables(
        soup=soup,
        target_date=target_date,
        source_url=source_url,
        season_type=season_type,
    )

    if not rows:
        rows = _parse_from_text_fallback(
            html_text=html_text,
            target_date=target_date,
            source_url=source_url,
            season_type=season_type,
        )

    return _deduplicate_rows(rows)