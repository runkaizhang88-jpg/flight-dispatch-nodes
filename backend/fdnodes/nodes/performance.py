# -*- coding: utf-8 -*-
"""跑道性能分析节点：双向起飞/着陆距离校核与侧风限制检查。

v1.2.0 审查修复：
  · 插槽解包回归：inputs["weather"]/["weights"] 已是内层字典，不再二次 .get；
  · 高度温度因子改用**压力高度**（标高 + QNH 修正），QNH 不再被解析后闲置；
  · 侧风检查使用稳风/阵风取大值；侧风硬限优先取机型字段 xwind_limit_kt；
  · 道面状态三档：dry / wet / contaminated（FZRA、SHRASN 等解析为空时
    不再按干跑道）；
  · 着陆重量因子分母改为 MLW（原来误用 MTOW，系统性低估 4-7%）。

模型局限（论文需声明）：基准距离与风修正系数为教学取值（无 AFM 出处）；
跑道长度直接当作可用跑道长度（未区分 TORA/TODA/ASDA/LDA、内移入口、坡度）。
"""
import re

from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register
from ..services.weather import (crosswind_component, headwind_component,
                                surface_state)


def runway_headings(name: str) -> list:
    """"36L/18R" → [360, 180]"""
    heads = []
    for part in str(name).split("/"):
        m = re.match(r"(\d{2})", part.strip())
        if m:
            heads.append(int(m.group(1)) * 10)
    return heads


def _inner(val, key):
    """插槽值兼容两种约定：内层字典直用；若为完整输出则取 key。"""
    if isinstance(val, dict):
        if key in val and isinstance(val[key], dict):
            return val[key]
        return val
    return {}


def _pressure_altitude(elev_ft, qnh):
    """压力高度 ≈ 标高 + (1013.25 − QNH) × 27 ft/ hPa。"""
    if qnh is None:
        return elev_ft
    return round(elev_ft + (1013.25 - qnh) * 27)


