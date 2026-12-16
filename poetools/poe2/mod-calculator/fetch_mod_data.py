#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PoE2DB 모드 데이터 다운로드 + mod-data.js 자동 변환

사용법
    py fetch_mod_data.py                  # 전체 (기본, 캐시 무시하고 전부 새로 다운로드)
    py fetch_mod_data.py 0                # 위와 동일 (전체)
    py fetch_mod_data.py 1                # 장비만 (한손 무기 ~ 보조 장비)
    py fetch_mod_data.py 0 --use-cache    # 캐시에 있는 페이지는 다운로드 생략
    py fetch_mod_data.py 1 --use-cache
    py fetch_mod_data.py Jewellery        # 카테고리만 (목걸이 + 반지 + 허리띠)
    py fetch_mod_data.py Ring             # 그룹 하나만
    py fetch_mod_data.py "Body Armours"   # 갑옷 카테고리 (능력치별 페이지 전부 합침)
    py fetch_mod_data.py "Boots(str_dex)" # 하위 페이지 하나만 (그룹 id: Boots_str_dex)
    py fetch_mod_data.py Armour Offhand   # 방어구 전부 + 보조 장비 전부 (능력치별 그룹으로 각각 저장)
    py fetch_mod_data.py Ring Belt Gloves # 여러 개를 한 번에

    NAME 으로 쓸 수 있는 것 (대소문자·띄어쓰기·_ 무시):
      - 카테고리: Weapons, OneHand, TwoHand, Armour, Jewellery, Jewels, TimeLostJewels, Flasks, Relics, Tablets, Waystones,
                  Body Armours, Helmets, Gloves, Boots, Shields, Offhand 등 (CATEGORIES 참고)
      - 그룹 id : Ring, Amulet, Belt, Boots_str_dex, Helmet_int, Shield_str, Quiver, Bow ...
      - 페이지  : Rings, Boots(str_dex), Boots_str_dex, Tower_Shields, Targes, Quivers ...
    ※ 방어구·보조 장비는 능력치별 페이지마다 그룹 하나씩 저장합니다 (Helmet_str, Quiver, Shield_str_dex ...). 합친 그룹은 만들지 않음.
    ※ 전체(인자 없음 또는 0)를 받을 때는 mod-data.js 를 새로 씁니다.
      NAME 을 주거나 1(장비만)로 받을 때는 기존 mod-data.js 와 합칩니다: 이번에 받은 그룹만 교체/추가하고
      나머지 그룹은 그대로 유지 (기존 파일은 poe2db_cache/mod-data.js.bak 로 백업). 이때도 새로 쓰려면 --overwrite

옵션
    --use-cache      캐시(poe2db_cache/<us|kr>/<페이지>.html)가 있으면 그걸 쓰고, 없는 페이지만 다운로드
    --only NAME ...  위의 NAME 과 같음 (예: --only Rings Belts)
    --overwrite      (NAME 지정·1 모드에서도) 기존 mod-data.js 와 합치지 않고 이번에 받은 그룹만으로 새로 저장
    --out PATH       출력 파일 (기본: 스크립트와 같은 폴더의 mod-data.js)
    --cache-dir DIR  캐시 폴더 (기본: 스크립트와 같은 폴더의 poe2db_cache)
    --delay SEC      다운로드 사이 대기 시간 (기본 1.0초)

동작
    1. 각 페이지의 영문(us) / 한글(kr) 버전을 받아 HTML 안의 ModsView JSON 에서 기본(normal) 접두어/접미어를 읽음
    2. 기존 mod-data.js 의 Amulet / Ring / Belt 와 같은 형식으로 변환해서 mod-data.js 로 저장
    3. 다운로드에 실패한 페이지가 있으면 mod-data.js 를 덮어쓰지 않음 (--use-cache 로 다시 실행하면 실패한 것만 재시도)
    4. 기본·훼손 외에 페이지에 있으면 블러드마크(bloodmark) / Otherworldly(breach_otherworldly) / 에센스(essence) / 완벽한 에센스(perfect_essence) 목록도
       그룹 안에 \"bloodmark\" / \"breach_otherworldly\" / \"essence\" / \"perfect_essence\" 키로 함께 저장 (없는 그룹은 그 키를 만들지 않음)
    5. 영혼핵 6종의 속성 목록(스루드의 완력 destruction / 메드베드의 보살핌 soul / 보라나의 학살 berserking / 콜르의 사냥 marksman /
       카틀라의 순흑 decay / 우트레드의 성좌 chronomancy)도 페이지에 있으면 같은 이름의 키로 저장 (없는 것은 키를 만들지 않음).
       이 6개는 다른 참고용 목록과 달리 PoE2DB 처럼 ModFamilyList 가 같은 모드끼리 블록으로 묶어서 저장
