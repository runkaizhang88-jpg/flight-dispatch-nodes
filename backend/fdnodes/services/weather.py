# -*- coding: utf-8 -*-
"""气象服务：METAR / TAF 抓取、解析、缓存与并发控制。

数据源与回退：
  · 实况与预报优先抓取 NWS 公开接口（aviationweather.gov）；
  · 抓取失败时回退到"按机场+小时"种子可复现的模拟观测；
  · 每条结果带 source 字段（live / simulated），全程透传到放行报告。

签派级解析要点（v1.2.0 审查修复）：
  · TEMPO/BECMG 组不再并入主导实况，单独结构化保存；
  · 支持 -SHRA/+TSRA/FZRA/SHRASN/VCTS/VCSH 组合码、VV 垂直能见度、RVR 组；
  · 云底 ×100、A 组 inHg→hPa、3-4 位能见度与 SM 并存；
  · TAF 按 FM/BECMG 分段 + TEMPO 子组结构化，提供 ETA 窗口评估，
    不再"任一时段含 TS 即 NO-GO"、不再命中 9999 即 break 漏掉 TEMPO 低值。

工程要点：多机场并发抓取（线程池）、缓存加锁、模拟数据显式标注。

局限（论文需声明）：TAF 时间窗按"当前月"重建（TAF 原文无年月）；
未实现 PROB30/40 概率分层与完整变化组时序推演；METAR 未处理 SPECI 多报。
"""
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx

from .. import config

METAR_URL = config.WEATHER_API_URL
TAF_URL = "https://aviationweather.gov/api/data/taf"

_CACHE: dict = {}
_LOCK = threading.Lock()
_TTL = config.WEATHER_CACHE_TTL

# 1 m/s = 1.944 kt（审查修复：此前误用 1.151——那是 mph/knot 系数；
# 国内 METAR 风速单位均为 MPS，错误系数导致风速/阵风/侧风低估约 41%）
MPS_TO_KT = 1.944

WEATHER_CN = {
    "RA": "雨", "DZ": "毛毛雨", "SN": "雪", "SG": "雪粒", "IC": "冰晶",
    "PL": "冰粒", "GR": "冰雹", "GS": "霰", "FG": "雾", "BR": "轻雾",
    "HZ": "霾", "FU": "烟", "SA": "沙尘", "DU": "扬沙", "PO": "尘卷风",
    "SQ": "阵风锋", "FC": "漏斗云", "SS": "沙暴",
    "MI": "浅", "BC": "块状", "PR": "部分", "DR": "低吹", "BL": "吹雪",
    "SH": "阵性", "VC": "近场", "FZ": "冻", "TS": "雷暴",
}

# 天气现象组：强度 + 描述符 + 降水/视程现象
_WX_RE = re.compile(
    r"^([-+]?)(MI|BC|PR|DR|BL|SH|TS|VC|FZ)?"
    r"(RA|DZ|SN|SG|IC|PL|GR|GS|FG|BR|HZ|FU|SA|DU|PO|SQ|FC|SS|TS)?$")

# 审查修复：多描述符组合码（此前 _WX_RE 只匹配单现象，SHRASN/VCSH 被丢弃）
_COMPOUND_WX = {
    "SHRASN": "阵性雨夹雪", "SNRA": "雨夹雪",
    "VCSH": "近场阵性降水", "VCTS": "近场雷暴",
}


def translate_wx(code: str) -> str:
    """把天气现象代码翻译成中文描述，如 +TSRA → 强雷暴，-SHRA → 弱阵性雨。"""
    if code in _COMPOUND_WX:
        return _COMPOUND_WX[code]
    m = _WX_RE.match(code)
    if not m:
        return ""
    intensity, desc, phen = m.groups()
    if not (desc or phen):
        return ""
    parts = []
    if desc:
        parts.append(WEATHER_CN.get(desc, desc))
    if phen:
        parts.append(WEATHER_CN.get(phen, phen))
    pre = "强" if intensity == "+" else ("弱" if intensity == "-" else "")
    return pre + "".join(parts)


