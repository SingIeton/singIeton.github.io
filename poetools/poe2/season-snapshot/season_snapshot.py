#!/usr/bin/env python3
"""
POE2 커런시 일별 가격(Exalted 기준) 수집 - poe2scout API (없는 항목은 poe.ninja 로 보완)

수집할 리그와 커런시는 이 파일 맨 위의 '사용자 설정' 구간에서 수정합니다.

사용법:
  python season_snapshot.py                              # CURRENCIES_INCLUDE 기준으로 수집
  python season_snapshot.py --list                       # API가 알려주는 리그 이름(시작일) 정보를 출력
  python season_snapshot.py --all-currencies             # 조회 가능한 모든 커런시를 수집(EXCLUDE만 적용)
  python season_snapshot.py --unique-only                # 유니크 장비만 수집(CURRENCIES_INCLUDE 중 [Unique] 항목)
  python season_snapshot.py --use-cache                  # 이미 받은 응답은 재요청하지 않음(중단 후 이어받기)
  python season_snapshot.py --dump-currencies all.txt    # API 전체 커런시를 붙여넣기용 텍스트로 저장
  python season_snapshot.py --leagues "리그 이름,2025-08-29"   # LEAGUES 대신 수집할 리그를 직접 지정
  python season_snapshot.py --leagues "Conquerors of Wraeclast"   # 시작일 생략 시 LEAGUES(없으면 API)의 시작일 사용
  (기존 season-snapshot-prices.js 가 있으면 읽어서, 이번에 수집한 리그만 교체하고 나머지 리그는 유지합니다)
  (새로 쓰기 전에 기존 파일을 raw_data/season-snapshot-prices.js.bak 으로 백업합니다)

저장 위치(기본값: 이 스크립트가 있는 폴더):
  season-snapshot-prices.js                        가격 이력 결과(HTML에서 <script src>로 읽음)
  raw_data/                               API 원본 응답
    ├ 리그__커런시.json                      커런시별 가격 이력
    ├ ninja__리그__커런시.json               poe.ninja 에서 받은 가격 이력
    └ catalog_id.json                       커런시 이름 -> item id 목록

데이터 출처 구분: 결과의 leagues.<리그>.currencies.<커런시>.source 값이 "poe2scout" 또는 "poe.ninja" 입니다.
  poe.ninja 데이터는 하루에 값 하나만 있어 open/high/low/volume 은 null 이고,
  close/average 에 그 값(Exalted 환산)을, volume_divine 에 거래액(Divine 단위)을 기록합니다.
"""

import argparse
import datetime as dt
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent  # 결과 파일의 기본 저장 위치(스크립트와 같은 폴더)

# =============================================================================
# 사용자 설정 - 이 구간만 수정하면 됩니다
#   · 한 줄에 이름 하나. 앞에 '#'을 붙이면 그 줄(또는 '#' 뒤)은 무시됩니다.
#   · 빈 줄은 무시됩니다. [카테고리] 제목 줄은 그 아래 항목들의 카테고리 이름(드롭다운 그룹 제목)으로 그대로 기록됩니다.
#   · 대소문자는 구분하지 않습니다.
#   · 한글 이름은 영어 이름 뒤에 공백을 두고 같은 줄에 적습니다. 예) Divine Orb    디바인 오브 (CURRENCIES_INCLUDE, LEAGUES 모두)
#     처음 나오는 한글부터가 한글 이름이고, 그 앞의 영어 이름은 API 이름과 같아야 합니다(검색·수집에 쓰임). 한글을 생략하면 HTML 에 영어로 표시됩니다.
#     한글 이름은 결과 season-snapshot-prices.js 의 names_ko 에 기록되고, HTML 은 거기서 읽어 표시합니다.
# =============================================================================

# ---- 가격 기준 통화 ----------------------------------------------------------
# 출력 JSON의 quote_currency 에 기록되는 값. API 가격이 이 통화 기준이라는 전제를 적어두는 용도이며,
# 스크립트가 환산하거나 API에 요청하는 값은 아닙니다.
QUOTE_CURRENCY = "Exalted Orb"

# ---- 수집할 리그 + 시즌 시작일 ----------------------------------------------
# 한 줄에 리그 하나. 아래 두 형식 모두 읽습니다(패치 번호는 선택, 구분은 쉼표·탭·공백 모두 가능).
#   패치번호  리그 전체 이름  시작일(YYYY-MM-DD, UTC)     예) 0.2.0  Dawn of the Hunt  2025-04-04
#   리그 전체 이름, 시작일                                  예) Dawn of the Hunt, 2025-04-04
#   · 위에서부터 차례로 수집합니다. 최근 리그부터 받으려면 최신 리그를 위에 적으세요.
#   · 시작일 이전 데이터는 버립니다.
#   · 시작일 당일 데이터가 없으면 하루씩 뒤로 넘겨, 데이터가 있는 가장 가까운 다음 날부터 수집합니다.
#   · 리그 이름은 API 이름과 같아야 합니다. `--list` 로 확인하세요(API가 시작일을 주면 함께 표시).
#   · 하드코어 리그는 수집하지 않습니다.
LEAGUES = """
# 형식 예시 ('#'을 지우면 적용, 여러 개면 줄을 추가)

1.0.0   Conquerors of Wraeclast, 2026-12-11
0.5.5   Forbidden Rites, 2026-09-04
0.5.0   Runes of Aldur, 2026-05-29
0.4.0   Fate of the Vaal, 2025-12-12
0.3.0   Rise of the Abyssal, 2025-08-29
0.2.0   Dawn of the Hunt, 2025-04-04
0.1.0   Early Access, 2024-12-06

"""

