# -*- coding: utf-8 -*-
"""运行最低标准分相校核（CCAR-121 教学简化模型，限值可经环境变量配置）。

v1.2.0 审查修复：不再用一套限值同时判起飞/目的地/备降场。

分相说明：
  · 起飞最低（121.649 思想）：取决于发动机数量、跑道视程/灯光与起飞备降场。
    本系统以 DEP_VIS 为"无起飞备降场"演示值；若存在起飞备降场则放宽一档。
    注：真实起飞最低为 RVR/云底矩阵，本处用能见度替代并显式标注。
  · 目的地进近（121.667/628 思想）：CAT I 参考 RVR 550 m / DH 60 m。
    系统无 RVR 与 DH 数据，以能见度/云底做分级替代；若 METAR 含 RVR 组
    则优先使用 RVR 判定。机场进近设施（ILS CAT II/I）来自机场数据。
  · 备降场最低（121.643 思想）：在目的地进近最低基础上增加
    +1600 m / +400 ft（≈120 m）；双跑道不同进近设施再加 +800 m / +200 ft
    的简化档位（此处用"该机场是否有 CAT II"区分演示）。

所有告警为结构化 {"text", "severity"}；severity 供放行决策使用。
"""
from .. import config


def _vis_warnings(vis, icao, phase, low_m, med_m, high_m):
    """能见度分级替代校核（明确标注为替代标准，不冒充 RVR）。"""
    w = []
    if vis is None:
        return w
    if vis < high_m:
        w.append({"text": f"{icao} {phase} 能见度 {vis}m 低于参考 RVR "
                          f"{high_m}m（能见度替代值，非实测 RVR）",
                  "severity": "high"})
    elif vis < med_m:
        w.append({"text": f"{icao} {phase} 能见度 {vis}m 偏低，须结合 RVR/DH 核实",
                  "severity": "medium"})
    elif vis < low_m:
        w.append({"text": f"{icao} {phase} 能见度 {vis}m 边缘，关注趋势",
                  "severity": "low"})
    return w


def check_departure(parsed: dict, icao: str, has_takeoff_alternate: bool) -> list:
    w = []
    if parsed.get("cavok"):
        return w
    high = config.DEP_VIS_M if not has_takeoff_alternate else config.DEP_VIS_MED_M
    med = config.DEP_VIS_MED_M if not has_takeoff_alternate else config.DEST_VIS_LOW_M
    vis = parsed.get("visibility_m")
    # 有 RVR 数据时优先用 RVR
    if parsed.get("rvr"):
        vis = min(parsed["rvr"].values())
    w += _vis_warnings(vis, icao, "起飞", low_m=med, med_m=med, high_m=high)
    for x in parsed.get("wx", []):
        if "雷暴" in x:
            w.append({"text": f"{icao} 起飞机场雷暴活动", "severity": "high"})
    if parsed.get("vertical_visibility_ft"):
        w.append({"text": f"{icao} 垂直能见度 {parsed['vertical_visibility_ft']}ft，"
                          f"视程受 obscuration 限制", "severity": "medium"})
    return w


def check_approach(parsed: dict, icao: str, ils_cat: str = "CAT I") -> list:
    """目的地进近最低：CAT II 机场允许更低演示值，CAT I 用 550 参考。"""
    w = []
    if parsed.get("cavok"):
        return w
    base = config.DEST_VIS_M if ils_cat == "CAT I" else max(300, config.DEST_VIS_M - 250)
    vis = parsed.get("visibility_m")
    if parsed.get("rvr"):
        vis = min(parsed["rvr"].values())
    w += _vis_warnings(vis, icao, "目的地进近",
                       low_m=config.DEST_VIS_LOW_M, med_m=config.DEST_VIS_MED_M,
                       high_m=base)
    for x in parsed.get("wx", []):
        if "雷暴" in x:
            w.append({"text": f"{icao} 目的地雷暴活动", "severity": "high"})
    for c in parsed.get("clouds", []):
        b = c.get("base_ft")
        if b is not None and b < config.DEST_CEIL_FT:
            w.append({"text": f"{icao} 云底 {b}ft 低于参考云高 "
                              f"{config.DEST_CEIL_FT}ft", "severity": "medium"})
    return w


def check_alternate(parsed: dict, icao: str, alt_airport: dict = None) -> list:
    """备降场最低 = 目的地进近最低 + 增量（121.643 教学简化）。

    审查修复：加严档方向写反（此前 -=）且误按目的地 ILS 分档。
    现按备降场自身跑道配置分档：两跑道且进近设施不同 → 再加 +800m/+200ft。
    """
    w = []
    add_vis = config.ALT_VIS_ADD_M
    add_ceil = config.ALT_CEIL_ADD_FT
    rws = (alt_airport or {}).get("runways", [])
    ils_set = {r.get("ils", "CAT I") for r in rws}
    if len(rws) >= 2 and len(ils_set) > 1:
        add_vis += 800   # 双跑道不同进近设施：加严（121.643 思想）
        add_ceil += 200
    if parsed.get("cavok"):
        return w
    vis = parsed.get("visibility_m")
    if parsed.get("rvr"):
        vis = min(parsed["rvr"].values())
    w += _vis_warnings(vis, icao, "备降",
                       low_m=config.DEST_VIS_MED_M, med_m=config.DEST_VIS_MED_M,
                       high_m=config.DEST_VIS_M + add_vis)
    for c in parsed.get("clouds", []):
        b = c.get("base_ft")
        if b is not None and b < config.DEST_CEIL_FT + add_ceil:
            w.append({"text": f"{icao} 备降云底 {b}ft 低于备降参考云高 "
                              f"{config.DEST_CEIL_FT + add_ceil}ft",
                      "severity": "medium"})
    for x in parsed.get("wx", []):
        if "雷暴" in x:
            w.append({"text": f"{icao} 备降场雷暴活动", "severity": "high"})
    return w