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
        base_vis, base_ceil = config.DEST_VIS_M, config.DEST_CEIL_FT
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


def _alt_baseline(alt_airport):
    """备降场自身进近设施对应的近似最低（CAT II→1200/300，否则 550/200）。"""
    rws = (alt_airport or {}).get("runways", [])
    best = "CAT I"
    if any(r.get("ils") == "CAT II" for r in rws):
        best = "CAT II"
    if best == "CAT II":
        return config.ALT_VIS_CAT2_M, config.ALT_CEIL_CAT2_FT, rws
    return config.DEST_VIS_M, config.DEST_CEIL_FT, rws


def check_alternate(parsed: dict, icao: str, alt_airport: dict = None) -> list:
    """备降最低（121.643）：基线取备降场自身 ILS 近似最低，
    再按备降场自身进近设施套数加档（1 套 +1600/400，≥2 套不同 +800/200）。"""
    w = []
    base_vis, base_ceil, rws = _alt_baseline(alt_airport)
    # 审查修复：分档看"不同跑道"数（≥2 条跑道进近），而非 ILS 类别是否不同
    add_vis, add_ceil = config.ALT_VIS_ADD_M, config.ALT_CEIL_ADD_FT
    if len(rws) >= 2:
        add_vis, add_ceil = config.ALT_VIS_ADD2_M, config.ALT_CEIL_ADD2_FT
    if base_ceil == config.ALT_CEIL_CAT2_FT:
        # 121.643(e)：CAT II/III 备降最低须机组/飞机资格（含 III 类一发失效进近能力）
        w.append({"text": f"{icao} 备降采用 CAT II/III 最低，须核实机组/飞机资格"
                          f"(含 III 类一发失效进近能力, 121.643(e))",
                  "severity": "medium"})
    if parsed.get("cavok"):
        return w
    w += _vis_warnings(_vis_value(parsed), icao, "备降",
                       low_m=config.DEST_VIS_MED_M, med_m=config.DEST_VIS_MED_M,
                       high_m=base_vis + add_vis)
    for c in parsed.get("clouds", []):
        if not c.get("is_ceiling"):
            continue
        b = c.get("base_ft")
        if b is not None and b < base_ceil + add_ceil:
            # 审查修复：备降云底低于标准与目的地同条件一致 → high
            w.append({"text": f"{icao} 备降云底 {b}ft 低于备降参考云高 "
                              f"{base_ceil + add_ceil}ft", "severity": "high"})
    w += _ts_warnings(parsed.get("wx"), icao, "备降场")
    return w