# ---- 수집할 커런시 ----------------------------------------------------------
# 기본 수집 대상 = CURRENCIES_INCLUDE 에서 CURRENCIES_EXCLUDE 를 뺀 것.
# (`--all-currencies` 옵션을 주면 INCLUDE 를 무시하고 조회 가능한 모든 커런시에서 EXCLUDE 만 뺍니다.)
# 빼고 싶은 줄을 INCLUDE 에서 잘라내 EXCLUDE 에 붙여넣으면 됩니다(나중에 되돌리기 쉬움).
# API의 전체 커런시 이름은 `--dump-currencies 파일.txt` 로 같은 형식으로 뽑아낼 수 있습니다.
CURRENCIES_INCLUDE = """

[화폐 Currency]
Mirror of Kalandra            칼란드라의 거울
Hinekora's Lock               히네코라의 머리카락
Divine Orb                    디바인 오브
Perfect Exalted Orb           완벽한 엑잘티드 오브
# Greater Exalted Orb         상위 엑잘티드 오브
Perfect Chaos Orb             완벽한 카오스 오브
Greater Chaos Orb             상위 카오스 오브
Chaos Orb                     카오스 오브
Fracturing Orb                분열의 오브
Orb of Annulment              소멸의 오브
Perfect Jeweller's Orb        완벽한 주얼러의 오브


[심연 Abyss]
Preserved Collarbone          보존된 빗장뼈
# Preserved Cranium           보존된 두개골
Ancient Jawbone               고대 턱뼈
Ancient Rib                   고대 갈비뼈
Ancient Collarbone            고대 빗장뼈
Altered Collarbone            뒤바뀐 빗장뼈
Omen of Light                 빛의 징조


[의식 Ritual]
Omen of Whittling             절사의 징조
Omen of Sinistral Annulment   좌측 소멸의 징조
Omen of Sinistral Erasure     좌측 말소의 징조
Omen of Dextral Annulment     우측 소멸의 징조
Omen of Dextral Erasure       우측 말소의 징조


[젬 Gem]
Uncut Skill Gem (Level 20)    미가공 스킬 젬 (20)
Uncut Spirit Gem (Level 20)   미가공 정신력 젬 (20)
Uhtred's Exodus               우트레드의 탈출
Uhtred's Omen                 우트레드의 징조
Uhtred's Augury               우트레드의 점술
Uul-Netol's Embrace           울네톨의 포옹
Tul's Stillness               툴의 고요함
Atalui's Bloodletting         아탈루이의 사혈
Rigwald's Ferocity            리그왈드의 흉포함
Vorana's Siege                보라나의 공성
Garukhan's Resolve            가루칸의 투지
Dialla's Desire               디알라의 갈망
Rakiata's Flow                라키아타의 흐름
Her Declaration               그녀의 선언
Atziri's communion            앗지리의 성찬식
Seraph's Heart                고위 천사의 심장
Silas' Hunger                 실라스의 굶주림



[에센스 Essences]
# Essence of the Breach       균열 에센스


[균열 Breach]
Refined Sibilant Catalyst     제련된 쇳소리 기폭제
Refined Reaver Catalyst       제련된 강탈자 기폭제


[사원 Temple]
Vaal Blacksmith's Infuser     바알 대장장이의 주입기
Vaal Arcanist's Infuser       바알 신비학자의 주입기
Vaal Armourer's Infuser       바알 방어구 장인의 주입기
Vaal Catalysing Infuser       바알 촉진시키는 주입기
Architect's Orb               건축가의 오브
Vaal Cultivation Orb          바알 함양 오브
Crystallised Corruption       결정화된 타락
Jiquani's Thesis              지콰니의 명제
Quipolatl's Thesis            퀴폴라틀의 명제
Guatelitzi's Thesis           과텔리치의 명제


[탐험 Expedition]
Aldur's Legacy                알두르의 유산
Serle's Triumph               세를의 승릴
Cadigan's Epiphany            캐디건의 통찰
Astrid's Creativity           아스트리드의 창의성
Uhtred's Sidereus             우트레드의 성좌
Kolr's Hunt                   콜르의 사냥
Vorana's Carnage              보라나의 학살
Thrud's Might                 스루드의 완력
Katla's Gloom                 카틀라의 순흑
Medved's Tending              메드베드의 보살핌
Perfect Flux                  완벽한 유동체
Blazing Flux                  맹렬한 유동체
Chilling Flux                 오싹한 유동체
Crackling Flux                치직대는 유동체
Void Flux                     공허 유동체


[1.0]
Bloodvial of Komaki
Bloodvial of Eldra
Bloodvial of Rithva


[키 Key]
# Ancient Crisis Fragment     고대 위기 조각
# Weathered Crisis Fragment   풍화된 위기 조각
# Faded Crisis Fragment       빛바랜 위기 조각
# Origin Cradle
# Origin Spark
# Breachlord Sac              균열 군주 낭
Raven-Touched Shard           큰까마귀의 손길에 닿은 파편
Mark of Silas

[고유 Unique]
# The Last Flame              마지막 불길
# Temporalis                  템포랄리스
# Voices                      목소리
# Mageblood                   마법사의 피
# Headhunter                  헤드헌터


[피 약병 Bloodvial]
Bloodvial of Komaki           코마키의 피 약병
Bloodvial of Eldra            엘드라의 피 약병
Bloodvial of Rithva           리트바의 피 약병
Bloodvial of Sevira           세비라의 피 약병


[제련의 징표 Forgemark]
# Crimson Iron
Sanguine Iron
Sovereign Iron
# Scarlet Hide
Incurable Hide
Undying Hide
# Vermilion Gold
Auric Gold
Eternal Gold
Raw Bloodstone

"""

CURRENCIES_EXCLUDE = """
# 수집하지 않을 커런시를 여기에 붙여넣으세요
"""

# ---- 카테고리 표시 이름 -------------------------------------------------------
# API가 주는 카테고리 id(예: currency, abyss, lineagesupportgems)를 season-snapshot-prices.js 에 기록하기 전에 바꿉니다.
#   · 왼쪽 키워드가 카테고리 id에 들어 있으면(대소문자·기호 무시) 오른쪽 이름으로 바꿉니다. 위에서부터 먼저 맞는 것을 씁니다.
#   · CURRENCIES_INCLUDE 의 [카테고리] 제목이 있는 항목은 이 규칙 대신 그 제목을 씁니다(--all-currencies 일 때만 이 규칙 적용).
#   · 같은 이름으로 바꾸면 한 카테고리로 합쳐집니다(incursion, vaal -> Temple).
#   · 아래 키워드에 걸리지 않는 카테고리는 첫 글자만 대문자로 바꿔 기록합니다(currency -> Currency, abyss -> Abyss).
#   · 한글 이름은 season-snapshot.html 의 NAME_KO.categories 에서 이 영어 이름을 키로 지정합니다.
CATEGORY_RENAME = {
    "incursion": "Temple",
    "vaal": "Temple",
    "lineage": "Gem",
}