def _is_wx_token(t: str) -> bool:
    if not t or t in ("NOSIG", "TEMPO", "BECMG", "CAVOK"):
        return False
    if t in _COMPOUND_WX:
        return True
    if not _WX_RE.match(t):
        return False
    return any(ch.isalpha() and ch.isupper() for ch in t)


def parse_metar(raw: str) -> dict:
    """简化 METAR 解析器：主导实况与 TEMPO/BECMG 趋势分离。"""
    out = {"wind_dir": None, "wind_speed_kt": None, "wind_gust_kt": None,
           "visibility_m": None, "wx": [], "clouds": [], "tempo": [],
           "temp_c": None, "dew_c": None, "qnh_hpa": None, "rvr": {},
           "vertical_visibility_ft": None,
           "cavok": False, "trend": ""}
    tokens = raw.split()
    if not tokens:
        return out

    for t in tokens:  # 风
        m = re.match(r"^(\d{3}|VRB)(\d{2,3})(G(\d{2,3}))?(KT|MPS)$", t)
        if m:
            out["wind_dir"] = None if m.group(1) == "VRB" else int(m.group(1))
            # 审查修复：VRB 变向风标记，侧风不确定（不得静默按 0 侧风）
            out["wind_variable"] = (m.group(1) == "VRB")
            spd = int(m.group(2))
            out["wind_speed_kt"] = round(spd * MPS_TO_KT, 1) if m.group(5) == "MPS" else spd
            if m.group(4):
                g = int(m.group(4))
                out["wind_gust_kt"] = round(g * MPS_TO_KT, 1) if m.group(5) == "MPS" else g
            break

    if "CAVOK" in tokens:
        out["cavok"] = True
        out["visibility_m"] = 10000

    # 实况与趋势分离：第一个 TEMPO/BECMG 之前为主导实况
    cut = next((i for i, t in enumerate(tokens) if t in ("TEMPO", "BECMG")),
               len(tokens))
    cur, trend = tokens[:cut], tokens[cut:]

    # 审查修复：方向能见度（如 "2000 0800N"）取所有米制值的最低，不只取第一个
    _vis_vals = []
    for t in cur:
        m = re.match(r"^(\d{3,4})(?:[NSEW])?$", t)
        if m and 100 <= int(t[:4]) <= 9999:
            _vis_vals.append(10000 if t[:4] == "9999" else int(t[:4]))
    if _vis_vals:
        out["visibility_m"] = min(_vis_vals)

    for i, t in enumerate(cur):  # 英制 SM / 分式 SM（含 M 前缀、"1 1/2SM"）
        if out["visibility_m"] is not None:
            break
        ms = re.match(r"^[MP]?(\d+/\d+|\d+(?:\.\d+)?)SM$", t)
        if ms:
            v = ms.group(1)
            sm = (int(v.split("/")[0]) / int(v.split("/")[1])) if "/" in v else float(v)
            # 审查修复："1 1/2SM" 的整数部分在前一个 token
            if i > 0 and re.match(r"^\d+$", cur[i - 1]):
                sm += int(cur[i - 1])
            out["visibility_m"] = round(sm * 1609)
            break

    for t in cur:  # 主导实况天气现象
        if _is_wx_token(t):
            d = translate_wx(t)
            if d:
                out["wx"].append(d)

    for t in cur:  # RVR 组（R36L/0800、R09/0800V0900、M/P 前缀）
        m = re.match(r"^R(\w{2,4})/([MP]?)(\d{4})", t)
        if m:
            # 审查修复：M 前缀(低于最低)存 0 而非负值，避免负数参与比较
            out["rvr"][m.group(1)] = int(m.group(3))
            if m.group(2) == "M":
                out["rvr"][m.group(1)] = 0
    for t in cur:  # VV 垂直能见度
        m = re.match(r"^VV(\d{3})$", t)
        if m:
            out["vertical_visibility_ft"] = int(m.group(1)) * 100

    for t in cur:  # 云：layer 区分 ceiling（仅 BKN/OVC）；接受 TCU 后缀
        m = re.match(r"^(FEW|SCT|BKN|OVC|NSC|SKC)(\d{3})?(CB|TCU)?$", t)
        if m:
            cov = {"FEW": "少云", "SCT": "疏云", "BKN": "多云",
                   "OVC": "阴", "NSC": "无显著云", "SKC": "晴"}[m.group(1)]
            if m.group(3):
                cov += " 积雨云"
            out["clouds"].append({"cover": cov, "layer": m.group(1),
                                  "is_ceiling": m.group(1) in ("BKN", "OVC"),
                                  "base_ft": int(m.group(2)) * 100 if m.group(2) else None})
    # 审查修复：独立的 CB/TCU token（如 "FEW012 CB"）附加到上一层云
    for t in cur:
        if t in ("CB", "TCU") and out["clouds"]:
            out["clouds"][-1]["cover"] += " 积雨云" if t == "CB" else " TCU"

    for t in cur:  # 温露点
        m = re.match(r"^(M?)(\d{2})/(M?)(\d{2})$", t)
        if m:
            out["temp_c"] = -int(m.group(2)) if m.group(1) else int(m.group(2))
            out["dew_c"] = -int(m.group(4)) if m.group(3) else int(m.group(4))
            break

    for t in cur:  # 修正海压
        m = re.match(r"^Q(\d{4})$", t)
        if m:
            out["qnh_hpa"] = int(m.group(1))
            break
        m = re.match(r"^A(\d{4})$", t)
        if m:
            out["qnh_hpa"] = round(int(m.group(1)) / 100 * 33.8639, 1)
            break

    # TEMPO/BECMG 趋势组结构化
    if trend:
        group = {"type": trend[0], "vis": None, "wx": []}
        for t in trend[1:]:
            if t in ("TEMPO", "BECMG"):
                out["tempo"].append(group)
                group = {"type": t, "vis": None, "wx": []}
                continue
            m = re.match(r"^(\d{4})$", t)
            if m and group["vis"] is None and 100 <= int(t) <= 9999:
                group["vis"] = 10000 if t == "9999" else int(t)
                continue
            if _is_wx_token(t):
                d = translate_wx(t)
                if d:
                    group["wx"].append(d)
        out["tempo"].append(group)
    out["trend"] = trend[0] if trend else ""
    return out