"""
import argparse
import datetime
import html as htmllib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import OrderedDict, deque
from html.parser import HTMLParser
from pathlib import Path

try:  # 윈도우 콘솔 인코딩에서 표현 못 하는 문자가 있어도 죽지 않게
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:
    pass

HERE = Path(__file__).resolve().parent
BASE_URL = "https://poe2db.tw"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# ──────────────────────────────────────────────────────────────────────────
# 1. 다운로드 대상
#    (MODDATA 그룹 id, [페이지 이름, ...])  페이지 주소 = https://poe2db.tw/<us|kr>/<페이지 이름>
#    (페이지가 여러 개인 그룹은 모드를 합쳐서(중복 제거) 하나의 그룹으로 만들지만, 지금은 모두 페이지 하나 = 그룹 하나)
# ──────────────────────────────────────────────────────────────────────────
ATTR6 = ["str", "dex", "int", "str_dex", "str_int", "dex_int"]
ATTR7 = ATTR6 + ["str_dex_int"]

# ── 장비 (속성 목록: 한손 무기 ~ 보조 장비) ──
EQUIPMENT = [
    # 한손 무기
    ("Claw", ["Claws"]),
    ("Dagger", ["Daggers"]),
    ("Wand", ["Wands"]),
    ("OneHandSword", ["One_Hand_Swords"]),
    ("OneHandAxe", ["One_Hand_Axes"]),
    ("OneHandMace", ["One_Hand_Maces"]),
    ("Sceptre", ["Sceptres"]),
    ("Spear", ["Spears"]),
    ("Flail", ["Flails"]),
    # 양손 무기
    ("Bow", ["Bows"]),
    ("Staff", ["Staves"]),
    ("TwoHandSword", ["Two_Hand_Swords"]),
    ("TwoHandAxe", ["Two_Hand_Axes"]),
    ("TwoHandMace", ["Two_Hand_Maces"]),
    ("Quarterstaff", ["Quarterstaves"]),
    ("Crossbow", ["Crossbows"]),
    ("Trap", ["Traps"]),
    ("Talisman", ["Talismans"]),
    # 장신구 / 허리띠
    ("Amulet", ["Amulets"]),
    ("Ring", ["Rings"]),
    ("Belt", ["Belts"]),
    # 방어구 (능력치별 페이지마다 그룹 하나. 합치지 않음)
    *[("Gloves_" + a, ["Gloves_" + a]) for a in ATTR6],
    *[("Boots_" + a, ["Boots_" + a]) for a in ATTR6],
    *[("BodyArmour_" + a, ["Body_Armours_" + a]) for a in ATTR7],
    *[("Helmet_" + a, ["Helmets_" + a]) for a in ATTR6],
    # 보조 장비 (페이지마다 그룹 하나)
    ("Quiver", ["Quivers"]),
    ("Shield_str", ["Tower_Shields"]),      # 거대 방패 (예전 페이지: Shields_str)
    ("Shield_str_dex", ["Targes"]),          # 타지 (예전 페이지: Shields_str_dex)
    ("Shield_str_int", ["Crest_Shields"]),    # 문양 방패 (예전 페이지: Shields_str_int)
    ("Buckler", ["Bucklers"]),
    ("Focus", ["Foci"]),
]

# 예전에 합쳐서 만들던 그룹: 병합 저장 시 기존 mod-data.js 에 남아 있으면 지움
OBSOLETE_GROUPS = {"Gloves", "Boots", "BodyArmour", "Helmet", "Offhand"}

# ── 장비 외 (전체 모드에서만 받음) ──
OTHERS = [
    # 주얼
    ("Ruby", ["Ruby"]),
    ("Emerald", ["Emerald"]),
    ("Sapphire", ["Sapphire"]),
    ("Diamond", ["Diamond"]),
    ("TimeLostRuby", ["Time-Lost_Ruby"]),
    ("TimeLostEmerald", ["Time-Lost_Emerald"]),
    ("TimeLostSapphire", ["Time-Lost_Sapphire"]),
    ("TimeLostDiamond", ["Time-Lost_Diamond"]),
    # 플라스크 / 호신부
    ("LifeFlask", ["Life_Flasks"]),
    ("ManaFlask", ["Mana_Flasks"]),
    ("Charm", ["Charms"]),
    # 유물
    ("UrnRelic", ["Urn_Relic"]),
    ("AmphoraRelic", ["Amphora_Relic"]),
    ("VaseRelic", ["Vase_Relic"]),
    ("SealRelic", ["Seal_Relic"]),
    ("CofferRelic", ["Coffer_Relic"]),
    ("TapestryRelic", ["Tapestry_Relic"]),
    ("IncenseRelic", ["Incense_Relic"]),
    # 서판
    ("BreachTablet", ["Breach_Tablet"]),
    ("ExpeditionTablet", ["Expedition_Tablet"]),
    ("DeliriumTablet", ["Delirium_Tablet"]),
    ("RitualTablet", ["Ritual_Tablet"]),
    ("IrradiatedTablet", ["Irradiated_Tablet"]),
    ("OverseerTablet", ["Overseer_Tablet"]),
    ("AbyssTablet", ["Abyss_Tablet"]),
    ("TempleTablet", ["Temple_Tablet"]),
    # 경로석 (주소가 다름: Waystones_low_tier 등)
    ("WaystoneLow", ["Waystones_low_tier"]),
    ("WaystoneMid", ["Waystones_mid_tier"]),
    ("WaystoneTop", ["Waystones_top_tier"]),
    # 속성 부여 (Modifiers): 금고만 받음, 나머지는 주석 처리
    ("Strongbox", ["Strongbox"]),
    # ("ModifiersPage", ["Modifiers"]),
    # ("Quality", ["Quality"]),
    # ("LiquidEmotions", ["Liquid_Emotions"]),
    # ("ExpeditionLogbook", ["Expedition_Logbook"]),
    # ("Corrupted", ["Corrupted"]),
    # ("Relics", ["Relics"]),
    # ("Waystones", ["Waystones"]),
    # ("InscribedUltimatum", ["Inscribed_Ultimatum"]),
    # ("DesecratedModifiers", ["Desecrated_Modifiers"]),
]

# 커맨드라인에서 카테고리 이름으로 여러 그룹을 한 번에 지정 (카테고리 이름 -> 그룹 id 목록)
CATEGORIES = {
    "Weapons": ["Claw", "Dagger", "Wand", "OneHandSword", "OneHandAxe", "OneHandMace", "Sceptre", "Spear", "Flail",
                "Bow", "Staff", "TwoHandSword", "TwoHandAxe", "TwoHandMace", "Quarterstaff", "Crossbow", "Trap", "Talisman"],
    "OneHand": ["Claw", "Dagger", "Wand", "OneHandSword", "OneHandAxe", "OneHandMace", "Sceptre", "Spear", "Flail"],
    "TwoHand": ["Bow", "Staff", "TwoHandSword", "TwoHandAxe", "TwoHandMace", "Quarterstaff", "Crossbow", "Trap", "Talisman"],
    "Armour": ["Gloves_" + a for a in ATTR6] + ["Boots_" + a for a in ATTR6]
              + ["BodyArmour_" + a for a in ATTR7] + ["Helmet_" + a for a in ATTR6],
    "Body Armours": ["BodyArmour_" + a for a in ATTR7],
    "Body Armour": ["BodyArmour_" + a for a in ATTR7],
    "Helmets": ["Helmet_" + a for a in ATTR6],
    "Helmet": ["Helmet_" + a for a in ATTR6],
    "Gloves": ["Gloves_" + a for a in ATTR6],
    "Boots": ["Boots_" + a for a in ATTR6],
    "Offhand": ["Quiver", "Shield_str", "Shield_str_dex", "Shield_str_int", "Buckler", "Focus"],
    "Shields": ["Shield_str", "Shield_str_dex", "Shield_str_int"],
    "Jewellery": ["Amulet", "Ring", "Belt"],
    "Jewels": ["Ruby", "Emerald", "Sapphire", "Diamond"],
    "TimeLostJewels": ["TimeLostRuby", "TimeLostEmerald", "TimeLostSapphire", "TimeLostDiamond"],
    "Flasks": ["LifeFlask", "ManaFlask"],
    "Relics": ["UrnRelic", "AmphoraRelic", "VaseRelic", "SealRelic", "CofferRelic", "TapestryRelic", "IncenseRelic"],
    "Tablets": ["BreachTablet", "ExpeditionTablet", "DeliriumTablet", "RitualTablet",
                "IrradiatedTablet", "OverseerTablet", "AbyssTablet", "TempleTablet"],
    "Waystones": ["WaystoneLow", "WaystoneMid", "WaystoneTop"],
}

# ──────────────────────────────────────────────────────────────────────────
# 2. 변환 설정
# ──────────────────────────────────────────────────────────────────────────
# PoE2DB 에서 weight 가 숨김 값(1)으로 표시되는 모드의 보정값 (비공식, 기존 mod-data.js 와 동일)
HIDDEN_WEIGHT_FIX = {"IncreasedCastSpeed": 500}
HIDDEN_WEIGHT_COMMENT = ("/* 시전 속도(IncreasedCastSpeed): PoE2DB 에는 weight 가 숨김 값(1)으로 표시되지만, "
                         "실제로는 500일 가능성이 매우 높다는 사용자 개인 정보에 따라 모든 티어를 500으로 지정함 (비공식 값) */")

# 갑옷(힘+민첩+지능) 페이지(BodyArmour_str_dex_int)는 모든 weight 가 숨김 값(1)이라서 아래 순서로 보정함 (build 후 fix_armour_hidden_weights):
#   1) 다른 갑옷 페이지(힘 / 민첩 / 지능 / 힘+민첩 / 힘+지능 / 민첩+지능)에 같은 모드 id + 같은 iLvl 의 weight(>1)가 있으면 그 값을 그대로 사용
#   2) 없으면 ARMOUR_GUESS_WEIGHT 의 모드당 추정값 사용
#   ※ 이 페이지에서 weight 가 1 로 와서 바꾼 모드는 1)·2) 모두 est 표시 (= 추측 weight 색)
ARMOUR_HIDDEN_GROUP = "BodyArmour_str_dex_int"
ARMOUR_REF_GROUPS = ["BodyArmour_" + a for a in ATTR6]
ARMOUR_GUESS_WEIGHT = {  # 모드 id -> weight (티어마다 같은 값, 모드당)
    "IncreasedLife": 1000, "DefencesPercent": 1000, "Thorns": 1000,
    "Strength": 1000, "Dexterity": 1000, "Intelligence": 1000,
    "FireResistance": 1000, "ColdResistance": 1000, "LightningResistance": 1000,
    "LifeRegeneration": 1000, "ArmourAppliesToElementalDamage": 1000,
    "EvasionAppliesToDeflection": 1000, "EnergyShieldRegeneration": 1000,
    "ChaosResistance": 250, "LocalAttributeRequirements": 900, "StunThreshold": 800,
}
ARMOUR_GUESS_PREFIX = (  # 모드 id 가 이 접두어로 시작하면 해당 weight (방어도/회피/에너지 보호막 #·% 모든 옵션, 출혈·중독 저항)
    ("BaseLocalDefences", 1000),
    ("ReducedAilmentDuration_v_reduced_Duration_of_Bleeding", 500),
    ("ReducedAilmentDuration_v_reduced_Poison_Duration", 500),
)
ARMOUR_WEIGHT_COMMENT = ("/* 갑옷(힘+민첩+지능): PoE2DB 에는 weight 가 숨김 값(1)으로 표시됨. 다른 갑옷 페이지에 같은 모드(같은 iLvl)의 weight 가 있으면 그 값을, "
                         "없으면 사용자 제공 추정값(모드당 weight)을 사용함 (비공식 값, 1 로 와서 바꾼 모드는 모두 est 표시) */")

# 한 칸에 묶여 표시할 모드 (같은 접두/접미 안에서, 페이지에 있는 것끼리만 묶임).
# ModFamilyList[0] 이 같은 모드는 자동으로 묶이고, 아래는 기존 mod-data.js 에서 묶여 있던 것을 그대로 유지하기 위한 목록.
BLOCK_OVERRIDES = [
    ["IncreaseSocketedGemLevelSpell", "IncreaseSocketedGemLevelMinion",
     "IncreaseSocketedGemLevelMelee", "IncreaseSocketedGemLevelProjectile"],
    ["BeltFlaskLifeRecoveryRate", "BeltFlaskManaRecoveryRate"],
]

# 어떤 모드와도 묶지 않고 항상 개별 블록으로 둘 모드 id (힘+지능 / 민첩+지능 / 힘+민첩 은 셋 다 따로 표시)
NEVER_BLOCK = {"des_Strength_Intelligence", "des_Dexterity_Intelligence", "des_Strength_Dexterity"}

GEN_NAMES = (("1", "prefix"), ("2", "suffix"))  # ModGenerationTypeID
# 기본·훼손 외에 따로 저장하는 목록: (mod-data.js 에 쓰는 키, PoE2DB ModsView 의 목록 이름).  페이지에 없거나 비어 있으면 키를 만들지 않음.
# 화면 표시 순서는 mod-calculator.html 에서 정함 (Bloodmark → Otherworldly → 훼손 → 에센스 → 완벽한 에센스)
EXTRA_SECTIONS = (("bloodmark", "bloodmark"), ("breach_otherworldly", "breach_otherworldly"), ("essence", "essence"), ("perfect_essence", "perfect_essence"))
# 영혼핵(Soul Core) 속성 목록: (mod-data.js 에 쓰는 키, PoE2DB ModsView 의 목록 이름).  표시 순서는 mod-calculator.html 의 SSEC 에서 정함.
# 에센스 등과 달리 {"prefix":[블록...],"suffix":[블록...]} (블록 = [모드, ...]) 형식이고, 그 안의 tiers = [모드 iLvl, DropChance, 값, 영문 이름]
SOUL_SECTIONS = (("destruction", "destruction"), ("soul", "soul"), ("berserking", "berserking"),
                 ("marksman", "marksman"), ("decay", "decay"), ("chronomancy", "chronomancy"))
SOUL_KEYS = {k for k, _ in SOUL_SECTIONS}
ALL_EXTRA = EXTRA_SECTIONS + SOUL_SECTIONS
DES_WEIGHT = 3500  # 훼손된 속성 모드의 weight (비공식 추정값, mod-calculator.html 의 DES_WEIGHT 와 같음)


# ──────────────────────────────────────────────────────────────────────────
# 3. 다운로드 / 캐시
# ──────────────────────────────────────────────────────────────────────────
def page_url(lang, slug):
    return "%s/%s/%s" % (BASE_URL, lang, slug)


def download(url, retries=3, timeout=40):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.8",
    })
    last = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return data.decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(3 * attempt)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            if attempt < retries:
                time.sleep(3 * attempt)
                continue
            raise
    raise last  # pragma: no cover


def get_page(lang, slug, cache_dir, use_cache, delay):
    """(html, 출처 'cache'|'download') 반환. 실패하면 예외."""
    path = cache_dir / lang / (slug + ".html")
    if use_cache and path.exists():
        return path.read_text(encoding="utf-8", errors="replace"), "cache"
    text = download(page_url(lang, slug))
    if "new ModsView(" not in text:
        raise ValueError("ModsView 데이터가 없는 응답입니다 (차단되었거나 페이지 구조가 다름)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    time.sleep(delay)
    return text, "download"


def parse_modsview(html_text):
    """페이지 안의 new ModsView({...}) JSON 을 dict 로 반환. 없으면 None."""
    marker = "new ModsView("
    i = html_text.find(marker)
    if i < 0:
        return None
    obj, _ = json.JSONDecoder().raw_decode(html_text[i + len(marker):])
    return obj


# ──────────────────────────────────────────────────────────────────────────
# 4. 모드 문구 변환:  HTML → ("{v}% increased [Fire] Damage", ["(3—7)"])
# ──────────────────────────────────────────────────────────────────────────
class _StrParser(HTMLParser):
    """mod-value → 값, KeywordPopups → [밑줄 용어], <br> → 줄바꿈."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = [[]]
        self.mode = None
        self.depth = 0
        self.buf = []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            if not self.mode:
                self.lines.append([])
            return
        if self.mode:
            if tag == "span":
                self.depth += 1
            return
        cls = (dict(attrs).get("class") or "").split()
        if tag == "span" and "mod-value" in cls:
            self.mode, self.depth, self.buf = "v", 1, []
        elif tag == "span" and "KeywordPopups" in cls:
            self.mode, self.depth, self.buf = "k", 1, []

    def handle_endtag(self, tag):
        if self.mode and tag == "span":
            self.depth -= 1
            if self.depth == 0:
                self.lines[-1].append((self.mode, "".join(self.buf).replace("\xa0", " ").strip()))
                self.mode = None

    def handle_data(self, data):
        if self.mode:
            self.buf.append(data)
        else:
            self.lines[-1].append(("t", data.replace("\xa0", " ")))