# =============================================================================
# 여기부터는 수정할 필요 없는 코드
# =============================================================================
BASE = "https://api.poe2scout.com"
UA = "poe2-currency-snapshot/0.4 (personal test script)"
MIN_INTERVAL = 7.0  # 초. 분당 ~10회 제한 보고가 있어 여유를 둠
HC_RE = re.compile(r"\b(hardcore|hc)\b", re.I)  # 하드코어: 목록/수집에서 완전히 제거

_last_request = 0.0

# poe.ninja (poe2scout 에 데이터가 없는 항목만 조회). overview 는 공식 문서에 있는 API 이고,
# 일별 이력을 주는 details 는 문서에 없는 API 라 예고 없이 바뀔 수 있습니다.
NINJA_BASE = "https://poe.ninja/poe2/api/economy"
NINJA_INTERVAL = 2.0  # 초
NINJA_TYPES = [  # 신규 아이템이 있을 가능성이 높은 분류부터 조회
    "Forgemarks", "LineageSupportGems", "Fragments", "Currency", "Ritual", "Abyss", "Expedition",
    "UncutGems", "Breach", "Essences", "Runes", "SoulCores", "Idols", "Delirium", "Verisium",
]


def log(msg=""):
    print(msg, flush=True)


def warn(msg):
    print(msg, file=sys.stderr, flush=True)


KO_RE = re.compile(r"[가-힣]")


def split_ko(line):
    """'영어 이름   한글 이름' 한 줄 -> (영어 이름, 한글 이름). 처음 나오는 한글부터가 한글 이름이며, 없으면 한글 이름은 ''.
    '#' 뒤는 주석이고, [카테고리] 제목 줄은 한글이 있어도 나누지 않습니다."""
    line = line.split("#", 1)[0].strip()
    m = None if line.startswith("[") else KO_RE.search(line)
    return (line[:m.start()].strip(), line[m.start():].strip()) if m else (line, "")


def parse_ko(text):
    """설정 블록 -> {소문자 영어 이름: 한글 이름}. 한글 이름이 적힌 줄만 담고, 같은 이름이 여러 번이면 먼저 나온 것을 씁니다."""
    out = {}
    for line in text.splitlines():
        en, ko = split_ko(line)
        if en and ko and not (en.startswith("[") and en.endswith("]")):
            out.setdefault(en.lower(), ko)
    return out


def parse_block(text):
    """설정 블록 -> 이름 목록. '#' 주석, 빈 줄, [카테고리] 줄은 무시하고 중복(대소문자 무시)은 제거. 한글 이름은 떼어 냄."""
    names, seen = [], set()
    for line in text.splitlines():
        line = split_ko(line)[0]
        if not line or (line.startswith("[") and line.endswith("]")):
            continue
        if line.lower() not in seen:
            seen.add(line.lower())
            names.append(line)
    return names


LEAGUE_LINE_RE = re.compile(r"^(?:(\d+(?:\.\d+)+)[\s,]+)?(.+?)[\s,]+(\d{4}-\d{2}-\d{2})$")


def parse_leagues(items):
    """['[패치번호] 리그 이름 YYYY-MM-DD', ...] -> [(리그 이름, 'YYYY-MM-DD', 패치번호 또는 None), ...]
    구분자는 쉼표/탭/공백 어느 것이든 되고, 패치번호(0.2.0 등)는 있어도 없어도 된다."""
    out = []
    for item in items:
        m = LEAGUE_LINE_RE.match(item.strip())
        try:
            if not m or re.fullmatch(r"\d+(\.\d+)+", m.group(2)):  # 패치 번호만 있고 리그 이름이 없는 줄
                raise ValueError
            patch, name, date = m.groups()
            dt.datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            sys.exit(f"리그 형식 오류: '{item}'\n'[패치번호] 리그 이름 YYYY-MM-DD' 형식으로 적어 주세요. "
                     f"예) 0.2.0  Dawn of the Hunt  2025-04-04")
        out.append((name.strip(), date, patch))
    return out


def complete_league_args(items, api_leagues):
    """--leagues 로 이름만 준 항목에 시작일(과 패치번호)을 채운다.
    스크립트 상단 LEAGUES 에 같은 이름이 있으면 그 줄을, 없으면 API가 알려주는 시작일을 쓴다."""
    known = {}
    for line in parse_block(LEAGUES):
        m = LEAGUE_LINE_RE.match(line)
        if m:
            known.setdefault(m.group(2).strip().lower(), line)
    api_start = {l["name"].lower(): norm_date(l.get("start")) for l in api_leagues}
    out = []
    for item in items:
        item, key = item.strip(), item.strip().lower()
        if LEAGUE_LINE_RE.match(item):
            out.append(item)
        elif key in known:
            out.append(known[key])
        elif api_start.get(key):
            out.append(f"{item}, {api_start[key]}")
        else:
            out.append(item)  # 시작일을 찾지 못하면 parse_leagues 가 형식 오류로 안내
    return out


def parse_league_ko(text):
    """LEAGUES 블록 -> {소문자 리그 이름: 한글 이름}. 줄 끝(시작일 뒤)에 한글 이름이 있는 리그만 담습니다."""
    out = {}
    for line in text.splitlines():
        en, ko = split_ko(line)
        m = LEAGUE_LINE_RE.match(en) if en and ko else None
        if m:
            out.setdefault(m.group(2).strip().lower(), ko)
    return out


def excluded_keys():
    return {n.lower() for n in parse_block(CURRENCIES_EXCLUDE)}


def parse_groups(text):
    """설정 블록 -> {소문자 이름: [카테고리] 제목}. 제목 줄 아래의 이름들이 그 제목에 속합니다(제목 앞 항목은 제외)."""
    groups, cur = {}, None
    for line in text.splitlines():
        line = split_ko(line)[0]
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1].strip() or None
        elif cur:
            groups.setdefault(line.lower(), cur)
    return groups