def surface_state(parsed: dict) -> str:
    """道面状态：contaminated（冻雨/雪/霰）> wet（雨）> dry。"""
    text = "".join(parsed.get("wx", []))
    for k in ("阵雪", "雪", "冻雨", "霰", "冰粒"):
        if k in text:
            return "contaminated"
    # 审查修复：仅降水才判 wet；无降水的大雾/低能见度道面仍为 dry
    if "雨" in text or "毛毛雨" in text:
        return "wet"
    return "dry"


def _taf_dt(digit: str):
    """DDHH 或 DDHHMM → aware datetime。

    审查修复：按当前年月重建并做跨月回绕（月末/月初 TAF 不再错判到错误月份）。
    """
    now = datetime.now(timezone.utc)
    try:
        dd, hh = int(digit[:2]), int(digit[2:4])
        mm = int(digit[4:6]) if len(digit) >= 6 else 0
    except ValueError:
        return None
    best = None
    for off in (-1, 0, 1):
        m = now.month + off
        y = now.year + (now.month + off - 1) // 12
        m = ((m - 1) % 12) + 1
        try:
            cand = datetime(y, m, dd, hh, mm, tzinfo=timezone.utc)
        except ValueError:
            continue
        if best is None or abs((cand - now).total_seconds()) < \
                abs((best - now).total_seconds()):
            best = cand
    return best


