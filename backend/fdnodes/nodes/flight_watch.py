# -*- coding: utf-8 -*-
"""节点：飞行监控（位置/进度/剩油推算 + 油量/目的天气告警）。

审查修复：
  · 滑行段耗油改用燃油计划的 taxi_kg + 可配置滑行时长（不再硬编码 15min）；
  · check_approach 传入目的地 ILS 类别，与气象节点判据一致；
  · 飞行中油量告警改用"预计落地剩油"对比"备降油+最后储备"：
    低于最后储备 → MAYDAY FUEL；低于备降油+储备 → MINIMUM FUEL。
    （应急油是放行前概念，不作为飞行中告警线。）
"""
from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register
from ..services import minima
from .common import inner


def _interp(a, b, t):
    return {"lat": round(a["lat"] + (b["lat"] - a["lat"]) * t, 4),
            "lon": round(a["lon"] + (b["lon"] - a["lon"]) * t, 4)}


def _best_ils(airport):
    cats = [r.get("ils", "CAT I") for r in (airport or {}).get("runways", [])]
    return "CAT II" if "CAT II" in cats else "CAT I"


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
    # 审查修复：ETA/总时与燃油节点同口径，乘巡航风修正因子
    wf = plan.get("wind_factor", 1.0)
    cruise_h = dist_nm / ac["cruise_speed_kt"] * wf
    total_min = cruise_h * 60

    # 审查修复：进度/位置扣除滑行时间（滑行阶段不应往前飞）
    taxi_min = float(config.WATCH_TAXI_MIN)
    airborne_min = max(0.0, elapsed_min - taxi_min)
    t = max(0.0, min(1.5, airborne_min / total_min))
    pos = _interp(flight["dep"], flight["dest"], min(t, 1.0))
    dist_to_dest = round(dist_nm * max(0.0, 1 - t))

    # 滑行油用机型/计划值；滑行时长可配置
    taxi_kg = plan.get("taxi_kg", ac.get("taxi_kg", 120))
    used = taxi_kg + airborne_min / 60 * ac["fuel_flow_kg_h"]
    remaining = round(plan.get("total_kg", 0) - used)
    reserve = plan.get("final_reserve_kg", 0)
    contingency = plan.get("contingency_kg", 0)
    alt_fuel = plan.get("alternate_kg", 0)

    # 预计落地剩油 = 当前剩油 − 当前位置到目的地的耗油
    # 审查修复：与燃油节点同口径，乘以巡航风修正因子
    wf = plan.get("wind_factor", 1.0)
    fuel_to_dest = dist_to_dest / ac["cruise_speed_kt"] * \
        ac["fuel_flow_kg_h"] * wf
    est_landing_fuel = round(remaining - fuel_to_dest)

    warnings = []
    if est_landing_fuel < reserve:
        warnings.append({"text": f"预计落地剩油 {est_landing_fuel}kg 低于最后储备 "
                                 f"{reserve}kg —— MAYDAY FUEL，立即改航并宣布应急",
                         "severity": "high"})
    elif est_landing_fuel < alt_fuel + reserve:
        warnings.append({"text": f"预计落地剩油 {est_landing_fuel}kg 低于 备降油+储备 "
                                 f"{alt_fuel + reserve}kg —— 宣布 MINIMUM FUEL 最低油量",
                          "severity": "medium"})

    dest_bad = False
    wdict = inner(inputs.get("weather"), "weather")
    m = wdict.get(flight["dest"]["icao"])
    if m:
        mw = minima.check_approach(m["parsed"], flight["dest"]["icao"],
                                   _best_ils(flight["dest"]))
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
            "est_landing_fuel_kg": est_landing_fuel,
            "fuel_plan_total_kg": plan.get("total_kg", 0),
            "final_reserve_kg": reserve,
            "contingency_kg": contingency,   # 审查修复：写出供改航决策使用
            "alternate_fuel_kg": alt_fuel,
            "wind_factor": wf,               # 审查修复：同口径供改航使用
            "eta_min": round(total_min - airborne_min, 1) if t < 1 else 0,
            "dest_weather_bad": dest_bad,
        },
        "warnings": warnings,
        "logs": [f"{flight['callsign']} 已飞 {elapsed_min:.0f}min"
                 f"（进度 {round(min(t, 1) * 100)}%），距目的 {dist_to_dest}NM，"
                 f"剩油 {remaining}kg，预计落地 {est_landing_fuel}kg"],
    }


register(NodeDef(
    type="flight_watch", title="飞行监控", category="监控",
    description="位置/进度/剩油推算；预计落地剩油对比备降+储备（MINIMUM/MAYDAY FUEL）+目的天气告警",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route"),
            Socket("fuel", "燃油计划", "fuel"),
            Socket("weather", "气象报告", "weather")],
    outputs=[Socket("watch", "监控数据", "watch"), Socket("warnings", "告警", "list")],
    widgets=[Widget("elapsed_min", "已飞时间 min", "number", 60)],
    execute=exec_flight_watch,
))