def selected_currency_names():
    exclude = excluded_keys()
    return [n for n in parse_block(CURRENCIES_INCLUDE) if n.lower() not in exclude]


def get_json(path, params=None, retries=4, label=None, base=BASE, interval=MIN_INTERVAL):
    """요청 간격은 조용히 유지하고, 재시도가 필요한 경우에만 한 줄 안내를 출력한다."""
    global _last_request
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    tag = label or path
    for attempt in range(retries):
        wait = interval - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                backoff = 15 * (attempt + 1)
                log(f"  {tag}: 서버 응답 HTTP {e.code}, {backoff}초 후 재시도 ({attempt + 1}/{retries})")
                time.sleep(backoff)
                continue
            raise RuntimeError(f"HTTP {e.code}: {url}") from e
        except urllib.error.URLError as e:
            log(f"  {tag}: 네트워크 오류({e.reason}), 5초 후 재시도 ({attempt + 1}/{retries})")
            time.sleep(5)
        except OSError as e:  # 응답을 읽는 중 시간 초과(TimeoutError)·연결 끊김 등은 URLError 로 감싸지지 않아 따로 받음
            log(f"  {tag}: 네트워크 오류({type(e).__name__}: {e}), 5초 후 재시도 ({attempt + 1}/{retries})")
            time.sleep(5)
    raise RuntimeError(f"요청 실패: {url}")


def pick(d, *names, default=None):
    """대소문자 무시하고 첫 번째로 존재하는 키의 값을 반환."""
    if not isinstance(d, dict):
        return default
    low = {str(k).lower(): v for k, v in d.items()}
    for n in names:
        v = low.get(n.lower())
        if v is not None:
            return v
    return default


def as_list(data, *keys):
    if isinstance(data, list):
        return data
    v = pick(data, *keys)
    if isinstance(v, list):
        return v
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return v
    return []


def norm_date(v):
    if isinstance(v, (int, float)):
        if v > 1e11:
            v /= 1000
        return dt.datetime.fromtimestamp(v, dt.timezone.utc).strftime("%Y-%m-%d")
    if isinstance(v, str):
        return v[:10]
    return None


def q(s):
    return urllib.parse.quote(s, safe="")


def safe_name(s):
    return re.sub(r"[^\w\-]+", "_", s).strip("_")


def is_hardcore(name):
    return bool(HC_RE.search(name))


# ---------------------------------------------------------------- 리그 / 카탈로그
def fetch_leagues():
    out = []
    for l in as_list(get_json("/poe2/Leagues", label="리그 목록"), "leagues", "items"):
        if isinstance(l, str):
            out.append({"name": l, "current": False})
            continue
        out.append({
            "name": pick(l, "Value", "Name", "LeagueName", "Text"),
            "short": pick(l, "ShortName"),
            "current": bool(pick(l, "IsCurrent", "Current", default=False)),
            "start": pick(l, "StartDate", "StartAt", "Start", "CreatedAt"),
        })
    return [l for l in out if l["name"]]


_catalog_cache = {}
_catalog_path = None    # main()에서 지정: <출력 폴더>/raw_data/catalog_id.json
_catalog_league = None  # catalog_id.json 에 저장되는 기준 리그(나머지 리그는 메모리에만 보관)
_use_cache = False


_cat_cache = {}         # (리그, 카테고리, 종류) -> [{"name", "id", "alias"(유니크만)}]
_categories_cache = {}  # 리그 -> Items/Categories 응답


def _catalog_file(league, suffix):
    return _catalog_path.parent / "catalog" / f"{safe_name(league)}__{suffix}.json" if _catalog_path else None


def get_categories(league):
    """리그의 카테고리 목록(CurrencyCategories / UniqueCategories). --use-cache 이면 저장된 파일을 재사용."""
    if league in _categories_cache:
        return _categories_cache[league]
    path = _catalog_file(league, "categories")
    if path and _use_cache and path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        data = get_json(f"/poe2/Leagues/{q(league)}/Items/Categories", label="카테고리 목록")
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    _categories_cache[league] = data
    return data


def category_items(league, cat, kind="currency"):
    """리그의 카테고리 하나에 속한 아이템 목록. kind 는 'currency' 또는 'unique'.
    같은 실행 안에서는 재사용하고, --use-cache 이면 raw_data/catalog/ 의 파일도 재사용한다.
    유니크는 Text(전체 이름)가 name, Name(짧은 이름)이 alias 로 들어간다."""
    key = (league, cat, kind)
    if key in _cat_cache:
        return _cat_cache[key]
    path = _catalog_file(league, safe_name(cat) if kind == "currency" else f"unique__{safe_name(cat)}")
    if path and _use_cache and path.exists():
        _cat_cache[key] = json.loads(path.read_text(encoding="utf-8"))
        return _cat_cache[key]
    log(f"  [{league}] {'유니크 ' if kind == 'unique' else ''}카테고리 '{cat}' 조회 중...")
    endpoint = "Uniques" if kind == "unique" else "Currencies"
    items, page = [], 1
    while True:
        data = get_json(
            f"/poe2/Leagues/{q(league)}/{endpoint}/ByCategory",
            {"category": cat, "page": page, "perPage": 100},
            label=f"카테고리 '{cat}'",
        )
        for item in as_list(data, "Items"):
            name = pick(item, "Text", "Name", "ItemName")
            item_id = pick(item, "ItemId", "Id", "ApiId")
            if name and item_id is not None:
                entry = {"name": str(name), "id": item_id}
                alias = pick(item, "Name") if kind == "unique" else None
                if alias and str(alias) != str(name):
                    entry["alias"] = str(alias)
                items.append(entry)
        pages = pick(data, "Pages", default=1) or 1
        if page >= pages:
            break
        page += 1
    _cat_cache[key] = items
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return items


def _category_keys(cats):
    keys = [c if isinstance(c, str) else pick(c, "ApiId", "Id", "Name", "Text") for c in cats]
    return [k for k in keys if k]