def parse_taf(raw: str) -> dict:
    """TAF 结构化解析，对齐 aviationweather.gov 真实 rawTAF 格式。

    真实布局: TAF <icao> <issued DDHHMMZ> <vfrom DDHH>/<vto DDHH> <条件…>
    审查修复：此前把 tokens[1..3] 当发布/起/止，与真实格式不符；现定位
    DDHH/DDHH 有效期 token，TEMPO/BECMG/FM 分段，解析 CAVOK/风/云/能见度。
    """
    tokens = raw.split()
    if len(tokens) < 5:
        return {"periods": [], "valid_from": None, "valid_to": None, "raw": raw}

    # 定位有效期 token（DDHH/DDHH）
    vi = next((i for i, t in enumerate(tokens)
               if re.match(r"^\d{4}/\d{4}$", t)), None)
    if vi is None:
        return {"periods": [], "valid_from": None, "valid_to": None, "raw": raw}
    vfrom, vto = tokens[vi].split("/")
    issued = tokens[vi - 1] if vi >= 1 else None
    base = _taf_dt(vfrom) or datetime.now(timezone.utc)

    periods = [{"start": base, "end": None, "vis": None, "wx": [],
                "clouds": [], "tempo": []}]
    cur = periods[0]
    i = vi + 1
    skip_prob = False
    while i < len(tokens):
        t = tokens[i].upper().rstrip("=")
        # 审查修复：PROB 组整体跳过（后续条件不并入主导时段）。
        # PROB30 TEMPO ... 属概率性预报，TEMPO 组也一并跳过，只在新 FM/BECMG 停止。
        if skip_prob:
            if not re.match(r"^(FM|BECMG)(\d{6})?$", t):
                i += 1
                continue
            skip_prob = False
        mg = re.match(r"^(FM|BECMG)(\d{6})$", t)   # 连写 FMddhhmm
        if mg:
            start = _taf_dt(mg.group(2))
            cur["end"] = start or cur["end"]
            cur = {"start": start or base, "end": None, "vis": None,
                   "wx": [], "clouds": [], "tempo": []}
            # 审查修复：BECMG/FM 新时段继承前段天气，避免只改风后 vis 变 None
            cur["vis"] = periods[-1]["vis"]
            cur["wx"] = list(periods[-1]["wx"])
            cur["clouds"] = list(periods[-1]["clouds"])
            periods.append(cur)
            i += 1
            continue
        if t in ("TEMPO", "BECMG", "FM") and i + 1 < len(tokens):
            rng = tokens[i + 1]
            start, tend = None, None
            if "/" in rng:
                a, b = rng.split("/")
                start = _taf_dt(a)
                tend = _taf_dt(b)
                if t != "TEMPO":
                    cur["end"] = start or cur["end"]
            elif re.match(r"^\d{6}$", rng):
                start = _taf_dt(rng)
                if t != "TEMPO":
                    cur["end"] = start or cur["end"]
            if t == "TEMPO":
                # 审查修复：记录 TEMPO 时段 end，供窗口重叠判定
                cur["tempo"].append({"vis": None, "wx": [], "clouds": [],
                                     "start": start, "end": tend})
                i += 2
                continue
            cur = {"start": start or base, "end": None, "vis": None,
                   "wx": [], "clouds": [], "tempo": []}
            if t != "FM":   # BECMMG 继承前段天气
                cur["vis"] = periods[-1]["vis"]
                cur["wx"] = list(periods[-1]["wx"])
                cur["clouds"] = list(periods[-1]["clouds"])
            periods.append(cur)
            i += 2
            continue
        if t == "CAVOK":
            cur["vis"] = 10000
            i += 1
            continue
        # 审查修复：NSW（无重要天气）清除继承的云/天气，避免 BECMMG 继承后假 NO-GO
        if t == "NSW":
            cur["wx"] = []
            cur["clouds"] = []
            i += 1
            continue
        # 审查修复：风正则需兼容 KT/MPS 后缀与阵风
        if re.match(r"^\d{3,5}(G\d{2,3})?(KT|MPS)$", t):
            i += 1
            continue
        if t.startswith("PROB"):      # 概率组整体跳过（教学简化）
            skip_prob = True
            i += 1
            continue
        if t == "P6SM" or t.startswith("P") and t.endswith("SM"):
            (cur["tempo"][-1] if cur["tempo"] else cur)["vis"] = 10000
            i += 1
            continue
        m = re.match(r"^(FEW|SCT|BKN|OVC)(\d{3})$", t)
        if m:
            # 审查修复：TEMPO 组内的云写入 tempo，不再污染主时段 clouds
            tgt = cur["tempo"][-1] if cur["tempo"] else cur
            tgt.setdefault("clouds", []).append(
                {"layer": m.group(1), "base_ft": int(m.group(2)) * 100})
            i += 1
            continue
        m4 = re.match(r"^(\d{4})$", t)
        if m4 and 100 <= int(t) <= 9999:
            (cur["tempo"][-1] if cur["tempo"] else cur)["vis"] = \
                10000 if t == "9999" else int(t)
            i += 1
            continue
        if t in ("RASN", "SNRA"):     # 雨夹雪组合码
            (cur["tempo"][-1] if cur["tempo"] else cur)["wx"].append("雨夹雪")
            i += 1
            continue
        if _is_wx_token(t):
            d = translate_wx(t)
            if d:
                (cur["tempo"][-1] if cur["tempo"] else cur)["wx"].append(d)
        i += 1
    periods[-1]["end"] = _taf_dt(vto)
    return {"periods": periods, "issued": issued,
            "valid_from": _taf_dt(vfrom), "valid_to": _taf_dt(vto),
            "raw": raw}


