# -*- coding: utf-8 -*-
"""节点层共享助手：距离/方位、巡航高度层、备降场选择、插槽解包。

抽到此处使各节点文件单一职责，新增节点文件无需改动其他节点。
"""
import math


def haversine_nm(a, b):
    """两点大圆距离（海里）。地球半径取 3440.065 NM，结果即为 NM。"""
    la1, lo1, la2, lo2 = map(math.radians,
                             (a["lat"], a["lon"], b["lat"], b["lon"]))
    d = 2 * math.asin(math.sqrt(
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))
    return round(d * 3440.065)


def initial_bearing(a, b):
    """起始真方位（度，0-360）。"""
    la1, lo1, la2, lo2 = map(math.radians,
                             (a["lat"], a["lon"], b["lat"], b["lon"]))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = (math.cos(la1) * math.sin(la2)
         - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1))
    return math.degrees(math.atan2(y, x)) % 360


# 中国境内公制 RVSM 高度层，东/西行各一套（审查修复：此前单表+奇偶劈分错误）
EAST_LEVELS = [8900, 9500, 10100, 10700, 11300, 11900, 12500]
WEST_LEVELS = [9200, 9800, 10400, 11000, 11600, 12200]


def cruise_level_for(bearing_deg, dist_nm):
    """公制 RVSM 高度层；返回 (FL参考, 公制米)。

    说明：传入为**真方位** initial_bearing（非磁航迹）；东西行以真方位近似，
    磁差修正需各机场磁差数据（目前仅 ZSSS 有），属教学简化。
    短航线设最低层 floor，避免 100NM 也给 8900m（不考虑最低安全高度问题）。
    """
    brg = bearing_deg % 360
    east = brg < 180                      # 0–179 东行
    levels = EAST_LEVELS if east else WEST_LEVELS
    # 按航程在多档间连续映射；floor=2 保证不低于 10100/10400m
    idx = max(2, min(len(levels) - 1, round(dist_nm / 250)))
    alt_m = levels[idx]
    fl = round(alt_m / 30.48 / 10) * 10
    return fl, alt_m


def pick_alternate(ctx, flight, route, weather=None):
    """目的地备降场选择（121.639 教学简化）。

    优先航路表 alternates_dest；表外城市对回退到库内距目的地最近机场，
    使非内置航线不再必然报"无可用备降场"。weather 传入时按天气评分。
    """
    dep, dest = flight["dep"]["icao"], flight["dest"]["icao"]
    # 审查修复：手填 flight.alternate 优先，与气象/改航/燃油同口径
    if flight.get("alternate"):
        ap = ctx.data.airport(flight["alternate"].upper())
        if ap and ap["icao"] not in (dep, dest):
            return ap
    cands = []
    for a in (route.get("alternates_dest") or []):
        ap = ctx.data.airport(a)
        if ap and a not in (dep, dest):
            cands.append(ap)
    if not cands:  # 回退：库内距目的地最近且在合理半径内的非起降机场
        fb = [ap for ap in ctx.data.airports()
              if ap["icao"] not in (dep, dest)
              and haversine_nm(flight["dest"], ap) <= 250]
        cands = fb
    if not cands:
        return None

    def score(ap):
        d = haversine_nm(flight["dest"], ap)
        ils = 0 if any(r.get("ils") == "CAT II" for r in ap["runways"]) else 50
        pen = 0
        if weather:
            m = weather.get(ap["icao"])
            if m:
                p = m.get("parsed") or {}
                if p.get("visibility_m") is not None and p["visibility_m"] < 1500:
                    pen += 40
                if any("雷暴" in x for x in p.get("wx", [])):
                    pen += 60
        return d + ils + pen

    return min(cands, key=score)


def inner(val, key):
    """插槽值兼容两种约定：内层字典直用；若为完整输出则取 key。"""
    if isinstance(val, dict):
        if key in val and isinstance(val[key], dict):
            return val[key]
        return val
    return {}