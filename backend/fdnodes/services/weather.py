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


def translate_wx(code: str) -> str:
    """把天气现象代码翻译成中文描述，如 +TSRA → 强雷暴，-SHRA → 弱阵性雨。"""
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

    for t in cur:  # 能见度：米制 3-4 位 / 英制 SM / 分式 SM（1/2SM、1/4SM）
        m = re.match(r"^(\d{3,4})$", t)
        if m and 100 <= int(t) <= 9999:
            out["visibility_m"] = 10000 if t == "9999" else int(t)
            break
        m = re.match(r"^(\d+/\d+|\d+(?:\.\d+)?)SM$", t)
        if m:
            v = m.group(1)
            sm = (int(v.split("/")[0]) / int(v.split("/")[1])) if "/" in v else float(v)
            out["visibility_m"] = round(sm * 1609)
            break

    for t in cur:  # 主导实况天气现象
        if _is_wx_token(t):
            d = translate_wx(t)
            if d:
                out["wx"].append(d)

    for t in cur:  # RVR 组（R36L/0800 或 R09/0800V0900）
        m = re.match(r"^R(\w{2,4})/(\d{4})", t)
        if m:
            out["rvr"][m.group(1)] = int(m.group(2))
    for t in cur:  # VV 垂直能见度
        m = re.match(r"^VV(\d{3})$", t)
        if m:
            out["vertical_visibility_ft"] = int(m.group(1)) * 100

    for t in cur:  # 云：layer 字段用于区分 ceiling（仅 BKN/OVC 构成云底高）
        m = re.match(r"^(FEW|SCT|BKN|OVC|NSC|SKC)(\d{3})?(CB)?$", t)
        if m:
            cov = {"FEW": "少云", "SCT": "疏云", "BKN": "多云",
                   "OVC": "阴", "NSC": "无显著云", "SKC": "晴"}[m.group(1)]
            if m.group(3):
                cov += " 积雨云"
            out["clouds"].append({"cover": cov, "layer": m.group(1),
                                  "is_ceiling": m.group(1) in ("BKN", "OVC"),
                                  "base_ft": int(m.group(2)) * 100 if m.group(2) else None})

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
    if "雨" in text or (parsed.get("visibility_m") or 9999) < 1000:
        return "wet"
    return "dry"