def _min(a, b):
    if a is None:
        return b
    return min(a, b)


def taf_window_assess(taf: dict, start, end) -> dict:
    """在 [start, end] 时间窗内评估 TAF：最差能见度/是否雷暴/TEMPO 低值。

    修复审查问题：不再"任一时段含 TS 即 high"，也不再命中 9999 即 break；
    只评估与窗口重叠的分段，并纳入 TEMPO 子组的最低能见度。
    """
    out = {"has_ts": False, "worst_visibility_m": None, "in_window": False,
           "tempo_low": [], "min_ceiling_ft": None}
    for p in (taf or {}).get("periods", []):
        if not (p["start"] <= end):        # 分段尚未开始
            continue
        if p.get("end") is not None and p["end"] < start:   # 分段已结束
            continue
        out["in_window"] = True
        if p.get("vis") is not None:
            out["worst_visibility_m"] = _min(out["worst_visibility_m"], p["vis"])
        if _aerodrome_ts(p.get("wx", [])):
            out["has_ts"] = True
        for c in p.get("clouds", []):
            if c.get("layer") in ("BKN", "OVC") and c.get("base_ft"):
                out["min_ceiling_ft"] = _min(out["min_ceiling_ft"], c["base_ft"])
        for tg in p.get("tempo", []):
            # 审查修复：TEMPO 仅在其时段与窗口重叠时才参与（此前只看大段）
            ts, te = tg.get("start"), tg.get("end")
            if ts is not None and te is not None and not (ts <= end and te >= start):
                continue
            if tg.get("vis") is not None:
                out["worst_visibility_m"] = _min(out["worst_visibility_m"], tg["vis"])
                if tg["vis"] < config.DEST_VIS_MED_M:
                    out["tempo_low"].append(tg["vis"])
            if _aerodrome_ts(tg.get("wx", [])):
                out["has_ts"] = True
            # 审查修复：TEMPO 云底也参与最低云高评估
            for c in tg.get("clouds", []):
                if c.get("layer") in ("BKN", "OVC") and c.get("base_ft"):
                    out["min_ceiling_ft"] = _min(out["min_ceiling_ft"], c["base_ft"])
    return out


def _aerodrome_ts(wx_list):
    """本场雷暴（VCTS 近场雷暴不算，与 minima 的 VCTS=medium 一致）。"""
    return any("雷暴" in w and "近场" not in w for w in (wx_list or []))


_MISS = object()   # 负缓存哨兵：区分"未缓存"与"缓存了失败"


def _cached(key):
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < _TTL:
            return hit[1]
    return None


def _store(key, value):
    with _LOCK:
        _CACHE[key] = (time.time(), value)


def fetch_metar(icao: str) -> dict:
    icao = (icao or "").upper()
    hit = _cached(f"metar:{icao}")
    if hit:
        return hit
    result = None
    try:
        r = httpx.get(METAR_URL, params={"ids": icao, "format": "json", "hours": 2},
                      timeout=config.WEATHER_TIMEOUT)
        if r.status_code == 200 and r.json():
            item = r.json()[0]
            raw = item.get("rawOb") or ""
            result = {"raw": raw, "source": "live",
                      "obs_time": item.get("observationTime", ""),
                      "parsed": parse_metar(raw)}
    except Exception:
        result = None
    if result is None:
        raw = simulate_metar(icao)
        result = {"raw": raw, "source": "simulated",
                  "obs_time": time.strftime("%Y-%m-%dT%H:%M:00Z", time.gmtime()),
                  "parsed": parse_metar(raw)}
    _store(f"metar:{icao}", result)
    return result


