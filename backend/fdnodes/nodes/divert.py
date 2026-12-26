# -*- coding: utf-8 -*-
"""节点：改航决策（当前位置→备降场计需油 + 可达性筛选）。"""
from .. import config
from ..engine.registry import NodeDef, Socket, register
from ..services import minima
from ..services.weather import fetch_metar
from .common import haversine_nm, pick_alternate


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

    cand, seen = [], set()
    # 审查修复：手填 flight.alternate 也纳入候选（表外城市对不再直接无备降）
    for a in list(route.get("alternates_dest", []) or []) + \
            [flight.get("alternate") or ""]:
        a = (a or "").upper()
        if not a or a in seen:
            continue
        seen.add(a)
        if a in (flight["dep"]["icao"], flight["dest"]["icao"]):
            continue
        cand.append(a)
    # 审查修复：估算航路 alternates_dest 为空时回退到库内最近机场，
    # 与 fuel/weather 的自动选场保持一致，不再直接 NO-FEASIBLE-ALT
    if not cand:
        fb = pick_alternate(ctx, flight, route, None)
        if fb:
            cand.append(fb["icao"])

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
        # 审查修复：备降场天气低于最低标准 → 不可行（不只看油量）
        mw = minima.check_alternate(p, icao, ap)
        minima_ok = not any(x["severity"] == "high" for x in mw)
        if not minima_ok:
            score = -100
        # 需油：当前位置→备降场，含复飞/进近相因子与复飞油
        # 审查修复：与监控同口径乘巡航风修正因子
        dist = haversine_nm({"lat": pos["lat"], "lon": pos["lon"]}, ap)
        required = dist / cruise * ff * watch.get("wind_factor", 1.0) \
            * config.ALT_PHASE_FACTOR + ac.get("go_around_kg", 0) + reserve
        feasible = (remaining >= required) and minima_ok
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
    # 审查修复：应急油是放行前概念，不作飞行中告警线（与 flight_watch 同原则）；
    # 飞行中油量线用"备降油+储备"(MINIMUM FUEL)。
    # 与 flight_watch 的 MINIMUM FUEL 同口径（备降油+储备），
    # 避免"watch 报 MINIMUM FUEL 但 divert 仍 CONTINUE"的矛盾
    alt_fuel = watch.get("alternate_fuel_kg", 0)
    # 审查修复：与 flight_watch 完全同判据——用"预计落地剩油"(est_landing_fuel_kg)，
    # 而非当前剩油，避免"watch 报 MINIMUM FUEL 但 divert 仍 CONTINUE"。
    est_ld = watch.get("est_landing_fuel_kg")
    est_ld = remaining if est_ld is None else est_ld
    if est_ld < alt_fuel + reserve:
        reasons.append(f"预计落地剩油 {est_ld}kg 低于备降油+储备 "
                       f"{alt_fuel + reserve}kg（MINIMUM FUEL）")
    # 审查修复：CONTINUE 也须校验余油够继续飞到目的地+储备
    fuel_to_dest = watch.get("dist_to_dest_nm", 0) / cruise * ff \
        * watch.get("wind_factor", 1.0)
    if not reasons and remaining < fuel_to_dest + reserve:
        reasons.append(f"剩余油量 {remaining}kg 不足以继续飞到目的地+储备"
                       f"({fuel_to_dest + reserve:.0f}kg)")

    if reasons:
        feasible_alts.sort(key=lambda x: -x[0])
        if feasible_alts:
            action, detail = "DIVERT", f"建议改航 {feasible_alts[0][1]}"
        else:
            action = "NO-FEASIBLE-ALT"
            detail = "目的不可用且无油量可达的备降场，需立即评估就近合适机场"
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
    description="当前位置→备降场计需油（含复进近相+复飞油）、可达性筛选 → 继续/改航/无可行备降",
    inputs=[Socket("watch", "监控数据", "watch"),
            Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route")],
    outputs=[Socket("divert", "改航建议", "divert"), Socket("warnings", "告警", "list")],
    widgets=[],
    execute=exec_divert,
))