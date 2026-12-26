# -*- coding: utf-8 -*-
"""运行最低标准分相校核（CCAR-121 教学简化模型，限值可经环境变量配置）。

v1.5.0 审查修复：
  · 起飞最低按发动机数（121.667：未公布起飞最低时双发 VIS 1600m、
    三发及以上 800m），不再默认 550m；
  · 目的地进近 CAT II 按 (e)(1) 用云高≥90m(300ft)、VIS/RVR≥1200m；
  · 云底高（ceiling）仅 BKN/OVC 计入，FEW/SCT 不构成云底；
  · VCTS（近场雷暴）不再当本场雷暴判 high，降为 medium；
  · 备降最低（121.643）按备降场自身进近设施分档（1 套 +1600m/+400ft，
    ≥2 套不同跑道 +800m/+200ft），基线取备降场自身 ILS 类别的近似最低。

所有告警为结构化 {"text", "severity"}；severity 供放行决策使用。
仍为教学简化：未含风/条件性预报/MEL 修正（121.643(c)），见 README。
"""
from .. import config


def _vis_warnings(vis, icao, phase, low_m, med_m, high_m):
    """能见度分级替代校核（明确标注为替代标准，不冒充 RVR）。

    审查修复：能见度缺失(None)不再当作"无风险"，而是标记"数据不完整"。
    """
    w = []
    if vis is None:
        w.append({"text": f"{icao} {phase} 能见度数据缺失，最低标准无法校核（数据不完整）",
                  "severity": "medium"})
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


def _vis_value(parsed):
    """有 RVR 数据时优先用 RVR（取在用/最小），否则用主导能见度。"""
    if parsed.get("rvr"):
        return min(parsed["rvr"].values())
    return parsed.get("visibility_m")


def _ts_warnings(wx_list, icao, phase):
    """雷暴告警：本场雷暴 high；近场雷暴(VCTS)降为 medium。"""
    w = []
    for x in wx_list or []:
        if "雷暴" in x:
            if "近场" in x:
                w.append({"text": f"{icao} {phase} 近场雷暴（VCTS），加强监控",
                          "severity": "medium"})
            else:
                w.append({"text": f"{icao} {phase} 本场雷暴活动", "severity": "high"})
    return w


def check_departure(parsed: dict, icao: str, engines: int = 2,
                    has_takeoff_alternate: bool = False) -> list:
    """起飞最低（121.667/121.649 思想）：未公布时双发 1600m、三发+ 800m。"""
    w = []
    if parsed.get("cavok"):
        return w
    base = config.DEP_VIS_TRIPLE_M if engines >= 3 else config.DEP_VIS_TWIN_M
    if has_takeoff_alternate:
        base = max(config.DEP_VIS_TRIPLE_M, base * 0.75)  # 有起飞备降场的教学放宽
    vis = _vis_value(parsed)
    w += _vis_warnings(vis, icao, "起飞", low_m=base * 2, med_m=base * 1.5,
                       high_m=base)
    w += _ts_warnings(parsed.get("wx"), icao, "起飞机场")
    if parsed.get("vertical_visibility_ft"):
        w.append({"text": f"{icao} 垂直能见度 {parsed['vertical_visibility_ft']}ft，"
                          f"视程受 obscuration 限制", "severity": "medium"})
    return w


def check_approach(parsed: dict, icao: str, ils_cat: str = "CAT I") -> list:
    """目的地进近最低：CAT I 550m/200ft；CAT II 按(e)(1) 1200m/300ft。"""
    w = []
    if parsed.get("cavok"):
        return w
    if ils_cat == "CAT II":
        base_vis, base_ceil = config.ALT_VIS_CAT2_M, config.ALT_CEIL_CAT2_FT
    else:
        # 审查修复：无 RVR 时 CAT I 用能见度≥800m（121.550），有 RVR 才用 550
        base_vis = 550 if parsed.get("rvr") else 800
        base_ceil = config.DEST_CEIL_FT
    w += _vis_warnings(_vis_value(parsed), icao, "目的地进近",
                       low_m=config.DEST_VIS_LOW_M, med_m=config.DEST_VIS_MED_M,
                       high_m=base_vis)
    w += _ts_warnings(parsed.get("wx"), icao, "目的地")
    for c in parsed.get("clouds", []):
        if not c.get("is_ceiling"):
            continue          # 仅 BKN/OVC 构成云底高
        b = c.get("base_ft")
        if b is not None and b < base_ceil:
            # 审查修复：云底低于最低标准属 minima 违规 → high（此前 medium 只到 CAUTION）
            w.append({"text": f"{icao} 云底 {b}ft 低于参考云高 {base_ceil}ft",
                      "severity": "high"})
    return w


def _alt_is_cat2(alt_airport):
    rws = (alt_airport or {}).get("runways", [])
    return any(r.get("ils") == "CAT II" for r in rws), rws


def check_alternate(parsed: dict, icao: str, alt_airport: dict = None,
                    force_cat1: bool = False) -> list:
    """备降最低（121.643）。

    审查修复：CAT II 备降直接取 1200m/300ft（(e)(1) 云高≥90m、VIS/RVR≥1200m），
    不再叠加 +1600/+800；CAT I/非精密才按跑道数加档（+1600/400 或 +800/200）。
    force_cat1：NOTAM ILS 检修时强制按 CAT I 加档（备降场也降级）。
    """
    w = []
    is_cat2, rws = _alt_is_cat2(alt_airport)
    is_cat2 = is_cat2 and not force_cat1
    if parsed.get("cavok"):
        return w
    if is_cat2:
        high_vis, ceil_ft = config.ALT_CAT2_VIS_M, config.ALT_CAT2_CEIL_FT
        w.append({"text": f"{icao} 备降采用 CAT II 最低(1200m/300ft)，"
                          f"须核实机组/飞机资格(121.643(e))", "severity": "low"})
    else:
        add_vis, add_ceil = config.ALT_VIS_ADD_M, config.ALT_CEIL_ADD_FT
        if len(rws) >= 2:
            add_vis, add_ceil = config.ALT_VIS_ADD2_M, config.ALT_CEIL_ADD2_FT
        high_vis, ceil_ft = config.DEST_VIS_M + add_vis, config.DEST_CEIL_FT + add_ceil
    w += _vis_warnings(_vis_value(parsed), icao, "备降",
                       low_m=config.DEST_VIS_LOW_M, med_m=config.DEST_VIS_MED_M,
                       high_m=high_vis)
    for c in parsed.get("clouds", []):
        if not c.get("is_ceiling"):
            continue
        b = c.get("base_ft")
        if b is not None and b < ceil_ft:
            w.append({"text": f"{icao} 备降云底 {b}ft 低于备降参考云高 "
                              f"{ceil_ft}ft", "severity": "high"})
    w += _ts_warnings(parsed.get("wx"), icao, "备降场")
    return w