def convert_str(html_str, lang):
    """HTML 한 줄 → (템플릿, 값 리스트).
    - 값 하나 = {v}.  'a to b'(영문) / 'a~b'(한글) 처럼 값 둘이 붙어 있으면 하나의 {v} 로 보고 값은 "a~b"
    - 줄이 여러 개(<br>)면 템플릿은 "\\n"(줄바꿈)으로 잇고, 값은 "|" 로 구분할 수 있게 리스트로 반환"""
    joiner = "to" if lang == "us" else "~"
    p = _StrParser()
    p.feed(html_str or "")
    p.close()
    out_lines, values = [], []
    for tokens in p.lines:
        tokens = [(k, t) for k, t in tokens if not (k == "t" and t == "")]
        merged, i = [], 0
        while i < len(tokens):
            if (tokens[i][0] == "v" and i + 2 < len(tokens) and tokens[i + 1][0] == "t"
                    and tokens[i + 1][1].strip() == joiner and tokens[i + 2][0] == "v"):
                merged.append(("v", tokens[i][1] + "~" + tokens[i + 2][1]))
                i += 3
            else:
                merged.append(tokens[i])
                i += 1
        parts = []
        for k, t in merged:
            if k == "v":
                parts.append("{v}")
                values.append(t)
            elif k == "k":
                parts.append("[" + t + "]")
            else:
                parts.append(t)
        line = " ".join("".join(parts).split())
        if line:
            out_lines.append(line)
    return "\n".join(out_lines), values