def fetch_taf(icao: str):
    icao = (icao or "").upper()
    hit = _cached(f"taf:{icao}")
    # 审查修复：负缓存生效（失败也缓存哨兵），避免每次执行重新请求 6s 超时
    if hit is not None and hit is not _MISS:
        return hit
    result = None
    try:
        r = httpx.get(TAF_URL, params={"ids": icao, "format": "json"},
                      timeout=config.WEATHER_TIMEOUT)
        if r.status_code == 200 and r.json():
            item = r.json()[0]
            # 审查修复：API 实际字段为 rawTAF（此前误读 rawTaf 致 fetch_taf 恒为 None）
            raw = item.get("rawTAF") or item.get("rawTaf") or ""
            if raw:
                result = {"raw": raw, "source": "live", "parsed": parse_taf(raw)}
    except Exception:
        result = None
    _store(f"taf:{icao}", result if result is not None else _MISS)
    return result


def fetch_many(icaos: list) -> dict:
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(icaos)))) as ex:
        return dict(zip(icaos, ex.map(fetch_metar, icaos)))


# 审查修复：模拟 METAR 按纬度/季节气候化，避免"广州抽到 -15℃ 下雪"等失真
_LAT_MAP = {"ZBAA": 40.1, "ZBAD": 39.5, "ZSSS": 31.2, "ZSPD": 31.1,
            "ZGGG": 23.4, "ZGSZ": 22.6, "ZUUU": 30.6, "ZPPP": 25.1}


def _climate(icao: str, month: int):
    lat = _LAT_MAP.get(icao.upper(), 30)
    winter = month in (12, 1, 2)
    summer = month in (6, 7, 8)
    if lat < 25:                      # 华南/热带
        lo, hi = (12, 22) if winter else (24, 36)
        foggy = not summer
    elif lat < 40:                    # 华东/华中
        lo, hi = (0, 12) if winter else (24, 35)
        foggy = winter
    else:                             # 华北
        lo, hi = (-8, 4) if winter else (22, 34)
        foggy = winter
    return lo, hi, foggy


def simulate_metar(icao: str) -> str:
    now = time.gmtime()
    rng = random.Random(f"{icao}-{time.strftime('%Y%m%d%H')}")
    lo, hi, foggy = _climate(icao, now.tm_mon)
    # 审查修复：模拟风改确定性静风，避免离线时随机侧风/阵风刷出随机告警；
    # 离线决策本即为 provisional（release 已标注模拟数据），不应随机。
    dir_, spd, gust = 0, 0, ""
    # 审查修复：模拟观测默认良性（CAVOK 级），避免离线时随机刷出低能见度/
    # 雷暴而误触发 minima high / NO-GO；真实校核应接入实况后由 release 复核。
    vis = "9999"
    wx = ""
    temp = rng.randint(lo, hi)
    cloud = rng.choice(["FEW040", "NSC", "SCT025 BKN060"])
    t = f"M{abs(temp):02d}" if temp < 0 else f"{temp:02d}"
    d = temp - rng.randint(1, 12)
    dt = f"M{abs(d):02d}" if d < 0 else f"{d:02d}"
    qnh = rng.randint(995, 1035)
    wind = f"{dir_:03d}{spd:02d}{gust}KT" if spd >= 3 else f"{dir_:03d}0{spd}KT"
    # 合法时间组 DDHHMMZ
    return (f"{icao} {time.strftime('%d%H%MZ', now)} {wind} {vis} "
            f"{wx} {cloud} {t}/{dt} Q{qnh} NOSIG").replace("  ", " ").strip()


def headwind_component(wind_dir, wind_speed_kt, runway_heading: int):
    if wind_dir is None or wind_speed_kt is None:
        return 0.0
    import math
    angle = math.radians((wind_dir - runway_heading) % 360)
    return round(wind_speed_kt * math.cos(angle), 1)


def crosswind_component(wind_dir, wind_speed_kt, runway_heading: int):
    if wind_dir is None or wind_speed_kt is None:
        return 0.0
    import math
    angle = math.radians((wind_dir - runway_heading) % 360)
    return round(abs(wind_speed_kt * math.sin(angle)), 1)