def fetch_catalog(league):
    """기준 리그의 모든 커런시 -> {소문자 이름: {name, id, category, api_category, kind}}.
    catalog_id.json 에 저장되며, --use-cache 이면 그 파일을 재사용한다."""
    if league in _catalog_cache:
        return _catalog_cache[league]
    cpath = _catalog_path if league == _catalog_league else None
    if cpath and _use_cache and cpath.exists():
        catalog = json.loads(cpath.read_text(encoding="utf-8"))
        _catalog_cache[league] = catalog
        return catalog
    catalog = {}
    for cat in _category_keys(pick(get_categories(league), "CurrencyCategories", default=[])):
        for it in category_items(league, cat):
            catalog.setdefault(it["name"].lower(), {"name": it["name"], "id": it["id"], "category": cat,
                                                    "api_category": cat, "kind": "currency"})
    _catalog_cache[league] = catalog
    if cpath:
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
    return catalog


_unique_catalog = {}


def fetch_unique_catalog(league):
    """리그의 유니크 장비 -> {소문자 이름: {name, id, category, api_category, kind}}.
    전체 이름(Text)과 짧은 이름(Name) 어느 쪽으로 적어도 찾을 수 있다. 카탈로그에 없는 이름이 있을 때만 조회한다."""
    if league in _unique_catalog:
        return _unique_catalog[league]
    found = []
    for cat in _category_keys(pick(get_categories(league), "UniqueCategories", default=[])):
        try:
            found += [(cat, it) for it in category_items(league, cat, "unique")]
        except RuntimeError as e:
            warn(f"  경고: 유니크 카테고리 '{cat}' 조회 실패: {e}")
    catalog = {}
    for cat, it in found:  # 전체 이름(Text)이 우선
        catalog.setdefault(it["name"].lower(), {"name": it["name"], "id": it["id"], "category": "unique",
                                                "api_category": cat, "kind": "unique"})
    for cat, it in found:  # 짧은 이름(Name)은 별칭
        if it.get("alias"):
            catalog.setdefault(it["alias"].lower(), {"name": it["alias"], "id": it["id"], "category": "unique",
                                                     "api_category": cat, "kind": "unique"})
    _unique_catalog[league] = catalog
    return catalog


# ---------------------------------------------------------------- 커런시 목록
def display_category(cat):
    """API 카테고리 id -> 표시용 영어 이름. CATEGORY_RENAME 에 걸리면 그 이름, 아니면 첫 글자만 대문자."""
    s = str(cat)
    key = re.sub(r"[^a-z0-9]", "", s.lower())
    for kw, label in CATEGORY_RENAME.items():
        if re.sub(r"[^a-z0-9]", "", kw.lower()) in key:
            return label
    return " ".join(w[:1].upper() + w[1:] for w in re.split(r"[_\-\s]+", s) if w)


def resolve_currencies(names, catalog, groups=None):
    ucat = fetch_unique_catalog(_catalog_league) if any(n.lower() not in catalog for n in names) else {}
    resolved = []
    for name in names:
        hit = catalog.get(name.lower()) or ucat.get(name.lower())
        if hit is None:
            log(f"  '{name}': poe2scout 카탈로그에 없어 poe.ninja 에서 찾습니다.")
            resolved.append({"name": name, "id": None, "category": (groups or {}).get(name.lower()),
                             "api_category": None, "kind": "ninja"})
            continue
        resolved.append({"name": hit["name"], "id": hit["id"], "category": (groups or {}).get(name.lower()) or display_category(hit["category"]),
                         "api_category": hit.get("api_category", hit["category"]), "kind": hit.get("kind", "currency")})
    return resolved


def dump_currencies(path, catalog):
    """API 전체 커런시를 설정 블록과 같은 형식([카테고리] + 이름들)의 텍스트로 저장."""
    groups = {}
    for c in catalog.values():
        groups.setdefault(str(c["category"]), []).append(c["name"])
    lines = []
    for cat in sorted(groups):
        lines.append(f"[{cat}]")
        lines.extend(sorted(groups[cat]))
        lines.append("")
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    log(f"전체 {len(catalog)}개 커런시를 {path} 에 저장했습니다. "
        f"필요한 줄만 스크립트 상단 CURRENCIES_INCLUDE 에 붙여넣으세요.")


# ---------------------------------------------------------------- 이력
def fetch_history(league, currency, item_id, days, raw_dir, use_cache):
    raw_path = raw_dir / f"{safe_name(league)}__{safe_name(currency)}.json"
    if use_cache and raw_path.exists():
        data = json.loads(raw_path.read_text(encoding="utf-8"))
    else:
        data = get_json(f"/poe2/Leagues/{q(league)}/Items/{item_id}/DailyStatsHistory", {"dayCount": days},
                        label=f"{league} / {currency}")
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    rows, skipped = [], 0
    for r in as_list(data, "DailyStats", "History", "Items", "Data"):
        row = {
            "date": norm_date(pick(r, "Time", "Date", "Day", "Timestamp")),
            "open": pick(r, "Open", "OpenPrice"),
            "high": pick(r, "High", "HighPrice"),
            "low": pick(r, "Low", "LowPrice"),
            "close": pick(r, "Close", "ClosePrice", "Price"),
            "average": pick(r, "Average"),
            "volume": pick(r, "Volume"),
        }
        if row["date"] is None or all(row[k] is None for k in ("open", "high", "low", "close")):
            skipped += 1
            continue
        if row["date"] == today:
            row["partial"] = True  # 아직 진행 중인 날(UTC 기준)
        rows.append(row)
    if skipped:
        warn(f"  경고: {league} / {currency} - 형식을 인식하지 못한 행 {skipped}개 무시")
    rows.sort(key=lambda r: r["date"])
    return rows


def load_existing(out):
    """기존 season-snapshot-prices.js 를 읽어 dict 로 반환. 없거나 읽을 수 없으면 None."""
    path = out / "season-snapshot-prices.js"
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
        prefix = "window.CURRENCY_DATA ="
        if not text.startswith(prefix):
            raise ValueError("형식 불일치")
        data = json.loads(text[len(prefix):].strip().rstrip(";"))
        if not isinstance(data.get("leagues"), dict):
            raise ValueError("leagues 없음")
        return data
    except (OSError, ValueError) as e:
        warn(f"경고: 기존 {path.name} 을(를) 읽지 못해 새로 만듭니다 ({e})")
        return None