def badge_tags(entry):
    tags = []
    for b in entry.get("mod_no") or []:
        key = 'data-tag="'
        i = b.find(key)
        if i >= 0:
            j = b.find('"', i + len(key))
            tags.append(b[i + len(key):j])
    return tags


# ──────────────────────────────────────────────────────────────────────────
# 5. 레코드 구성 (영문/한글 페이지 맞추기) → 그룹 데이터
# ──────────────────────────────────────────────────────────────────────────
def entry_key(e):
    return (str(e.get("ModGenerationTypeID")), tuple(e.get("ModFamilyList") or []),
            str(e.get("Level")), str(e.get("DropChance")))


DES_TAGS = {"ulaman_mod", "amanamu_mod", "kurgal_mod"}  # 훼손된 속성 모드에만 붙는 태그


def is_des(entry):
    return bool(DES_TAGS & set(badge_tags(entry)))


def mods_of(mv, des):
    """ModsView 의 모든 목록에서 모드 항목을 모음. des=True 면 훼손 태그가 붙은 것만, False 면 normal 목록에서 훼손 태그가 없는 것만."""
    if not mv:
        return []
    out, seen = [], set()
    for k, v in mv.items():
        if not isinstance(v, list) or (not des and k != "normal"):
            continue
        for e in v:
            if not isinstance(e, dict) or is_des(e) != des:
                continue
            sig = json.dumps(e, sort_keys=True, ensure_ascii=False)
            if sig not in seen:
                seen.add(sig)
                out.append(e)
    return out


def page_records(us_mv, kr_mv, page_idx, warn, label, kind="normal"):
    """한 페이지의 normal(또는 kind="des" 면 훼손된 속성) 목록 → 레코드 리스트 (영문/한글을 (종류, 패밀리, 레벨, 가중치)로 맞춤)."""
    des = kind == "des"
    us_list = mods_of(us_mv, des)
    kr_list = mods_of(kr_mv, des)
    kr_by_key = {}
    for e in kr_list:
        kr_by_key.setdefault(entry_key(e), deque()).append(e)
    records = []
    for e in us_list:
        gen = str(e.get("ModGenerationTypeID"))
        if gen not in ("1", "2"):
            warn("%s: 접두/접미가 아닌 항목 건너뜀 (ModGenerationTypeID=%s, %s)" % (label, gen, e.get("Name")))
            continue
        q = kr_by_key.get(entry_key(e))
        k = q.popleft() if q else None
        if k is None:
            warn("%s: 한글 페이지에서 짝을 못 찾음 -> 영문 문구로 대체 (%s Lv%s)" % (
                label, "/".join(e.get("ModFamilyList") or []), e.get("Level")))
        us_tpl, us_vals = convert_str(e.get("str"), "us")
        kr_tpl, kr_vals = convert_str(k.get("str"), "kr") if k else (us_tpl, us_vals)
        if k and kr_vals != us_vals:
            warn("%s: 영문/한글 수치가 다름 %s Lv%s: %s / %s" % (
                label, "/".join(e.get("ModFamilyList") or []), e.get("Level"), us_vals, kr_vals))
        try:
            weight = int(e.get("DropChance"))
        except (TypeError, ValueError):
            weight = 0
        raw_fam = tuple(e.get("ModFamilyList") or [])
        if des:
            weight = DES_WEIGHT
            if not raw_fam:  # 패밀리가 없으면 문구로 구분
                raw_fam = (re.sub(r"\W+", "_", us_tpl).strip("_")[:40],)
        fam = tuple("des:" + f for f in raw_fam) if des else raw_fam  # 기본 모드와 패밀리가 겹쳐 묶이지 않게
        records.append({
            "gen": gen, "fam": fam, "raw_fam": raw_fam, "des": des, "level": int(e.get("Level") or 0),
            "name": e.get("Name") or "", "weight": weight,
            "us": (us_tpl, us_vals), "kr": (kr_tpl, kr_vals), "tags": badge_tags(e), "page": page_idx,
        })
    return records


def plain_text(s):
    """HTML 조각 → 글자만 (에센스 이름의 <a><img>…</a> 등)."""
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", "", s or "")).split())


def extra_key(e):
    """영문/한글 짝 맞추기용 키. 에센스는 Code 가 항목마다 달라서 같이 씀 (힘/민첩/지능 에센스 등 문구가 같은 항목 구분)."""
    return (str(e.get("ModGenerationTypeID")), str(e.get("Code") or ""), tuple(e.get("ModFamilyList") or []), str(e.get("Level")))


def extra_records(us_mv, kr_mv, src_key, page_idx, warn, label):
    """ModsView 의 src_key 목록(breach_otherworldly / essence / perfect_essence) → 레코드 리스트 (영문/한글 맞춤)."""
    us_list = [e for e in ((us_mv or {}).get(src_key) or []) if isinstance(e, dict)]
    kr_list = [e for e in ((kr_mv or {}).get(src_key) or []) if isinstance(e, dict)]
    kr_by_key = {}
    for e in kr_list:
        kr_by_key.setdefault(extra_key(e), deque()).append(e)
    records = []
    for e in us_list:
        gen = str(e.get("ModGenerationTypeID"))
        if gen not in ("1", "2"):
            warn("%s: 접두/접미가 아닌 항목 건너뜀 (ModGenerationTypeID=%s, %s)" % (label, gen, plain_text(e.get("Name"))))
            continue
        q = kr_by_key.get(extra_key(e))
        k = q.popleft() if q else None
        us_tpl, us_vals = convert_str(e.get("str"), "us")
        if k is None:
            warn("%s: 한글 페이지에서 짝을 못 찾음 -> 영문 문구로 대체 (%s Lv%s)" % (
                label, e.get("Code") or "/".join(e.get("ModFamilyList") or []), e.get("Level")))
            kr_tpl, kr_vals = us_tpl, us_vals
        else:
            kr_tpl, kr_vals = convert_str(k.get("str"), "kr")
            if kr_vals != us_vals:
                warn("%s: 영문/한글 수치가 다름 %s Lv%s: %s / %s" % (
                    label, e.get("Code") or "/".join(e.get("ModFamilyList") or []), e.get("Level"), us_vals, kr_vals))
        try:
            weight = int(e.get("DropChance"))
        except (TypeError, ValueError):
            weight = 0
        name = plain_text(e.get("Name"))
        records.append({
            "gen": gen, "level": int(e.get("Level") or 0), "weight": weight,
            "name": name, "name_ko": plain_text(k.get("Name")) if k else name,
            "fam": tuple(e.get("ModFamilyList") or []) or ((e.get("Code"),) if e.get("Code") else ()),
            "code": e.get("Code") or "", "us": (us_tpl, us_vals), "kr": (kr_tpl, kr_vals),
            "tags": badge_tags(e), "page": page_idx,
        })
    return records


