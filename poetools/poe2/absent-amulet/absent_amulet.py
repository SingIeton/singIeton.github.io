"""PoE2 부재 목걸이(Absent Amulet) 경매장 매물 수 수집 (결과: absent-amulet-prices.js -> absent-amulet.html 이 읽음).

목적: 스킬 레벨 유저군(근접 / 투사체 / 주문)별로 어떤 부재 목걸이 implicit 스킬 옵션이 가장 많이 쓰이는지 한눈에 보기.
  가격은 보지 않는다. 우연히 붙는 매물의 수는 조합마다 비슷하다고 가정하면, 사람들은 쓸모없는 조합을 애초에 띄우지 않으므로
  조합별 매물 수가 곧 실제로 쓰이는 조합을 가장 확실하게 보여주는 지표가 된다.

부재 목걸이에 붙는 스킬 7종 x 스킬 레벨군 3종(근접 / 투사체 / 주문) = 21개 조합을 각각 거래소에서 검색한다.
  - 스킬 종류 : 레벨과 무관 (스킬 옵션에 수치 조건을 걸지 않음)
  - 스킬 레벨군 : 해당 레벨군(근접/투사체/주문 스킬 레벨) 옵션'만' 붙은 장비. 나머지 두 레벨군 옵션과 EXCLUDE_MODS 는 NOT 그룹으로 제외
  - 분열 : 스킬 레벨 옵션과 SPIRIT_FRACTURED(+# to Spirit 43+)만 분열돼 있어도 되고, 다른 옵션이 분열된 매물은 세지 않는다. fractured:any 로는
           이를 구분할 수 없으므로 조합마다 3번 검색한다. (a) 분열 없음  (b) 레벨 옵션이 분열  (c) Spirit 43+ 가 분열 (레벨 옵션은 일반 옵션)
조합마다 (1) 전체 매물 수 n = a + b + c, (2) Spirit 분열 매물 수 fs = c, (3) 거래소 링크(a: u / b: u2 / c: fu)를 저장한다.

※ 검색 조건(옵션 id / 공통 필터)은 아래 '검색 설정' 에 채워져 있다. 비어 있는 조합은 거래소 검색 없이 "unset" 으로 저장되고, html 은 그 조합을 '조건 미설정' 으로 표시한다.

실행:
  python absent_amulet.py                       # 전체 조합, 최신 리그
  python absent_amulet.py --league "리그이름"    # latest | previous | standard | 이름
  python absent_amulet.py --out other_dir       # 저장 폴더 (기본: 스크립트 옆)
  python absent_amulet.py --url                 # 거래소 검색 없이 조합별 검색 링크만 출력 (조건을 채우는 중 확인용)
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests

# ================================================================ 기본 설정
BASE = "https://www.pathofexile.com"
POESESSID = ""                          # 선택
UA = "poe2-price-test/0.1 (contact: augustusminu@hotmail.com)"
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_NAME = "absent-amulet-prices.js"


# ================================================================ 검색 설정
def M(stat="", min=None, max=None, id=None, group="explicit"):
    """검색 옵션 하나. stat = 거래소 옵션 문구, 스탯 id 를 알면 id 로 직접 지정. group = 옵션 목록의 그룹(implicit / explicit / skill ...).
    stat 도 id 도 비어 있으면 '아직 안 채움' 으로 보고 그 옵션을 검색에 넣지 않는다."""
    return {"stat": stat, "min": min, "max": max, "id": id, "group": group}


BASE_TYPE = "Absent Amulet"  # 베이스 타입 (거래소 type)
RARITY = None                # TODO: 희귀도 조건. None = 제한 없음 / "normal" "magic" "rare" "unique" 중 하나
FILTERS = {                  # 모든 검색에 추가할 거래소 필터 (query.filters 에 그대로 합침): 타락 / 거울 / 신성화 / 모독 / 제작 옵션 없는 매물만
    "misc_filters": {"filters": {   # (분열 여부 fractured_item 은 조합당 3번 검색하므로 build_query 에서 지정)
        "corrupted": {"option": "false"},
        "mirrored": {"option": "false"},
        "sanctified": {"option": "false"},
        "desecrated": {"option": "false"},
        "crafted": {"option": "false"},
    }},
}
COMMON_MODS = [              # 모든 검색에 공통으로 넣을 옵션
    M(id="pseudo.pseudo_number_of_empty_affix_mods", min=2),   # 빈 옵션 슬롯(Empty Modifiers) 2개 이상
    M(id="pseudo.pseudo_number_of_empty_suffix_mods", min=1),  # 빈 접미 슬롯(Empty Suffix Modifiers) 1개 이상
]
SPIRIT_FRACTURED = M(id="fractured.stat_3981240776", min=43)   # 스킬 레벨 옵션 외에 분열돼 있어도 되는 옵션: +# to Spirit 43 이상
EXCLUDE_MODS = []            # TODO: '그 옵션만 붙은 장비' 를 만들기 위해 모든 검색에서 제외할 옵션 (예: 소환수/기타 스킬 레벨). M(...) 목록


# 스킬 종류 (poe2db.tw/kr/Absent_Amulet 기준 7종). en = 영문명, ko = 한글명, mod = 스킬 옵션 (레벨 무관)
SKILLS = [
    {"key": "cast_on_elemental_ailment", "en": "Cast on Elemental Ailment", "ko": "원소 상태 이상 시 시전", "mod": M(id="skill.cast_on_elemental_ailment", group="skill")},
    {"key": "cast_on_critical",          "en": "Cast on Critical",          "ko": "치명타 시 시전",           "mod": M(id="skill.cast_on_critical_strike", group="skill")},
    {"key": "cast_on_dodge",             "en": "Cast on Dodge",             "ko": "회피 구르기 시 시전",       "mod": M(id="skill.cast_on_dodge", group="skill")},
    {"key": "rhoa_mount",                "en": "Rhoa Mount",                "ko": "로아 탈것",               "mod": M(id="skill.summon_rhoa_mount", group="skill")},
    {"key": "archmage",                  "en": "Archmage",                  "ko": "대마법사",                "mod": M(id="skill.archmage", group="skill")},
    {"key": "trinity",                   "en": "Trinity",                   "ko": "삼위일체",                "mod": M(id="skill.trinity", group="skill")},
    {"key": "eternal_rage",              "en": "Eternal Rage",              "ko": "영원한 격노",              "mod": M(id="skill.eternal_rage", group="skill")},
]

# 스킬 레벨군 3종. mod = 레벨 옵션 (예: "+# to Level of all Melee Skills"). 수치 조건은 필요하면 M(min=..) 으로
LEVEL_GROUPS = [
    {"key": "melee",      "en": "Melee Skill Level",      "ko": "근접 스킬 레벨",   "mod": M(id="explicit.stat_9187492", min=3)},
    {"key": "projectile", "en": "Projectile Skill Level", "ko": "투사체 스킬 레벨", "mod": M(id="explicit.stat_1202301673", min=3)},
    {"key": "spell",      "en": "Spell Skill Level",      "ko": "주문 스킬 레벨",   "mod": M(id="explicit.stat_124131830", min=3)},
]

session = requests.Session()
session.headers.update({"User-Agent": UA, "Content-Type": "application/json"})
if POESESSID:
    session.cookies.set("POESESSID", POESESSID, domain="www.pathofexile.com")

# ================================================================ 레이트리밋 (슬라이딩 윈도우)
RATE_MARGIN = 1
RATE_PAD = 0.5
MIN_GAP = 0.3
RATE_HEADERS = ("X-Rate-Limit-Ip", "X-Rate-Limit-Account")
DEFAULT_RULES = {
    "search": [(5, 10, 60), (15, 60, 300), (30, 300, 1800), (600, 21600, 3600)],
    "fetch": [(12, 4, 10), (16, 12, 300), (50, 300, 300), (1000, 21600, 1800)],
}


def parse_rules(text):
    out = []
    for part in (text or "").split(","):
        try:
            a, b, c = map(int, part.split(":"))
        except ValueError:
            continue
        out.append((a, b, c))
    return out


class RateLimiter:
    def __init__(self, rules=None):
        self.rules = {k: list(v) for k, v in (rules or {}).items()}
        self.times = {}
        self.pseudo = {}
        self.block = {}
        self.last = -1e9
        self.count = 0

    def wait_time(self, kind, now=None):
        now = time.monotonic() if now is None else now
        wait, why = 0.0, ""
        if self.block.get(kind, 0) - now > 0:
            wait, why = self.block[kind] - now, "차단 해제"
        if self.last + MIN_GAP - now > wait:
            wait, why = self.last + MIN_GAP - now, ""
        ts = self.times.get(kind, [])
        for limit, period, _ in self.rules.get(kind, []):
            cap = max(1, limit - RATE_MARGIN)
            stamps = sorted([t for t in ts if t > now - period] +
                            [t for t in self.pseudo.get((kind, limit, period), []) if t > now - period])
            if len(stamps) >= cap:
                w = stamps[-cap] + period + RATE_PAD - now
                if w > wait:
                    wait, why = w, f"{limit}:{period}"
        return wait, why

    def record(self, kind, now=None):
        now = time.monotonic() if now is None else now
        self.times.setdefault(kind, []).append(now)
        self.last = now
        self.count += 1

    def update(self, kind, headers, now=None):
        now = time.monotonic() if now is None else now
        rules = []
        for name in RATE_HEADERS:
            rules += parse_rules(headers.get(name))
        if rules:
            self.rules[kind] = rules
        ts = self.times.get(kind, [])
        for name in RATE_HEADERS:
            for (limit, period, _), (hits, _p, restricted) in zip(parse_rules(headers.get(name)),
                                                                parse_rules(headers.get(name + "-State"))):
                key = (kind, limit, period)
                ps = [t for t in self.pseudo.get(key, []) if t > now - period]
                local = sum(1 for t in ts if t > now - period) + len(ps)
                if hits > local:
                    ps += [now] * (hits - local)
                self.pseudo[key] = ps
                if restricted > 0:
                    self.block[kind] = max(self.block.get(kind, 0), now + restricted + 1)


limiter = RateLimiter(DEFAULT_RULES)


def request_kind(url):
    return "search" if "/search/" in url else "fetch" if "/fetch/" in url else "data"


def estimate_seconds(n_search, n_fetch, latency=0.5):
    rl = RateLimiter(DEFAULT_RULES)
    seq = []
    for i in range(max(n_search, n_fetch)):
        if i < n_search:
            seq.append("search")
        if i < n_fetch:
            seq.append("fetch")
    now = 0.0
    for kind in seq:
        w, _ = rl.wait_time(kind, now)
        now += w
        rl.record(kind, now)
        now += latency
    return now


def call(method, url, **kw):
    kind = request_kind(url)
    while True:
        wait, why = limiter.wait_time(kind)
        if wait > 0:
            if wait >= 3:
                print(f"  (레이트리밋{' ' + why if why else ''} 보호: {wait:.0f}초 대기)")
            time.sleep(wait)
        limiter.record(kind)
        r = session.request(method, url, timeout=30, **kw)
        limiter.update(kind, r.headers)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", 60)) + 1
            print(f"  429 -> {wait}초 대기")
            limiter.block[kind] = max(limiter.block.get(kind, 0), time.monotonic() + wait)
            continue
        if not r.ok:
            raise RuntimeError(f"{r.status_code}: {r.text[:500]}")
        return r.json()


# ================================================================ 리그
_EXCLUDE = re.compile(r"\b(hc|ssf|hardcore|ruthless|solo)\b", re.IGNORECASE)


def resolve_league(choice):
    key = choice.strip().lower()
    if key == "standard":
        return "Standard"
    if key not in ("latest", "previous"):
        return choice.strip()
    data = call("GET", f"{BASE}/api/trade2/data/leagues")
    names = [lg.get("id") or lg.get("text") for lg in data.get("result", []) if lg.get("realm") in (None, "poe2")]
    current = [n for n in names if n and n.lower() != "standard" and not _EXCLUDE.search(n)]
    idx = 0 if key == "latest" else 1
    if len(current) <= idx:
        sys.exit(f"'{choice}' 리그를 찾지 못했습니다. --league \"이름\" 으로 직접 지정하세요. (감지: {current})")
    return current[idx]


# ================================================================ 옵션(stat) id 해석
def norm_stat(t):
    t = re.sub(r"\(local\)", "", str(t or "").lower())
    return re.sub(r"\s+", " ", t.replace("+", "")).strip()


def raw_stat(t):
    return re.sub(r"\s+", " ", str(t or "").lower().replace("+", "")).strip()


def load_stats():
    """trade2 옵션 목록 -> {그룹(explicit/implicit/..): {정규화 문구: [id, ...]}}"""
    data = call("GET", f"{BASE}/api/trade2/data/stats")
    idx = {}
    for grp in data.get("result", []):
        gid = str(grp.get("id") or grp.get("label") or "").lower()
        for e in grp.get("entries", []):
            if e.get("id"):
                idx.setdefault(gid, {}).setdefault(norm_stat(e.get("text")), []).append(e["id"])
                if "(local)" in str(e.get("text") or "").lower():
                    idx[gid].setdefault(raw_stat(e.get("text")), []).append(e["id"])
    return idx


STATS = {}


class StatNotFound(Exception):
    """trade2 옵션 목록에서 옵션 문구를 찾지 못했을 때 (패치로 문구가 바뀐 경우 등). 해당 조합만 건너뛰기 위해 사용."""


def stat_id(text, group="explicit"):
    if not STATS:                      # 옵션 목록은 실제로 필요할 때만 로드
        STATS.update(load_stats())
    pool = STATS.get(group, {})
    ids = pool.get(raw_stat(text)) if "(local)" in str(text).lower() else None
    ids = ids or pool.get(norm_stat(text))
    if ids:
        if len(ids) > 1:
            print(f"  ⚠ '{text}' 와 일치하는 옵션이 {len(ids)}개라 첫 번째({ids[0]}) 사용")
        return ids[0]
    words = [w for w in norm_stat(text).split() if w != "#"]
    near = [k for k in pool if words and all(w in k for w in words)][:8]
    raise StatNotFound(f"옵션 문구를 찾지 못했습니다: '{text}' (그룹 {group}). 비슷한 문구: {near or '없음'}. "
                       f"정확한 문구로 고치거나 M(id='implicit.stat_...') 로 id 를 직접 지정하세요.")


# ================================================================ 검색
def is_set(m):
    return bool(m and (m.get("id") or m.get("stat")))


def _range(lo, hi):
    r = {}
    if lo is not None:
        r["min"] = lo
    if hi is not None:
        r["max"] = hi
    return r


def to_filters(mods):
    out = []
    for m in mods:
        if not is_set(m):
            continue
        f = {"id": m.get("id") or stat_id(m["stat"], m.get("group", "explicit"))}
        v = _range(m.get("min"), m.get("max"))
        if v:
            f["value"] = v
        out.append(f)
    return out


def combo_ready(skill, lv):
    """스킬 옵션과 레벨군 옵션이 둘 다 채워져 있어야 검색할 수 있다."""
    return is_set(skill["mod"]) and is_set(lv["mod"])


def fractured_mod(m):
    """레벨군 옵션을 분열(fractured) 옵션 버전으로 바꾼다 (explicit.stat_x -> fractured.stat_x)."""
    out = dict(m, group="fractured")
    if out.get("id"):
        out["id"] = re.sub(r"^explicit\.", "fractured.", out["id"])
    return out


MODES = ("plain", "level", "spirit")


def build_query(skill, lv, mode="plain"):
    """mode = plain  : 분열 옵션이 없는 매물.
    mode = level  : 분열 매물 중 해당 레벨군 옵션이 분열 옵션인 매물.
    mode = spirit : 분열 매물 중 SPIRIT_FRACTURED 가 분열 옵션인 매물 (레벨 옵션은 일반 옵션으로 붙어 있어야 함).
    분열은 아이템당 1개라 다른 분열 옵션은 있을 수 없다."""
    others = [g["mod"] for g in LEVEL_GROUPS if g["key"] != lv["key"]]      # 다른 레벨군 옵션이 붙은 장비는 제외
    lv_mods = {"plain": [lv["mod"]], "level": [fractured_mod(lv["mod"])], "spirit": [lv["mod"], SPIRIT_FRACTURED]}[mode]
    q = {
        "status": {"option": "securable"},
        "type": BASE_TYPE,
        "stats": [{"type": "and", "filters": to_filters([skill["mod"]] + lv_mods + list(COMMON_MODS))}],
        "filters": json.loads(json.dumps(FILTERS)),
    }
    q["filters"]["misc_filters"]["filters"]["fractured_item"] = {"option": "false" if mode == "plain" else "true"}
    nots = to_filters(others + list(EXCLUDE_MODS))
    if nots:
        q["stats"].append({"type": "not", "filters": nots})
    if RARITY:
        q["filters"].setdefault("type_filters", {}).setdefault("filters", {})["rarity"] = {"option": RARITY}
    return {"query": q, "sort": {"price": "asc"}}


def search_url(league, skill, lv, mode="plain"):
    """검색 요청 없이 조건만 담은 경매장 링크 (?q=) 생성."""
    q = json.dumps(build_query(skill, lv, mode), separators=(",", ":"), ensure_ascii=False)
    return f"{BASE}/trade2/search/poe2/{quote(league)}?q={quote(q)}"


def cheapest(league, skill, lv, mode="plain"):
    s = call("POST", f"{BASE}/api/trade2/search/poe2/{league}", json=build_query(skill, lv, mode))
    total = s.get("total", 0)
    return total, [], s.get("id")     # 가격 조회(fetch) 비활성화: 검색 1회로 매물 수와 링크만 얻는다


STAT_ERRORS = []      # 옵션 문구를 찾지 못해 건너뛴 조합 (analyze 가 채움)


def analyze(league, skill, lv):
    tag = f"{lv['en']} x {skill['en']}"
    item = {"g": lv["key"], "s": skill["key"]}
    if not combo_ready(skill, lv):
        print(f"  [{tag}] 검색 조건 미설정 -> 건너뜀")
        item.update({"unset": True, "n": None})
        return item
    try:
        n_plain, _, sid_plain = cheapest(league, skill, lv, "plain")     # (a) 분열 없음
        n_level, _, sid_level = cheapest(league, skill, lv, "level")     # (b) 스킬 레벨 옵션이 분열
        n_spirit, _, sid_spirit = cheapest(league, skill, lv, "spirit")  # (c) Spirit 43+ 가 분열
    except StatNotFound as e:      # 옵션 문구를 못 찾으면 이 조합만 '미설정' 으로 두고 나머지는 계속 수집
        print(f"  [{tag}] ⚠ {e} -> 이 조합은 건너뜀")
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning title=부재 목걸이 옵션 문구 오류::[{tag}] {e}")
        STAT_ERRORS.append(tag)
        item.update({"unset": True, "n": None})
        return item
    link = lambda sid: f"{BASE}/trade2/search/poe2/{quote(league)}/{sid}" if sid else None
    item["n"] = n_plain + n_level + n_spirit
    item["u"], item["u2"] = link(sid_plain), link(sid_level)
    item["fs"], item["fu"] = n_spirit, link(sid_spirit)
    print(f"  [{tag}] 매물 {item['n']}건 (분열 없음 {n_plain} + 레벨 분열 {n_level} + Spirit 분열 {n_spirit})")
    return item


# ================================================================ 저장
def save(data, league, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data["league"], data["stamp"] = league, stamp
    path = os.path.join(out_dir, OUT_NAME)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"/* Absent Amulet / 리그: {league} / 수집: {stamp} */\n")
        f.write("window.AA_DATA = " + json.dumps(data, ensure_ascii=False, indent=1) + ";\n")
    return path


def main():
    ap = argparse.ArgumentParser(description="PoE2 부재 목걸이 경매장 시세 수집")
    ap.add_argument("--league", default="latest", help="latest | previous | standard | 리그 이름 (기본: %(default)s)")
    ap.add_argument("--out", default=OUT_DIR, help="저장 폴더 (기본: 스크립트 옆)")
    ap.add_argument("--url", action="store_true", help="거래소 검색 없이 조합별 검색 링크만 출력")
    args = ap.parse_args()

    combos = [(s, g) for g in LEVEL_GROUPS for s in SKILLS]
    ready = [(s, g) for s, g in combos if combo_ready(s, g)]
    league = resolve_league(args.league)

    if args.url:
        for s, g in combos:
            if combo_ready(s, g):
                for m, label in zip(MODES, ("분열 없음", "레벨 분열", "Spirit 분열")):
                    try:
                        print(f"{g['en']} x {s['en']} [{label}]: {search_url(league, s, g, m)}")
                    except StatNotFound as e:
                        print(f"{g['en']} x {s['en']} [{label}]: ⚠ {e}")
            else:
                print(f"{g['en']} x {s['en']}: (검색 조건 미설정)")
        return

    est = estimate_seconds(len(ready) * len(MODES), 0)
    print(f"리그: {league}\n조합 {len(combos)}개 (검색 가능 {len(ready)}개 / 조건 미설정 {len(combos) - len(ready)}개)"
          f"\n요청 최대 {len(ready) * len(MODES)}회 · 레이트리밋 기준 최단 약 {est / 60:.1f}분")
    if not ready:
        print("⚠ 검색 조건이 채워진 조합이 없습니다. 파일 상단 '검색 설정' 의 TODO 항목을 채우세요 (모든 조합이 '미설정' 으로 저장됩니다).")
    started = time.monotonic()
    items = [analyze(league, s, g) for g in LEVEL_GROUPS for s in SKILLS]
    if STAT_ERRORS and not any(it.get("n") is not None for it in items):
        # 모든 조합이 실패했으면(옵션 목록 자체가 비정상 등) 기존 정상 데이터를 '전부 미설정' 으로 덮어쓰지 않고 실패 처리
        sys.exit(f"옵션 문구 오류로 수집된 조합이 하나도 없어 저장하지 않습니다 (오류 {len(STAT_ERRORS)}건). 기존 파일을 유지합니다.")
    data = {
        "groups": [{"key": g["key"], "en": g["en"], "ko": g["ko"]} for g in LEVEL_GROUPS],
        "skills": [{"key": s["key"], "en": s["en"], "ko": s["ko"]} for s in SKILLS],
        "items": items,
    }
    path = save(data, league, args.out)
    print(f"\n완료: 요청 {limiter.count}회, 소요 {(time.monotonic() - started) / 60:.1f}분\n  -> {path} 저장")
    if STAT_ERRORS:
        print(f"⚠ 옵션 문구를 찾지 못해 '미설정' 으로 저장된 조합 {len(STAT_ERRORS)}개: {', '.join(STAT_ERRORS)}")


if __name__ == "__main__":
    main()
