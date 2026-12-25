# -*- coding: utf-8 -*-
"""放行监控节点：飞行进程模拟与改航决策。

v1.2.0 审查修复：
  · 插槽解包回归：weather 内层字典直用，不再二次 .get（dest_weather_bad
    在注入恶劣天气时不再恒为 False）；
  · 改航需油按**当前位置→备降场**计算（原来误用目的地→备降场，
    会把不可达判为可达）；并计入复飞/进近相因子与复飞油；
  · 油量阈值用燃油计划的储备+应急线，不再硬编码 2000kg；
  · 备降场剔除起降场本身，且只评估数据库存在的机场码。
"""
import math

from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register
from ..services import minima
from ..services.weather import fetch_metar
from .flight import haversine_nm


def _interp(a, b, t):
    return {"lat": round(a["lat"] + (b["lat"] - a["lat"]) * t, 4),
            "lon": round(a["lon"] + (b["lon"] - a["lon"]) * t, 4)}


def _inner(val, key):
    if isinstance(val, dict):
        if key in val and isinstance(val[key], dict):
            return val[key]
        return val
    return {}


def exec_flight_watch(ctx, inputs, params):
    flight = inputs.get("flight")
    route_in = inputs.get("route")
    f_in = inputs.get("fuel")
    plan = f_in.get("fuel", f_in) if isinstance(f_in, dict) else f_in
    if not (flight and route_in and plan):
        raise ValueError("需要连接『飞行任务输入』『航路规划』『油量计算』节点")
    r = route_in.get("route", route_in) if isinstance(route_in, dict) else route_in

    elapsed_min = float(params.get("elapsed_min", 60))
    ac = flight["aircraft"]
    dist_nm = r["distance_nm"]
    cruise_h = dist_nm / ac["cruise_speed_kt"]
    total_min = cruise_h * 60

    t = max(0.0, min(1.5, elapsed_min / total_min))
    pos = _interp(flight["dep"], flight["dest"], min(t, 1.0))
    dist_to_dest = round(dist_nm * max(0.0, 1 - t))

    taxi = plan.get("taxi_kg", 120)
    used = taxi + max(0.0, elapsed_min - 15) / 60 * ac["fuel_flow_kg_h"]
    remaining = round(plan.get("total_kg", 0) - used)
    reserve = plan.get("final_reserve_kg", 0)
    contingency = plan.get("contingency_kg", 0)

    warnings = []
    if remaining < reserve:
        warnings.append({"text": f"剩余油量 {remaining}kg 低于最后储备 {reserve}kg，"
                                 f"必须立即就近 Landing", "severity": "high"})
    elif remaining < reserve + contingency:
        warnings.append({"text": f"剩余油量 {remaining}kg 低于 储备+应急 线，进入告警状态",
                         "severity": "medium"})

    dest_bad = False
    wdict = _inner(inputs.get("weather"), "weather")
    m = wdict.get(flight["dest"]["icao"])
    if m:
        mw = minima.check_approach(m["parsed"], flight["dest"]["icao"])
        if any(x["severity"] == "high" for x in mw):
            dest_bad = True
        warnings += mw

    return {
        "watch": {
            "callsign": flight["callsign"],
            "elapsed_min": elapsed_min,
            "progress_pct": round(min(t, 1) * 100, 1),
            "position": pos,
            "dist_to_dest_nm": dist_to_dest,
            "fuel_remaining_kg": remaining,
            "fuel_plan_total_kg": plan.get("total_kg", 0),
            "final_reserve_kg": reserve,
            "contingency_kg": contingency,
            "eta_min": round(total_min - elapsed_min, 1) if t < 1 else 0,
            "dest_weather_bad": dest_bad,
        },
        "warnings": warnings,
        "logs": [f"{flight['callsign']} 已飞 {elapsed_min:.0f}min"
                 f"（进度 {round(min(t, 1) * 100)}%），距目的 {dist_to_dest}NM，"
                 f"剩油 {remaining}kg"],
    }


register(NodeDef(
    type="flight_watch", title="飞行监控", category="监控",
    description="按已飞时间推算位置/进度/剩油；储备线+目的天气（分相校核）告警",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route"),
            Socket("fuel", "燃油计划", "fuel"),
            Socket("weather", "气象报告", "weather")],
    outputs=[Socket("watch", "监控数据", "watch"), Socket("warnings", "告警", "list")],
    widgets=[Widget("elapsed_min", "已飞时间 min", "number", 60)],
    execute=exec_flight_watch,
))


