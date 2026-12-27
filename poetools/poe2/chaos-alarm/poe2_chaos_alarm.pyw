# -*- coding: utf-8 -*-
"""
PoE2 Mod Guard - 카오스 오브 옵션 감시기 (Windows 전용)

설치:
    pip install mss pillow winsdk customtkinter
    (선택) Tesseract 사용 시: pip install pytesseract  + kor 학습 데이터 설치

Windows 한국어 OCR 팩이 필요합니다 (관리자 PowerShell):
    Add-WindowsCapability -Online -Name "Language.OCR~~~ko-KR~0.0.1.0"

실행:
    poe2_chaos_alarm.pyw 더블클릭 (콘솔 창 없음). 오류는 poe2_chaos_alarm_error.log에 기록됩니다.

* 게임은 '창 모드(전체 창 모드)'로 실행해야 경고 창이 게임 위에 표시됩니다.
"""
import array
import asyncio
import ctypes
import ctypes.wintypes
import io
import json
import math
import os
import queue
import re
import threading
import time
import tkinter as tk
import customtkinter as ctk
import wave
from difflib import SequenceMatcher
from tkinter import ttk, messagebox, filedialog

# 좌표를 실제 픽셀 기준으로 맞추기 위한 DPI 설정 (tkinter 생성 전에 호출)
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import mss
from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageTk

try:
    import winsound
except ImportError:
    winsound = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "poe2_chaos_alarm.json")
SESSION_LOG_DIR = os.path.join(BASE_DIR, "log")  # 감시 세션마다 읽은 옵션을 파일 하나씩 저장


def log_exc(*_args):
    import traceback
    try:
        with open(os.path.join(BASE_DIR, "poe2_chaos_alarm_error.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S]\n") + traceback.format_exc() + "\n")
    except Exception:
        pass
def log_alert(source, hits):
    """어느 감지가 알림 창을 띄웠는지 기록"""
    try:
        now = time.time()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + f".{int(now * 1000) % 1000:03d}"
        with open(os.path.join(BASE_DIR, "poe2_chaos_alarm.log"), "a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {source}: " + " | ".join(text for _, text in hits) + "\n")
    except Exception:
        log_exc()


FONT = "Malgun Gothic"
GOLD = "#4f8cff"
BG = "#1f2023"
WHITE = "#ffffff"
TEXT = "#1d1d1f"
MUTED = "#8e8e93"
FIELD = "#f3f3f6"
WIN_W = 290
VEIL_SECONDS = 4      # 클릭 차단 화면이 자동으로 풀리는 시간
CARD_SECONDS = 20     # 안내 카드가 자동으로 닫히는 시간
RECENT_MAX = 10       # 아래 화살표로 보여줄 최근 필터 옵션 개수
REGION_MAX = 10       # 목록에 저장할 기존 영역 개수
REGION_SAME_PX = 5    # 좌표·크기 차이가 모두 이 픽셀 이하면 같은 영역으로 저장
MOVE_PX = 15          # 마우스가 이 거리(픽셀) 이상 이동하면 경고 해제
ANCHORS = ("요구사항", "요구", "requirements", "requires")


GUARD_MAX_SECONDS = 1.0  # 판독 중 차단이 이보다 길어지면 강제로 해제 (갇힘 방지)


CHANGE_LEVEL = 96   # 글자 밝기 기준으로 이 값보다 크게 달라진 픽셀만 셈
CHANGE_PIXELS = 6   # 그런 픽셀이 이 개수 이상이면 화면이 바뀐 것으로 판단 (숫자 하나만 바뀌어도 넘는 값)


