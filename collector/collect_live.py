#!/usr/bin/env python3
"""딱쿠폰(TapCoupon) 실전 자동 수집기 — 무료 GitHub Actions 운영용.

기존 collect_sample.py(자리표시자 스켈레톤)를 대체하는 실제 수집기.
`collector/sources.json` 에 적어 둔 공개 출처(2027-01-01 직접 HTTP 200·파싱 확인)를
호스트별로 천천히(순차 1건씩) 읽어 `coupons-live.json` 과 `health.json` 을 만든다.

흐름
    load sources.json -> fetch(primary -> fallback) -> parse -> normalize
      -> dedupe -> 만료/활성 계산 -> merge previous -> validate -> write feed/health

원칙
    * 표준 라이브러리만 사용(Python 3.12).
    * 공개 HTML/JSON만 읽는다. 로그인·캡차·유료 벽 뒤는 수집하지 않는다.
    * User-Agent는 "TapCouponCollector/1.0 (coupon feed updater)" 하나만 쓴다.
    * 호스트별 delay(기본 2.5초, prydwen.gg는 robots.txt Crawl-delay 10초)를 지킨다.
    * 출처 하나가 실패해도 전체 실행은 죽지 않는다. 실패한 게임은 이전 피드의 값을 보존하고
      health.json 에 어떤 출처가 왜 막혔는지 기록한다.
    * 내용이 그대로면 파일을 다시 쓰지 않는다(updated_at/verified_at도 유지) ->
      워크플로의 `git diff` 가 조용해져 실제 변화가 있을 때만 커밋된다.

사용 예
    python3 collector/collect_live.py
    python3 collector/collect_live.py --out public/coupons.json --health public/health.json
    python3 collector/collect_live.py --cache-dir .cache   # 저장해 둔 HTML로 오프라인 파서 테스트
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import date, datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
KST = timezone(timedelta(hours=9))
HERE = Path(__file__).resolve().parent
DEFAULT_SOURCES = HERE / "sources.json"
DEFAULT_GAMES_META = HERE / "coupons-sample.json"  # 게임 메타(이름 KO/EN·모노그램·색 등)만 빌려 쓴다
DEFAULT_OUT = HERE / "coupons-live.json"
DEFAULT_HEALTH = HERE / "health.json"
DEFAULT_MANUAL = HERE / "manual-coupons.json"


# ---------------------------------------------------------------------------
# 시간·문자열 유틸
# ---------------------------------------------------------------------------
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def normalize_iso(value: str | None) -> str | None:
    """'2027-01-21T14:59:00.000Z' → '2027-01-21T14:59:00Z'. 실패하면 None."""
    dt = parse_dt(value)
    if dt is None:
        return None
    return iso_utc(dt)


def eod_kst(d: date) -> str:
    """날짜만 공개된 만료일은 KST 그날 23:59로 본다(앱의 D-day 계산과 같은 시간대)."""
    return f"{d.isoformat()}T23:59:00+09:00"


def kst_date(iso_str: str) -> date | None:
    dt = parse_dt(iso_str)
    if dt is None:
        return None
    return dt.astimezone(KST).date()


def compute_dday(expires_at: str | None, today_kst: date) -> int | None:
    if not expires_at:
        return None
    d = kst_date(expires_at)
    if d is None:
        return None
    return (d - today_kst).days


def clean_text(fragment: str) -> str:
    if not fragment:
        return ""
    text = re.sub(r"<[^>]+>", " ", fragment)
    text = unescape(text)
    return " ".join(text.split())


def clean_reward(text: str) -> str:
    t = clean_text(text)
    if t in {"—", "-", "–", "--"}:
        return ""
    t = re.sub(r"\s*×\s*", " ×", t)  # "× 1" -> "×1"
    # game.guide 등에서 붙는 표시용 꼬리표 제거
    t = re.sub(r"\s*(?:Latest!|New!?|NEW)\s*$", "", t).strip()
    return t


# ---------------------------------------------------------------------------
# 보상 문구 한국어 번역 — 유료 API·외부 라이브러리 없이 100% 결정적으로 동작
#   * reward_en 원문은 그대로 두고 reward_ko 만 규칙 기반으로 채운다.
#   * 게임별 공식 한국어 명칭(원석·성옥·폴리크롬·엘리프 등)을 우선 사용한다.
#   * 모르는 문구가 와도 깨진 문자열을 만들지 않고 영문 원문을 그대로 둔다.
# ---------------------------------------------------------------------------
_APOSTROPHE_MAP = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'"})

# 수량 단위(재화·재료·티켓) → (한국어 명칭, 뒤에 붙는 수량 단위)
# 키는 소문자. 복수형(-s)은 자동으로 단수형 키를 다시 찾는다.
_REWARD_UNIT_KO: dict[str, tuple[str, str]] = {
    # 원신
    "mora": ("모라", "개"),
    "hero's wit": ("영웅의 경험", "개"),
    "adventurer's experience": ("모험가의 경험", "개"),
    "primogem": ("원석", "개"),
    "mystic enhancement ore": ("신비한 강화 광석", "개"),
    "fine enhancement ore": ("정교한 강화 광석", "개"),
    "rimecurrant ice cream": ("라임커런트 아이스크림", "개"),
    "mint jelly": ("민트 젤리", "개"),
    "grace of everwinter": ("영원한 겨울의 은혜", "개"),
    "order of the morning": ("아침의 질서", "개"),
    "hoarfrost soup": ("눈서리꽃 수프", "개"),
    "iridescent aria": ("비늘빛 아리아", "개"),
    "energy-replenishing meal": ("에너지 보충식", "개"),
    "stir-fried fish noodles": ("생선 볶음면", "개"),
    "jueyun chili chicken": ("절운고추 닭고기", "개"),
    # 붕괴: 스타레일
    "stellar jade": ("성옥", "개"),
    "credits": ("크레딧", "개"),  # 스타레일은 게임별 사전에서 '신용 포인트'로 덮어쓴다
    "traveler's guide": ("여행 가이드", "개"),
    "condensed aether": ("응축한 에테르", "개"),
    "lost gold fragment": ("유실된 황금 파편", "개"),
    "fuel": ("연료", "개"),
    "heroic variable": ("영웅 변수", "개"),
    "bottled soda": ("병 음료", "개"),
    "the fluffy multi-functional fan glowstick": ("푹신한 다기능 응원봉", "개"),
    # 젠레스 존 제로
    "polychrome": ("폴리크롬", "개"),
    "denny": ("데니", "개"),
    "w-engine energy module": ("W-엔진 에너지 모듈", "개"),
    "w-engine power supplies": ("변조 W-엔진 전원", "개"),
    "senior investigator log": ("선임 조사원 기록", "개"),
    "official investigator log": ("정규 조사원 기록", "개"),
    "bangboo algorithm module": ("방부 알고리즘 모듈", "개"),
    # 명조: 워더링 웨이브
    "astrite": ("별의 소리", "개"),
    "premium resonance potion": ("특급 공명 촉진제", "개"),
    "medium revival inhaler": ("중급 흡입식 소생제", "개"),
    "medium energy bag": ("중급 에너지 주머니", "개"),
    "shell credits": ("클램 코인", "개"),
    # 명일방주: 엔드필드
    "t-credits": ("T-크레딧", "개"),
    "intermediate combat record": ("중급 전투 기록", "개"),
    # 승리의 여신: 니케
    "advanced recruit voucher": ("고급 모집 바우처", "장"),
    "burst manual box": ("버스트 매뉴얼 상자", "개"),
    "growth set: 24h": ("그로우 세트: 24시간", "개"),
    "ultra boost module": ("울트라 부스트 모듈", "개"),
    "code manual selection box": ("코드 매뉴얼 선택 상자", "개"),
    "darling for a day": ("달링 포 어 데이", "개"),
    "skill manual box": ("스킬 매뉴얼 상자", "개"),
    "recruit voucher": ("모집 바우처", "장"),
    # 에픽세븐
    "leif": ("리프", "개"),
    "epic equipment charm": ("에픽 장비 매력", "개"),
    "epic accessory charm": ("에픽 액세서리 매력", "개"),
    "epic artifact charm": ("에픽 아티팩트 매력", "개"),
    "molagora": ("몰라고라", "개"),
    "potion of ascension": ("승급의 물약", "개"),
    "awakening elixir": ("각성의 엘릭서", "개"),
    "epic catalyst chest": ("에픽 촉매 상자", "개"),
    "rare catalyst chest": ("희귀 촉매 상자", "개"),
    # 버섯커 키우기
    "diamond": ("다이아", "개"),
    "advanced seed": ("고급 씨앗", "개"),
    "high-yield fertilizer": ("대량 생산 비료", "개"),
    "speedup coupon": ("가속 쿠폰", "장"),
    "pal coupon": ("동료 쿠폰", "장"),
    "skill coupon": ("스킬 쿠폰", "장"),
    "gold": ("골드", "개"),
    # 세븐나이츠 키우기
    "free rubies": ("무료 루비", "개"),
    "100m hero exp chest": ("영웅 경험치 100M 상자", "개"),
    "hero summon ticket": ("영웅 소환권", "장"),
    "pet summon ticket": ("펫 소환권", "장"),
    "skill card summon ticket": ("스킬 카드 소환권", "장"),
    "rate up hero summon ticket": ("픽업 영웅 소환권", "장"),
    "hero strengthening stone": ("영웅 강화석", "개"),
    "ego stone": ("에고 스톤", "개"),
    "ego stone essence": ("에고 스톤 정수", "개"),
    "rainbow ore": ("무지개 광석", "개"),
    "dice": ("주사위", "개"),
    "elixir": ("엘릭서", "개"),
    "equipment selection ticket": ("장비 선택권", "장"),
    # 트릭컬 리바이브
    "candy": ("사탕", "개"),
    "star candy": ("별사탕", "개"),
    "recruitment ticket": ("모집 티켓", "장"),
    "card ticket": ("카드 티켓", "장"),
    "crystal leaf": ("엘리프", "개"),
    # 탕탕특공대
    "gem": ("보석", "개"),
    "key": ("열쇠", "개"),
    "energy": ("에너지", "개"),
    "pet cookie": ("펫 쿠키", "개"),
    "energy essence": ("에너지 에센스", "개"),
    # 서머너즈 워: 천공의 아레나
    "crystal": ("크리스탈", "개"),
    "fire scroll": ("불 속성 소환서", "개"),
    "wind scroll": ("바람 속성 소환서", "개"),
    "water scroll": ("물 속성 소환서", "개"),
    # 쿠키런: 킹덤 / 오븐브레이크
    "rainbow cube": ("무지개 큐브", "개"),
    "choco chalk": ("초코 분필", "개"),
    "flames of bravery": ("용기의 불꽃", "개"),
    "stellar points": ("별빛 포인트", "개"),
    "1-hour auto hunt coin": ("1시간 자동사냥 코인", "개"),
    "lucky dough": ("행운 반죽", "개"),
    "rune crystal": ("룬 크리스탈", "개"),
    # PUBG 모바일
    "challenge points": ("챌린지 포인트", "개"),
    "silver fragments": ("실버 파편", "개"),
    # 콜 오브 듀티: 모바일
    "cp": ("CP", "개"),
    "mythic sigil": ("신화 인장", "개"),
    # EA SPORTS FC 모바일
    "star shard": ("스타 샤드", "개"),
    # 브라운더스트2
    "draw ticket": ("뽑기권", "장"),
    # 라이즈 오브 킹덤즈
    "tomes of knowledge": ("지식의 고서", "개"),
    "tome of knowledge": ("지식의 고서", "개"),
    "golden key": ("황금 열쇠", "개"),
    "silver key": ("은 열쇠", "개"),
    "speedup": ("속도 향상 아이템", "개"),
    "speedups": ("속도 향상 아이템", "개"),
    "commander xp": ("사령관 경험치", "개"),
}

# 같은 영문 단위라도 게임마다 공식 명칭이 다른 경우(게임별 우선)
_REWARD_UNIT_KO_BY_GAME: dict[str, dict[str, tuple[str, str]]] = {
    "starrail": {"credits": ("신용 포인트", "개")},
    "codm": {"credits": ("크레딧", "개")},
}

# 수량이 없는 문장·고유 아이템 이름 (소문자·공백 정리 키)
_REWARD_PHRASE_KO: dict[str, str] = {
    "free rewards": "무료 보상",
    "redeemable for a free in-game reward": "무료 인게임 보상으로 교환 가능",
    # 클래시 로얄
    "a banner decoration": "배너 장식",
    "banner decoration": "배너 장식",
    "a banner frame": "배너 테두리",
    "banner frame": "배너 테두리",
    "frozen banner decoration": "얼어붙은 배너 장식",
    "a freeze-themed banner frame": "얼음 테마 배너 테두리",
    "a valkyrie emote": "발키리 이모트",
    "minion emote": "미니언 이모트",
    "snoring dragon banner set": "코 자는 드래곤 배너 세트",
    "royale affair emote": "로얄 어페어 이모트",
    "a hero musketeer emote": "영웅 머스킷티어 이모트",
    "flying royal hogs emote": "날아가는 로얄 호그 이모트",
    # 콜 오브 듀티: 모바일
    "weapon bundle of choice": "선택형 무기 번들",
    "weapon xp": "무기 경험치",
    "epic secret cache": "에픽 비밀 캐시",
    "agr 556 - orbital station weapon skin": "AGR 556 – 오비탈 스테이션 무기 스킨",
    "elite pmc - moonlight ops operator skin": "엘리트 PMC – 문라이트 옵스 오퍼레이터 스킨",
    "nomad - groovy agent operator skin": "노마드 – 그루비 에이전트 오퍼레이터 스킨",
    "soap - toxic splash operator skin": "소프 – 톡식 스플래시 오퍼레이터 스킨",
    "bathysphere - killer whale operator skin": "배시스피어 – 킬러 웨일 오퍼레이터 스킨",
    "nomad - druid operator skin": "노마드 – 드루이드 오퍼레이터 스킨",
    # EA SPORTS FC 모바일
    "fc draft voucher": "FC 드래프트 바우처",
    "118-120 ovr winter wonders player pack": "118-120 OVR 윈터 원더스 선수 팩",
    # PUBG 모바일
    "sea breeze mythic voucher": "씨 브리즈 신화 바우처",
    "7-day star chart parachute": "7일 한정 성좌 낙하산",
    "brazil championship outfit": "브라질 챔피언십 의상",
    # 포켓몬 GO
    "adidas avatar shoes": "아디다스 아바타 신발",
    "pikachu classic clog avatar shoes": "피카츄 클래식 클로그 아바타 신발",
    # 로블록스 (아이템 이름 — 괄호 설명은 _REWARD_PAREN_KO 가 따로 번역)
    "ring of flames": "불꽃의 반지",
    "kinetic staff": "키네틱 스태프",
    "artist backpack": "아티스트 배낭",
    "speedy shades": "스피디 선글라스",
    "head slime": "머리 슬라임",
    "tomes of the magus": "마구스의 고서",
    "build it backpack": "빌드 잇 배낭",
    "spider cola": "스파이더 콜라",
    "hustle hat": "허슬 모자",
    "ghastly aura": "유령 오라",
    "cardio cans": "카디오 캔",
    "crystalline companion": "수정 동반자",
}

# 항목 안에 쉼표가 들어가 통째로 매핑해야 하는 특수 문장
_REWARD_SPECIAL_KO: dict[str, str] = {
    "3 ×1h each building, training and research speedups, 10 lv. 5 tomes of knowledge, 1 golden key":
        "건설·훈련·연구 속도 향상 아이템(1시간) 각 3개, 5레벨 지식의 고서 10개, 황금 열쇠 1개",
}

# 괄호 안 설명
_REWARD_PAREN_KO: dict[str, str] = {
    "waist accessory": "허리 액세서리",
    "shoulder accessory": "어깨 액세서리",
    "shoulder pet": "어깨 펫",
    "hat": "모자",
    "brazil": "브라질",
    "pc only": "PC 전용",
}

_TRAILING_PAREN_RE = re.compile(r"\s*\(([^()]*)\)\s*$")


def _norm_reward_key(text: str) -> str:
    t = text.translate(_APOSTROPHE_MAP).replace("–", "-").replace("—", "-")
    return " ".join(t.split()).strip().lower()


def _format_count(raw: str) -> str:
    """'5000' → '5,000', '2,222' → '2,222' (천 단위 쉼표만 정리)."""
    s = raw.replace(",", "").strip()
    whole, dot, frac = s.partition(".")
    if not whole.isdigit():
        return raw.strip()
    out = f"{int(whole):,}"
    return f"{out}.{frac}" if dot and frac else out


def _lookup_reward_unit(unit: str, game_id: str | None = None) -> tuple[str, str] | None:
    key = _norm_reward_key(unit)
    if game_id and game_id in _REWARD_UNIT_KO_BY_GAME:
        hit = _REWARD_UNIT_KO_BY_GAME[game_id].get(key)
        if hit:
            return hit
    if key in _REWARD_UNIT_KO:
        return _REWARD_UNIT_KO[key]
    if key.endswith("s") and key[:-1] in _REWARD_UNIT_KO:
        return _REWARD_UNIT_KO[key[:-1]]
    return None


def _translate_reward_paren(inner: str) -> str | None:
    key = _norm_reward_key(inner)
    if key in _REWARD_PAREN_KO:
        return _REWARD_PAREN_KO[key]
    m = re.match(r"^(.+?)\s+in-game$", inner.strip(), re.IGNORECASE)
    if m:
        base = _REWARD_PHRASE_KO.get(_norm_reward_key(m.group(1)))
        return f"{base or m.group(1).strip()} 인게임"
    m = re.match(r"^one code per account from the (.+) set$", inner.strip(), re.IGNORECASE)
    if m:
        return f"{m.group(1)} 세트 중 계정당 1개 코드만 사용 가능"
    return None


def _split_reward_items(text: str) -> list[str]:
    """괄호 밖의 ', ' · ' and ' · ' & ' 에서만 항목을 나눈다(숫자 쉼표 20,000 은 보존)."""
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        if depth == 0:
            if ch == "," and i + 1 < n and text[i + 1].isspace():
                items.append("".join(buf).strip())
                buf = []
                i += 1
                continue
            if ch == "&":
                items.append("".join(buf).strip())
                buf = []
                i += 1
                continue
            if text[i:i + 5].lower() == " and ":
                items.append("".join(buf).strip())
                buf = []
                i += 5
                continue
        buf.append(ch)
        i += 1
    items.append("".join(buf).strip())
    return [x for x in items if x]


def _translate_reward_item(item: str, game_id: str | None = None) -> str | None:
    core = " ".join(item.translate(_APOSTROPHE_MAP).split())
    parens: list[str] = []
    while True:
        m = _TRAILING_PAREN_RE.search(core)
        if not m:
            break
        tr = _translate_reward_paren(m.group(1))
        if tr is None:
            break  # 모르는 괄호는 원문 그대로 둔다
        parens.insert(0, tr)
        core = core[:m.start()].strip()
    suffix = "".join(f" ({p})" for p in parens)
    key = _norm_reward_key(core)
    # 1) 문장·고유 아이템 이름 통째 매핑
    if key in _REWARD_PHRASE_KO:
        return _REWARD_PHRASE_KO[key] + suffix
    if key in _REWARD_SPECIAL_KO:
        return _REWARD_SPECIAL_KO[key] + suffix
    # 2) "20,000 Mora" · "10 Lv. 5 Tomes of Knowledge" — 수량 + 단위
    m = re.match(r"^(\d[\d,]*(?:\.\d+)?)\s+(.+)$", core)
    if m:
        rest = m.group(2)
        lv = re.match(r"^Lv\.?\s*(\d+)\s+(.+)$", rest, re.IGNORECASE)
        if lv:
            unit = _lookup_reward_unit(lv.group(2), game_id)
            if unit:
                return f"{lv.group(1)}레벨 {unit[0]} {_format_count(m.group(1))}{unit[1]}" + suffix
        unit = _lookup_reward_unit(rest, game_id)
        if unit:
            return f"{unit[0]} {_format_count(m.group(1))}{unit[1]}" + suffix
    # 3) "Candy ×100" · "Free Rubies ×330,000" — 단위 + ×수량
    m = re.match(r"^(.+?)\s*(?:×|\s[xX]\s*)\s*(\d[\d,]*(?:\.\d+)?)$", core)
    if m:
        unit = _lookup_reward_unit(m.group(1), game_id)
        if unit:
            return f"{unit[0]} {_format_count(m.group(2))}{unit[1]}" + suffix
    # 4) "Lv. 5 Tome of Knowledge" — 레벨 표기가 붙은 수량 없는 아이템
    m = re.match(r"^Lv\.?\s*(\d+)\s+(.+)$", core, re.IGNORECASE)
    if m:
        unit = _lookup_reward_unit(m.group(2), game_id)
        if unit:
            return f"{m.group(1)}레벨 {unit[0]}" + suffix
    # 5) 수량 없는 단위 이름("Golden Key", "Speedups" 등)
    unit = _lookup_reward_unit(core, game_id)
    if unit:
        return unit[0] + suffix
    return None


def translate_reward_to_ko(text: str, game_id: str | None = None) -> str:
    """영문 보상 원문을 규칙 기반으로 자연스러운 한국어 한 줄로 바꾼다.

    예) translate_reward_to_ko("60 Primogems, 5 Adventurer's Experience", "genshin")
        -> "원석 60개, 모험가의 경험 5개"
    빈 문자열은 빈 문자열 그대로 돌려준다.
    """
    raw = " ".join(str(text or "").translate(_APOSTROPHE_MAP).split())
    if not raw:
        return ""
    whole_key = _norm_reward_key(raw)
    if whole_key in _REWARD_SPECIAL_KO:
        return _REWARD_SPECIAL_KO[whole_key]
    parts: list[str] = []
    for item in _split_reward_items(raw):
        ko = _translate_reward_item(item, game_id)
        parts.append(ko if ko is not None else item)  # 모르는 문구는 원문 유지
    return ", ".join(parts)


_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}


def parse_date_label(text: str) -> date | None:
    """'January 30, 2027' / '30 Jan 2027' / '2027-01-30' 같은 표기를 date로."""
    t = clean_text(text)
    if not t or t in {"—", "-", "–", "N/A", "n/a", "None"}:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.search(r"([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})", t)
    if m and m.group(1).lower().rstrip(".") in _MONTHS:
        return date(int(m.group(3)), _MONTHS[m.group(1).lower().rstrip(".")], int(m.group(2)))
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\.?,?\s+(\d{4})", t)
    if m and m.group(2).lower().rstrip(".") in _MONTHS:
        return date(int(m.group(3)), _MONTHS[m.group(2).lower().rstrip(".")], int(m.group(1)))
    return None


def expiry_from_label(text: str) -> str | None:
    d = parse_date_label(text)
    return eod_kst(d) if d else None


# ---------------------------------------------------------------------------
# 파서들 — 각자 (records, meta) 형태를 돌려준다.
#   record = {"code", "reward", "expires_at"(ISO|None), "added_at"(YYYY-MM-DD|None)}
#   meta   = {"checked_label": str|None, "note": str|None, "declared": int|None}
# ---------------------------------------------------------------------------
class ParseError(Exception):
    pass


def _result(records: list[dict[str, Any]], checked_label: str | None = None,
            note: str | None = None, declared: int | None = None) -> dict[str, Any]:
    return {"records": records, "checked_label": checked_label, "note": note, "declared": declared}


def parse_gamizm_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """gamizm.com/<lang>/<slug>-codes — Active codes 표(gm-code-rows). 활성 0개 페이지도 정상."""
    bm = re.search(r'<div class="cd-code-detail__block[^"]*block--active[^"]*"[^>]*>', html)
    if not bm:
        raise ParseError("gamizm: active block not found")
    start = bm.end()
    # active 블록 끝: 표 끝(</table>) 또는 다음 블록 시작 중 먼저 오는 곳.
    # (활성 0개 페이지에는 표가 없고 'no-codes' 안내 div만 있어서 다음 'Expired' 블록의 표를 먹지 않게 한다)
    ends = [i for i in (html.find("</table>", start),
                        html.find('<div class="cd-code-detail__block', start)) if i > 0]
    block = html[start:min(ends) if ends else len(html)]
    records: list[dict[str, Any]] = []
    for row in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", block):
        if "<th" in row:
            continue
        cm = re.search(r'data-copy="([^"]+)"', row) or re.search(r'<span class="cd-code-chip__text">([\s\S]*?)</span>', row)
        if not cm:
            continue
        code = unescape(cm.group(1)).strip()
        tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", row)
        reward = clean_reward(tds[1]) if len(tds) > 1 else ""
        exp_txt = clean_text(tds[2]) if len(tds) > 2 else ""
        records.append({
            "code": code,
            "reward": reward,
            "expires_at": expiry_from_label(exp_txt),
            "added_at": None,
        })
    if not records and "no-codes" not in block:
        raise ParseError("gamizm: active block has no code rows and no empty-state message")
    lm = re.search(r"Last updated:\s*([A-Z][a-z]+ \d{1,2}, \d{4})", html)
    dm = re.search(r"Active codes \((\d+)\)", block) or re.search(r"Active codes \((\d+)\)", html)
    note = "There are no active codes for this game right now." if (not records and "no-codes" in block) else None
    return _result(records, lm.group(1) if lm else None, note, int(dm.group(1)) if dm else None)


def parse_game_guide_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """game.guide/<slug>-codes — Active Codes 목록(ul.rcp-list)."""
    dm = re.search(r'<h2 id="active-codes"[^>]*>\s*Active Codes\s*</h2>\s*<span[^>]*>\s*(\d+)\s*</span>', html)
    declared = int(dm.group(1)) if dm else None
    lm = re.search(r'<ul class="[^"]*rcp-list[^"]*">([\s\S]*?)</ul>', html)
    records: list[dict[str, Any]] = []
    if lm:
        for li in re.findall(r'<li class="rcp-row">([\s\S]*?)</li>', lm.group(1)):
            cm = re.search(r'<button[^>]*class="rcp-code"[^>]*>([\s\S]*?)</button>', li) or \
                 re.search(r'class="rcp-code"[^>]*>([\s\S]*?)</button>', li)
            if not cm:
                continue
            code = clean_text(cm.group(1))
            rm = re.search(r'<div class="rcp-row-reward">([\s\S]*?)</div>', li)
            reward_block = rm.group(1) if rm else ""
            tm = re.search(r'<time[^>]*dateTime="([^"]+)"', reward_block)
            added = tm.group(1)[:10] if tm else None
            reward = clean_reward(re.sub(r"<time[\s\S]*?</time>", "", reward_block))
            records.append({"code": code, "reward": reward, "expires_at": None, "added_at": added})
    else:
        if not (declared == 0 or "No working" in html):
            raise ParseError("game.guide: active list not found and not a zero-code page")
    if declared is not None and declared != len(records):
        raise ParseError(f"game.guide: declared {declared} != parsed {len(records)}")
    lm2 = re.search(r"Last checked\s*(?:<!-- -->)?\s*([A-Z][a-z]+ \d{1,2}, \d{4})", html)
    return _result(records, lm2.group(1) if lm2 else None, None, declared)


def parse_gachafeed_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """gachafeed.moe/<game>/codes/ — 페이지 안 script[type=application/json] 배열."""
    blocks = re.findall(r'<script type="application/json">([\s\S]*?)</script>', html)
    data = None
    for b in blocks:
        try:
            j = json.loads(b)
        except Exception:
            continue
        if isinstance(j, list) and (len(j) == 0 or (isinstance(j[0], dict) and "code" in j[0])):
            data = j
            break
    if data is None:
        raise ParseError("gachafeed: json block not found")
    records: list[dict[str, Any]] = []
    for it in data:
        if it.get("status") != "active":
            continue
        records.append({
            "code": str(it.get("code", "")).strip(),
            "reward": clean_reward(str(it.get("rewards", ""))),
            "expires_at": normalize_iso(it.get("expiresAt")) if it.get("expiresAt") else None,
            "added_at": (str(it.get("firstSeenAt"))[:10] if it.get("firstSeenAt") else None),
        })
    dm = re.search(r"data-active-count[^>]*>\s*(\d+)\s+active", html)
    declared = int(dm.group(1)) if dm else None
    if declared is not None and declared != len(records):
        raise ParseError(f"gachafeed: declared {declared} != parsed {len(records)}")
    cm = re.search(r'data-checked-for="[^"]*">Checked ([^<]+)<', html)
    return _result(records, cm.group(1).strip() if cm else None, None, declared)


def parse_prydwen_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """prydwen.gg/<game>/codes — article.code-card[data-code]. (robots Crawl-delay 10초)"""
    if "code-card" in html and '<article class="code-card"' not in html:
        raise ParseError("prydwen: code-card markup changed")
    records: list[dict[str, Any]] = []
    for attrs, body in re.findall(r'<article class="code-card"([^>]*)>([\s\S]*?)</article>', html):
        a = dict(re.findall(r'data-([a-z-]+)="([^"]*)"', attrs))
        if a.get("state") != "active" or a.get("manually-expired") == "true":
            continue
        code = unescape(a.get("code", "")).strip()
        rewards: list[str] = []
        rm = re.search(r'<p class="code-rewards">([\s\S]*?)</p>', body)
        if rm:
            for part in re.findall(r'<span class="code-reward">[\s\S]*?<span>([\s\S]*?)</span></span>', rm.group(1)):
                txt = clean_reward(part)
                if txt:
                    rewards.append(txt)
        am = re.search(r'<span class="code-added">Added <time dateTime="([^"]+)"', body)
        records.append({
            "code": code,
            "reward": ", ".join(rewards),
            "expires_at": normalize_iso(a.get("expires-at")) if a.get("expires-at") else None,
            "added_at": am.group(1)[:10] if am else None,
        })
    cm = re.search(r"Updated\s*<time[^>]*>([^<]+)</time>", html) or re.search(r"Updated\s+(\d{1,2} [A-Z][a-z]{2} \d{4})", html)
    return _result(records, cm.group(1).strip() if cm else None, None, None)


_ROBLOX_SECTIONS = {
    "Roblox_promo_code_for_the_website": "web",
    "Island_of_Move_codes": "Island of Move in-game",
    "Mansion_of_Wonder_codes": "Mansion of Wonder in-game",
}


def parse_gamingroute_roblox_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """gamingroute.com/roblox-promo-codes/ — 웹/Island of Move/Mansion of Wonder 표 3개만."""
    records: list[dict[str, Any]] = []
    for sec in re.split(r"(?=<h2>)", html):
        m = re.search(r'<h2>[\s\S]*?id="([^"]+)"', sec)
        if not m or m.group(1) not in _ROBLOX_SECTIONS:
            continue
        label = _ROBLOX_SECTIONS[m.group(1)]
        tbl = re.search(r"<table[\s\S]*?</table>", sec)
        if not tbl:
            raise ParseError(f"gamingroute: table not found in {m.group(1)}")
        for row in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", tbl.group(0)):
            if "<th" in row:
                continue
            cm = re.search(r"<code>([\s\S]*?)</code>", row)
            if not cm:
                continue
            tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", row)
            code = clean_text(cm.group(1))
            item = clean_text(tds[1]) if len(tds) > 1 else ""
            reward = item if label == "web" else f"{item} ({label})"
            records.append({"code": code, "reward": reward, "expires_at": None, "added_at": None})
    if not records:
        raise ParseError("gamingroute: no Roblox code tables parsed")
    # 페이지 상단 업데이트 표기 (있으면)
    um = re.search(r"Updated\s+(?:Friday,\s*)?([A-Z][a-z]+ \d{1,2}, \d{4})", html)
    return _result(records, um.group(1) if um else None, None, None)


def parse_itechguides_table_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """itechguides.com/clash-royale-codes/ — 'codes listed as active' 표."""
    hm = re.search(r"codes listed as active", html, re.I)
    if not hm:
        raise ParseError("itechguides: active heading not found")
    start = hm.start()
    end = html.find("<h2", hm.end())
    chunk = html[start:end if end > 0 else len(html)]
    tbl = re.search(r"<table[\s\S]*?</table>", chunk)
    if not tbl:
        raise ParseError("itechguides: active table not found")
    records: list[dict[str, Any]] = []
    for row in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", tbl.group(0)):
        if "<th" in row:
            continue
        tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", row)
        if len(tds) < 2:
            continue
        records.append({
            "code": clean_text(tds[0]),
            "reward": clean_reward(tds[1]),
            "expires_at": None,
            "added_at": None,
        })
    tm = re.search(r'<time datetime="([^"]+)"', html)
    checked = tm.group(1)[:10] if tm else None
    dm = re.search(r"are\s+(\d+)\s+active\s+Clash Royale codes", html, re.I)
    declared = int(dm.group(1)) if dm else None
    if declared is not None and declared != len(records):
        raise ParseError(f"itechguides: declared {declared} != parsed {len(records)}")
    return _result(records, checked, None, declared)


def parse_pockettactics_list_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """pockettactics.com/clash-royale/codes — 'Clash Royale redeem codes' ul 목록(대체용)."""
    hm = re.search(r"<h2[^>]*>\s*Clash Royale redeem codes", html, re.I)
    if not hm:
        raise ParseError("pockettactics: redeem codes heading not found")
    end = html.find("<h2", hm.end())
    chunk = html[hm.end():end if end > 0 else len(html)]
    records: list[dict[str, Any]] = []
    for li in re.findall(r"<li>([\s\S]*?)</li>", chunk):
        sm = re.search(r"<strong>([\s\S]*?)</strong>\s*(.*)$", li.strip())
        if not sm:
            continue
        code = clean_text(sm.group(1))
        reward = clean_reward(sm.group(2)).lstrip("-–—: ").strip()
        if code:
            records.append({"code": code, "reward": reward, "expires_at": None, "added_at": None})
    if not records:
        raise ParseError("pockettactics: no list items parsed")
    um = re.search(r"Updated:\s*([A-Z][a-z]{2} \d{1,2}, \d{4})", html)
    return _result(records, um.group(1) if um else None, None, None)


def parse_brawls_wiki_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """brawls.wiki/codes/ — Verified active Store Codes 표. 활성 0개도 정상 상태로 기록."""
    sec = re.search(r'<section id="active-codes"[\s\S]*?</section>', html)
    if not sec:
        raise ParseError("brawls.wiki: active-codes section not found")
    tbl = re.search(r"<table[\s\S]*?</table>", sec.group(0))
    if not tbl:
        raise ParseError("brawls.wiki: active table not found")
    records: list[dict[str, Any]] = []
    note = None
    for row in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", tbl.group(0)):
        if "<th" in row:
            continue
        tds = re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", row)
        if len(tds) == 1:
            note = clean_text(tds[0])
            continue
        if len(tds) >= 3:
            code = clean_text(tds[0])
            if code:
                records.append({
                    "code": code,
                    "reward": clean_reward(tds[1]),
                    "expires_at": expiry_from_label(tds[2]),
                    "added_at": None,
                })
    cm = re.search(r'Last source check[\s\S]{0,60}?<time dateTime="([^"]+)"', html)
    return _result(records, cm.group(1)[:10] if cm else None, note, None)


def parse_kupon_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """kupon.kr/en/games/<slug> — 'Active codes' 섹션의 공식 확인 카드만.

    kupon.kr는 'Active codes' 섹션 안에 공식 페이지에서 확인한 활성 코드 카드와,
    아직 확인 중인 'Unconfirmed codes'(<details> 블록)를 함께 둔다. 여기서는 <details>
    앞의 확인된 카드만 수집한다. 활성 코드 0개 페이지("No codes you can use right now")도 정상.
    카드 구조: <div class="mt-2.5 rounded-[12px] border border-line p-3 ...">
                  <span data-kp-code="true" ...>CODE</span> ... <div class="kp-reward ..."><ul>...</ul></div>
                  <time dateTime="...">Expires ...</time>  (또는 'No end date announced')
    """
    sm = re.search(r'<section[^>]*aria-labelledby="active"[^>]*>([\s\S]*?)</section>', html)
    if not sm:
        raise ParseError("kupon: active section not found")
    seg = sm.group(1)
    cut = seg.find("<details")
    if cut >= 0:
        seg = seg[:cut]
    code_positions = [m.start() for m in re.finditer(r'data-kp-code="true"', seg)]
    if not code_positions and "No codes you can use right now" not in seg and "No codes" not in seg:
        raise ParseError("kupon: active section has neither code cards nor an empty-state message")
    card_starts: list[int] = []
    for pos in code_positions:
        start = seg.rfind('<div class="mt-2.5 rounded-[12px] border border-line p-3', 0, pos)
        card_starts.append(start if start >= 0 else pos)
    records: list[dict[str, Any]] = []
    for i, start in enumerate(card_starts):
        end = card_starts[i + 1] if i + 1 < len(card_starts) else len(seg)
        card = seg[start:end]
        cm = re.search(r'data-kp-code="true"[^>]*>([\s\S]*?)</span>', card)
        if not cm:
            continue
        code = clean_text(cm.group(1))
        rewards: list[str] = []
        # kp-reward 블록부터 만료/투표 <p> 전까지 (li 안에 중첩 div가 있어 정규식 </div> 경계로는 잘림)
        rstart = card.find('<div class="kp-reward')
        if rstart >= 0:
            pend = card.find('<p class="mt-2 flex flex-wrap', rstart)
            reward_scope = card[rstart:pend if pend > 0 else len(card)]
        else:
            reward_scope = ""
        for li in re.findall(r"<li[^>]*>([\s\S]*?)</li>", reward_scope):
            txt = clean_text(li)
            txt = re.sub(r"^[`'\"\[\]|\s]+", "", txt)
            txt = clean_reward(txt)
            if txt:
                rewards.append(txt)
        tm = re.search(r'<time[^>]*dateTime="([^"]+)"', card)
        expires_at = normalize_iso(tm.group(1)) if tm else None
        records.append({"code": code, "reward": ", ".join(rewards), "expires_at": expires_at, "added_at": None})

    checked = None
    cm = re.search(r'Checked against the official page[\s\S]{0,400}?<time[^>]*dateTime="[^"]+"[^>]*>([\s\S]*?)</time>', html)
    if cm:
        checked = clean_text(cm.group(1))
    declared = None
    dm = re.search(r"(\d+)\s+active official codes", html)
    if dm:
        declared = int(dm.group(1))
        if declared != len(records):
            raise ParseError(f"kupon: declared {declared} != parsed {len(records)}")
    note = None
    if not records and "No codes you can use right now" in html:
        note = "No codes you can use right now — no official code is confirmed active."
    return _result(records, checked, note, declared)


def parse_pocketgamer_ovenbreak_html(html: str, src: dict[str, Any]) -> dict[str, Any]:
    """pocketgamer.com/cookie-run-ovenbreak/coupon-codes/ — 'The latest ... coupon codes' 목록만.

    그 아래 <h3>Expired</h3> 목록은 만료된 코드라 수집하지 않는다.
    """
    hm = re.search(r"<h2[^>]*>\s*The latest Cookie Run: OvenBreak coupon codes\s*</h2>", html, re.I)
    if not hm:
        raise ParseError("pocketgamer: latest codes heading not found")
    end = html.find("<h3", hm.end())
    chunk = html[hm.end():end if end > 0 else len(html)]
    records: list[dict[str, Any]] = []
    for li in re.findall(r"<li[^>]*>([\s\S]*?)</li>", chunk):
        sm = re.search(r"<strong>([\s\S]*?)</strong>", li)
        raw_code = sm.group(1) if sm else li
        code = clean_text(raw_code).rstrip(" -–—:").strip()
        rest_html = re.sub(r"<strong>[\s\S]*?</strong>", "", li, count=1)
        reward = clean_reward(clean_text(rest_html)).lstrip("-–—: ").strip()
        if code:
            records.append({"code": code, "reward": reward, "expires_at": None, "added_at": None})
    if not records:
        raise ParseError("pocketgamer: no code list items parsed")
    um = re.search(r"Updated on\s+([A-Z][a-z]+ \d{1,2}(?:st|nd|rd|th)?, \d{4})", html)
    return _result(records, um.group(1) if um else None, None, None)


PARSERS = {
    "gamizm_html": parse_gamizm_html,
    "game_guide_html": parse_game_guide_html,
    "gachafeed_html": parse_gachafeed_html,
    "prydwen_html": parse_prydwen_html,
    "gamingroute_roblox_html": parse_gamingroute_roblox_html,
    "itechguides_table_html": parse_itechguides_table_html,
    "pockettactics_list_html": parse_pockettactics_list_html,
    "brawls_wiki_html": parse_brawls_wiki_html,
    "kupon_html": parse_kupon_html,
    "pocketgamer_ovenbreak_html": parse_pocketgamer_ovenbreak_html,
}


# ---------------------------------------------------------------------------
# fetch — 호스트별 순차·지연 요청
# ---------------------------------------------------------------------------
class Fetcher:
    def __init__(self, policy: dict[str, Any], cache_dir: Path | None = None):
        self.ua = policy.get("user_agent") or "TapCouponCollector/1.0 (coupon feed updater)"
        self.default_delay = float(policy.get("default_host_delay_sec", 2.5))
        self.host_delays = {k.lower(): float(v) for k, v in (policy.get("host_delays_sec") or {}).items()}
        self.timeout = float(policy.get("timeout_sec", 20))
        self.max_attempts = int(policy.get("max_attempts_per_source", 2))
        self.last_by_host: dict[str, float] = {}
        self.cache_dir = cache_dir

    def delay_for(self, host: str) -> float:
        return self.host_delays.get(host, self.default_delay)

    def _wait(self, host: str) -> None:
        last = self.last_by_host.get(host)
        if last is not None:
            wait = self.delay_for(host) - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)

    def fetch(self, src: dict[str, Any]) -> dict[str, Any]:
        if self.cache_dir is not None:
            cf = self.cache_dir / f"{src['id']}.html"
            if cf.exists():
                return {"ok": True, "http_status": 200, "text": cf.read_text(encoding="utf-8", errors="replace"),
                        "error": None, "url": src["url"], "elapsed_ms": 0, "cache": True}

        url = src["url"]
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        last_err: str | None = None
        last_status: int | None = None
        total_ms = 0
        for attempt in range(1, self.max_attempts + 1):
            self._wait(host)
            t0 = time.monotonic()
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": self.ua,
                    "Accept": "application/json, text/html;q=0.9, */*;q=0.5",
                    "Accept-Language": "en-US,en;q=0.8,ko;q=0.6",
                    "Accept-Encoding": "gzip, deflate",
                })
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 (신뢰한 sources.json만)
                    status = int(resp.status)
                    raw = resp.read()
                    enc = (resp.headers.get("Content-Encoding") or "").lower()
                    if enc == "gzip":
                        raw = gzip.decompress(raw)
                    elif enc == "deflate":
                        raw = zlib.decompress(raw)
                    charset = resp.headers.get_content_charset() or "utf-8"
                    text = raw.decode(charset, errors="replace")
                    final_url = resp.geturl()
                ms = int((time.monotonic() - t0) * 1000)
                total_ms += ms
                self.last_by_host[host] = time.monotonic()
                return {"ok": True, "http_status": status, "text": text, "error": None,
                        "url": final_url, "elapsed_ms": total_ms, "attempts": attempt, "cache": False}
            except urllib.error.HTTPError as exc:
                ms = int((time.monotonic() - t0) * 1000)
                total_ms += ms
                self.last_by_host[host] = time.monotonic()
                last_status = int(exc.code)
                last_err = f"HTTP {exc.code}"
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.max_attempts:
                    time.sleep(3.0)
                    continue
                break
            except Exception as exc:  # 타임아웃·DNS·연결 오류 등
                ms = int((time.monotonic() - t0) * 1000)
                total_ms += ms
                self.last_by_host[host] = time.monotonic()
                last_status = None
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt < self.max_attempts:
                    time.sleep(3.0)
                    continue
                break
        return {"ok": False, "http_status": last_status, "text": "", "error": last_err or "fetch failed",
                "url": url, "elapsed_ms": total_ms, "cache": False}


# ---------------------------------------------------------------------------
# 정규화·검증·시그니처
# ---------------------------------------------------------------------------
def slugify(code: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", code.lower()).strip("-") or "code"


def build_coupon(game_id: str, rec: dict[str, Any], src: dict[str, Any], used_meta: dict[str, Any],
                 run_dt: datetime, today_kst: date, prev: dict[str, Any] | None) -> dict[str, Any] | None:
    code = str(rec.get("code") or "").strip()
    if not code or len(code) < 2 or len(code) > 40 or re.search(r"\s", code):
        return None
    exp = rec.get("expires_at")
    if exp:
        exp = normalize_iso(exp) or exp
        dt = parse_dt(exp)
        if dt is None:
            exp = None
        elif dt <= run_dt:
            return None  # 이미 만료된 코드는 피드에서 뺀다
    host = (urllib.parse.urlparse(src["url"]).hostname or "").removeprefix("www.")
    label = used_meta.get("checked_label")
    source = f"{host} — {label} 확인" if label else f"{host} — {today_kst.isoformat()} 확인"
    added = None
    if prev and prev.get("added_at"):
        added = prev["added_at"]
    if not added and rec.get("added_at"):
        added = str(rec["added_at"])[:10]
    if not added:
        added = today_kst.isoformat()
    reward_en = clean_reward(str(rec.get("reward") or ""))
    return {
        "id": f"{game_id}-{slugify(code)}"[:64].rstrip("-"),
        "game_id": game_id,
        "code": code,
        "reward_ko": translate_reward_to_ko(reward_en, game_id),
        "reward_en": reward_en,
        "expires_at": exp,
        "verified": True,
        "verified_at": iso_utc(run_dt),
        "source_type": "auto",
        "source": source,
        "source_url": src["url"],
        "active": True,
        "expired": False,
        "dday": compute_dday(exp, today_kst),
        "added_at": added,
    }


def validate_feed(payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for key in ("schema_version", "updated_at", "check_date", "games", "coupons"):
        if key not in payload:
            errors.append(f"missing: {key}")
    games = payload.get("games", [])
    ids = [g.get("id") for g in games]
    if len(ids) != len(set(ids)):
        errors.append("duplicate game id")
    for g in games:
        for k in ("id", "name_ko", "name_en", "category", "monogram"):
            if not g.get(k):
                errors.append(f"game {g.get('id')} missing {k}")
        if not re.match(r"^[a-z0-9-]+$", str(g.get("id", ""))):
            errors.append(f"bad game id: {g.get('id')}")
    game_ids = set(ids)
    seen: set[str] = set()
    for c in payload.get("coupons", []):
        cid = str(c.get("id", ""))
        if not re.match(r"^[a-z0-9-]+$", cid):
            errors.append(f"bad coupon id: {cid}")
        if cid in seen:
            errors.append(f"duplicate coupon id: {cid}")
        seen.add(cid)
        if c.get("game_id") not in game_ids:
            errors.append(f"unknown game_id: {c.get('game_id')}")
        code = str(c.get("code", ""))
        if not (2 <= len(code) <= 40):
            errors.append(f"bad code length: {cid}")
        if not isinstance(c.get("verified"), bool):
            errors.append(f"verified not bool: {cid}")
        if c.get("source_type") not in ("auto", "manual"):
            errors.append(f"bad source_type: {cid}")
        if not isinstance(c.get("active"), bool):
            errors.append(f"active not bool: {cid}")
        if c.get("expires_at") is not None and parse_dt(c.get("expires_at")) is None:
            errors.append(f"bad expires_at: {cid}")
        if c.get("dday") is not None and not isinstance(c.get("dday"), int):
            errors.append(f"bad dday: {cid}")
        if not isinstance(c.get("reward_ko"), str) or not isinstance(c.get("reward_en"), str):
            errors.append(f"reward not str: {cid}")
    return errors


_FEED_SIG_KEYS = ("id", "game_id", "code", "reward_ko", "reward_en", "expires_at", "verified",
                  "source_type", "source_url", "active", "expired", "dday", "added_at")


def feed_signature(feed: dict[str, Any]) -> str:
    """내용 비교용 지문 — updated_at/verified_at(수집 시각)은 뺀다."""
    obj = {
        "schema_version": feed.get("schema_version"),
        "check_date": feed.get("check_date"),
        "games": [g.get("id") for g in feed.get("games", [])],
        "coupons": [{k: c.get(k) for k in _FEED_SIG_KEYS} for c in feed.get("coupons", [])],
    }
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def health_signature(health: dict[str, Any]) -> str:
    """상태 지문 — run_at/소요시간은 빼고 '어떤 게임이 어떤 출처로 몇 개 수집됐는지'만."""
    games = []
    for g in health.get("games", []):
        games.append({
            "game_id": g.get("game_id"),
            "status": g.get("status"),
            "used_source": (g.get("used_source") or {}).get("id"),
            "active_codes": g.get("active_codes"),
            "preserved_previous": g.get("preserved_previous"),
            "note": g.get("note"),
            "attempts": [{k: a.get(k) for k in ("source_id", "http_status", "ok", "error", "parsed")}
                         for a in g.get("attempts", [])],
        })
    obj = {"summary": {k: v for k, v in (health.get("summary") or {}).items() if k != "duration_sec"},
           "games": games}
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="딱쿠폰 실전 자동 수집기 (sources.json -> coupons-live.json + health.json)")
    parser.add_argument("--sources", default=str(DEFAULT_SOURCES))
    parser.add_argument("--games-meta", default=str(DEFAULT_GAMES_META))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--health", default=str(DEFAULT_HEALTH))
    parser.add_argument("--manual", default=str(DEFAULT_MANUAL), help="사람이 확인해 보강한 쿠폰 목록(JSON 배열, 선택)")
    parser.add_argument("--cache-dir", default=None, help="source_id.html 캐시로 네트워크 없이 파서만 시험")
    args = parser.parse_args(argv)

    started = time.monotonic()
    run_dt = now_utc()
    today_kst = run_dt.astimezone(KST).date()

    sources = load_json(Path(args.sources))
    if not isinstance(sources, dict) or not isinstance(sources.get("games"), list):
        print(f"[fatal] cannot read sources: {args.sources}", file=sys.stderr)
        return 1
    meta_doc = load_json(Path(args.games_meta)) or {}
    meta_by_id = {g.get("id"): g for g in meta_doc.get("games", []) if isinstance(g, dict)}

    out_path = Path(args.out)
    health_path = Path(args.health)
    prev_feed = load_json(out_path)
    prev_health = load_json(health_path)
    prev_coupons: list[dict[str, Any]] = list((prev_feed or {}).get("coupons", [])) if isinstance(prev_feed, dict) else []

    fetcher = Fetcher(sources.get("policy") or {}, Path(args.cache_dir) if args.cache_dir else None)

    games_out: list[dict[str, Any]] = []
    coupons_out: list[dict[str, Any]] = []
    health_games: list[dict[str, Any]] = []
    sources_attempted = 0
    sources_ok = 0
    total_skipped_past = 0

    for g in sources["games"]:
        game_id = g["game_id"]
        meta = meta_by_id.get(game_id)
        if not meta:
            print(f"[fatal] game meta missing in {args.games_meta}: {game_id}", file=sys.stderr)
            return 1
        games_out.append(meta)

        attempts_log: list[dict[str, Any]] = []
        used_src: dict[str, Any] | None = None
        used_parsed: dict[str, Any] | None = None

        for src in g.get("sources", []):
            fres = fetcher.fetch(src)
            sources_attempted += 1
            att = {
                "source_id": src["id"],
                "parser": src["parser"],
                "url": src["url"],
                "role": src.get("role", "primary"),
                "http_status": fres.get("http_status"),
                "ok": False,
                "parsed": None,
                "error": None,
                "elapsed_ms": fres.get("elapsed_ms", 0),
            }
            if not fres["ok"]:
                att["error"] = fres.get("error") or "fetch failed"
                attempts_log.append(att)
                continue
            try:
                fn = PARSERS.get(src["parser"])
                if fn is None:
                    raise ParseError(f"unknown parser: {src['parser']}")
                parsed = fn(fres["text"], src)
            except Exception as exc:
                att["error"] = f"parse: {type(exc).__name__}: {exc}"
                attempts_log.append(att)
                continue
            att["ok"] = True
            att["parsed"] = len(parsed.get("records", []))
            if parsed.get("checked_label"):
                att["checked_label"] = parsed["checked_label"]
            if parsed.get("note"):
                att["note"] = parsed["note"]
            sources_ok += 1
            attempts_log.append(att)
            used_src, used_parsed = src, parsed
            break

        prev_for_game = [c for c in prev_coupons if c.get("game_id") == game_id]
        prev_by_code = {str(c.get("code", "")).upper(): c for c in prev_for_game}

        game_coupons: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        skipped_past = 0
        preserved = 0
        note = None
        status = "failed"

        if used_parsed is not None:
            status = "ok" if len(attempts_log) == 1 else "fallback_ok"
            note = used_parsed.get("note")
            seen_codes: set[str] = set()
            for rec in used_parsed.get("records", []):
                code_up = str(rec.get("code", "")).strip().upper()
                if not code_up or code_up in seen_codes:
                    continue
                seen_codes.add(code_up)
                coupon = build_coupon(game_id, rec, used_src, used_parsed, run_dt, today_kst, prev_by_code.get(code_up))
                if coupon is None:
                    skipped_past += 1
                    continue
                # id 충돌(기호만 다른 코드 등) 방지
                base_id = coupon["id"]
                n = 2
                while coupon["id"] in used_ids:
                    suffix = f"-{n}"
                    coupon["id"] = base_id[:64 - len(suffix)].rstrip("-") + suffix
                    n += 1
                used_ids.add(coupon["id"])
                game_coupons.append(coupon)
        else:
            # 모든 출처 실패 → 이전 피드 값 보존(마지막 정상 수집분)
            for c in prev_for_game:
                copy = dict(c)
                used_ids.add(str(copy.get("id")))
                game_coupons.append(copy)
            preserved = len(game_coupons)
            errors = [f"{a['source_id']}: {a['error']}" for a in attempts_log if a.get("error")]
            note = "; ".join(errors)[:500] if errors else "no source available"

        total_skipped_past += skipped_past
        coupons_out.extend(game_coupons)

        health_games.append({
            "game_id": game_id,
            "name_ko": g.get("name_ko") or meta.get("name_ko"),
            "status": status,
            "used_source": ({
                "id": used_src["id"], "parser": used_src["parser"], "url": used_src["url"],
                "checked_label": used_parsed.get("checked_label") if used_parsed else None,
            } if used_src else None),
            "active_codes": len(game_coupons) if used_parsed is not None else 0,
            "past_expiry_skipped": skipped_past,
            "preserved_previous": preserved,
            "note": note,
            "attempts": attempts_log,
        })

    coupons_out.sort(key=lambda c: (c["game_id"], c["code"].upper()))

    # 사람이 원문을 확인해 보강한 수동 쿠폰(manual-coupons.json, 선택) — 자동 수집에 이미 있는 코드는 자동 우선
    manual_raw = load_json(Path(args.manual))
    if isinstance(manual_raw, dict):
        manual_raw = manual_raw.get("coupons", [])
    manual_items = manual_raw if isinstance(manual_raw, list) else []
    game_ids = {g["id"] for g in games_out}
    existing_keys = {(c["game_id"], str(c["code"]).upper()) for c in coupons_out}
    used_ids_now = {c["id"] for c in coupons_out}
    manual_added = 0
    for m in manual_items:
        if not isinstance(m, dict):
            continue
        gid = str(m.get("game_id") or "")
        code = str(m.get("code") or "").strip()
        if gid not in game_ids or not code or re.search(r"\s", code) or not (2 <= len(code) <= 40):
            continue
        if (gid, code.upper()) in existing_keys:
            continue
        exp = normalize_iso(m.get("expires_at")) if m.get("expires_at") else None
        exp_dt = parse_dt(exp)
        if exp_dt is not None and exp_dt <= run_dt:
            continue
        cid = str(m.get("id") or f"{gid}-{slugify(code)}")[:64].rstrip("-")
        n = 2
        while cid in used_ids_now:
            suffix = f"-{n}"
            cid = str(m.get("id") or f"{gid}-{slugify(code)}")[:64 - len(suffix)].rstrip("-") + suffix
            n += 1
        used_ids_now.add(cid)
        existing_keys.add((gid, code.upper()))
        coupons_out.append({
            "id": cid,
            "game_id": gid,
            "code": code,
            "reward_ko": str(m.get("reward_ko") or ""),
            "reward_en": str(m.get("reward_en") or ""),
            "expires_at": exp,
            "verified": True,
            "verified_at": normalize_iso(m.get("verified_at")) or iso_utc(run_dt),
            "source_type": "manual",
            "source": str(m.get("source") or "수동 보강"),
            "source_url": str(m.get("source_url") or ""),
            "active": True,
            "expired": False,
            "dday": compute_dday(exp, today_kst),
            "added_at": str(m.get("added_at") or today_kst.isoformat())[:10],
        })
        manual_added += 1
    coupons_out.sort(key=lambda c: (c["game_id"], c["code"].upper()))

    # reward_ko 자동 채우기 — 보존된 이전 피드·수동 보강분까지 reward_en 이 있으면 모두 번역
    # (reward_en 원문은 손대지 않고, 비어 있으면 reward_ko 도 빈 문자열 유지)
    for c in coupons_out:
        if not str(c.get("reward_ko") or "").strip():
            c["reward_ko"] = translate_reward_to_ko(str(c.get("reward_en") or ""), str(c.get("game_id") or ""))

    payload = {
        "schema_version": SCHEMA_VERSION,
        "updated_at": iso_utc(run_dt),
        "check_date": today_kst.isoformat(),
        "source": "TapCoupon live collector (collector/collect_live.py)",
        "games": games_out,
        "coupons": coupons_out,
    }

    errors = validate_feed(payload)
    if errors:
        for e in errors:
            print(f"[invalid] {e}", file=sys.stderr)
        return 1

    new_feed_sig = feed_signature(payload)
    feed_written = False
    if isinstance(prev_feed, dict) and prev_feed.get("schema_version") == SCHEMA_VERSION and feed_signature(prev_feed) == new_feed_sig:
        feed_written = False  # 내용 그대로 → 파일 유지(시각 필드도 그대로) → git diff 없음
    else:
        write_json(out_path, payload)
        feed_written = True

    games_ok = sum(1 for h in health_games if h["status"] == "ok")
    games_fallback = sum(1 for h in health_games if h["status"] == "fallback_ok")
    games_failed = sum(1 for h in health_games if h["status"] == "failed")
    games_with_codes = sum(1 for h in health_games if h["active_codes"] > 0)
    summary = {
        "games_total": len(games_out),
        "games_ok": games_ok,
        "games_fallback_ok": games_fallback,
        "games_failed": games_failed,
        "games_with_active_codes": games_with_codes,
        "active_codes_total": len(coupons_out),
        "past_expiry_skipped": total_skipped_past,
        "sources_attempted": sources_attempted,
        "sources_ok": sources_ok,
        "sources_failed": sources_attempted - sources_ok,
        "preserved_previous_coupons": sum(h["preserved_previous"] for h in health_games),
        "manual_coupons_total": manual_added,
        "duration_sec": round(time.monotonic() - started, 1),
    }
    health = {
        "schema_version": SCHEMA_VERSION,
        "run_at": iso_utc(run_dt),
        "summary": summary,
        "games": health_games,
        "feed_signature": new_feed_sig,
    }
    hsig = health_signature(health)
    health["signature"] = hsig
    health_written = False
    # health.json의 run_at·feed_signature가 실제 피드와 어긋나지 않도록, 피드를 새로 쓴 실행에서는 함께 갱신한다.
    if isinstance(prev_health, dict) and prev_health.get("signature") == hsig and not feed_written:
        health_written = False
    else:
        write_json(health_path, health)
        health_written = True

    # ── 사람이 읽는 요약(워크플로에서 GITHUB_STEP_SUMMARY로도 붙인다) ──
    print(f"## 딱쿠폰 자동 수집 결과 — {today_kst.isoformat()} ({iso_utc(run_dt)})")
    print("")
    print(f"- 핵심 게임 {len(games_out)}개: 기본 출처 성공 {games_ok} · 대체 출처 성공 {games_fallback} · 실패 {games_failed}")
    print(f"- 활성 코드 {len(coupons_out)}개 (자동 {len(coupons_out) - manual_added} · 수동 {manual_added}) · 코드 보유 게임 {games_with_codes}/{len(games_out)} · 만료일 지난 코드 제외 {total_skipped_past}개")
    print(f"- 요청 {sources_attempted}건 중 성공 {sources_ok} · 실패 {sources_attempted - sources_ok} · {summary['duration_sec']}초")
    print(f"- 피드 파일 {'갱신' if feed_written else '변화 없음(유지)'} · health.json {'갱신' if health_written else '변화 없음(유지)'}")
    print("")
    print("| 게임 | 상태 | 출처 | 활성 코드 |")
    print("| --- | --- | --- | ---: |")
    for h in health_games:
        used = h["used_source"]["id"] if h.get("used_source") else "-"
        mark = {"ok": "OK", "fallback_ok": "대체 OK", "failed": "실패"}[h["status"]]
        extra = f" — {h['note'][:90]}" if (h["status"] == "failed" and h.get("note")) else ""
        print(f"| {h['name_ko']} | {mark} | {used}{extra} | {h['active_codes']} |")
    if games_failed:
        print("")
        print("실패 상세:")
        for h in health_games:
            if h["status"] == "failed":
                for a in h["attempts"]:
                    print(f"- {h['game_id']} / {a['source_id']}: HTTP {a.get('http_status')} · {a.get('error')}")
    print("")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