def exec_divert(ctx, inputs, params):
    w_in = inputs.get("watch")
    watch = w_in.get("watch", w_in) if isinstance(w_in, dict) else w_in
    flight = inputs.get("flight")
    r_in = inputs.get("route")
    route = r_in.get("route", r_in) if isinstance(r_in, dict) else (r_in or {})
    if not (watch and flight):
        raise ValueError("需要连接『飞行监控』和『飞行任务输入』节点")

    ac = flight["aircraft"]
    cruise = ac["cruise_speed_kt"]
    ff = ac["fuel_flow_kg_h"]
    remaining = watch.get("fuel_remaining_kg", 0)
    reserve = watch.get("final_reserve_kg", 0)
    contingency = watch.get("contingency_kg", 0)
    pos = watch.get("position") or flight["dep"]

    # 候选备降场：目的地侧列表，剔除起降场本身与未知机场码
    cand, seen = [], set()
    for a in route.get("alternates_dest", []) or []:
        a = (a or "").upper()
        if not a or a in seen:
            continue
        seen.add(a)
        if a in (flight["dep"]["icao"], flight["dest"]["icao"]):
            continue
        cand.append(a)

    alt_report, feasible_alts = [], []
    for icao in cand:
        ap = ctx.data.airport(icao)
        if not ap:
            alt_report.append({"icao": icao, "source": "unknown",
                               "feasible": False, "score": -1,
                               "note": "机场码不在数据库中，不评估、不推荐"})
            continue
        m = fetch_metar(icao)
        p = m["parsed"]
        score = 100
        if p.get("visibility_m") is not None and p["visibility_m"] < 1500:
            score -= 40
        if any("雷暴" in x for x in p.get("wx", [])):
            score -= 60
        if p.get("wind_gust_kt") and p["wind_gust_kt"] > 30:
            score -= 20
        if any(c.get("base_ft") and c["base_ft"] < 400 for c in p.get("clouds", [])):
            score -= 20
        # 需油：当前位置→备降场（审查修复），含复飞/进近相因子与复飞油
        dist = haversine_nm({"lat": pos["lat"], "lon": pos["lon"]}, ap)
        required = dist / cruise * ff * config.ALT_PHASE_FACTOR \
            + ac.get("go_around_kg", 0) + reserve
        feasible = remaining >= required
        if feasible:
            feasible_alts.append((score, icao))
        alt_report.append({"icao": icao, "source": m["source"],
                           "visibility_m": p.get("visibility_m"),
                           "dist_from_now_nm": round(dist),
                           "required_fuel_kg": round(required),
                           "feasible": feasible, "score": score})

    reasons = []
    if watch.get("dest_weather_bad"):
        reasons.append("目的地天气低于运行标准")
    if remaining < reserve + contingency:
        reasons.append(f"剩余油量 {remaining}kg 低于储备+应急线")

    if reasons:
        feasible_alts.sort(key=lambda x: -x[0])
        if feasible_alts:
            action, detail = "DIVERT", f"建议改航 {feasible_alts[0][1]}"
        else:
            action = "NO-FEASIBLE-ALT"
            detail = "目的不可用且无油量可达的备降场，需立即评估就近 Landing"
            reasons.append("无可行备降场")
    else:
        action, detail = "CONTINUE", "天气与油量均在标准内，继续飞向目的地"

    return {
        "divert": {"action": action, "detail": detail, "reasons": reasons,
                   "alternates": alt_report, "callsign": watch.get("callsign")},
        "warnings": [{"text": r, "severity": "high"} for r in reasons]
        if action != "CONTINUE" else [],
        "logs": [f"监控决策: {action} —— {detail}"],
    }


register(NodeDef(
    type="divert_decision", title="改航决策", category="监控",
    description="当前位置→备降场计需油（含复进近相+复飞油）；可达性筛选后给继续/改航建议",
    inputs=[Socket("watch", "监控数据", "watch"),
            Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route")],
    outputs=[Socket("divert", "改航建议", "divert"), Socket("warnings", "告警", "list")],
    widgets=[],
    execute=exec_divert,
))