def backup_existing(out, raw_dir):
    """기존 season-snapshot-prices.js 를 새로 쓰기 전에 raw_data/season-snapshot-prices.js.bak 으로 복사(매번 덮어씀)."""
    src = out / "season-snapshot-prices.js"
    if not src.exists():
        return
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, raw_dir / "season-snapshot-prices.js.bak")
    except OSError as e:
        warn(f"경고: 기존 결과 백업 실패 ({e})")


def write_output(result, out):
    out.mkdir(parents=True, exist_ok=True)
    used_ninja = any(c.get("source") == "poe.ninja" for data in result["leagues"].values()
                     for c in data.get("currencies", {}).values())
    result["source"] = "api.poe2scout.com" + (", poe.ninja" if used_ninja else "")
    text = json.dumps(result, ensure_ascii=False, indent=1)
    # file:// 로 열린 HTML은 fetch()로 JSON을 못 읽으므로 <script src>로 읽는 JS 파일 하나로 저장
    (out / "season-snapshot-prices.js").write_text(f"window.CURRENCY_DATA = {text};\n", encoding="utf-8")


# ---------------------------------------------------------------- poe.ninja (보완)
def _norm_name(s):
    return str(s).replace("\u2019", "'").strip().lower()


class NinjaSource:
    """poe2scout 에 없는 항목의 일별 가격을 poe.ninja 에서 받아 Exalted 기준으로 환산한다."""

    def __init__(self, raw_dir, use_cache):
        self.raw_dir, self.use_cache = raw_dir, use_cache
        self.overviews, self.divine, self.dead, self._leagues = {}, {}, set(), None

    def _get(self, path, params=None, label=None):
        return get_json(path, params, label=label, base=NINJA_BASE, interval=NINJA_INTERVAL)

    def _league_id(self, league):
        if self._leagues is None:
            try:
                self._leagues = {str(l["name"]).lower(): l["id"] for l in self._get("/leagues", label="ninja 리그 목록")}
            except (RuntimeError, ValueError, KeyError, TypeError) as e:
                warn(f"  경고: poe.ninja 리그 목록 조회 실패: {e}")
                self._leagues = {}
        return self._leagues.get(league.lower(), league)

    def _overview(self, league, kind):
        key = (league, kind)
        if key not in self.overviews:
            found = {}
            try:
                data = self._get("/exchange/current/overview", {"league": self._league_id(league), "type": kind},
                                 label=f"ninja {league} / {kind}")
                lines = {l["id"]: l for l in data.get("lines", [])}
                primary = (data.get("core") or {}).get("primary")
                for it in data.get("items", []):
                    if it.get("id") in lines and it.get("detailsId"):
                        found[_norm_name(it["name"])] = {
                            "type": kind, "id": it["detailsId"],
                            "divine": lines[it["id"]].get("primaryValue") if primary == "divine" else None}
            except (RuntimeError, ValueError, KeyError, TypeError, AttributeError) as e:
                warn(f"  경고: poe.ninja {league} / {kind} 조회 실패: {e}")
                if "HTTP 404" in str(e):  # ninja 에 없는 리그
                    self.dead.add(league)
            self.overviews[key] = found
        return self.overviews[key]

    def find(self, league, name):
        for kind in NINJA_TYPES:
            if league in self.dead:
                break
            hit = self._overview(league, kind).get(_norm_name(name))
            if hit:
                return hit
        return None

    def _details(self, league, kind, item_id, name):
        """{상대 통화 id: {날짜: (1개당 상대 통화 수량, 거래액 Divine)}}"""
        path = self.raw_dir / f"ninja__{safe_name(league)}__{safe_name(name)}.json"
        if self.use_cache and path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            data = self._get("/exchange/current/details",
                             {"league": self._league_id(league), "type": kind, "id": item_id},
                             label=f"ninja {league} / {name}")
            self.raw_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        out = {}
        for pair in data.get("pairs") or []:
            days = out.setdefault(pair.get("id"), {})
            for h in pair.get("history") or []:
                date = norm_date(h.get("timestamp"))
                rate, vol = h.get("rate") or 0, h.get("volumePrimaryValue") or 0
                if date and rate > 0 and vol > 0:  # 거래 없는 날의 자리표시 값은 버림
                    days[date] = (rate, vol)
        return out

    def rows(self, league, name):
        """(item id, 일별 행 목록). 찾지 못하면 (None, [])."""
        hit = self.find(league, name)
        if not hit:
            return None, []
        if league not in self.divine:
            self.divine[league] = self._details(league, "Currency", "divine-orb", "Divine Orb")
        ex_per_div = self.divine[league].get("exalted", {})
        chaos_per_div = self.divine[league].get("chaos", {})
        pairs = self._details(league, hit["type"], hit["id"], name)
        today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        rows = []
        for date in sorted({d for days in pairs.values() for d in days}):
            # 그날 거래액이 가장 큰 상대 통화의 값을 쓰고, 환산할 수 없으면 다음 것을 시도
            quotes = sorted(((days[date][1], cur, days[date][0]) for cur, days in pairs.items() if date in days),
                            key=lambda x: x[0], reverse=True)
            exd = ex_per_div.get(date, (None,))[0]
            chd = chaos_per_div.get(date, (None,))[0]
            for vol, cur, rate in quotes:
                if cur == "exalted":
                    value = rate
                elif cur == "divine" and exd:
                    value = rate * exd
                elif cur == "chaos" and exd and chd:
                    value = rate / chd * exd
                else:
                    continue
                row = {"date": date, "open": None, "high": None, "low": None, "close": value,
                       "average": value, "volume": None, "volume_divine": vol}
                if date == today:
                    row["partial"] = True
                rows.append(row)
                break
        # 현재가(overview)와 크게 어긋나면 응답 형식이 바뀌었을 수 있으므로 알림
        if rows and hit["divine"]:
            exd = ex_per_div.get(rows[-1]["date"], (None,))[0]
            if exd and not 1 / 3 <= rows[-1]["close"] / exd / hit["divine"] <= 3:
                warn(f"  경고: {league} / {name} - poe.ninja 이력과 현재가 차이가 큽니다. 값을 확인하세요.")
        return hit["id"], rows