def merge_page_records(per_page, warn, label):
    """여러 페이지(능력치별 투구 등)의 레코드를 하나로. 서로 다른 페이지에 같은 (종류, 패밀리, 레벨)이 있으면 처음 것만 사용."""
    seen = {}
    out = []
    for recs in per_page:
        for r in recs:
            key = (r["gen"], r["fam"], r["level"])
            if key in seen and seen[key]["page"] != r["page"]:
                f = seen[key]
                if f["weight"] != r["weight"] or f["us"] != r["us"]:
                    warn("%s: 페이지마다 내용이 다른 모드 (첫 페이지 값 사용) %s Lv%s: weight %s/%s" % (
                        label, "/".join(r["fam"]), r["level"], f["weight"], r["weight"]))
                continue
            seen.setdefault(key, r)
            out.append(r)
    return out


def build_group(records, warn, label, plain=False):
    """레코드 → {"prefix": [블록...], "suffix": [블록...]}  (블록 = [모드 dict, ...])"""
    by_key = OrderedDict()
    for r in records:
        by_key.setdefault((r["gen"], r["fam"]), []).append(r)

    # 같은 패밀리인데 같은 iLvl 이 겹치고 문구도 다르면(예: 목걸이의 주문/소환수/근접/투사체 스킬 레벨) 서로 다른 모드이므로 문구별로 분리
    split = OrderedDict()
    for (gen, fam), rs in by_key.items():
        lvs = [r["level"] for r in rs]
        tpls = OrderedDict((r["us"][0], 1) for r in rs)
        if len(tpls) > 1 and len(set(lvs)) < len(lvs):
            for r in rs:
                split.setdefault((gen, fam, r["us"][0]), []).append(r)
        else:
            split[(gen, fam, None)] = rs
    by_key = split

    items = {"1": [], "2": []}  # gen -> [(fam, mod)]
    used_ids = {}
    for (gen, fam, split_tpl), rs in by_key.items():
        rs = sorted(rs, key=lambda r: r["level"])  # iLvl 오름차순 (안정 정렬)
        last = rs[-1]
        des = bool(last.get("des"))
        if des:
            raw = last["raw_fam"]
            mid = "des_" + (raw[0] if len(raw) == 1 else "_".join(raw))
        else:
            mid = fam[0] if len(fam) == 1 else ("_".join(fam) if fam else last["name"])
            if split_tpl is not None:  # 문구로 분리된 모드: id 중복 방지용 접미사 (BLOCK_OVERRIDES 의 id 와 같은 규칙)
                for kw in ("Spell", "Minion", "Melee", "Projectile"):
                    if "[%s]" % kw in split_tpl:
                        mid += kw
                        break
                else:
                    mid += "_" + re.sub(r"\W+", "_", split_tpl).strip("_")[:30]
        en_tpl = last["us"][0]
        ko_tpl = last["kr"][0]
        if any(r["us"][0] != en_tpl for r in rs):
            warn("%s: 티어마다 문구가 다름 (최상위 티어 문구 사용): %s" % (label, mid))
        weights = [r["weight"] for r in rs]
        mod = OrderedDict()
        mod["id"] = mid
        if des:
            mod["est"] = 1
            mod["des"] = 1
        elif not plain and all(w == 1 for w in weights):
            if mid in HIDDEN_WEIGHT_FIX:
                weights = [HIDDEN_WEIGHT_FIX[mid]] * len(rs)
                mod["est"] = 1
            elif label != ARMOUR_HIDDEN_GROUP:  # 갑옷(힘+민첩+지능)은 fix_armour_hidden_weights 에서 따로 보정
                warn("%s: weight 가 숨김 값(1)인 모드, 보정값 없음: %s (HIDDEN_WEIGHT_FIX 에 추가 가능)" % (label, mid))
        mod["ko"] = ko_tpl
        mod["en"] = en_tpl
        mod["tags"] = list(last["tags"])
        if not plain and re.search(r"Level of all .*Skills", en_tpl) and "gem" not in mod["tags"]:
            mod["tags"].append("gem")  # PoE2DB 가 근접/투사체 스킬 레벨 모드에는 젬 태그를 빠뜨리므로 스킬 레벨 모드에는 항상 gem 태그를 붙임
        mod["tiers"] = [[r["level"], w, "|".join(r["us"][1]), r["name"]] for r, w in zip(rs, weights)]
        if mid in used_ids:
            warn("%s: id 중복 %s (접두/접미 또는 서로 다른 패밀리)" % (label, mid))
        used_ids[mid] = 1
        items[gen].append((fam, mod))

    group = OrderedDict()
    for gen, name in GEN_NAMES:
        group[name] = make_blocks(items[gen])
    return group


def build_extra(records, warn, label):
    """Otherworldly / 에센스 / 완벽한 에센스 레코드 → {\"prefix\": [모드...], \"suffix\": [모드...]}  (블록으로 묶지 않은 평평한 목록)
    같은 접두/접미 + 같은 문구(영문)인 항목은 한 모드로 묶고 티어로 나열함 (예: 하위/일반/상위 육신의 에센스, 힘·민첩·지능 에센스).
    티어 = [모드 iLvl, DropChance, 값, 영문 이름, 한글 이름]  (에센스는 이름이 에센스 이름, Otherworldly 는 접두/접미 이름)"""
    by_tpl = OrderedDict()
    for r in records:
        by_tpl.setdefault((r["gen"], r["us"][0]), []).append(r)
    items = {"1": [], "2": []}
    used = {"1": set(), "2": set()}
    for (gen, tpl), rs in by_tpl.items():
        rs = sorted(rs, key=lambda r: r["level"])  # iLvl 오름차순 (안정 정렬)
        last = rs[-1]
        tiers = OrderedDict()
        for r in rs:
            val = "|".join(r["us"][1])
            tiers.setdefault((r["level"], r["name"], val), [r["level"], r["weight"], val, r["name"], r["name_ko"]])
        fams = list(OrderedDict((f, 1) for r in rs for f in r["fam"]))
        mid = "_".join(fams) if fams else re.sub(r"\\W+", "_", tpl).strip("_")[:40]
        base, n = mid, 1
        while mid in used[gen]:
            n += 1
            mid = "%s_%d" % (base, n)
        if n > 1:
            warn("%s: id 중복 %s -> %s" % (label, base, mid))
        used[gen].add(mid)
        mod = OrderedDict()
        mod["id"] = mid
        mod["ko"] = last["kr"][0]
        mod["en"] = last["us"][0]
        mod["tags"] = list(last["tags"])
        mod["tiers"] = list(tiers.values())
        items[gen].append(mod)
    return OrderedDict((name, items[gen]) for gen, name in GEN_NAMES)