def text_level(img):
    """글자 판독에 쓰는 밝기만 남김 (글자보다 어두운 배경의 움직임은 모두 0이 됨)"""
    r, g, b = img.split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b).point(
        lambda v: 0 if v <= TEXT_LO else 255 if v >= TEXT_HI else (v - TEXT_LO) * 255 // (TEXT_HI - TEXT_LO))


def screen_changed(a, b):
    """text_level 화면 두 장을 비교해, 글자가 바뀔 만한 변화만 감지"""
    if a.size != b.size:
        return True
    return sum(ImageChops.difference(a, b).histogram()[CHANGE_LEVEL + 1:]) >= CHANGE_PIXELS


# 수치가 깨진 흔적: 원문자·괄호문자(①, ㈕ 등)·한자(町 등)이거나 '+' 뒤에 숫자가 없음
BROKEN_RE = re.compile(r"[\u2460-\u24ff\u3200-\u33ff\u3400-\u9fff]|\+(?!\s*[\d(\[])|\d\s*[가-힣]\s*/?\s*[0Oo](?=$|\s*(?:증가|감소|를|률))")


# '0%'가 통째로 다른 글자로 읽힌 흔적 (예: 2쏘%, 2쬐6, 2匿, 4CM, 4096). 옵션 이름과 무관하게 수치 자리만 봄
_PCT_END = r"(?=$|\s*(?:증가|감소|를|률))"
ZERO_PCT_RES = tuple(re.compile(r"(?<![\d.])([1-9])" + body + _PCT_END) for body in (
    r"\s*[가-힣\u3400-\u9fff]\s*[%6]",        # 한글·한자 + % (%가 6으로 읽히기도 함)
    r"\s*(?:[\u3400-\u9fff]|CM)(?:\s*[%6])?",     # 한자·CM은 뒤에 %가 없어도 깨진 것
    r"096"))
REGEN_RE = re.compile(r"(1초마다.*?(?<![\d.])\d\d)(\d)(?=\s*재생)")  # 소수점 누락 (12.2 → 122)
LONE_NUM_RE = re.compile(r"^\s*\+\s*(\d+)\s*%?\s*$")  # 옵션 이름 없이 수치만 읽힌 줄


def is_garbled(t):
    return bool(REGEN_RE.search(t) or LONE_NUM_RE.match(t) or any(r.search(t) for r in ZERO_PCT_RES))


# ───────────────────────────── OCR ─────────────────────────────
class OCR:
    """Windows 내장 OCR(우선) 또는 Tesseract. read(img) -> [(text, (x, y, w, h))]"""

    def __init__(self):
        self.backend = None
        self.err = ""
        self._tl = threading.local()
        self._reread_cache = {}  # 같은 그림의 깨진 줄은 다시 판독하지 않고 이전 결과를 사용
        try:
            from winsdk.windows.media.ocr import OcrEngine
            from winsdk.windows.globalization import Language
            from winsdk.windows.graphics.imaging import (
                SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode)
            eng = OcrEngine.try_create_from_language(Language("ko"))
            if eng is None:
                raise RuntimeError("Windows 한국어 OCR 팩이 설치되어 있지 않습니다.")
            self._eng, self._SB = eng, SoftwareBitmap
            self._BPF, self._BAM = BitmapPixelFormat, BitmapAlphaMode
            self.backend = "windows"
            return
        except Exception as e:
            self.err = str(e)
        try:
            import pytesseract
            pytesseract.get_tesseract_version()
            self._pt = pytesseract
            self.backend = "tesseract"
        except Exception as e:
            self.err += " / " + str(e)

    def read(self, img, skip=None):
        if self.backend == "windows":
            raw = self._read_win
        elif self.backend == "tesseract":
            raw = self._read_tess
        else:
            return []
        lines = build_lines(raw(img))
        retries = 0
        # '요구 사항' 줄까지(아이템 이름 등)는 옵션이 아니므로 다시 읽지 않음
        top = min((r[1] + r[3] for t, r in lines if "사항" in norm(t) or ("레벨" in t and ":" in t)), default=0)
        for i, (text, rect) in enumerate(lines):
            if (retries < 6 and rect[1] + rect[3] / 2 > top and (BROKEN_RE.search(text) or is_garbled(text))
                    and not (skip and skip(rect))):  # 버릴 설명 문구는 다시 읽지 않음
                retries += 1
                lines[i] = (self._reread(raw, img, text, rect), rect)
        return lines

    def _reread(self, raw, img, text, rect):
        """수치가 특수문자로 깨진 줄(예: '+60' → '+㈕')만 잘라 크기를 바꿔 다시 읽음.
        끝까지 온전히 읽히지 않으면 처음 읽은 글을 그대로 둠"""
        x, y, w, h = (int(v) for v in rect)
        lone = LONE_NUM_RE.match(text)
        left = 8 * h if lone else h  # 이름이 빠진 줄은 왼쪽을 넓게 잘라 이름까지 다시 읽음
        crop = img.crop((max(0, x - left), max(0, y - h // 2),
                         min(img.width, x + w + 2 * h), min(img.height, y + h + h // 2)))
        crop = ImageOps.expand(crop, border=max(1, h), fill="white")
        name = norm(text.split("+")[0])
        key = (text, crop.size, crop.tobytes())
        cached = self._reread_cache.get(key)
        if cached is not None:
            return cached
        if len(self._reread_cache) >= 200:
            self._reread_cache.clear()
        # 크기만 바꿔서 안 되면, 살짝 흐리게(blur) 해서 획 모양을 바꿔 한 번 더 시도
        for k, blur in ((0.5, 0), (0.75, 0), (1.5, 0), (1.25, 0), (0.6, 0), (0.9, 0),
                        (1.0, 1.0), (0.75, 0.7), (1.5, 1.5)):
            big = crop.resize((max(1, int(crop.width * k)), max(1, int(crop.height * k))), Image.LANCZOS)
            if blur:
                big = big.filter(ImageFilter.GaussianBlur(blur))
            read = " ".join(t for t, _ in build_lines(raw(big)))
            if is_garbled(read):  # 추측 보정보다 제대로 읽힌 결과를 먼저 찾음
                continue
            got = clean_text(read)  # '%' 오인식은 보정한 뒤 판정
            if lone:  # 같은 수치 앞에 이름이 붙어 읽혔을 때만 채택
                same = re.match(rf"\D+\+\s*{lone.group(1)}(?!\d)", got)
            else:
                same = SequenceMatcher(None, name, norm(got.split("+")[0])).ratio() >= 0.8
            if not BROKEN_RE.search(got) and re.search(r"\d", got) and same:
                self._reread_cache[key] = got
                return got
        self._reread_cache[key] = text
        return text

    def _read_win(self, img):
        loop = getattr(self._tl, "loop", None)
        if loop is None:
            loop = self._tl.loop = asyncio.new_event_loop()
        rgba = img.convert("RGBA")

        async def run():
            bmp = self._SB(self._BPF.RGBA8, rgba.width, rgba.height, self._BAM.STRAIGHT)
            try:
                bmp.copy_from_buffer(rgba.tobytes())
            except Exception:
                from winsdk.windows.storage.streams import DataWriter
                dw = DataWriter()
                dw.write_bytes(rgba.tobytes())
                bmp = self._SB.create_copy_from_buffer(
                    dw.detach_buffer(), self._BPF.RGBA8, rgba.width, rgba.height, self._BAM.STRAIGHT)
            res = await self._eng.recognize_async(bmp)
            out = []
            for ln in res.lines:
                for w in ln.words:
                    r = w.bounding_rect
                    out.append((w.text, (r.x, r.y, r.width, r.height)))
            return out

        return loop.run_until_complete(run())

    def _read_tess(self, img):
        d = self._pt.image_to_data(img, lang="kor+eng", config="--psm 11",
                                   output_type=self._pt.Output.DICT)
        return [(t, (d["left"][i], d["top"][i], d["width"][i], d["height"][i]))
                for i, t in enumerate(d["text"]) if t.strip() and float(d["conf"][i]) >= 30]


def build_lines(words):
    """단어들을 같은 행으로 묶고, 간격이 크게 벌어진 곳에서 끊어 '줄'을 만든다.
    (OCR이 멀리 떨어진 글자를 한 줄로 합쳐도 영향을 받지 않도록)"""
    rows = []
    for w in sorted(words, key=lambda w: w[1][1] + w[1][3] / 2):
        cy = w[1][1] + w[1][3] / 2
        if rows and abs(cy - rows[-1][0]) <= 0.5 * min(w[1][3], rows[-1][1]):
            r = rows[-1]
            r[2].append(w)
            r[0] = (r[0] * (len(r[2]) - 1) + cy) / len(r[2])
            r[1] = min(r[1], w[1][3])
        else:
            rows.append([cy, w[1][3], [w]])
    lines = []
    for _cy, h, ws in rows:
        ws.sort(key=lambda w: w[1][0])
        seg = [ws[0]]
        for w in ws[1:] + [None]:
            if w is None or w[1][0] - (seg[-1][1][0] + seg[-1][1][2]) > 2.2 * h:
                x0 = min(v[1][0] for v in seg)
                y0 = min(v[1][1] for v in seg)
                x1 = max(v[1][0] + v[1][2] for v in seg)
                y1 = max(v[1][1] + v[1][3] for v in seg)
                lines.append((" ".join(v[0] for v in seg), (x0, y0, x1 - x0, y1 - y0)))
                if w is not None:
                    seg = [w]
            else:
                seg.append(w)
    return lines


TEXT_LO, TEXT_HI = 70, 150  # 이 밝기 이하는 배경, 이상은 글자 (뒤 그림이 남으면 LO를 올림)


UNDERLINE_PX = 18  # 가로로 이 길이 이상 이어진 얇은 선은 밑줄로 보고 지움 (글자 획은 이보다 짧음)


def remove_underline(mx):
    """키워드 밑줄(예: '회생') 때문에 OCR이 단어를 놓치지 않도록, 길고 얇은 가로선만 지움"""
    on = mx.point(lambda v: 255 if v >= 80 else 0)
    def spread(im, op, sign):  # 1px씩 옮기는 대신 옮기는 폭을 2배씩 늘려 계산 (결과는 같고 훨씬 빠름)
        n = 1
        while n < UNDERLINE_PX:
            step = min(n, UNDERLINE_PX - n)
            im = op(im, ImageChops.offset(im, sign * step, 0))
            n += step
        return im
    run = spread(on, ImageChops.darker, -1)  # 오른쪽으로 계속 이어지는 시작점
    line = spread(run, ImageChops.lighter, 1)  # 시작점을 선 전체 길이로 복원
    thick = ImageChops.darker(ImageChops.offset(on, 0, 2), ImageChops.offset(on, 0, -2))
    # 위아래가 함께 차 있는 곳(굵은 면)은 남기고, 선의 번진 가장자리까지 함께 지움
    thin = ImageChops.subtract(line, thick).filter(ImageFilter.MaxFilter(3))
    return ImageChops.subtract(mx, thin)


def prep(img):
    """OCR 정확도를 높이기 위한 전처리: 색깔 글자(파란 옵션 등)도 가장 밝은 채널 기준으로 밝게 만든 뒤
    반전해서 '밝은 배경 + 검은 글자'로 바꾼다 (윈도우 OCR은 어두운 배경의 파란 글자를 잘 못 읽음)."""
    r, g, b = img.split()
    mx = ImageChops.lighter(ImageChops.lighter(r, g), b)
    # 반투명 툴팁 뒤로 비치는 아이콘·숫자는 글자보다 어두우므로 배경으로 지움
    # (금색 옵션처럼 덜 밝은 글자가 뒤 그림과 섞여 오인식되는 것 방지)
    mx = mx.point(lambda v: 0 if v <= TEXT_LO else 255 if v >= TEXT_HI else (v - TEXT_LO) * 255 // (TEXT_HI - TEXT_LO))
    return ImageOps.invert(remove_underline(mx))  # 흑백 1채널로 두어 확대 시간을 줄임


def center_column(lines, scale):
    """툴팁 글은 모두 가운데 정렬이므로, 가장 많은 줄이 모여 있는 중심선을 찾아
    그 선에서 벗어난 글자(툴팁 뒤로 비쳐 보이는 인벤토리 숫자 등)는 버린다."""
    if len(lines) < 3:
        return lines
    hs = sorted(l[1][3] for l in lines)
    tol = max(45 * scale, 2.5 * hs[len(hs) // 2])

    def cx(l):
        return l[1][0] + l[1][2] / 2

    def members(a):
        return [l for l in lines if abs(cx(l) - cx(a)) <= tol]
    best = max(lines, key=lambda a: (len(members(a)), sum(len(l[0]) for l in members(a))))
    mem = members(best)
    cs = sorted(cx(l) for l in mem)
    axis = cs[len(cs) // 2]
    kept = [l for l in lines if abs(cx(l) - axis) <= tol]
    # 같은 높이에서 바로 옆에 붙은 조각(밑줄 단어가 따로 읽힌 경우)은 원래 줄에 다시 이어 붙임
    for f in sorted((l for l in lines if l not in kept), key=lambda l: l[1][0]):
        fx, fy, fw, fh = f[1]
        for i, (t, (x, y, w, h)) in enumerate(kept):
            if abs((fy + fh / 2) - (y + h / 2)) <= 0.7 * h and -0.3 * h <= fx - (x + w) <= 1.5 * h:
                y0 = min(y, fy)
                kept[i] = (f"{t} {f[0]}", (x, y0, fx + fw - x, max(y + h, fy + fh) - y0))
                break
    return kept


# ─────────────────────── 설명 문구 제외 ───────────────────────
G_MIN = [math.ceil(0.40 * v) for v in range(256)]  # 빨강 값에 따른 초록·파랑의 허용 범위
G_MAX = [int(0.70 * v) for v in range(256)]
B_MAX = [int(0.45 * v) for v in range(256)]


def is_flavor(img):
    """주황색 설명 문구(고유 아이템 하단 코멘트)인지 판단: 밝은 픽셀의 절반 이상이 주황색이면 True
    (금색 옵션은 초록 성분이 더 많아 제외되지 않음)"""
    r, g, b = img.split()
    lit = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v >= 100 else 0)
    bad = ImageChops.lighter(ImageChops.subtract(r.point(G_MIN), g), ImageChops.subtract(g, r.point(G_MAX)))
    bad = ImageChops.lighter(bad, ImageChops.subtract(b, r.point(B_MAX)))  # 0인 픽셀만 주황색
    orange = ImageChops.darker(lit, bad.point(lambda v: 0 if v else 255))
    return orange.histogram()[255] > 0.5 * lit.histogram()[255]


# ─────────────────────── 하이라이트 감지 ───────────────────────
HL_PAD = 8  # 드래그가 조금 어긋나도 테두리가 들어오도록 사방에 두는 여유(px)


def fixed_slot():
    """화폐 탭 가운데 아이템 칸 [x, y, w, h]. 1920x1080 기준 좌표를 주 모니터 높이에 맞춰 환산
    (보관함은 화면 왼쪽에 붙어 있고 UI 크기는 화면 높이에 비례)"""
    k = ctypes.windll.user32.GetSystemMetrics(1) / 1080
    p = HL_PAD
    return [round(v * k) for v in (291 - p, 363 - p, 86 + 2 * p, 167 + 2 * p)]


def is_highlighted(img):
    """필터에 걸린 칸에는 금색 테두리 선이 생김. 금색 픽셀이 길게 이어진 가로·세로 선이 2개 이상이면 True
    (커서가 일부를 가려도 나머지 선으로 판단)"""
    r, g, b = img.split()
    mask = ImageChops.multiply(r.point(lambda v: 255 if v > 180 else 0), g.point(lambda v: 255 if v > 140 else 0))
    mask = ImageChops.multiply(mask, ImageChops.subtract(r, b).point(lambda v: 255 if v > 60 else 0))
    w, h = mask.size
    found = 0
    for size in ((w, 1), (1, h)):  # 열마다 / 행마다 금색 비율
        hits = [v > 255 * 0.6 for v in mask.resize(size, Image.BOX).tobytes()]
        found += sum(x and not y for x, y in zip(hits, [False] + hits))  # 붙어 있는 줄은 선 1개
    return found >= 2


# ───────────────────────── 규칙 / 매칭 ─────────────────────────
def norm(s):
    return re.sub(r"\s+", "", s).lower()


def is_anchor(text):
    n = norm(text)
    if any(a in n for a in ANCHORS) or "사항" in n or ("레벨" in text and ":" in text):
        return True
    return len(n) >= 3 and find_kw("요구사항", n) >= 0  # OCR 오인식은 유사 일치로 허용


def has_tooltip(lines):
    """툴팁이 실제로 떠 있는지 판단: 툴팁에는 항상 '요구 사항' 줄이 있으므로,
    그 줄이 없으면 툴팁이 아니라 게임 화면 글자로 보고 버림"""
    return any(is_anchor(t) for t, _ in lines)


def clean_text(t):
    """OCR이 자주 틀리는 글자를 바로잡음:
    '%' 기호는 '0/0' 또는 '여/0'처럼 읽히고(예: 10% → 100/0, 40% → 4여/0),
    구분선은 줄 앞뒤의 '-'로 읽힘 (음수 앞의 '-'는 유지)"""
    # %가 글자로 깨진 경우 (예: 10% → 1에0, 1町0)
    t = re.sub(r"(?<=\d)\s*[가-힣\u3400-\u9fff]\s*/?\s*[0Oo](?=$|\s*(?:증가|감소|를|률))", "0%", t)
    t = re.sub(r"(?<=\d)여(?=\s*/\s*[0Oo])", "00", t)
    t = re.sub(r"(?<=\d)\s*[0Oo]\s*/\s*[0Oo](?!\d)", "%", t)
    for r in ZERO_PCT_RES:
        t = r.sub(r"\g<1>0%", t)
    t = REGEN_RE.sub(r"\1.\2", t)
    # 수치 뒤에 붙는 범위 표시 제거 (예: +11(11-15)% → +11%)
    t = re.sub(r"(?<=\d)\s*\(\s*\d+(?:\.\d+)?\s*[-–—~]\s*\d+(?:\.\d+)?\s*\)", "", t)
    t = re.sub(r"(?<=%)\s*률(?=\s|$)", "를", t)  # 조사 '를'이 '률'로 읽힘 (예: 17%률 → 17%를)
    t = re.sub(r"^[\s\-–—_|]+(?=\D)|[\s\-–—_|]+$", "", t)
    return t.strip()


def display_lines(lines):
    """읽은 텍스트 칸에 보여줄 줄: 실제로 검사하는 옵션만 (고정 옵션, 아이템 이름·종류 제외)"""
    ls = [(clean_text(t), r) for t, r in lines]
    return [l for l in mods_only(drop_implicit(ls)) if l[0]]


def mods_only(lines):
    """표시용: '요구 사항' 줄 위쪽(아이템 이름, 종류, 기본 속성 등)은 빼고 그 아래 옵션 줄만 남김.
    '요구 사항' 줄을 찾지 못하면 그대로 둠"""
    anchors = [l for l in lines if is_anchor(l[0])]
    if not anchors:
        return lines
    a = min(anchors, key=lambda l: l[1][1])
    ay = a[1][1] + a[1][3] * 1.5  # 같은 줄에 이어진 조각(요구 능력치 등)도 함께 제외
    return [l for l in lines if l[1][1] + l[1][3] / 2 > ay]


# 수치 범위 표기: "정신력 +[43-50]" (구분자는 - ~ 모두 허용). 앞에 +를 붙이면 + 수치만, 뒤에 %를 붙이면 % 수치만 일치
RANGE_RE = re.compile(r"^(.*?)\s*([+\-])?\s*\[\s*(\d+)\s*[-~–]\s*(\d+)\s*\]\s*(%)?$")
MIN_RE = re.compile(r"^(.*?)\s*(\+)?\s*(?:>=|≥)\s*(\d+)\s*(%)?$")
NUM_RE = re.compile(r"(\+?)(\d+)(?:\.\d+)?(%?)")  # 부호, 수치, % 여부


def parse_rules(text):
    """한 줄에 하나. 예) '민첩'  /  '마나 최대치 >=40'  /  '모든 근접 스킬 레벨 >=3'  /  '정신력 +[43-50]'"""
    rules = []
    for raw in (p for ln in text.splitlines() for p in ln.split(",")):  # 줄바꿈 또는 쉼표로 구분
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        rg = RANGE_RE.match(raw)
        if rg and rg.group(1).strip():
            lo, hi = sorted((int(rg.group(3)), int(rg.group(4))))
            rules.append({"raw": raw, "kw": rg.group(1).strip(), "min": lo, "max": hi,
                          "plus": rg.group(2) == "+", "pct": bool(rg.group(5))})
            continue
        m = MIN_RE.match(raw)
        if m and m.group(1).strip():
            rules.append({"raw": raw, "kw": m.group(1).strip(), "min": int(m.group(3)),
                          "plus": bool(m.group(2)), "pct": bool(m.group(4))})
        else:
            rules.append({"raw": raw, "kw": raw, "min": None})
    return rules


def find_kw(kw, line):
    i = line.find(kw)
    if i >= 0:
        return i + len(kw)
    n = len(kw)
    if n == 2:  # 두 글자 옵션(지능 등): 한 글자가 틀려도, 바로 뒤에 수치(+10 등)가 이어지면 일치로 봄
        for s in range(len(line) - 2):
            w, nx = line[s:s + 2], line[s + 2]
            if nx in "+-0123456789" and sum(a == b for a, b in zip(kw, w)) >= 1:
                return s + 2
        return -1
    if n < 3:
        return -1
    best, bi = 0.0, -1
    kd = re.sub(r"\D", "", kw)  # 옵션 이름에 숫자가 있으면(예: '정신력 +4') 그 숫자는 유사 일치로 넘기지 않고 정확히 같아야 함
    for s in range(0, max(1, len(line) - n + 1)):
        if kd and re.sub(r"\D", "", line[s:s + n]) != kd:
            continue
        r = SequenceMatcher(None, kw, line[s:s + n]).ratio()
        if r > best:
            best, bi = r, s
    return bi + n if best >= 0.8 else -1  # OCR 오인식 보정


def drop_implicit(lines):
    """고정 옵션(요구 사항 줄 바로 아래 구분선 블록)은 검사에서 제외.
    '요구 사항' 줄 아래로 구분선(줄 간격이 넓은 곳)이 2개 이상이면 첫 블록을 고정 옵션으로 본다."""
    ls = sorted(lines, key=lambda l: l[1][1])
    ai = next((i for i, l in enumerate(ls) if "사항" in norm(l[0]) or ("레벨" in l[0] and ":" in l[0])), None)
    if ai is None:
        return lines
    rest = ls[ai:]

    def cy(l):
        return l[1][1] + l[1][3] / 2
    gaps = [cy(rest[i + 1]) - cy(rest[i]) for i in range(len(rest) - 1)]
    if len(gaps) < 2:
        return lines
    # 같은 블록 안의 일반 줄 간격(같은 줄에 붙은 조각은 제외)보다 눈에 띄게 넓은 간격만 구분선으로 인정.
    # 고정 옵션이 없는 아이템에서 첫 번째 일반 옵션이 고정 옵션으로 오인되어 빠지는 일을 막기 위해,
    # 구분선이 분명하지 않으면 아무것도 빼지 않음 (불필요한 알림이 옵션을 놓치는 것보다 낫기 때문)
    inblock = min((g for g in gaps[1:] if g > 0.5 * rest[0][1][3]), default=None)
    if inblock is None:
        return lines
    nxt = next((i for i in range(1, len(gaps)) if gaps[i] >= 1.2 * inblock), None)
    if nxt is None:
        return lines
    drop = {id(l) for l in rest[1:nxt + 1]}
    return [l for l in lines if id(l) not in drop]


def evaluate(rules, lines):
    hits = []
    for r in rules:
        kw = norm(r["kw"])
        for text, _ in lines:
            n = norm(text)
            end = find_kw(kw, n)
            if end < 0:
                continue
            if r["min"] is not None:
                nums = list(NUM_RE.finditer(n))
                if not nums:
                    continue
                m = next((m for m in nums if m.start(2) >= end), nums[0])  # 옵션 이름 뒤의 첫 수치
                value = int(m.group(2))
                if value < r["min"] or (r.get("max") is not None and value > r["max"]):
                    continue
                if (r["plus"] and not m.group(1)) or (r["pct"] and not m.group(3)):
                    continue
            hits.append((r["raw"], text))
            break
    return hits


# ─────────────────────── 툴팁 자동 감지 ───────────────────────
def detect_tooltip(lines, screen_h, cursor=None, hints=()):
    """툴팁의 글자는 모두 가운데 정렬이라는 점을 이용:
    같은 중심선에 세로로 이어진 줄 묶음을 후보로 만들고,
    '요구 사항' 줄 / 사용자가 입력한 옵션 / 마우스와의 거리로 점수를 매겨 가장 그럴듯한 것을 고른다."""
    scale = max(0.5, screen_h / 1080)
    hs = sorted(l[1][3] for l in lines)
    hm = hs[len(hs) // 2] if hs else 0  # 글자 높이 중앙값
    tol = max(45 * scale, 2.5 * hm)
    keys = [norm(h) for h in hints if h]

    def cx(l):
        return l[1][0] + l[1][2] / 2

    def has(l, ks):
        n = norm(l[0])
        return any(k in n for k in ks)

    best, best_score, seen = None, -1e9, set()
    for i, a in enumerate(lines):
        col = sorted((j for j, l in enumerate(lines) if abs(cx(l) - cx(a)) <= tol),
                     key=lambda j: lines[j][1][1])
        pos = col.index(i)
        lo = hi = pos

        def near(u, v):
            a_, b_ = lines[col[u]][1], lines[col[v]][1]
            return b_[1] - (a_[1] + a_[3]) <= max(1.5 * max(a_[3], b_[3]), 22 * scale)
        while lo > 0 and near(lo - 1, lo):
            lo -= 1
        while hi < len(col) - 1 and near(hi, hi + 1):
            hi += 1
        grp = tuple(col[lo:hi + 1])
        if grp in seen:
            continue
        seen.add(grp)
        gl = [lines[j] for j in grp]
        score = min(len(gl), 12)
        anchored = any(has(l, ANCHORS) for l in gl)
        if anchored:
            score += 100
        nhit = sum(has(l, keys) for l in gl) if keys else 0
        score += 5 * nhit
        if len(gl) < 3 and not anchored and not nhit:
            continue
        x0 = min(l[1][0] for l in gl)
        y0 = min(l[1][1] for l in gl)
        x1 = max(l[1][0] + l[1][2] for l in gl)
        y1 = max(l[1][1] + l[1][3] for l in gl)
        if cursor:
            dx = max(x0 - cursor[0], 0, cursor[0] - x1)  # 마우스와 박스 가장자리 사이 거리
            dy = max(y0 - cursor[1], 0, cursor[1] - y1)
            score -= 40 * min(math.hypot(dx, dy) / screen_h, 1.5)
        if score > best_score:
            padx, pady = 28 * scale, 14 * scale
            cs = sorted(cx(l) for l in gl)
            axis = cs[len(cs) // 2]  # 가운데 정렬된 글줄들의 중심선
            half = max(axis - x0, x1 - axis)
            w_box = max(2 * (half + padx), 450 * scale)  # 최소 너비: 더 긴 옵션이 떠도 잘리지 않을 만큼
            best_score = score
            best = (int(axis - w_box / 2), int(y0 - pady), int(w_box), int(y1 - y0 + 2 * pady))
    return best


# ─────────────────────────── 사운드 ───────────────────────────
CHIMES = {  # 이름: (음 목록 (주파수, 시작, 길이), 감쇠)
    "차임": (((659.25, 0.0, 0.55), (880.0, 0.16, 0.85)), 4.5),
    "벨": (((1046.5, 0.0, 1.3), (1568.0, 0.0, 1.0)), 3.2),
    "삑삑": (((1000.0, 0.0, 0.12), (1000.0, 0.2, 0.12)), 6.0),
    "알람": (((784.0, 0.0, 0.2), (988.0, 0.18, 0.2), (1175.0, 0.36, 0.5)), 5.0),
}
SYS_SOUNDS = {"윈도우 알림": "SystemAsterisk", "윈도우 경고": "SystemExclamation", "윈도우 오류": "SystemHand"}
FILE_SOUND = "내 파일…"
SOUND_CHOICES = list(CHIMES) + list(SYS_SOUNDS) + [FILE_SOUND]


def make_chime(volume, kind="차임"):
    notes, decay = CHIMES.get(kind, CHIMES["차임"])
    sr = 22050
    n = int(sr * (max(s0 + d for _, s0, d in notes) + 0.05))
    buf = [0.0] * n
    for f, start, dur in notes:
        s0 = int(sr * start)
        for i in range(int(sr * dur)):
            if s0 + i >= n:
                break
            t = i / sr
            env = min(1.0, t / 0.03) * math.exp(-t * decay)
            buf[s0 + i] += (math.sin(2 * math.pi * f * t) * 0.6 +
                            math.sin(2 * math.pi * f * 2 * t) * 0.12) * env
    peak = max(abs(v) for v in buf) or 1
    scale = 32767 * 0.7 * max(0.0, min(1.0, volume)) / peak
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(int(v * scale).to_bytes(2, "little", signed=True) for v in buf))
    return bio.getvalue()


def scale_wav(path, volume):
    """사용자가 고른 wav 파일에 볼륨을 적용 (16비트 PCM만 조절)"""
    with wave.open(path, "rb") as w:
        params, data = w.getparams(), w.readframes(w.getnframes())
    if params.sampwidth == 2:
        f = max(0.0, min(1.0, volume))
        a = array.array("h")
        a.frombytes(data)
        data = array.array("h", (int(v * f) for v in a)).tobytes()
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setparams(params)
        w.writeframes(data)
    return bio.getvalue()


def no_activate(win, through=False):
    """클릭은 받되 게임 창의 포커스는 빼앗지 않도록 설정"""
    try:
        win.update_idletasks()
        u = ctypes.windll.user32
        hwnd = u.GetParent(win.winfo_id()) or win.winfo_id()
        style = u.GetWindowLongW(hwnd, -20)
        u.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080 | (0x20 if through else 0))  # NOACTIVATE | TOOLWINDOW | (TRANSPARENT)
    except Exception:
        pass


def fade(win, target, step, cur=0.0):
    try:
        cur = min(target, cur + step)
        win.attributes("-alpha", cur)
        if cur < target:
            win.after(16, lambda: fade(win, target, step, cur))
    except tk.TclError:
        pass


def vk_name(vk):
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return f"Num{vk - 0x60}"
    try:
        u = ctypes.windll.user32
        ext = (1 << 24) if vk in (0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E) else 0
        buf = ctypes.create_unicode_buffer(64)
        if u.GetKeyNameTextW((u.MapVirtualKeyW(vk, 0) << 16) | ext, buf, 64):
            return buf.value
    except Exception:
        pass
    return f"0x{vk:02X}"


def hk_text(hk):
    if not hk:
        return "없음"
    mod, vk = hk
    pre = "".join(n + " + " for b, n in ((1, "Ctrl"), (2, "Alt"), (4, "Shift")) if mod & b)
    return pre + vk_name(vk)


def has_new_line(old, new):
    """new(옵션 줄 목록) 안에 old에는 없는 줄이 있으면 True (OCR 오차를 감안해 유사한 줄은 같은 줄로 봄)"""
    return any(not any(SequenceMatcher(None, a, b).ratio() >= 0.85 for b in old) for a in new)


def game_active():
    """지금 사용 중인(맨 앞) 창이 PoE2인지 확인. 창 제목 또는 실행 파일 이름으로 판단"""
    try:
        u = ctypes.WinDLL("user32")
        k = ctypes.WinDLL("kernel32")
        u.GetForegroundWindow.restype = ctypes.wintypes.HWND
        k.OpenProcess.restype = ctypes.wintypes.HANDLE
        hwnd = ctypes.wintypes.HWND(u.GetForegroundWindow())
        buf = ctypes.create_unicode_buffer(260)
        u.GetWindowTextW(hwnd, buf, 260)
        if buf.value.strip() == "Path of Exile 2":
            return True
        pid = ctypes.wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = ctypes.wintypes.HANDLE(k.OpenProcess(0x1000, False, pid.value))  # QUERY_LIMITED_INFORMATION
        if not h.value:
            return False
        try:
            n = ctypes.wintypes.DWORD(260)
            ok = k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
            return bool(ok) and buf.value.rsplit("\\", 1)[-1].lower().startswith("pathofexile")
        finally:
            k.CloseHandle(h)
    except Exception:
        log_exc()
        return True  # 확인할 수 없으면 감시를 계속함


# ───────────────────────── 클릭 차단 ─────────────────────────
class ClickBlocker(threading.Thread):
    """화면을 창으로 덮지 않고 마우스 훅으로 클릭·휠만 막음 (커서는 게임이 그대로 그림)"""
    DOWN = {0x201: 0x202, 0x204: 0x205, 0x207: 0x208, 0x20B: 0x20C}  # 누름: 뗌

    def __init__(self, on_blocked):
        super().__init__(daemon=True)
        self.on_blocked = on_blocked
        self.guard_until = 0.0  # 이 시각까지 차단 (시간이 지나면 저절로 풀림)
        self.veil_until = 0.0
        self.failed = False

    def run(self):
        try:
            W = ctypes.wintypes
            u = ctypes.WinDLL("user32")
            k = ctypes.WinDLL("kernel32")
            proc_t = ctypes.WINFUNCTYPE(W.LPARAM, ctypes.c_int, W.WPARAM, W.LPARAM)
            u.SetWindowsHookExW.restype = W.HHOOK
            u.SetWindowsHookExW.argtypes = [ctypes.c_int, proc_t, W.HINSTANCE, W.DWORD]
            u.CallNextHookEx.restype = W.LPARAM
            u.CallNextHookEx.argtypes = [W.HHOOK, ctypes.c_int, W.WPARAM, W.LPARAM]
            u.WindowFromPoint.restype = W.HWND
            u.WindowFromPoint.argtypes = [W.POINT]
            u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
            k.GetModuleHandleW.restype = W.HMODULE
            eaten = set()  # 막은 누름의 짝(뗌)만 막아야 버튼이 눌린 채로 남지 않음

            def own_window(lp):  # 이 프로그램의 창(안내 카드 등)은 클릭 허용
                pt = ctypes.cast(lp, ctypes.POINTER(W.POINT)).contents
                pid = W.DWORD()
                u.GetWindowThreadProcessId(u.WindowFromPoint(pt), ctypes.byref(pid))
                return pid.value == os.getpid()

            def proc(code, msg, lp):
                try:
                    if code == 0 and msg != 0x200:  # 이동은 항상 통과
                        if msg in eaten:
                            eaten.discard(msg)
                            return 1
                        if (msg in self.DOWN or msg in (0x20A, 0x20E)) \
                                and time.time() < max(self.guard_until, self.veil_until) and not own_window(lp):
                            if msg in self.DOWN:
                                eaten.add(self.DOWN[msg])
                                if msg == 0x201:
                                    self.on_blocked()
                            return 1
                except Exception:
                    log_exc()
                return u.CallNextHookEx(None, code, msg, lp)

            self.proc = proc_t(proc)
            if not u.SetWindowsHookExW(14, self.proc, k.GetModuleHandleW(None), 0):  # WH_MOUSE_LL
                self.failed = True
                return
            msg = W.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        except Exception:
            self.failed = True
            log_exc()


# ───────────────────────── 감시 스레드 ─────────────────────────
class Monitor(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.stop_ev = threading.Event()

    def run(self):
        sct = mss.mss()
        cache = {}  # 마지막으로 읽은 화면과 결과
        sent = 0.0
        while not self.stop_ev.is_set():
            t0 = time.time()
            live = self.app.live
            wait = 0.005
            try:
                if not game_active():  # 게임을 보고 있지 않으면 캡처·판독을 쉼
                    cache.clear()
                    self.app.q.put(("release",))
                    wait = 0.2
                else:
                    if live["slot"]:  # 하이라이트는 글자 판독보다 먼저 확인
                        x, y, w, h = live["slot"]
                        img = self.app.grab(sct, {"left": x, "top": y, "width": w, "height": h})
                        self.app.q.put(("hl", is_highlighted(img)))
                        wait = 0.01
                    if not live["region"]:
                        self.stop_ev.wait(wait)
                        continue
                    guard = live["guard"] and bool(live["rules"])

                    def on_change():
                        cache["guarding"] = True
                        self.app.q.put(("guard",))
                    lines = self.app.read_region(sct, live["region"], live["extra"], cache,
                                                 on_change if guard else None)
                    fresh = lines is not None
                    if fresh:
                        cache["lines"] = lines
                    # 화면이 그대로면 이전 결과를 0.05초마다 다시 전달 (옵션 수 확인·설정 변경 반영)
                    if fresh or t0 - sent >= 0.05:
                        lines = cache.get("lines", [])
                        hits = evaluate(live["rules"], drop_implicit(lines))
                        self.app.q.put(("scan", lines, hits))
                        sent = t0
                    # 판독한 화면이 그대로인 것을 확인한 뒤에 차단 해제 (경고가 있으면 위에서 먼저 전달됨)
                    if not fresh and cache.pop("guarding", False):
                        self.app.q.put(("release",))
                    wait = max(wait, live["interval"] / 1000 - (time.time() - t0))
            except Exception as e:
                cache.clear()
                self.app.q.put(("release",))
                self.app.q.put(("error", str(e)))
                wait = 0.2
            self.stop_ev.wait(wait)


# ───────────────────────────── 앱 ─────────────────────────────
class App:
    def __init__(self):
        self.ocr = OCR()
        self.q = queue.Queue()
        self.monitor = None
        self.blocker = ClickBlocker(lambda: self.q.put(("pulse",)))
        self.blocker.start()
        self.alert_open = False
        self.busy = False
        self.hk = False
        self.alert_t = 0.0
        self.alert_sig = None
        self.card = None
        self.suppressed = []  # 이미 확인한 감지 값 (툴팁이 사라졌다 다시 떠도 다시 알리지 않음)
        self.roll_count = 0    # 확인한 옵션 수 (카오스 오브를 쓸 때마다 바뀐 옵션 구성을 1개로 셈)
        self.roll_last = None  # 마지막으로 센 옵션 구성
        self.roll_cand = None  # 새로 바뀐 것으로 보이는 옵션 구성 (연속 2번 같게 읽히면 확정)
        self.alert_wins = []
        self.guard_timer = None
        self.live = {}
        self.capturing = False
        self.hk_btns = {}
        self.opt_win = None
        self.user_size = False   # 사용자가 창 크기를 직접 조절했는지
        self.maxi = False        # 최대화 상태
        self.restore_geo = None
        self.min_h_px = 0
        self.win_rect = None     # 이 프로그램 창이 화면에서 차지하는 영역 (자기 글자를 다시 읽지 않기 위함)
        cfg = self.load()
        self.slot = fixed_slot()  # 하이라이트를 볼 아이템 칸
        self.v_hl = None
        self.hl_count, self.hl_latch, self.hl_hold = 0, False, 0.0
        hk = cfg.get("hotkeys", {})
        self.hotkeys = {n: (tuple(hk[n]) if hk.get(n) else None) for n in ("hk_auto", "hk_manual")}

        ctk.set_appearance_mode("light")
        self.root = ctk.CTk()
        self.root.title("PoE2 Mod Guard")
        self.root.report_callback_exception = log_exc
        self.region = cfg.get("region")
        self.win_pos = cfg.get("win_pos")  # 마지막으로 종료한 창 위치 [x, y]
        self.regions = cfg.get("region_history", [])  # 기존에 사용한 영역 목록 (최신순)
        if self.region:
            self.remember_region(self.region)
        ex = cfg.get("extra", 0)
        self.v_extra = tk.IntVar(value=0 if ex in (250, 80) else ex)
        self.v_interval = tk.IntVar(value=cfg.get("interval_ms", 0))
        self.v_need = tk.IntVar(value=cfg.get("need", 1))
        self.v_sound = tk.BooleanVar(value=cfg.get("sound", True))
        self.v_vol = tk.DoubleVar(value=cfg.get("volume", 0.5))
        self.v_block = tk.BooleanVar(value=cfg.get("block", True))
        self.v_guard = tk.BooleanVar(value=cfg.get("guard", False))
        self.guard_pause = 0.0
        self.v_show = tk.BooleanVar(value=False)  # 항상 체크 해제 상태로 시작
        self.v_snd = tk.StringVar(value=cfg.get("sound_kind", "차임"))
        self._snd_prev = self.v_snd.get()
        self.sound_file = cfg.get("sound_file", "")
        self.ov_region = None
        self.v_hl = tk.BooleanVar(value=False)  # 항상 체크 해제 상태로 시작
        self.history = cfg.get("filter_history", [])  # 최근 필터 옵션 묶음 (최신순)
        self.recent_win = None
        self.build(cfg.get("rules", ""))
        self.remember_rules()
        self.frameless()
        self.sync()
        for v in (self.v_extra, self.v_interval, self.v_need, self.v_sound, self.v_vol, self.v_block, self.v_guard, self.v_hl):
            v.trace_add("write", lambda *_: self.sync())
        self.rules_txt.bind("<KeyRelease>", lambda _e: self.sync())
        for v in (self.v_show, self.v_extra):
            v.trace_add("write", lambda *_: self.refresh_overlay())
        self.root.after(600, self.refresh_overlay)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        if not self.ocr.backend:
            messagebox.showwarning("OCR 사용 불가", "OCR 엔진을 찾지 못했습니다.\n\n" + self.ocr.err)
        self.poll()
        threading.Thread(target=self.hotkey_loop, daemon=True).start()

    # ── 설정 ──
    def load(self):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def save(self):
        try:  # 현재 창 위치 기록 (최대화 중이면 복원될 위치, 최소화 중이면 이전 값 유지)
            if self.maxi and self.restore_geo:
                self.win_pos = [self.restore_geo[2], self.restore_geo[3]]
            else:
                x, y = self.root.winfo_x(), self.root.winfo_y()
                if x > -10000 and y > -10000:
                    self.win_pos = [x, y]
        except Exception:
            pass
        d = {"win_pos": self.win_pos, "region": self.region, "extra": self.v_extra.get(), "interval_ms": self.v_interval.get(),
             "need": self.v_need.get(), "sound": self.v_sound.get(), "volume": self.v_vol.get(),
             "block": self.v_block.get(), "guard": self.v_guard.get(), "rules": self.get_rules().strip(),
             "show_region": self.v_show.get(), "filter_history": self.history, "region_history": self.regions,
             "hl_mode": self.v_hl.get(), "sound_kind": self.v_snd.get(), "sound_file": self.sound_file,
             "hotkeys": {n: (list(v) if v else None) for n, v in self.hotkeys.items()}}
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def sync(self):
        """감시 스레드가 읽는 값을 갱신 (Tk 변수를 스레드에서 직접 읽지 않기 위함)"""
        def g(v, d):
            try:
                return v.get()
            except Exception:
                return d
        hl = self.v_hl is not None and g(self.v_hl, False)
        if not hl:
            self.hl_count, self.hl_latch = 0, False
        self.live = {"slot": self.slot if hl else None, "region": self.region, "extra": max(0, g(self.v_extra, 0)),
                     "interval": max(0, g(self.v_interval, 0)),
                     "need": max(1, g(self.v_need, 1)),
                     "guard": g(self.v_guard, False),
                     "rules": parse_rules(self.get_rules()) if hasattr(self, "rules_txt") else []}

    # ── UI ──
    def font(self, size=13, bold=False):
        return ctk.CTkFont(family=FONT, size=size, weight="bold" if bold else "normal")

    def btn(self, parent, text, cmd, primary=False, small=False):
        return ctk.CTkButton(
            parent, text=text, command=cmd, font=self.font(12 if small else 14, primary),
            fg_color=TEXT if primary else "#ececf0", hover_color="#3a3a3c" if primary else "#dedee3",
            text_color=WHITE if primary else TEXT, corner_radius=8 if small else 10,
            height=28 if small else 36, width=0 if small else 140)

    def head(self, parent, text):
        ctk.CTkLabel(parent, text=text, font=self.font(12), text_color=MUTED, anchor="w"
                     ).pack(fill="x", pady=(12, 3))

    def row(self, parent):
        r = ctk.CTkFrame(parent, fg_color="transparent")
        r.pack(fill="x", pady=1)
        return r

    def num(self, parent, var, width=56):
        return ctk.CTkEntry(parent, textvariable=var, width=width, height=30, justify="center",
                            font=self.font(13), fg_color=FIELD, border_width=0, text_color=TEXT, corner_radius=8)

    def switch(self, parent, text, var):
        return ctk.CTkCheckBox(parent, text=text, variable=var, font=self.font(13), text_color=TEXT,
                               fg_color=TEXT, hover_color="#3a3a3c", border_color="#c7c7cc", border_width=2,
                               checkmark_color=WHITE, width=24, checkbox_width=20, checkbox_height=20, corner_radius=6)

    def get_rules(self):
        return "" if self._ph else self.rules_txt.get("1.0", "end")

    def _ph_show(self, _e=None):
        if not self.rules_txt.get("1.0", "end").strip():
            self.rules_txt.delete("1.0", "end")
            self.rules_txt.insert("1.0", "민첩\n마나 최대치 >=40")
            self.rules_txt.configure(text_color=MUTED)
            self._ph = True
            self.sync()

    def _ph_hide(self, _e=None):
        if self._ph:
            self.rules_txt.delete("1.0", "end")
            self.rules_txt.configure(text_color=TEXT)
            self._ph = False

    # ── 최근 필터 옵션 ──
    def remember_rules(self):
        """현재 입력된 필터 옵션 전체를 하나의 항목으로 최근 목록 맨 앞에 기록"""
        now = self.get_rules().strip()
        if parse_rules(now):
            self.history = list(dict.fromkeys([now] + self.history))[:RECENT_MAX]

    def close_recent(self):
        if self.recent_win is not None:
            self.recent_win.destroy()
            self.recent_win = None

    def open_recent(self):
        if not self.history:
            return
        box = self.rules_txt
        w = self.recent_win = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        lb = self.recent_lb = tk.Listbox(
            w, font=(FONT, 10), height=len(self.history), bg=WHITE, fg=TEXT, selectbackground="#dedee3",
            selectforeground=TEXT, activestyle="none", relief="solid", bd=1, highlightthickness=0, takefocus=0)
        lb.pack(fill="both", expand=True)
        lb.insert("end", *(", ".join(r["raw"] for r in parse_rules(h)) for h in self.history))
        lb.selection_set(0)

        def click(e):
            self.pick_recent(lb.nearest(e.y))
            return "break"
        lb.bind("<ButtonPress-1>", click)
        lb.bind("<Motion>", lambda e: self.select_recent(lb.nearest(e.y)))  # 커서를 댄 항목을 선택
        w.update_idletasks()
        w.geometry(f"{box.winfo_width()}x{w.winfo_reqheight()}"
                   f"+{box.winfo_rootx()}+{box.winfo_rooty() + box.winfo_height()}")
        no_activate(w)

    def select_recent(self, i):
        self.recent_lb.selection_clear(0, "end")
        self.recent_lb.selection_set(i)

    def delete_recent(self, i):
        """항목을 최근 목록에서 삭제. 목록은 펼친 채로 두고, 남은 항목이 없으면 닫음"""
        del self.history[i]
        self.save()
        if not self.history:
            self.close_recent()
            return
        lb = self.recent_lb
        lb.delete(i)
        lb.configure(height=lb.size())
        self.select_recent(min(i, lb.size() - 1))
        lb.update_idletasks()
        self.recent_win.geometry(f"{self.recent_win.winfo_width()}x{lb.winfo_reqheight()}")

    def pick_recent(self, i):
        """고른 항목으로 입력 칸 전체를 교체"""
        value = self.history[i]
        self.close_recent()
        self._ph_hide()
        box = self.rules_txt
        box.delete("1.0", "end")
        box.insert("1.0", value)
        box.mark_set("insert", "end-1c")
        box.see("insert")
        self.sync()

    def on_rules_key(self, e):
        if self.recent_win is None:
            # 마지막 줄에서 아래 화살표를 누르면 목록 표시 (그 외에는 평소처럼 커서 이동)
            box = self.rules_txt
            if e.keysym == "Down" and not e.state & 0x5 and box.index("insert lineend") == box.index("end-1c"):
                self.open_recent()
                return "break"
            return None
        lb = self.recent_lb
        i = lb.curselection()[0]
        if e.keysym in ("Up", "Down"):
            i = (i + (1 if e.keysym == "Down" else -1)) % lb.size()
            self.select_recent(i)
        elif e.keysym in ("Delete", "KP_Delete"):
            self.delete_recent(i)
        elif e.keysym in ("Return", "KP_Enter"):
            self.pick_recent(i)
        else:
            self.close_recent()
            if e.keysym != "Escape":
                return None  # 다른 키는 그대로 입력
        return "break"

    def fit(self):
        self.root.update_idletasks()
        try:
            sc = self.root._get_window_scaling()
        except Exception:
            sc = 1
        self.min_h_px = self.root.winfo_reqheight()
        if self.user_size or self.maxi:  # 사용자가 조절한 크기는 유지 (필요한 최소 높이보다 작을 때만 늘림)
            if not self.maxi and self.root.winfo_height() < self.min_h_px:
                self.root.wm_geometry(f"{self.root.winfo_width()}x{self.min_h_px}")
            return
        self.root.geometry(f"{WIN_W}x{int(self.min_h_px / sc)}")

    def toggle_adv(self):
        if self.adv.winfo_ismapped():
            self.adv.pack_forget()
            self.lbl_adv.configure(text="고급  ▸")
        else:
            self.adv.pack(fill="x")
            self.lbl_adv.configure(text="고급  ▾")
        self.fit()

    def build(self, rules_text):
        root = self.root
        root.configure(fg_color=WHITE)
        root.resizable(True, True)
        self.titlebar()
        body = ctk.CTkFrame(root, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=(0, 14))

        r = self.row(body)
        r.pack_configure(pady=(12, 1))
        ctk.CTkLabel(r, text="영역", font=self.font(12), text_color=MUTED).pack(side="left", padx=(0, 8))
        self.switch(r, "표시", self.v_show).pack(side="left")
        self.btn(r, "수동", lambda: self.begin("manual", False), small=True).pack(side="right")
        self.btn(r, "자동 감지", lambda: self.begin("auto", False), small=True).pack(side="right", padx=(0, 6))
        self.btn_regions = self.btn(r, "목록", self.open_regions, small=True)
        self.btn_regions.pack(side="right", padx=(0, 6))

        r = self.row(body)
        r.pack_configure(pady=(10, 1))
        self.switch(r, "판독 중 클릭 차단", self.v_guard).pack(side="left")
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(fill="x", pady=(8, 3))
        ctk.CTkLabel(r, text="필터", font=self.font(12), text_color=MUTED).pack(side="left")
        self._ph = False
        self.rules_txt = ctk.CTkTextbox(body, height=54, font=self.font(13), fg_color=FIELD, text_color=TEXT,
                                        corner_radius=10, border_width=0, activate_scrollbars=False)
        self.rules_txt.pack(fill="x")
        self.rules_txt.insert("1.0", rules_text)
        self.rules_txt.bind("<FocusIn>", self._ph_hide)
        self.rules_txt.bind("<FocusOut>", self._ph_show)
        self._ph_show()
        self.rules_txt.bind("<KeyPress>", self.on_rules_key)
        self.rules_txt.bind("<FocusOut>", lambda _e: self.root.after(150, self.close_recent))
        root.bind("<ButtonPress-1>", lambda _e: self.close_recent(), add="+")
        self.log = ctk.CTkTextbox(body, height=80, font=self.font(12), fg_color=FIELD, text_color=TEXT,
                                  corner_radius=10, border_width=0, activate_scrollbars=True, wrap="word",
                                  state="disabled")
        self.log.pack(fill="both", expand=True, pady=(8, 0))  # 창을 키우면 읽은 텍스트 칸도 함께 커짐
        r = self.row(body)
        self.lbl_count = ctk.CTkLabel(r, text="본 옵션  0개", font=self.font(12), text_color=TEXT)
        self.lbl_count.pack(side="left")
        self.btn(r, "초기화", self.reset_count, small=True).pack(side="right")

        r = self.row(body)
        r.pack_configure(pady=(12, 1))
        self.switch(r, "소리", self.v_sound).pack(side="left")
        self.menu_snd = ctk.CTkOptionMenu(
            r, values=SOUND_CHOICES, variable=self.v_snd, command=self.on_snd, width=96, height=28,
            font=self.font(12), dropdown_font=self.font(12), fg_color=FIELD, button_color=FIELD,
            button_hover_color="#e6e6ea", text_color=TEXT, dropdown_fg_color=WHITE, dropdown_text_color=TEXT,
            dropdown_hover_color="#ececf0", corner_radius=8)
        self.menu_snd.pack(side="right")
        sld = ctk.CTkSlider(r, from_=0.05, to=1.0, variable=self.v_vol, width=64, height=14,
                            progress_color=TEXT, button_color=TEXT, button_hover_color="#3a3a3c",
                            fg_color="#d1d1d6")
        sld.pack(side="right", padx=(0, 8))
        # 볼륨 바를 놓았을 때 변경된 볼륨으로 소리 재생
        sld.bind("<ButtonRelease-1>", lambda _e: self.root.after(30, self.play_chime) if winsound else None, add="+")
        r = self.row(body)
        self.switch(r, "클릭 차단", self.v_block).pack(side="left")
        self.btn(r, "미리보기", self.preview_alert, small=True).pack(side="right")

        self.btn_run = self.btn(body, "시작", self.toggle, primary=True)
        self.btn_run.pack(fill="x", pady=(14, 4))
        self.lbl_status = ctk.CTkLabel(body, text="", font=self.font(12), text_color=MUTED)  # 오류가 있을 때만 표시

        self.lbl_adv = ctk.CTkButton(body, text="고급  ▸", command=self.toggle_adv, font=self.font(12),
                                     fg_color="transparent", hover_color="#f0f0f3", text_color=MUTED,
                                     width=0, height=24, anchor="w")
        self.lbl_adv.pack(anchor="w", pady=(6, 0))
        self.adv = ctk.CTkFrame(body, fg_color="transparent")
        r = self.row(self.adv)
        self.switch(r, "하이라이트 감지", self.v_hl).pack(side="left")
        r = self.row(self.adv)
        ctk.CTkLabel(r, text="최소 일치", font=self.font(12), text_color=TEXT).pack(side="left")
        self.num(r, self.v_need, 40).pack(side="left", padx=(6, 0))
        r = ctk.CTkFrame(self.adv, fg_color="transparent")
        r.pack(fill="x", pady=(2, 2))
        ctk.CTkLabel(r, text="아래 여유", font=self.font(12), text_color=TEXT).pack(side="left")
        self.num(r, self.v_extra, 40).pack(side="left", padx=(6, 8))
        ctk.CTkLabel(r, text="간격(ms)", font=self.font(12), text_color=TEXT).pack(side="left")
        self.num(r, self.v_interval, 40).pack(side="left", padx=6)
        self.btn(r, "읽기", self.read_once, small=True).pack(side="right")
        self.fit()
        self.add_grip()

    def titlebar(self):
        """기본 제목 표시줄 대신 직접 그린 표시줄: [제목 ......  옵션  최소화  닫기]"""
        root = self.root
        bar = ctk.CTkFrame(root, fg_color=WHITE, corner_radius=0)
        bar.pack(fill="x")
        ttl = ctk.CTkLabel(bar, text="PoE2 Mod Guard", font=self.font(12), text_color=MUTED)
        ttl.pack(side="left", padx=(18, 0))

        def icon(glyph, cmd, hover, close=False):
            b = ctk.CTkButton(bar, text=glyph, command=cmd, width=38, height=36, corner_radius=0,
                              font=ctk.CTkFont(family="Segoe MDL2 Assets", size=12),
                              fg_color="transparent", hover_color=hover, text_color=TEXT)
            if close:
                b.bind("<Enter>", lambda _e: b.configure(text_color=WHITE), add="+")
                b.bind("<Leave>", lambda _e: b.configure(text_color=TEXT), add="+")
            b.pack(side="right")
            return b
        icon("\uE8BB", self.on_close, "#e81123", True)   # 닫기
        self.btn_max = icon("\uE922", self.toggle_max, "#ececf0")  # 최대화 / 이전 크기로
        icon("\uE921", self.minimize, "#ececf0")         # 최소화
        icon("\uE713", self.open_options, "#ececf0")     # 옵션

        off = {}

        def start(e):
            off["x"], off["y"] = e.x_root - root.winfo_x(), e.y_root - root.winfo_y()

        def move(e):
            root.wm_geometry(f"+{e.x_root - off['x']}+{e.y_root - off['y']}")
        for w in (bar, ttl):
            w.bind("<ButtonPress-1>", start, add="+")
            w.bind("<B1-Motion>", move, add="+")

    def scaling(self):
        try:
            return self.root._get_window_scaling()
        except Exception:
            return 1

    def add_grip(self):
        """오른쪽 아래 모서리를 끌어 창 크기 조절"""
        root = self.root
        grip = tk.Label(root, text="◢", font=(FONT, 10), fg="#c7c7cc", bg=WHITE, cursor="size_nw_se")
        grip.place(relx=1.0, rely=1.0, anchor="se")
        grip.lift()
        st = {}

        def start(e):
            st["x"], st["y"] = e.x_root, e.y_root
            st["w"], st["h"] = root.winfo_width(), root.winfo_height()

        def move(e):
            if self.maxi or "x" not in st:
                return
            w = max(int(WIN_W * self.scaling()), st["w"] + e.x_root - st["x"])
            h = max(self.min_h_px, st["h"] + e.y_root - st["y"])
            root.wm_geometry(f"{w}x{h}")
            self.user_size = True
        grip.bind("<ButtonPress-1>", start)
        grip.bind("<B1-Motion>", move)

    def toggle_max(self):
        """최대화 / 이전 크기로 (제목 표시줄이 없는 창이라 작업 영역 크기에 직접 맞춤)"""
        root = self.root
        try:
            if self.maxi:
                self.maxi = False
                w, h, x, y = self.restore_geo
                root.wm_geometry(f"{w}x{h}+{x}+{y}")
                self.btn_max.configure(text="\uE922")
                return
            self.restore_geo = (root.winfo_width(), root.winfo_height(), root.winfo_x(), root.winfo_y())
            r = ctypes.wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
            self.maxi = True
            root.wm_geometry(f"{r.right - r.left}x{r.bottom - r.top}+{r.left}+{r.top}")
            self.btn_max.configure(text="\uE923")
        except Exception:
            log_exc()

    def hwnd(self):
        u = ctypes.windll.user32
        return u.GetParent(self.root.winfo_id()) or self.root.winfo_id()

    def minimize(self):
        try:
            ctypes.windll.user32.ShowWindow(self.hwnd(), 6)  # SW_MINIMIZE
        except Exception:
            log_exc()

    def frameless(self):
        """제목 표시줄을 없애고 화면 중앙에 배치, 작업 표시줄에는 계속 표시"""
        root = self.root
        root.overrideredirect(True)
        try:
            sc = root._get_window_scaling()
        except Exception:
            sc = 1
        root.update_idletasks()
        w, h = int(WIN_W * sc), root.winfo_reqheight()
        x, y = (root.winfo_screenwidth() - w) // 2, (root.winfo_screenheight() - h) // 2
        try:  # 저장된 위치가 현재 화면 안에 있으면 그 위치에서 시작
            px, py = self.win_pos
            vl, vt, vw, vh = self.virtual_rect()
            if vl <= px <= vl + vw - 100 and vt <= py <= vt + vh - 60:
                x, y = int(px), int(py)
        except Exception:
            pass
        root.wm_geometry(f"+{x}+{y}")

        def taskbar():
            try:
                u = ctypes.windll.user32
                hw = self.hwnd()
                u.SetWindowLongW(hw, -20, (u.GetWindowLongW(hw, -20) & ~0x80) | 0x40000)  # APPWINDOW
                root.withdraw()
                root.after(30, root.deiconify)
            except Exception:
                log_exc()
        root.after(300, taskbar)

    def set_status(self, s=""):
        """오류가 있을 때만 표시하고, 비어 있으면 숨김"""
        if s:
            self.lbl_status.configure(text=s)
            if not self.lbl_status.winfo_ismapped():
                self.lbl_status.pack(after=self.btn_run)
                self.fit()
        elif self.lbl_status.winfo_ismapped():
            self.lbl_status.pack_forget()
            self.fit()

    def hide_overlay(self):
        if self.ov_region is not None:
            try:
                self.ov_region.destroy()
            except Exception:
                pass
            self.ov_region = None

    def refresh_overlay(self):
        """현재 감시 중인 범위(영역 + 아래 여유)를 화면에 테두리로 표시. 클릭은 통과하며,
        테두리는 읽는 범위 바깥에 그려 OCR에 영향을 주지 않음"""
        self.hide_overlay()
        if not self.region or self.busy:
            return
        try:
            if not self.v_show.get():
                return
            try:
                extra = max(0, int(self.v_extra.get()))
            except Exception:
                extra = 0
            x, y, w, h = self.region
            m = 4
            W, H = w + 2 * m, h + extra + 2 * m
            ov = tk.Toplevel(self.root)
            ov.overrideredirect(True)
            ov.attributes("-topmost", True)
            ov.configure(bg="#010101")
            ov.attributes("-transparentcolor", "#010101")
            ov.geometry(f"{W}x{H}{x - m:+d}{y - m:+d}")
            cv = tk.Canvas(ov, bg="#010101", highlightthickness=0)
            cv.pack(fill="both", expand=True)
            cv.create_rectangle(1, 1, W - 1, H - 1, outline=GOLD, width=2)
            no_activate(ov, True)
            self.ov_region = ov
        except Exception:
            log_exc()

    def set_log(self, lines):
        text = "\n".join(t for t, _ in display_lines(lines))
        if text == getattr(self, "_log_text", None):  # 내용이 같으면 건드리지 않음 (드래그한 선택이 풀려 깜빡이는 것 방지)
            return
        self._log_text = text
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("1.0", text)
        self.log.configure(state="disabled")

    # ── 화면 읽기 ──
    @staticmethod
    def grab(sct, rect):
        s = sct.grab(rect)
        return Image.frombytes("RGB", s.size, s.bgra, "raw", "BGRX")

    def read_region(self, sct, region, extra, cache=None, on_change=None):
        """cache를 주면, 화면이 이전과 같을 때 OCR을 생략하고 None을 돌려줌"""
        mon = sct.monitors[0]
        x, y, w, h = region
        h += extra
        x0, y0 = max(x, mon["left"]), max(y, mon["top"])
        x1 = min(x + w, mon["left"] + mon["width"])
        y1 = min(y + h, mon["top"] + mon["height"])
        if x1 - x0 < 10 or y1 - y0 < 10:
            return []
        raw = self.grab(sct, {"left": x0, "top": y0, "width": x1 - x0, "height": y1 - y0})
        if cache is not None:
            key = (raw.tobytes(), x0, y0, raw.size, self.win_rect)
            if key == cache.get("key"):
                return None
            level = text_level(raw)
            old, prev = cache.get("key"), cache.get("level")  # 마지막으로 판독한 화면과 비교
            if prev is not None and old[1:] == key[1:] and not screen_changed(prev, level):
                return None
            if on_change:
                on_change()
        img = prep(raw)
        k = 2 if (x1 - x0) < 1800 else 1
        if k > 1:
            img = img.resize((img.width * k, img.height * k), Image.LANCZOS)
        def flavor(rect):  # 확대한 그림의 좌표 → 원본 색 그림의 좌표
            x, y, w, h = (v / k for v in rect)
            return is_flavor(raw.crop((int(x), int(y), int(x + w), int(y + h))))
        lines = [(t, (x0 + bx / k, y0 + by / k, bw / k, bh / k)) for t, (bx, by, bw, bh) in self.ocr.read(img, flavor)]
        wr = self.win_rect  # 이 프로그램 창 위에 있는 글자는 제외 (로그 글자를 다시 읽는 순환 방지)
        if wr:
            lines = [l for l in lines
                     if not (wr[0] <= l[1][0] + l[1][2] / 2 <= wr[2] and wr[1] <= l[1][1] + l[1][3] / 2 <= wr[3])]
        lines = center_column(lines, max(0.5, mon["height"] / 1080))
        lines = [(clean_text(t), r) for t, r in lines]
        lines = [l for l in lines if l[0]]
        # 주황색 설명 문구는 글만 비움 (위치는 남겨야 고정 옵션의 구분선 판단이 유지됨)
        lines = [("" if is_flavor(raw.crop((int(x - x0), int(y - y0), int(x - x0 + w), int(y - y0 + h)))) else t,
                  (x, y, w, h)) for t, (x, y, w, h) in lines]
        if cache is not None:
            cache["level"] = level
            cache["key"] = key  # 판독에 성공한 화면만 기억
        return lines if has_tooltip(lines) else []  # 툴팁이 인지되지 않으면 읽은 글자를 모두 버림

    def read_once(self):
        if not self.region:
            return messagebox.showinfo("안내", "먼저 영역을 설정해 주세요.")
        if not self.ocr.backend:
            return
        def work():
            try:
                lines = self.read_region(mss.mss(), self.region, self.v_extra.get())
                self.q.put(("scan_once", lines))
            except Exception as e:
                self.q.put(("error", str(e)))
        threading.Thread(target=work, daemon=True).start()

    # ── 영역 설정 ──
    def remember_region(self, region):
        """영역을 목록 맨 앞에 기록 (거의 같은 영역은 하나로 합침)"""
        region = list(region)
        others = [r for r in self.regions if any(abs(a - b) > REGION_SAME_PX for a, b in zip(r, region))]
        self.regions = [region] + others[:REGION_MAX - 1]

    def open_regions(self):
        """저장된 기존 영역 목록을 버튼 아래에 표시. 고르면 그 영역을 사용"""
        menu = tk.Menu(self.root, tearoff=0, font=(FONT, 10))
        current = tk.IntVar(value=self.regions.index(self.region) if self.region in self.regions else -1)
        for i, (x, y, w, h) in enumerate(self.regions):
            menu.add_radiobutton(label=f"{i + 1}.  {w}×{h}  (x {x}, y {y})", variable=current, value=i,
                                 command=lambda r=list(self.regions[i]): self.pick_region(r))
        if not self.regions:
            menu.add_command(label="저장된 영역 없음", state="disabled")
        b = self.btn_regions
        try:
            menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())
        finally:
            menu.grab_release()

    def pick_region(self, region):
        if not (self.busy or self.alert_open):
            self.set_region(region)

    def set_region(self, region):
        self.region = list(region)
        self.remember_region(region)
        self.sync()
        self.save()
        self.refresh_overlay()
        if not self.v_show.get():
            self.flash_region()

    def virtual_rect(self):
        with mss.mss() as s:
            m = s.monitors[0]
            return m["left"], m["top"], m["width"], m["height"]

    def hotkey_loop(self):
        """사용자가 지정한 단축키(자동 감지/수동 지정)와 경고 해제 키를 확인합니다.
        게임 포커스를 빼앗지 않도록 키 상태만 확인합니다."""
        try:
            st = ctypes.windll.user32.GetAsyncKeyState
        except Exception:
            return
        prev = {}
        pt = ctypes.wintypes.POINT()
        origin = None  # 경고 해제 기준이 되는 마우스 위치
        while True:
            if self.alert_open and time.time() - self.alert_t > 0.4:  # 뜨는 순간의 움직임은 무시
                try:
                    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
                    if origin is None:
                        origin = (pt.x, pt.y)
                    elif math.hypot(pt.x - origin[0], pt.y - origin[1]) >= MOVE_PX:
                        self.q.put(("alert_key",))
                        origin = None
                except Exception:
                    origin = None
            else:
                origin = None
            items = []  # Esc / Enter / Space로는 경고를 해제하지 않음 (마우스 이동 또는 카드 클릭으로만 해제)
            if not self.capturing:
                items += [(n, hk[0], hk[1]) for n, hk in self.hotkeys.items() if hk]
            mods = (1 if st(0x11) & 0x8000 else 0) | (2 if st(0x12) & 0x8000 else 0) | (4 if st(0x10) & 0x8000 else 0)
            cur = {}
            for name, mod, vk in items:
                down = bool(st(vk) & 0x8000) and (name == "alert_key" or mods == mod)
                if down and not prev.get((name, vk)):
                    self.q.put((name,))
                cur[(name, vk)] = down
            prev = cur
            time.sleep(0.03)

    # ── 옵션 창 (단축키) ──
    def open_options(self):
        if self.opt_win is not None and self.opt_win.winfo_exists():
            self.opt_win.lift()
            return
        w = self.opt_win = ctk.CTkToplevel(self.root)
        w.title("옵션")
        w.geometry("320x180")
        w.resizable(False, False)
        w.configure(fg_color=WHITE)
        w.transient(self.root)
        tv = ctk.CTkTabview(w, fg_color=WHITE, text_color=TEXT, segmented_button_selected_color="#dedee3",
                            segmented_button_selected_hover_color="#dedee3",
                            segmented_button_unselected_color=FIELD)
        tv.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        tab = tv.add("단축키")
        self.hk_btns = {}
        for name, label in (("hk_auto", "자동 감지"), ("hk_manual", "수동 지정")):
            r = ctk.CTkFrame(tab, fg_color="transparent")
            r.pack(fill="x", pady=6)
            ctk.CTkLabel(r, text=label, font=self.font(13), text_color=TEXT).pack(side="left")
            self.btn(r, "지우기", lambda n=name: self.set_hotkey(n, None), small=True).pack(side="right")
            b = self.btn(r, hk_text(self.hotkeys[name]), None, small=True)
            b.configure(width=110)
            b.configure(command=lambda n=name, bb=b: self.capture_hotkey(n, bb))
            b.pack(side="right", padx=(0, 6))
            self.hk_btns[name] = b
        w.after(150, w.focus)

    def set_hotkey(self, name, val):
        hk = dict(self.hotkeys)
        hk[name] = val
        if val:
            for o in hk:
                if o != name and hk[o] == val:
                    hk[o] = None
        self.hotkeys = hk
        for n, b in self.hk_btns.items():
            try:
                b.configure(text=hk_text(hk[n]))
            except Exception:
                pass
        self.save()

    def capture_hotkey(self, name, btn):
        """버튼을 누른 뒤 원하는 키(조합 가능)를 누르면 등록, Esc는 취소"""
        if self.capturing:
            return
        self.capturing = True
        btn.configure(text="키를 누르세요…")
        st = ctypes.windll.user32.GetAsyncKeyState
        skip = {0x10, 0x11, 0x12, 0x1B, 0x5B, 0x5C} | set(range(0xA0, 0xA6))

        def end(val=None):
            self.capturing = False
            if val:
                self.set_hotkey(name, val)
            else:
                btn.configure(text=hk_text(self.hotkeys[name]))

        def poll():
            try:
                if not btn.winfo_exists():
                    self.capturing = False
                    return
                if st(0x1B) & 0x8000:
                    return end()
                for vk in range(0x08, 0xFF):
                    if vk not in skip and st(vk) & 0x8000:
                        mod = (1 if st(0x11) & 0x8000 else 0) | (2 if st(0x12) & 0x8000 else 0) | \
                              (4 if st(0x10) & 0x8000 else 0)
                        return end((mod, vk))
                btn.after(30, poll)
            except tk.TclError:
                self.capturing = False
        btn.after(150, poll)

    def begin(self, kind, hotkey):
        if self.busy or self.alert_open:
            return
        if kind == "auto" and not self.ocr.backend:
            return messagebox.showwarning("OCR 사용 불가", self.ocr.err)
        self.busy, self.hk = True, hotkey
        self.hide_overlay()  # 감지 화면에 테두리가 찍히지 않도록
        if hotkey:  # 창을 투명하게만 해서 게임 포커스 유지
            self.root.attributes("-alpha", 0.0)
            self.root.after(150, lambda: self._grab(kind))
        else:       # 버튼: 창을 숨기고 3초 안에 툴팁을 띄우도록 카운트다운
            self.root.withdraw()
            cd = tk.Toplevel(self.root)
            cd.overrideredirect(True)
            cd.attributes("-topmost", True)
            lbl = tk.Label(cd, font=(FONT, 16, "bold"), fg=WHITE, bg=BG, padx=18, pady=8)
            lbl.pack()
            cd.geometry("+40+40")

            def tick(n):
                if n > 0:
                    lbl.config(text=f"아이템에 마우스를 올려 주세요  {n}")
                    cd.after(1000, lambda: tick(n - 1))
                else:
                    cd.destroy()
                    self.root.after(200, lambda: self._grab(kind))
            tick(3)

    def finish(self):
        self.busy = False
        if self.hk:
            self.root.attributes("-alpha", 1.0)
        else:
            self.root.deiconify()
        self.refresh_overlay()

    def _grab(self, kind):
        try:
            pt = ctypes.wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            cur = (pt.x, pt.y)
        except Exception:
            cur = None
        try:
            with mss.mss() as sct:
                mon = sct.monitors[0]
                img = self.grab(sct, mon)
        except Exception as e:
            self.finish()
            return self.set_status("화면 캡처 실패: " + str(e)[:40])
        if kind == "manual":
            self._manual_overlay(img, mon)
            return

        hints = [r["kw"] for r in self.live["rules"]]

        def work():
            try:
                L, T = mon["left"], mon["top"]
                R, B = L + mon["width"], T + mon["height"]
                if cur:  # 툴팁은 마우스 근처에 뜨므로 그 주변만 읽음 (정확도/속도 향상)
                    sc = max(0.5, mon["height"] / 1080)
                    hw, hh = int(1100 * sc), int(800 * sc)
                    cx0, cy0 = max(L, cur[0] - hw), max(T, cur[1] - hh)
                    cx1, cy1 = min(R, cur[0] + hw), min(B, cur[1] + hh)
                else:
                    cx0, cy0, cx1, cy1 = L, T, R, B
                crop = prep(img.crop((cx0 - L, cy0 - T, cx1 - L, cy1 - T)))
                k = 2 if crop.width * 2 <= 9000 and crop.height * 2 <= 9000 else 1
                big = crop.resize((crop.width * k, crop.height * k), Image.LANCZOS) if k > 1 else crop
                lines = [(t, (cx0 + x / k, cy0 + y / k, w / k, h / k))
                         for t, (x, y, w, h) in self.ocr.read(big)]
                self.q.put(("detected", detect_tooltip(lines, mon["height"], cur, hints), lines))
            except Exception as e:
                self.q.put(("detect_error", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _manual_overlay(self, img, mon):
        """캡처한 화면을 고정해서 보여주고, 그 위에서 드래그로 영역을 지정 (마우스를 움직여도 툴팁이 사라지지 않음)"""
        vl, vt, vw, vh = mon["left"], mon["top"], mon["width"], mon["height"]
        ov = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.configure(cursor="crosshair")
        ov.geometry(f"{vw}x{vh}{vl:+d}{vt:+d}")
        cv = tk.Canvas(ov, highlightthickness=0, bd=0)
        cv.pack(fill="both", expand=True)
        dim = Image.blend(img, Image.new("RGB", img.size, "black"), 0.35)
        photo = ImageTk.PhotoImage(dim)
        cv.photo = photo
        cv.create_image(0, 0, anchor="nw", image=photo)
        cv.create_rectangle(vw // 2 - 190, 28, vw // 2 + 190, 72, fill=BG, outline="")
        cv.create_text(vw // 2, 50, text="툴팁을 드래그해 주세요   Esc 취소", fill=WHITE, font=(FONT, 12))
        st = {}

        def close():
            ov.destroy()
            self.finish()

        def down(e):
            st["x"], st["y"] = e.x_root, e.y_root
            st["r"] = cv.create_rectangle(e.x, e.y, e.x, e.y, outline=GOLD, width=2)

        def move(e):
            if "r" in st:
                cv.coords(st["r"], st["x"] - vl, st["y"] - vt, e.x_root - vl, e.y_root - vt)

        def up(e):
            if "x" not in st:
                return
            x0, x1 = sorted((st["x"], e.x_root))
            y0, y1 = sorted((st["y"], e.y_root))
            close()
            if x1 - x0 > 20 and y1 - y0 > 20:
                self.set_region((x0, y0, x1 - x0, y1 - y0))
        cv.bind("<ButtonPress-1>", down)
        cv.bind("<B1-Motion>", move)
        cv.bind("<ButtonRelease-1>", up)
        ov.bind("<Escape>", lambda _e: close())
        ov.focus_force()

    def flash_region(self):
        if not self.region:
            return
        vl, vt, vw, vh = self.virtual_rect()
        ov = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.configure(bg="#010101")
        ov.attributes("-transparentcolor", "#010101")
        ov.geometry(f"{vw}x{vh}{vl:+d}{vt:+d}")
        cv = tk.Canvas(ov, bg="#010101", highlightthickness=0)
        cv.pack(fill="both", expand=True)
        x, y, w, h = self.region
        h += self.live["extra"]  # 아래 여유까지 포함
        m = 3  # 판독에 영향이 없도록 테두리는 읽는 범위 바깥에 그림
        cv.create_rectangle(x - vl - m, y - vt - m, x - vl + w + m, y - vt + h + m, outline=GOLD, width=3)
        no_activate(ov, True)  # 클릭은 통과, 게임 포커스 유지
        ov.after(1800, ov.destroy)

    # ── 감시 ──
    def toggle(self):
        if self.monitor:
            self.monitor.stop_ev.set()
            self.monitor = None
            self.guard_off()
            self.btn_run.configure(text="시작")
            self.set_status()
            return
        self.sync()
        if not self.v_hl.get():
            if not self.ocr.backend:
                return messagebox.showwarning("OCR 사용 불가", self.ocr.err)
            if not self.region:
                return messagebox.showinfo("안내", "먼저 감시 영역을 설정해 주세요.")
            if not self.live["rules"]:
                return messagebox.showinfo("안내", "찾을 옵션을 한 줄 이상 입력해 주세요.")
        self.sync()
        self.close_recent()
        self.remember_rules()
        self.save()
        self.suppressed = []
        self.hl_count, self.hl_latch = 0, False
        self.start_session_log()
        self.monitor = Monitor(self)
        self.monitor.start()
        self.btn_run.configure(text="중지")
        self.set_status()
        if not self.v_show.get():  # '표시'가 켜져 있으면 테두리가 이미 보임
            self.flash_region()

    def poll(self):
        try:
            r = self.root
            self.win_rect = (r.winfo_rootx(), r.winfo_rooty(), r.winfo_rootx() + r.winfo_width(),
                             r.winfo_rooty() + r.winfo_height()) if r.winfo_viewable() else None
        except Exception:
            self.win_rect = None
        try:
            while True:
                kind, *a = self.q.get_nowait()
                if kind == "scan":
                    self.on_scan(*a)
                elif kind == "hl":
                    self.on_hl(a[0])
                elif kind == "scan_once":
                    self.set_log(a[0])
                elif kind == "alert_key":
                    if self.alert_open and time.time() - self.alert_t > 0.4:
                        self.dismiss(self.alert_sig)
                elif kind == "hk_auto":
                    self.begin("auto", True)
                elif kind == "hk_manual":
                    self.begin("manual", True)
                elif kind == "detected":
                    self.finish()
                    if a[0]:  # 감지된 영역 안, 중심선 위의 글자만 표시
                        rx, ry, rw, rh = a[0]
                        inside = [l for l in a[1]
                                  if rx <= l[1][0] + l[1][2] / 2 <= rx + rw
                                  and ry <= l[1][1] + l[1][3] / 2 <= ry + rh]
                        self.set_log(center_column(inside, max(0.5, self.virtual_rect()[3] / 1080)))
                        self.set_region(a[0])
                        self.set_status()
                    else:
                        self.set_log(a[1])
                        if self.hk:
                            self.set_status("툴팁을 찾지 못했습니다")
                        else:
                            messagebox.showinfo("감지 실패", "툴팁을 찾지 못했습니다.\n수동 지정을 사용하거나, 아래 읽힌 텍스트를 확인해 주세요.")
                elif kind == "guard":
                    if self.monitor and not self.monitor.stop_ev.is_set():
                        self.guard_on()
                elif kind == "pulse":
                    self.pulse()
                elif kind == "release":
                    self.guard_off()
                elif kind == "detect_error":
                    self.finish()
                    self.set_status("감지 오류: " + a[0][:40])
                elif kind == "error":
                    self.set_status("오류: " + a[0][:50])
        except queue.Empty:
            pass
        self.root.after(5, self.poll)

    def guard_on(self):
        if self.guard_timer or self.alert_open or self.busy or time.time() < self.guard_pause:
            return
        if self.blocker.failed:
            self.set_status("클릭 차단을 사용할 수 없습니다")
            return
        self.blocker.guard_until = time.time() + GUARD_MAX_SECONDS
        self.guard_timer = self.root.after(int(GUARD_MAX_SECONDS * 1000), self.guard_expire)

    def guard_off(self):
        self.blocker.guard_until = 0.0
        if self.guard_timer:
            self.root.after_cancel(self.guard_timer)
            self.guard_timer = None

    def guard_expire(self):
        self.guard_timer = None
        self.guard_pause = time.time() + 1.0
        self.guard_off()

    def on_scan(self, lines, hits):
        if self.alert_open:
            return
        alerted = False
        if len(hits) >= self.live["need"] and not (self.live["slot"] and self.hl_latch):
            # OCR 글자는 프레임마다 조금씩 달라지므로, 일치한 '옵션 규칙 + 수치'를 기준으로 같은 감지인지 판단
            sig = self.hit_key(hits)
            if not self.is_suppressed(sig):
                self.show_alert(hits, sig, "텍스트")
                alerted = True
        self.count_roll(lines)
        self.set_log(lines)
        if self.monitor:
            self.write_session_log(lines, alerted)

    def on_hl(self, lit):
        """2번 연속 켜진 것으로 보이면 알림. 한 번 알린 뒤에는 꺼졌다 켜져야 다시 알림"""
        if self.alert_open or self.busy or time.time() < self.hl_hold:
            return
        if not lit:
            self.hl_count, self.hl_latch = 0, False
            return
        self.hl_count += 1
        if self.hl_count >= 2 and not self.hl_latch:
            self.hl_latch = True
            self.show_alert([("하이라이트", "하이라이트 감지")], None, "하이라이트")

    def count_roll(self, lines):
        """툴팁의 옵션 구성이 이전과 달라졌으면 '본 옵션'을 1 늘림 (카오스 오브를 쓰면 옵션이 바뀜).
        OCR 흔들림으로 잘못 세지 않도록, 바뀐 구성이 연속 2번 같게 읽혔을 때만 확정"""
        mods = [m for m in (norm(t) for t, _ in display_lines(lines)) if len(m) >= 3]
        if not mods:
            return
        if self.roll_last is not None and not has_new_line(self.roll_last, mods):
            self.roll_cand = None
            return
        c = self.roll_cand
        if c is not None and not has_new_line(c, mods) and not has_new_line(mods, c):
            self.roll_count += 1
            self.roll_last, self.roll_cand = mods, None
            self.lbl_count.configure(text=f"본 옵션  {self.roll_count}개")
        else:
            self.roll_cand = mods

    def reset_count(self):
        self.roll_count = 0
        self.roll_cand = None
        self.lbl_count.configure(text="본 옵션  0개")

    def hit_key(self, hits):
        return tuple(sorted((h[0], tuple(re.findall(r"\d+", self.hit_label(h[0], h[1])))) for h in hits))

    def is_suppressed(self, sig):
        """이미 '계속 진행'으로 확인한 감지 값이면 True. 수치를 못 읽은 경우(빈 값)는 같은 값으로 취급"""
        for old in self.suppressed:
            if len(old) == len(sig) and all(
                    a[0] == b[0] and (not a[1] or not b[1] or a[1] == b[1]) for a, b in zip(old, sig)):
                return True
        return False

    # ── 세션 로그 ──
    def start_session_log(self):
        """감시를 시작할 때마다 log 폴더에 시작 시각을 이름으로 한 새 파일을 만듦"""
        self.sess_last, self.sess_cand, self.sess_count = None, None, 0
        now = time.time()
        name = time.strftime("session_%Y%m%d_%H%M%S", time.localtime(now)) + f"_{int(now * 1000) % 1000:03d}.log"
        self.sess_path = os.path.join(SESSION_LOG_DIR, name)
        try:
            os.makedirs(SESSION_LOG_DIR, exist_ok=True)
            with open(self.sess_path, "w", encoding="utf-8") as f:
                f.write(time.strftime("감시 시작: %Y-%m-%d %H:%M:%S\n"))
        except Exception:
            log_exc()

    def write_session_log(self, lines, alerted=False):
        """이전 기록에 없던 줄(새 옵션, 수치 변화)만 한 줄로 기록. 연속 2번 같게 읽혀야 남기고, 알림이 뜬 화면은 바로 기록"""
        texts = [t for t, _ in display_lines(lines) if len(norm(t)) >= 3]
        if not texts:
            return

        def changed(old):  # old에 비슷하면서 수치까지 같은 줄이 없는 것만 남김
            return [t for t in texts if not any(
                re.findall(r"\d+", t) == re.findall(r"\d+", o)
                and SequenceMatcher(None, norm(t), norm(o)).ratio() >= 0.85 for o in old or [])]

        new = changed(self.sess_last)
        if not new:
            self.sess_cand = None
            return
        if not alerted and (self.sess_cand is None or changed(self.sess_cand)):
            self.sess_cand = texts
            return
        self.sess_last, self.sess_cand = texts, None
        self.sess_count += 1
        mark = " (알림)" if alerted else ""
        try:
            with open(self.sess_path, "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%H:%M:%S')}] #{self.sess_count}{mark} " + " | ".join(new) + "\n")
        except Exception:
            log_exc()

    # ── 알림 ──
    def preview_alert(self):
        self.show_alert([("민첩 >=20", "민첩 +24"), ("마나 최대치 >=40", "마나 최대치 +45")], None)

    @staticmethod
    def hit_label(rule, text):
        """경고 카드에 보여줄 글: 옵션 이름과 수치가 깨끗하게 읽혔으면 읽은 줄 그대로,
        글자가 깨졌으면(예: '4여/0') 깨진 글자는 버리고 '입력한 옵션 이름 + 온전히 읽힌 수치'만 보여줌"""
        t = text.strip()
        rg = RANGE_RE.match(rule.strip())
        kw = rg.group(1).strip() if rg else re.sub(r"\s*\+?\s*(?:>=|≥)\s*\d+\s*%?$", "", rule).strip()
        num = re.compile(r"^[+\-]?\(?\d[\d.,]*(?:[-–—~]\d[\d.,]*)?\)?%?$")
        toks = t.split()
        clean = all(num.match(k) for k in toks if any(c.isdigit() for c in k))  # 숫자가 든 조각은 모두 온전한 수치여야 함
        if norm(kw) in norm(t) and clean:
            return t
        nums = [k for k in toks if num.match(k)]
        return f"{kw} {nums[0].rstrip('.,')}" if nums else kw

    def show_alert(self, hits, sig, source="미리보기"):
        if self.alert_open:
            return
        self.alert_open = True
        log_alert(source, hits)
        self.alert_t = time.time()
        self.alert_sig = sig
        self.alert_wins = []
        self.card = None
        try:
            vl, vt, vw, vh = self.virtual_rect()
            if self.v_block.get():
                veil = tk.Toplevel(self.root)
                veil.overrideredirect(True)
                veil.attributes("-topmost", True)
                veil.attributes("-alpha", 0.20)
                veil.configure(bg="black", cursor="arrow")
                veil.geometry(f"{vw}x{vh}{vl:+d}{vt:+d}")
                no_activate(veil, through=True)  # 어둡게 표시만 하고 마우스는 통과
                self.blocker.veil_until = time.time() + VEIL_SECONDS
                veil.update_idletasks()
                self.alert_wins.append(veil)

                def release_veil():  # 갇히지 않도록 일정 시간 뒤 차단 화면만 먼저 해제
                    if veil in self.alert_wins:
                        self.alert_wins.remove(veil)
                        try:
                            veil.destroy()
                        except Exception:
                            pass
                veil.after(int(VEIL_SECONDS * 1000), release_veil)
            if self.v_sound.get() and winsound:
                self.play_chime()

            card = tk.Toplevel(self.root)
            card.overrideredirect(True)
            card.attributes("-topmost", True)
            card.attributes("-alpha", 0.0)
            card.configure(bg="#3a3b3f")
            inner = tk.Frame(card, bg=BG)
            inner.pack(padx=2, pady=2)
            tk.Label(inner, text="원하는 옵션이 나왔어요", font=(FONT, 13, "bold"), fg=WHITE, bg=BG
                     ).pack(padx=22, pady=(14, 6))
            for rule, text in hits[:5]:
                tk.Label(inner, text=self.hit_label(rule, text), font=(FONT, 11), fg="#d8d8dc", bg=BG
                         ).pack(padx=22, anchor="w")
            tk.Label(inner, text="계속 진행", font=(FONT, 10), fg=WHITE, bg="#2e2f33",
                     padx=16, pady=7).pack(pady=(12, 14))
            card.update_idletasks()
            cw, ch = card.winfo_reqwidth(), card.winfo_reqheight()
            m = self.target_monitor()
            x = m["left"] + (m["width"] - cw) // 2
            y = m["top"] + (m["height"] - ch) // 2
            card.geometry(f"+{int(x)}+{int(y)}")
            no_activate(card)

            def bind_all(w):  # 카드 어디를 눌러도 해제
                w.bind("<Button-1>", lambda _e: self.dismiss(sig))
                for c in w.winfo_children():
                    bind_all(c)
            bind_all(card)
            card.lift()
            card.attributes("-topmost", True)
            fade(card, 0.97, 0.08)
            self.alert_wins.append(card)
            self.card = card
            card.after(int(CARD_SECONDS * 1000), lambda: self.card is card and self.dismiss(sig))
        except Exception:
            log_exc()
            self.dismiss(sig)

    def on_snd(self, choice):
        if choice == FILE_SOUND:
            path = filedialog.askopenfilename(title="소리 파일 선택", filetypes=[("WAV 파일", "*.wav")])
            if not path:
                self.menu_snd.set(self._snd_prev)
                return
            self.sound_file = path
        self._snd_prev = choice
        self.save()
        if winsound:
            self.play_chime()  # 고른 소리를 바로 들려줌

    def play_chime(self):
        # winsound는 SND_MEMORY + SND_ASYNC 조합을 지원하지 않으므로(RuntimeError) 별도 스레드에서 재생
        kind, vol, path = self.v_snd.get(), self.v_vol.get(), self.sound_file

        def work():
            try:
                if kind in SYS_SOUNDS:
                    winsound.PlaySound(SYS_SOUNDS[kind], winsound.SND_ALIAS)
                elif kind == FILE_SOUND and path:
                    winsound.PlaySound(scale_wav(path, vol), winsound.SND_MEMORY)
                else:
                    winsound.PlaySound(make_chime(vol, kind), winsound.SND_MEMORY)
            except Exception:
                log_exc()
        threading.Thread(target=work, daemon=True).start()

    def target_monitor(self):
        """감시 영역(없으면 이 프로그램 창)이 속한 모니터"""
        with mss.mss() as sct:
            mons = sct.monitors[1:] or [sct.monitors[0]]
        if self.region:
            cx, cy = self.region[0] + self.region[2] / 2, self.region[1] + self.region[3] / 2
        else:
            cx, cy = self.root.winfo_rootx() + 50, self.root.winfo_rooty() + 50
        for m in mons:
            if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]:
                return m
        return mons[0]

    def pulse(self):
        """차단 화면을 눌렀을 때: 깜빡이지 않고 카드만 살짝 어두워졌다 돌아옴"""
        try:
            self.card.attributes("-alpha", 0.75)
            self.card.after(160, lambda: fade(self.card, 0.97, 0.06, 0.75))
        except Exception:
            pass

    def dismiss(self, sig):
        if not self.alert_open:
            return
        for w in self.alert_wins:
            try:
                w.destroy()
            except Exception:
                pass
        self.alert_wins = []
        self.blocker.veil_until = 0.0
        self.card = None
        if sig is not None and not self.is_suppressed(sig):
            self.suppressed.append(sig)
            del self.suppressed[:-50]
        self.alert_open = False
        self.hl_hold = time.time() + 0.3  # 어두운 차단 화면이 찍힌 판독은 버림
        self.set_status()

    def on_close(self):
        self.dismiss(self.alert_sig)
        if self.monitor:
            self.monitor.stop_ev.set()
        self.remember_rules()
        self.save()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    try:
        App().run()
    except Exception:
        log_exc()
        raise
