# -*- coding: utf-8 -*-
"""节点：跑道性能分析（双向起降距离、侧风、压力高度、道面状态）。

审查修复：
  · 着陆方向全部不满足裕度时发 high 告警（此前静默返回 None）；
  · 目的机场着陆侧风同样校核（此前只查起飞侧风）。
"""
import re

from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register
from ..services import performance as perf
from ..services.weather import (crosswind_component, headwind_component,
                                surface_state)
from .common import inner


def runway_headings(name: str) -> list:
    """"36L/18R" → [360, 180]"""
    heads = []
    for part in str(name).split("/"):
        m = re.match(r"(\d{2})", part.strip())
        if m:
            heads.append(int(m.group(1)) * 10)
    return heads


def _pressure_altitude(elev_ft, qnh):
    if qnh is None:
        return elev_ft
    return round(elev_ft + (1013.25 - qnh) * 27)


def exec_runway(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    wdict = inner(inputs.get("weather"), "weather")
    wdata = inner(inputs.get("weights"), "weights")
    ac = flight["aircraft"]
    tow = wdata.get("tow_kg", ac["mtow_kg"])
    lw = wdata.get("est_ldw_kg", ac["mlw_kg"])
    min_margin = float(params.get("min_margin_m", 300))
    xwind_hard = float(ac.get("xwind_limit_kt", config.XWIND_HARD_KT))
    xwind_soft = float(config.XWIND_SOFT_KT)
    warnings = []

    dep_w = wdict.get(flight["dep"]["icao"], {}).get("parsed")
    dest_w = wdict.get(flight["dest"]["icao"], {}).get("parsed")

    # 审查修复：VRB 变向风时侧风/顶风不确定，显式告警而非静默按 0 侧风
    for nm, w in (("起飞", dep_w), ("目的", dest_w)):
        if w and w.get("wind_variable"):
            warnings.append({"text": f"{nm}机场 VRB 变向风，侧风/顶风校核不确定",
                             "severity": "medium"})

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
    surf_factor = perf.SURF_FACTOR[state]

    wf_to = 0.75 + 0.25 * (min(tow, ac["mtow_kg"]) / ac["mtow_kg"]) ** 1.5
    ef_to = 1 + ac["alt_penalty_per_1000ft"] * (pa_dep / 1000) \
        + ac["temp_penalty_per_10c"] * max(0, (temp_c - 20) / 10)
    # 审查修复：METAR 风向为真北、跑道编号为磁向，需磁差修正（虹桥 -5.78°）
    dep_mag = flight["dep"].get("mag_variance_deg", 0)
    to_candidates = []
    for rwy in flight["dep"]["runways"]:
        for heading in runway_headings(rwy["name"]):
            true_h = heading + dep_mag
            wd = dep_w or {}
            # 审查修复：顶风修正只用持续风（阵风给顶风折扣非保守）；
            # 侧风校核用 持续风/阵风 取大（保守）
            steady = wd.get("wind_speed_kt")
            gusty = max(steady or 0, wd.get("wind_gust_kt") or 0) or None
            hw = headwind_component(wd.get("wind_dir"), steady, true_h)
            xw = crosswind_component(wd.get("wind_dir"), gusty, true_h)
            d = ac["takeoff_base_m"] * wf_to * ef_to * surf_factor \
                - hw * perf.TAKEOFF_HW_COEF_M_PER_KT
            d = max(400, round(d))
            # 审查修复：内移入口只影响对应着陆方向，起飞用全长
            avail_to = rwy["length_m"]
            margin = avail_to - d
            ok = margin >= min_margin
            # 审查修复：单方向超限只标记该方向不可用（medium），不全局 high；
            # 仅当"无任何可用方向"才 high（见下方汇总）。
            if xw > xwind_hard:
                ok = False
                warnings.append({"text": f"{rwy['name']} 方向{heading:03d}° 侧风 {xw}kt "
                                         f"超机型硬限 {xwind_hard}kt，该方向不可用",
                                 "severity": "medium"})
            elif xw > xwind_soft:
                warnings.append({"text": f"{rwy['name']} 方向{heading:03d}° 侧风 {xw}kt "
                                         f"超软限 {xwind_soft}kt，需谨慎",
                                 "severity": "low"})
            if hw is not None and hw < -config.TAILWIND_MAX_KT:
                ok = False
                warnings.append({"text": f"{rwy['name']} 方向{heading:03d}° 起飞尾风 "
                                         f"{-hw:.0f}kt 超限 {config.TAILWIND_MAX_KT}kt，该方向不可用",
                                 "severity": "medium"})
            to_candidates.append({"runway": rwy["name"], "heading": heading,
                                  "length_m": rwy["length_m"], "takeoff_dist_m": d,
                                  "margin_m": margin, "headwind_kt": hw,
                                  "crosswind_kt": xw, "ok": ok})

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
    dest_mag = flight["dest"].get("mag_variance_deg", 0)
    # 121.195/121.197：喷气机着陆需用距离 ≤ 目的地 LDA 的 60%，湿跑道 ×1.15
    lda_factor = perf.LDA_FACTOR
    wet_mult = perf.WET_MULT if d_state in ("wet", "contaminated") else 1.0
    ld_candidates = []
    for rwy in flight["dest"]["runways"]:
        for heading in runway_headings(rwy["name"]):
            true_h = heading + dest_mag
            wd = dest_w or {}
            steady = wd.get("wind_speed_kt")
            gusty = max(steady or 0, wd.get("wind_gust_kt") or 0) or None
            hw = headwind_component(wd.get("wind_dir"), steady, true_h)
            xw = crosswind_component(wd.get("wind_dir"), gusty, true_h)
            d = ac["landing_base_m"] * wf_ld * ef_ld * surf_d \
                - hw * perf.LANDING_HW_COEF_M_PER_KT
            d = max(350, round(d))
            # 审查修复：内移入口只扣对应着陆方向，反向着陆与起飞用全长
            lda = rwy["length_m"]
            if heading == rwy.get("displaced_heading") and \
                    rwy.get("displaced_threshold_m"):
                lda -= rwy["displaced_threshold_m"]
            required = d * wet_mult
            margin = lda - required
            ok = required <= lda_factor * lda   # 60% LDA 规则
            if xw > xwind_hard:
                ok = False
                warnings.append({"text": f"目的 {rwy['name']} 方向{heading:03d}° 着陆侧风 "
                                         f"{xw}kt 超硬限 {xwind_hard}kt，该方向不可用",
                                 "severity": "medium"})
            elif xw > xwind_soft:
                warnings.append({"text": f"目的 {rwy['name']} 方向{heading:03d}° 着陆侧风 "
                                         f"{xw}kt 超软限 {xwind_soft}kt", "severity": "low"})
            if hw is not None and hw < -config.TAILWIND_MAX_KT:
                ok = False
                warnings.append({"text": f"目的 {rwy['name']} 方向{heading:03d}° 尾风 "
                                         f"{-hw:.0f}kt 超限 {config.TAILWIND_MAX_KT}kt，该方向不可用",
                                 "severity": "medium"})
            ld_candidates.append({"runway": rwy["name"], "heading": heading,
                                  "length_m": rwy["length_m"], "landing_dist_m": d,
                                  "margin_m": margin, "headwind_kt": hw,
                                  "crosswind_kt": xw, "ok": ok})

    to_ok = sorted([c for c in to_candidates if c["ok"]], key=lambda c: -c["margin_m"])
    ld_ok = sorted([c for c in ld_candidates if c["ok"]], key=lambda c: -c["margin_m"])
    if not to_ok:
        warnings.append({"text": "起飞机场无满足裕度的跑道方向，考虑减载/减油/等待",
                         "severity": "high"})
    if not ld_ok:
        warnings.append({"text": "目的机场无满足裕度的着陆方向，考虑减油/等待/备降",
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
            # 审查修复：主输出内嵌 warnings，直连数据插槽也携带告警
            "warnings": warnings,
        },
        "warnings": warnings,
        "logs": [f"推荐起飞 {best_to['runway'] if best_to else '无'}"
                 f"({best_to['takeoff_dist_m'] if best_to else '-'}m)，"
                 f"推荐着陆 {best_ld['runway'] if best_ld else '无'}，"
                 f"道面 {state}，压力高度 {pa_dep}ft"],
    }


register(NodeDef(
    type="runway_analysis", title="跑道性能分析", category="计算",
    description="双向起降距离、起降侧风(机型限)、压力高度、三档道面；着陆全失败发 high 告警",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("weather", "气象报告", "weather"),
            Socket("weights", "重量数据", "weights")],
    outputs=[Socket("analysis", "分析结果", "analysis"), Socket("warnings", "告警", "list")],
    widgets=[Widget("min_margin_m", "最小裕度 m", "number", 300)],
    execute=exec_runway,
))