def normalize_fixed_numbers(records):
    """같은 모드(접두/접미 + 패밀리)의 티어 중 문구에 고정 숫자가 박힌 것(예: "기본 격노 상실이 1초 늦게 시작")을
    최상위 티어 문구("...{v}초...")에 맞춰 값으로 바꿈 → 티어 표에서 그 숫자가 값으로 표시됨. 같은 iLvl 이 겹치는 패밀리(여러 모드가 한 패밀리)는 건드리지 않음."""
    by = OrderedDict()
    for r in records:
        by.setdefault((r["gen"], r["fam"]), []).append(r)
    for rs in by.values():
        if len(rs) < 2 or len({r["level"] for r in rs}) < len(rs):
            continue
        top = max(rs, key=lambda r: r["level"])
        for lang in ("us", "kr"):
            ref_tpl, ref_vals = top[lang]
            if "{v}" not in ref_tpl:
                continue
            pat = re.compile(re.escape(ref_tpl).replace(re.escape("{v}"), "(.+?)"), re.S)
            for r in rs:
                tpl, vals = r[lang]
                if r is top or tpl == ref_tpl or "{v}" in tpl:
                    continue
                m = pat.fullmatch(tpl)
                if m and len(m.groups()) == len(ref_vals):
                    r[lang] = (ref_tpl, list(m.groups()))


def build_soul(records, warn, label):
    """영혼핵 레코드 → {"prefix": [블록...], "suffix": [블록...]}  (build_group 과 같은 규칙: 패밀리가 같으면 한 모드의 티어, ModFamilyList[0] 이 같으면 한 블록).
    weight 가 전부 1 인 것은 PoE2DB 에 표시된 값 그대로 쓰므로 숨김 weight 경고·gem 태그 보정은 하지 않음."""
    for r in records:
        r["raw_fam"], r["des"] = r["fam"], False
    normalize_fixed_numbers(records)

    def w2(msg):  # 같은 문구 앞부분으로 만든 id 중복은 아래에서 번호를 붙여 해결하므로 경고하지 않음
        if "id 중복" not in msg:
            warn(msg)
    group = build_group(records, w2, label, plain=True)
    for gname in ("prefix", "suffix"):
        used = set()
        for block in group[gname]:
            for m in block:
                base, n = m["id"], 1
                while m["id"] in used:
                    n += 1
                    m["id"] = "%s_%d" % (base, n)
                used.add(m["id"])
    return group


def make_blocks(items):
    """ModFamilyList[0] 이 같은 모드(PoE2DB 와 동일) + BLOCK_OVERRIDES 에 있는 모드를 한 블록으로 묶음."""
    n = len(items)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    owner = {}  # PoE2DB(ModsView.js)와 같은 기준: ModFamilyList[0] 이 같은 모드끼리만 한 블록
    for i, (fam, mod) in enumerate(items):
        if fam and mod["id"] not in NEVER_BLOCK:
            if fam[0] in owner:
                union(i, owner[fam[0]])
            else:
                owner[fam[0]] = i
    id_idx = {mod["id"]: i for i, (_, mod) in enumerate(items)}
    for grp in BLOCK_OVERRIDES:
        idx = [id_idx[g] for g in grp if g in id_idx]
        for j in idx[1:]:
            union(idx[0], j)
    blocks = OrderedDict()
    for i in range(n):
        blocks.setdefault(find(i), []).append(items[i][1])
    return list(blocks.values())


# ──────────────────────────────────────────────────────────────────────────
# 6. mod-data.js 출력
# ──────────────────────────────────────────────────────────────────────────
HEADER = """/* 모드 데이터 (fetch_mod_data.py 로 자동 생성, %s). 출처: PoE2DB 영문(us)·한글(kr) 페이지의 기본 접두어/접미어.
 * MODDATA[그룹id] = {prefix:[블록], suffix:[블록]},  블록 = [모드, ...] (한 칸에 묶여 표시되는 모드)
 * tiers = [[모드 iLvl, weight, 값, 티어 이름], ...]  iLvl 오름차순 (마지막이 T1)
 * ko/en 의 {v} = 값, [..] = 밑줄 용어.
 * 값이 둘인 모드(공격 시 ~ 피해 추가)는 "최소~최대" 로, 한 줄에 두 수치가 있는 모드는 "|" 로 구분
 * 그룹에 bloodmark / otherworldly / essence / perfect_essence 가 있으면 {prefix:[모드], suffix:[모드]} (블록 없이 평평한 목록, 참고용 표).
 *   그 안의 tiers = [모드 iLvl, DropChance, 값, 영문 이름, 한글 이름]  (에센스는 에센스 이름)
 * 그룹에 destruction / soul / berserking / marksman / decay / chronomancy (영혼핵 6종)가 있으면 {prefix:[블록], suffix:[블록]} (기본 모드와 같은 블록 형식, 참고용 표).
 *   그 안의 tiers = [모드 iLvl, DropChance, 값, 영문 이름]
 * 이 파일은 스크립트가 덮어쓰므로 직접 고치지 말고 fetch_mod_data.py 의 설정(HIDDEN_WEIGHT_FIX, BLOCK_OVERRIDES 등)을 수정하세요. */
window.MODDATA=window.MODDATA||{};
"""


def read_existing_groups(path):
    """기존 mod-data.js 를 그룹별 원문(앞의 주석 + window.MODDATA.<id>={...};)으로 나눠 {id: 텍스트} 반환."""
    text = path.read_text(encoding="utf-8", errors="replace")
    marker = "window.MODDATA=window.MODDATA||{};"
    i = text.find(marker)
    rest = text[i + len(marker):] if i >= 0 else text
    out = OrderedDict()
    pos = 0
    for m in re.finditer(r"^window\.MODDATA\.(\w+)=\{", rest, re.M):
        if m.start() < pos:
            continue
        end = rest.find("\n};", m.end())
        if end < 0:
            break
        end += 3
        out[m.group(1)] = rest[pos:end].strip()
        pos = end
    return out


def load_group_from_chunk(chunk):
    """read_existing_groups 가 돌려준 그룹 원문(주석 + window.MODDATA.<id>={...};) → 그룹 dict (블록 사이 주석은 무시)."""
    i = chunk.index("window.MODDATA.")
    i = chunk.index("={", i) + 1
    body = chunk[i:].rstrip()
    if body.endswith(";"):
        body = body[:-1]
    return json.loads(re.sub(r"/\*.*?\*/", "", body, flags=re.S))


def armour_guess_weight(mid):
    if mid in ARMOUR_GUESS_WEIGHT:
        return ARMOUR_GUESS_WEIGHT[mid]
    for prefix, w in ARMOUR_GUESS_PREFIX:
        if mid.startswith(prefix):
            return w
    return None


