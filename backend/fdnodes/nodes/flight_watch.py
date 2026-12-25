# -*- coding: utf-8 -*-
"""节点：飞行监控（位置/进度/剩油推算 + 储备线与目的天气告警）。

审查修复：
  · 滑行段耗油改用燃油计划的 taxi_kg + 可配置滑行时长（不再硬编码 15min）；
  · check_approach 传入目的地 ILS 类别，与气象节点判据一致；
  · 文案去除中英混杂（"就近 Landing"→"就近 suitable 机场"统一为规范表述）。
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
    cruise_h = dist_nm / ac["cruise_speed_kt"]
    total_min = cruise_h * 60

    t = max(0.0, min(1.5, elapsed_min / total_min))
    pos = _interp(flight["dep"], flight["dest"], min(t, 1.0))
    dist_to_dest = round(dist_nm * max(0.0, 1 - t))

    # 滑行油用机型/计划值；滑行时长可配置（审查修复：不再硬编码 15）
    taxi_kg = plan.get("taxi_kg", ac.get("taxi_kg", 120))
    taxi_min = float(config.WATCH_TAXI_MIN)
    used = taxi_kg + max(0.0, elapsed_min - taxi_min) / 60 * ac["fuel_flow_kg_h"]
    remaining = round(plan.get("total_kg", 0) - used)
    reserve = plan.get("final_reserve_kg", 0)
    contingency = plan.get("contingency_kg", 0)

    warnings = []
    if remaining < reserve:
        warnings.append({"text": f"剩余油量 {remaining}kg 低于最后储备 {reserve}kg，"
                                 f"必须立即改航至合适机场", "severity": "high"})
    elif remaining < reserve + contingency:
        warnings.append({"text": f"剩余油量 {remaining}kg 低于 储备+应急 线，进入告警状态",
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
    description="按已飞时间推算位置/进度/剩油（滑行油用计划值+可配置时长）；储备线+目的天气告警",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route"),
            Socket("fuel", "燃油计划", "fuel"),
            Socket("weather", "气象报告", "weather")],
    outputs=[Socket("watch", "监控数据", "watch"), Socket("warnings", "告警", "list")],
    widgets=[Widget("elapsed_min", "已飞时间 min", "number", 60)],
    execute=exec_flight_watch,
))