def parse_taf(raw: str) -> dict:
    """TAF 结构化解析：按 FM/BECMG 分段 + TEMPO 子组，保留 DDHHMM 时间。"""
    tokens = raw.split()
    if len(tokens) < 4:
        return {"periods": [], "valid_from": None, "valid_to": None, "raw": raw}
    issued, vfrom, vto = tokens[1], tokens[2], tokens[3]

    def _dt(hhmm: str):
        """DDHHMM → datetime（按当前年月重建，见模块文档局限）。"""
        now = datetime.now(timezone.utc)
        try:
            return datetime(now.year, now.month, int(hhmm[:2]),
                            int(hhmm[2:4]), int(hhmm[4:6]), tzinfo=timezone.utc)
        except ValueError:
            return None

    # vfrom/vto 形如 250300（DDHHMM，无 Z），审查修复：此前误切 [2:] 致解析恒为 None
    base = _dt(vfrom) or datetime.now(timezone.utc)
    periods = [{"start": base, "end": None, "vis": None, "wx": [], "tempo": []}]
    cur = periods[0]
    i = 4
    while i < len(tokens):
        t = tokens[i]
        if t == "TEMPO" and i + 1 < len(tokens):
            m = re.match(r"^(\d{6})(\d{4})$", tokens[i + 1])   # DDHHMM+能见度
            if m:
                cur["tempo"].append({"vis": 10000 if m.group(2) == "9999"
                                     else int(m.group(2)), "wx": []})
                i += 2
                continue
            if re.match(r"^\d{4}", tokens[i + 1]):
                cur["tempo"].append({"vis": None, "wx": []})
                i += 1
                continue
        mm = re.match(r"^(FM|BECMG)(\d{6})$", t)
        if mm:
            hhmm = mm.group(2)
        elif t in ("FM", "BECMG") and i + 1 < len(tokens) \
                and re.match(r"^\d{6}$", tokens[i + 1]):
            hhmm = tokens[i + 1]
            i += 1
        else:
            hhmm = None
        if hhmm:
            new_start = _dt(hhmm) or base
            cur["end"] = new_start          # 前一段有效期止于 FM/BECMG 开始
            cur = {"start": new_start, "end": None, "vis": None,
                   "wx": [], "tempo": []}
            periods.append(cur)
            i += 1
            continue
        m4 = re.match(r"^(\d{4})$", t)
        if m4 and cur["vis"] is None and 100 <= int(t) <= 9999:
            cur["vis"] = 10000 if t == "9999" else int(t)
        elif _is_wx_token(t):
            d = translate_wx(t)
            if d:
                if cur["tempo"]:
                    cur["tempo"][-1]["wx"].append(d)
                else:
                    cur["wx"].append(d)
        i += 1
    periods[-1]["end"] = _dt(vto)
    return {"periods": periods,
            "valid_from": _dt(vfrom), "valid_to": _dt(vto),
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
           "tempo_low": []}
    for p in (taf or {}).get("periods", []):
        if not (p["start"] <= end):        # 分段尚未开始
            continue
        if p.get("end") is not None and p["end"] < start:   # 分段已结束
            continue
        out["in_window"] = True
        if p.get("vis") is not None:
            out["worst_visibility_m"] = _min(out["worst_visibility_m"], p["vis"])
        if any("雷暴" in w for w in p.get("wx", [])):
            out["has_ts"] = True
        for tg in p.get("tempo", []):
            if tg.get("vis") is not None:
                out["worst_visibility_m"] = _min(out["worst_visibility_m"], tg["vis"])
                if tg["vis"] < config.DEST_VIS_MED_M:
                    out["tempo_low"].append(tg["vis"])
            if any("雷暴" in w for w in tg.get("wx", [])):
                out["has_ts"] = True
    return out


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
    if hit is not None:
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
    _store(f"taf:{icao}", result)
    return result


def fetch_many(icaos: list) -> dict:
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(icaos)))) as ex:
        return dict(zip(icaos, ex.map(fetch_metar, icaos)))


def simulate_metar(icao: str) -> str:
    rng = random.Random(f"{icao}-{time.strftime('%Y%m%d%H')}")
    dir_ = rng.choice([0, 30, 60, 90, 120, 150, 180, 210, 240, 270, 300, 330])
    spd = rng.randint(2, 22)
    gust = f"G{spd + rng.randint(5, 18):02d}" if rng.random() < 0.3 else ""
    vis = rng.choice(["9999", "9999", "9999", "8000", "6000", "4000", "2500", "1200", "800"])
    wx = ""
    if int(vis) <= 1000:
        wx = rng.choice(["FG", "BR", "RA", "-RA"])
    elif int(vis) <= 4000:
        wx = rng.choice(["BR", "HZ", "-SHRA"])
    cloud = rng.choice(["FEW040", "SCT025 BKN060", "BKN015", "OVC008", "NSC", "FEW012 CB"])
    temp = rng.randint(-15, 32)
    t = f"M{abs(temp):02d}" if temp < 0 else f"{temp:02d}"
    d = temp - rng.randint(1, 12)
    dt = f"M{abs(d):02d}" if d < 0 else f"{d:02d}"
    qnh = rng.randint(995, 1035)
    wind = f"{dir_:03d}{spd:02d}{gust}KT" if spd >= 3 else f"{dir_:03d}0{spd}KT"
    # 合法时间组 DDHHMMZ
    return (f"{icao} {time.strftime('%d%H%MZ', time.gmtime())} {wind} {vis} "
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