def fix_armour_hidden_weights(group, refs, warn):
    """갑옷(힘+민첩+지능) 그룹의 weight 가 전부 1 인 모드를 보정 (규칙은 ARMOUR_* 설정 위 주석 참고). refs = 다른 갑옷 페이지 그룹 목록 (우선순위 순)."""
    ref_w = {}  # (모드 id, iLvl) -> weight (가장 먼저 나온 갑옷 페이지의 1 초과 값)
    for rg in refs:
        for gname in ("prefix", "suffix"):
            for block in rg.get(gname, []):
                for m in block:
                    if m.get("des"):
                        continue
                    for t in m["tiers"]:
                        if t[1] > 1:
                            ref_w.setdefault((m["id"], t[0]), t[1])
    for gname in ("prefix", "suffix"):
        for block in group[gname]:
            for bi, m in enumerate(block):
                if m.get("des") or any(t[1] != 1 for t in m["tiers"]):
                    continue
                changed = False
                for t in m["tiers"]:
                    w = ref_w.get((m["id"], t[0]))
                    if w is None:
                        w = armour_guess_weight(m["id"])
                        if w is None:
                            warn("%s: weight 가 숨김 값(1)인 모드, 다른 갑옷 페이지에도 없고 보정값도 없음: %s Lv%s" % (ARMOUR_HIDDEN_GROUP, m["id"], t[0]))
                            continue
                    t[1] = w
                    changed = True
                if changed:  # est 는 id 바로 뒤에 오도록 키 순서 유지
                    new = OrderedDict()
                    for k, v in m.items():
                        new[k] = v
                        if k == "id":
                            new["est"] = 1
                    block[bi] = new


def render_group(key, group, comment):
    extras = [name for name, _ in ALL_EXTRA if group.get(name) and any(group[name].get(g) for _, g in GEN_NAMES)]
    lines = ["/* %s */" % comment, "window.MODDATA.%s={" % key]
    for gi, (_, name) in enumerate(GEN_NAMES):
        blk_lines = []
        for block in group[name]:
            text = "[" + ",".join(json.dumps(m, ensure_ascii=False, separators=(",", ":")) for m in block) + "]"
            if any(m.get("est") and not m.get("des") for m in block):
                text = (ARMOUR_WEIGHT_COMMENT if key == ARMOUR_HIDDEN_GROUP else HIDDEN_WEIGHT_COMMENT) + "\n" + text
            blk_lines.append(text)
        lines.append('"%s":[' % name)
        lines.append(",\n".join(blk_lines))
        lines.append("]" + ("," if gi == 0 or extras else ""))
    for ei, ename in enumerate(extras):  # breach_otherworldly / essence / perfect_essence: {"prefix":[모드...],"suffix":[모드...]}
        lines.append('"%s":{' % ename)
        for gi, (_, name) in enumerate(GEN_NAMES):
            lines.append('"%s":[' % name)
            if ename in SOUL_KEYS:  # 영혼핵: 블록([모드, ...]) 목록
                lines.append(",\n".join("[" + ",".join(json.dumps(m, ensure_ascii=False, separators=(",", ":")) for m in b) + "]" for b in group[ename][name]))
            else:
                lines.append(",\n".join(json.dumps(m, ensure_ascii=False, separators=(",", ":")) for m in group[ename][name]))
            lines.append("]" + ("," if gi == 0 else ""))
        lines.append("}" + ("," if ei < len(extras) - 1 else ""))
    lines.append("};")
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────────────────
# 7. 실행
# ──────────────────────────────────────────────────────────────────────────
def norm_name(s):
    """대소문자·공백·_·-·괄호 차이를 무시하기 위한 정규화. 'Boots(str_dex)' -> 'boots_str_dex'"""
    s = s.strip().lower().replace("(", "_").replace(")", "").replace(" ", "_").replace("-", "_")
    return s.strip("_")


def select_targets(mode, names):
    """names 가 없으면 mode(0 전체 / 1 장비만) 기준. 있으면 카테고리 / 그룹 id / 페이지 이름으로 골라냄."""
    if not names:
        return list(EQUIPMENT) + ([] if mode == "1" else list(OTHERS))
    pool = list(EQUIPMENT) + list(OTHERS)
    cats = {norm_name(k): v for k, v in CATEGORIES.items()}
    targets = []
    added = set()

    def add(key, pages):
        if key not in added:
            added.add(key)
            targets.append((key, pages))

    for name in names:
        n = norm_name(name)
        before = len(targets)
        if n in cats:                                   # 카테고리
            for key, pages in pool:
                if key in cats[n]:
                    add(key, pages)
        else:
            for key, pages in pool:
                if norm_name(key) == n:                 # 그룹 id (Ring 등)
                    add(key, pages)
            if len(targets) == before:
                for key, pages in pool:
                    for s in pages:
                        if norm_name(s) == n:           # 페이지 이름 (Rings, Boots(str_dex) 등)
                            add(key, [s])
        if len(targets) == before and n not in added:
            print("알 수 없는 이름: %s (건너뜀)" % name)
    return targets