class HistoryLoader:
    """(리그, 커런시)별 이력 캐시. itemId는 대개 리그 간 동일하므로 먼저 재사용하고, 비면 해당 리그의 같은 카테고리만 재조회."""

    def __init__(self, days, raw_dir, use_cache, starts):
        self.days, self.raw_dir, self.use_cache, self.starts = days, raw_dir, use_cache, starts
        self.cache, self.ids = {}, {}
        self.sources, self.categories = {}, {}
        self.ninja = NinjaSource(raw_dir, use_cache)

    def _load(self, league, cur, item_id):
        """이력을 받아 시작일 이후 행만 남긴다. 시작일 당일이 비어 있으면 자연히 다음 날 중
        데이터가 있는 가장 이른 날부터 시작한다."""
        rows = fetch_history(league, cur["name"], item_id, self.days, self.raw_dir, self.use_cache)
        return [r for r in rows if r["date"] >= self.starts[league]]

    def get(self, league, cur):
        key = (league, cur["name"])
        if key in self.cache:
            return self.cache[key]
        rows, used, source = [], cur["id"], "poe2scout"
        if cur["id"] is not None:
            try:
                rows = self._load(league, cur, cur["id"])
                if not rows:
                    alt = next((it for it in category_items(league, cur["api_category"], cur["kind"])
                                if cur["name"].lower() in (it["name"].lower(), it.get("alias", "").lower())), None)
                    if alt and alt["id"] != cur["id"]:
                        used = alt["id"]
                        rows = self._load(league, cur, used)
            except RuntimeError as e:
                warn(f"  poe2scout 실패({league}/{cur['name']}): {e}")
        if not rows and cur["kind"] != "unique":  # 유니크는 poe.ninja 보완 대상이 아님
            try:
                ninja_id, found = self.ninja.rows(league, cur["name"])
                found = [r for r in found if r["date"] >= self.starts[league]]
                if found:
                    rows, used, source = found, ninja_id, "poe.ninja"
                    self.categories[key] = display_category(self.ninja.find(league, cur["name"])["type"])
            except (RuntimeError, ValueError, KeyError, TypeError, AttributeError) as e:
                warn(f"  poe.ninja 실패({league}/{cur['name']}): {e}")
        self.cache[key] = rows
        self.ids[key] = used
        self.sources[key] = source
        return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="리그 목록만 출력")
    ap.add_argument("--all-currencies", action="store_true",
                    help="CURRENCIES_INCLUDE 대신 조회 가능한 모든 커런시를 수집(CURRENCIES_EXCLUDE는 적용)")
    ap.add_argument("--unique-only", action="store_true",
                    help="유니크 장비만 수집(CURRENCIES_INCLUDE 에서 '#'을 푼 유니크 이름만 대상)")
    ap.add_argument("--dump-currencies", metavar="PATH", help="전체 커런시 목록을 붙여넣기용 텍스트로 저장하고 종료")
    ap.add_argument("--leagues", nargs="+", metavar="이름,시작일",
                    help="수집할 리그를 '[패치번호,]리그 이름,YYYY-MM-DD' 형식으로 직접 지정(스크립트 상단 LEAGUES보다 우선)")
    ap.add_argument("--days", type=int, default=300, help="이력 조회 일수 최소값(시작일이 더 오래되면 자동 확장)")
    ap.add_argument("--out", default=str(SCRIPT_DIR),
                    help="결과 저장 폴더(기본: 스크립트가 있는 폴더). 원본 응답은 그 안의 raw_data/ 에 저장")
    ap.add_argument("--use-cache", action="store_true", help="raw_data/에 이미 받은 응답은 재요청하지 않음")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    names = selected_currency_names()
    if not names and not (args.list or args.dump_currencies or args.all_currencies):
        sys.exit("수집할 커런시가 없습니다. 스크립트 상단 CURRENCIES_INCLUDE 를 확인하세요.")
    requested = args.leagues or parse_block(LEAGUES)
    if not requested and not (args.list or args.dump_currencies):
        sys.exit("수집할 리그가 없습니다. 스크립트 상단 LEAGUES 에 '[패치번호] 리그 이름 YYYY-MM-DD' 를 적어 주세요.")

    log("리그 목록 조회 중...")
    leagues = [l for l in fetch_leagues() if not is_hardcore(l["name"])]  # 소프트코어만 사용
    if args.list:
        print("API가 반환한 리그 목록 (하드코어 제외, 반환 순서 그대로):")
        for i, l in enumerate(leagues):
            extra = []
            if l["current"]:
                extra.append("CURRENT")
            start = norm_date(l.get("start"))
            if start:
                extra.append(f"시작일 {start}")
            print(f"  [{i}] {l['name']}  {' '.join(extra)}")
        return

    out = Path(args.out)
    raw_dir = out / "raw_data"

    starts, patches = {}, {}  # {API 정식 리그 이름: 시작일 / 패치 번호}
    if requested:
        by_lower = {l["name"].lower(): l["name"] for l in leagues}
        hc, unknown = [], []
        for name, start, patch in parse_leagues(complete_league_args(requested, leagues)):
            if is_hardcore(name):
                hc.append(name)
            elif name.lower() not in by_lower:
                unknown.append(name)
            else:
                real = by_lower[name.lower()]
                if real not in starts:
                    starts[real] = start
                    if patch:
                        patches[real] = patch
        if hc:
            warn(f"하드코어 리그는 수집하지 않습니다. 제외: {hc}")
        if unknown:
            warn(f"API 리그 목록에 없어 건너뜁니다: {unknown} (오타라면 --list 로 정확한 이름을 확인하세요)")
        if not starts:
            sys.exit("수집할 수 있는 리그가 없습니다.")
        ref_league = next(iter(starts))
    else:  # --dump-currencies 만 해당: 현재 리그의 카탈로그를 사용
        ref_league = next((l["name"] for l in leagues if l["current"]), None)
        if ref_league is None:
            sys.exit("현재 리그를 찾지 못했습니다. 스크립트 상단 LEAGUES 에 리그를 적어 주세요.")

    global _catalog_path, _catalog_league, _use_cache
    _catalog_path, _catalog_league, _use_cache = raw_dir / "catalog_id.json", ref_league, args.use_cache

    log(f"[{ref_league}] 커런시 목록 조회 중...")
    catalog = fetch_catalog(ref_league)

    if args.dump_currencies:
        dump_currencies(args.dump_currencies, catalog)
        return

    if args.all_currencies:
        skip = excluded_keys()
        names = [c["name"] for c in sorted(catalog.values(), key=lambda c: (str(c["category"]), c["name"]))
                 if c["name"].lower() not in skip]
    currencies = resolve_currencies(names, catalog, None if args.all_currencies else parse_groups(CURRENCIES_INCLUDE))
    if args.unique_only:
        currencies = [c for c in currencies if c["kind"] == "unique"]
        if not currencies:
            sys.exit("수집할 수 있는 유니크가 없습니다. CURRENCIES_INCLUDE 의 [Unique] 항목에서 '#'을 지웠는지 확인하세요.")
    if not currencies:
        sys.exit("수집할 수 있는 커런시가 없습니다.")

    # 한글 이름은 CURRENCIES_INCLUDE / LEAGUES 의 '영어 이름   한글 이름' 줄에서 읽어 결과의 names_ko 에 기록 (HTML 이 이것을 읽음)
    ko_items, ko_leagues = parse_ko(CURRENCIES_INCLUDE), parse_league_ko(LEAGUES)
    names_ko = {"leagues": {lg: ko_leagues[lg.lower()] for lg in starts if lg.lower() in ko_leagues},
                "items": {c["name"]: ko_items[c["name"].lower()] for c in currencies if c["name"].lower() in ko_items}}
    no_ko = [c["name"] for c in currencies if c["name"].lower() not in ko_items]
    if no_ko:
        log(f"한글 이름이 없어 영어로 표시될 아이템 {len(no_ko)}개 (영어 이름 뒤에 한글 이름을 적어 주세요): " + ", ".join(no_ko))

    # 가장 오래된 시작일까지 이력이 닿도록 조회 일수를 확장
    today = dt.datetime.now(dt.timezone.utc).date()
    oldest = min(dt.datetime.strptime(d, "%Y-%m-%d").date() for d in starts.values())
    days = max(args.days, (today - oldest).days + 1)
    targets = list(starts)
    loader = HistoryLoader(days, raw_dir, args.use_cache, starts)

    todo = len(targets) * len(currencies)
    log(f"\n수집 리그 {len(targets)}개:")
    for lg in targets:
        log(f"  - {lg} (시작일 {starts[lg]})")
    log(f"수집 커런시 {len(currencies)}개 / 요청 약 {todo}회 (최소 {todo * MIN_INTERVAL / 60:.1f}분 소요)\n")

    # 기존 결과가 있으면 이어받고, 이번에 수집하는 리그만 교체한다(지정하지 않은 리그는 그대로 유지)
    backup_existing(out, raw_dir)  # 덮어쓰기 전에 백업
    prev = load_existing(out) or {}
    prev_ko = prev.get("names_ko") or {}
    names_ko = {"leagues": {**(prev_ko.get("leagues") or {}), **names_ko["leagues"]},
                "items": {**(prev_ko.get("items") or {}), **names_ko["items"]}}
    result = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source": "api.poe2scout.com",
        "quote_currency": QUOTE_CURRENCY,
        "complete": False,  # 수집이 끝까지 끝나면 True
        "names_ko": names_ko,  # {"leagues": {영어: 한글}, "items": {영어: 한글}} - HTML 이 표시용으로 읽음
        "leagues": dict(prev.get("leagues") or {}),
    }
    try:
        for lg in targets:
            lg_out = {}
            for i, cur in enumerate(currencies, 1):
                rows = loader.get(lg, cur)
                if not rows:
                    warn(f"[{lg}] ({i}/{len(currencies)}) {cur['name']}: 시작일({starts[lg]}) 이후 이력 없음")
                    continue
                lg_out[cur["name"]] = {
                    "item_id": loader.ids.get((lg, cur["name"]), cur["id"]),
                    "source": loader.sources[(lg, cur["name"])],  # "poe2scout" 또는 "poe.ninja"
                    "category": cur["category"] or loader.categories.get((lg, cur["name"]), "Other"),
                    "first_date": rows[0]["date"],
                    "last_date": rows[-1]["date"],
                    "days": rows,
                }
                result["leagues"][lg] = {"start_date": starts[lg], **({"patch": patches[lg]} if lg in patches else {}),
                                         "currencies": lg_out}
                write_output(result, out)  # 커런시 하나 끝날 때마다 저장
                shifted = f"  [시작일 당일 데이터 없음 -> {rows[0]['date']}부터]" if rows[0]["date"] != starts[lg] else ""
                tag = " [poe.ninja]" if loader.sources[(lg, cur["name"])] == "poe.ninja" else ""
                log(f"[{lg}] ({i}/{len(currencies)}) {cur['name']}{tag}: {len(rows)}일치 "
                    f"({rows[0]['date']} ~ {rows[-1]['date']}){shifted}")
        result["complete"] = True
    except KeyboardInterrupt:
        log("\n중단됨. 지금까지 받은 결과는 저장되어 있습니다. --use-cache 로 다시 실행하면 이어받습니다.")
    write_output(result, out)
    from_ninja = [f"{lg} / {name}" for lg, data in result["leagues"].items()
                  for name, c in data.get("currencies", {}).items() if c.get("source") == "poe.ninja"]
    if from_ninja:
        log(f"\npoe.ninja 에서 받은 항목 {len(from_ninja)}개:\n  " + "\n  ".join(from_ninja))
    state = "완료" if result["complete"] else "부분 저장(중단됨)"
    log(f"\n{state}: {out / 'season-snapshot-prices.js'}")


if __name__ == "__main__":
    main()