def exec_runway(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    wdict = _inner(inputs.get("weather"), "weather")      # 解包修复
    wdata = _inner(inputs.get("weights"), "weights")      # 解包修复
    ac = flight["aircraft"]
    tow = wdata.get("tow_kg", ac["mtow_kg"])
    lw = wdata.get("est_ldw_kg", ac["mlw_kg"])
    min_margin = float(params.get("min_margin_m", 300))
    xwind_hard = float(ac.get("xwind_limit_kt", config.XWIND_HARD_KT))
    xwind_soft = float(config.XWIND_SOFT_KT)
    warnings = []

    dep_w = wdict.get(flight["dep"]["icao"], {}).get("parsed")
    dest_w = wdict.get(flight["dest"]["icao"], {}).get("parsed")

    degraded = dep_w is None
    temp_c = (dep_w or {}).get("temp_c")
    if temp_c is None:
        temp_c = 20
    state = surface_state(dep_w) if dep_w else "dry"
    if degraded:
        warnings.append({"text": "无起飞机场气象数据，性能按标准日假设(20℃/干/静风)评估",
                         "severity": "medium"})
    if dest_w is None:
        warnings.append({"text": "无目的机场气象数据，着陆校核按标准日假设评估",
                         "severity": "medium"})

    pa_dep = _pressure_altitude(flight["dep"]["elevation_ft"],
                                (dep_w or {}).get("qnh_hpa"))
    surf_factor = {"dry": 1.0, "wet": 1.18, "contaminated": 1.35}[state]

    # 起飞：重量因子以 MTOW 归一
    wf_to = 0.75 + 0.25 * (min(tow, ac["mtow_kg"]) / ac["mtow_kg"]) ** 1.5
    ef_to = 1 + ac["alt_penalty_per_1000ft"] * (pa_dep / 1000) \
        + ac["temp_penalty_per_10c"] * max(0, (temp_c - 20) / 10)
    to_candidates = []
    for rwy in flight["dep"]["runways"]:
        for heading in runway_headings(rwy["name"]):
            wd = dep_w or {}
            wind_eff = max(wd.get("wind_speed_kt") or 0,
                           wd.get("wind_gust_kt") or 0) or None
            hw = headwind_component(wd.get("wind_dir"), wind_eff, heading)
            xw = crosswind_component(wd.get("wind_dir"), wind_eff, heading)
            d = ac["takeoff_base_m"] * wf_to * ef_to * surf_factor - hw * 18
            d = max(400, round(d))
            margin = rwy["length_m"] - d
            ok = margin >= min_margin
            if xw > xwind_hard:
                ok = False
                warnings.append({"text": f"{rwy['name']} 方向{heading:03d}° 侧风 {xw}kt "
                                         f"超机型硬限 {xwind_hard}kt，该方向不可用",
                                 "severity": "high"})
            elif xw > xwind_soft:
                warnings.append({"text": f"{rwy['name']} 方向{heading:03d}° 侧风 {xw}kt "
                                         f"超软限 {xwind_soft}kt，需谨慎",
                                 "severity": "medium"})
            to_candidates.append({"runway": rwy["name"], "heading": heading,
                                  "length_m": rwy["length_m"], "takeoff_dist_m": d,
                                  "margin_m": margin, "headwind_kt": hw,
                                  "crosswind_kt": xw, "ok": ok})

    # 着陆：重量因子以 MLW 归一（审查修复）
    d_temp = (dest_w or {}).get("temp_c")
    if d_temp is None:
        d_temp = 20
    d_state = surface_state(dest_w) if dest_w else "dry"
    pa_dest = _pressure_altitude(flight["dest"]["elevation_ft"],
                                 (dest_w or {}).get("qnh_hpa"))
    surf_d = {"dry": 1.0, "wet": 1.18, "contaminated": 1.35}[d_state]
    wf_ld = 0.75 + 0.25 * (min(lw, ac["mlw_kg"]) / ac["mlw_kg"]) ** 1.5
    ef_ld = 1 + ac["alt_penalty_per_1000ft"] * (pa_dest / 1000) \
        + ac["temp_penalty_per_10c"] * max(0, (d_temp - 20) / 10)
    ld_candidates = []
    for rwy in flight["dest"]["runways"]:
        for heading in runway_headings(rwy["name"]):
            wd = dest_w or {}
            wind_eff = max(wd.get("wind_speed_kt") or 0,
                           wd.get("wind_gust_kt") or 0) or None
            hw = headwind_component(wd.get("wind_dir"), wind_eff, heading)
            d = ac["landing_base_m"] * wf_ld * ef_ld * surf_d - hw * 12
            d = max(350, round(d))
            margin = rwy["length_m"] - d
            ld_candidates.append({"runway": rwy["name"], "heading": heading,
                                  "length_m": rwy["length_m"], "landing_dist_m": d,
                                  "margin_m": margin, "headwind_kt": hw,
                                  "ok": margin >= min_margin})

    to_ok = sorted([c for c in to_candidates if c["ok"]], key=lambda c: -c["margin_m"])
    ld_ok = sorted([c for c in ld_candidates if c["ok"]], key=lambda c: -c["margin_m"])
    if not to_ok:
        warnings.append({"text": "起飞机场无满足裕度的跑道方向，考虑减载/减油/等待",
                         "severity": "high"})

    best_to, best_ld = (to_ok[0] if to_ok else None), (ld_ok[0] if ld_ok else None)
    return {
        "analysis": {
            "airport": flight["dep"]["icao"], "temp_c": temp_c,
            "surface_state": state, "pressure_altitude_ft": pa_dep,
            "qnh_hpa": (dep_w or {}).get("qnh_hpa"),
            "tow_kg": round(tow), "est_ldw_kg": round(lw),
            "degraded": degraded or dest_w is None,
            "takeoff_candidates": to_candidates,
            "landing_candidates": ld_candidates,
            "recommended_takeoff": (f"{best_to['runway']} / {best_to['heading']:03d}°"
                                    if best_to else None),
            "recommended_landing": (f"{best_ld['runway']} / {best_ld['heading']:03d}°"
                                    if best_ld else None),
        },
        "warnings": warnings,
        "logs": [f"推荐起飞 {best_to['runway'] if best_to else '无'}"
                 f"({best_to['takeoff_dist_m'] if best_to else '-'}m)，"
                 f"推荐着陆 {best_ld['runway'] if best_ld else '无'}，"
                 f"道面 {state}，压力高度 {pa_dep}ft"],
    }


register(NodeDef(
    type="runway_analysis", title="跑道性能分析", category="计算",
    description="双向起降距离、压力高度、阵风侧风(机型限)、三档道面状态；无气象降级告警",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("weather", "气象报告", "weather"),
            Socket("weights", "重量数据", "weights")],
    outputs=[Socket("analysis", "分析结果", "analysis"), Socket("warnings", "告警", "list")],
    widgets=[Widget("min_margin_m", "最小裕度 m", "number", 300)],
    execute=exec_runway,
))