def main():
    ap = argparse.ArgumentParser(description="PoE2DB 모드 데이터 다운로드 + mod-data.js 변환")
    ap.add_argument("targets", nargs="*", metavar="MODE|NAME",
                    help="0 또는 생략 = 전체, 1 = 장비만 / 또는 카테고리·그룹·페이지 이름 (예: Jewellery Ring \"Boots(str_dex)\")")
    ap.add_argument("--use-cache", action="store_true", help="캐시가 있으면 다운로드하지 않고 캐시 사용")
    ap.add_argument("--only", nargs="+", metavar="NAME", help="그룹 id 또는 페이지 이름만 처리 (예: Rings Belts)")
    ap.add_argument("--overwrite", action="store_true", help="기존 mod-data.js 와 합치지 않고 이번에 받은 그룹만으로 새로 저장")
    ap.add_argument("--out", default=str(HERE / "mod-data.js"), help="출력 파일 경로")
    ap.add_argument("--cache-dir", default=str(HERE / "poe2db_cache"), help="캐시 폴더")
    ap.add_argument("--delay", type=float, default=1.0, help="다운로드 사이 대기 시간(초)")
    args = ap.parse_args()

    out_path = Path(args.out)
    cache_dir = Path(args.cache_dir)
    mode = "0"
    names = list(args.only or [])
    for t in args.targets:
        if t in ("0", "1"):
            mode = t
        else:
            names.append(t)
    targets = select_targets(mode, names)
    if not targets:
        print("처리할 대상이 없습니다. (이름을 확인하세요)")
        return 1

    slugs = []
    for _, pages in targets:
        for s in pages:
            if s not in slugs:
                slugs.append(s)
    print("모드: %s | 대상 그룹 %d개 / 페이지 %d개 x 2개 언어 | 캐시 사용: %s" % (
        ", ".join(names) if names else ("장비만" if mode == "1" else "전체"), len(targets), len(slugs), "예" if args.use_cache else "아니오(전부 다운로드)"))

    warnings = []
    warn = warnings.append
    failures = []      # 다운로드/읽기 실패 (있으면 저장 안 함)
    skipped = []       # 모드 데이터가 없는 비장비 페이지 (경고만)
    no_des = []        # 훼손된 속성 모드를 못 찾은 페이지
    equip_slugs = {s for _, pages in EQUIPMENT for s in pages}
    mv = {}            # (lang, slug) -> ModsView dict

    total = len(slugs) * 2
    n = 0
    for slug in slugs:
        for lang in ("us", "kr"):
            n += 1
            tag = "[%d/%d] %s/%s" % (n, total, lang, slug)
            try:
                text, src = get_page(lang, slug, cache_dir, args.use_cache, args.delay)
                data = parse_modsview(text)
                if data is None:
                    raise ValueError("ModsView 데이터를 찾지 못함")
                mv[(lang, slug)] = data
                print("%s ... %s (normal %d개)" % (tag, "캐시" if src == "cache" else "다운로드", len(data.get("normal") or [])))
            except Exception as e:  # 한 페이지 실패해도 나머지는 계속 받아서 캐시에 남김
                print("%s ... 실패: %s" % (tag, e))
                failures.append((lang, slug, str(e)))

    if failures:
        print("\n실패한 페이지 %d개:" % len(failures))
        for lang, slug, msg in failures:
            print("  - %s: %s" % (page_url(lang, slug), msg))
        print("mod-data.js 는 변경하지 않았습니다. 다시 실행하면(--use-cache) 실패한 페이지만 다시 받습니다.")
        return 1

    # 변환
    groups = []  # (key, group, comment)
    for key, pages in targets:
        label = key
        per_page = []
        extra_recs = OrderedDict((ek, []) for ek, _ in ALL_EXTRA)  # breach_otherworldly / essence / perfect_essence / 영혼핵 6종
        extra_seen = set()
        for idx, slug in enumerate(pages):
            lbl = "%s(%s)" % (key, slug)
            recs = page_records(mv[("us", slug)], mv[("kr", slug)], idx, warn, lbl)
            drecs = page_records(mv[("us", slug)], mv[("kr", slug)], idx, warn, lbl, "des")
            if not drecs:
                no_des.append(slug)
            per_page.append(recs + drecs)
            page_sigs = set()
            for ek, src in ALL_EXTRA:
                for r in extra_records(mv[("us", slug)], mv[("kr", slug)], src, idx, warn, "%s:%s" % (lbl, ek)):
                    sig = (ek, r["gen"], r["code"], r["fam"], r["level"], r["name"], r["us"][0], tuple(r["us"][1]))
                    if idx > 0 and sig in extra_seen:
                        continue  # 다른 페이지에 이미 있는 항목
                    page_sigs.add(sig)
                    extra_recs[ek].append(r)
            extra_seen |= page_sigs
        records = merge_page_records(per_page, warn, label)
        if not records:
            msg = "%s: 기본 모드(normal)가 없어 건너뜀 (%s)" % (key, ", ".join(pages))
            if all(s in equip_slugs for s in pages):
                print("오류: " + msg)
                print("mod-data.js 는 변경하지 않았습니다.")
                return 1
            skipped.append(msg)
            continue
        urls = ", ".join(page_url("us", s) for s in pages)
        group = build_group(records, warn, label)
        for ek, _ in ALL_EXTRA:
            if extra_recs[ek]:
                builder = build_soul if ek in SOUL_KEYS else build_extra
                group[ek] = builder(extra_recs[ek], warn, "%s:%s" % (label, ek))
        groups.append((key, group, "%s  (PoE2DB: %s)" % (key, urls)))

    # 갑옷(힘+민첩+지능) 숨김 weight 보정: 다른 갑옷 페이지는 이번에 받은 것을 우선, 없으면 기존 mod-data.js 에서 읽음
    for key, g, _ in groups:
        if key != ARMOUR_HIDDEN_GROUP:
            continue
        refs, existing = [], None
        for rk in ARMOUR_REF_GROUPS:
            rg = next((x for k, x, _ in groups if k == rk), None)
            if rg is None and out_path.exists():
                if existing is None:
                    existing = read_existing_groups(out_path)
                if rk in existing:
                    rg = load_group_from_chunk(existing[rk])
            if rg is None:
                warn("%s: 참조할 갑옷 페이지 %s 가 없음 (이번 실행에도, 기존 mod-data.js 에도 없음)" % (ARMOUR_HIDDEN_GROUP, rk))
            else:
                refs.append(rg)
        fix_armour_hidden_weights(g, refs, warn)

    # 저장
    new_chunks = OrderedDict((k, render_group(k, g, c)) for k, g, c in groups)
    kept = []
    full_run = not names and mode == "0"  # 전체를 받을 때는 합치지 않고 새로 씀
    if not args.overwrite and not full_run and out_path.exists():
        # 기존 mod-data.js 의 그룹은 그대로 두고, 이번에 받은 그룹만 교체/추가
        merged = OrderedDict()
        for k, chunk in read_existing_groups(out_path).items():
            if k in OBSOLETE_GROUPS and k not in new_chunks:
                continue  # 예전 합친 그룹은 버림
            if k in new_chunks:
                merged[k] = new_chunks.pop(k)
            else:
                merged[k] = chunk
                kept.append(k)
        merged.update(new_chunks)
        new_chunks = merged
    body = HEADER % datetime.date.today().isoformat() + "\n".join(new_chunks.values()) + "\n"
    if out_path.exists():
        cache_dir.mkdir(parents=True, exist_ok=True)
        bak = cache_dir / (out_path.name + ".bak")
        bak.write_text(out_path.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
    out_path.write_text(body, encoding="utf-8")

    # 요약
    print("\n저장 완료: %s (%d bytes, 이번에 받은 그룹 %d개)" % (out_path, len(body.encode("utf-8")), len(groups)))
    if kept:
        print("기존 그룹 유지: " + ", ".join(kept))
    for key, g, _ in groups:
        multi = [[m["id"] for m in b] for gname in ("prefix", "suffix") for b in g[gname] if len(b) > 1]
        cnt = {name: sum(1 for b in g[name] for m in b if not m.get("des")) for name in ("prefix", "suffix")}
        dcnt = sum(1 for gname in ("prefix", "suffix") for b in g[gname] for m in b if m.get("des"))
        line = "  %-18s 접두 %2d / 접미 %2d / 훼손 %2d" % (key, cnt["prefix"], cnt["suffix"], dcnt)
        ex = [(ek, sum((sum(len(b) for b in g[ek][n]) if ek in SOUL_KEYS else len(g[ek][n])) for n in ("prefix", "suffix"))) for ek, _ in ALL_EXTRA if ek in g]
        if ex:
            line += " | " + " / ".join("%s %d" % (ek, c) for ek, c in ex)
        if multi:
            line += " | 묶음 블록: " + " ; ".join("+".join(b) for b in multi)
        print(line)
    first = next(iter(mv.values()), None)
    if first is not None:
        print("\nModsView 키 (첫 페이지): " + ", ".join("%s(%d)" % (k, len(v)) if isinstance(v, list) else k for k, v in first.items()))
    if no_des:
        print("훼손된 속성 목록을 찾지 못한 페이지 %d개: %s" % (len(no_des), ", ".join(dict.fromkeys(no_des))))
    if skipped:
        print("\n건너뛴 페이지:")
        for s in skipped:
            print("  - " + s)
    if warnings:
        print("\n경고 %d건:" % len(warnings))
        for w in warnings[:60]:
            print("  - " + w)
        if len(warnings) > 60:
            print("  ... 외 %d건" % (len(warnings) - 60))
    return 0


if __name__ == "__main__":
    sys.exit(main())
