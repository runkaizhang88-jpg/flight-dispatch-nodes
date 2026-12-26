# -*- coding: utf-8 -*-
"""节点：油量计算（CCAR-121.657/663 教学简化）。

审查修复（v1.5.0）：
  · weather 插槽真实生效：备降场选择按 ETA 前实况/预报评分（121.639 思想）；
  · 手填备降场 ICAO 不存在时直接报错，不再静默替换；
  · 备降燃油覆盖放行单所列"最远"备降场（此前按最近选场计油）；
  · 最后储备按型别流量×预计落地重量修正（教学简化，非纯型别常数）。
"""
from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register
from .common import haversine_nm, pick_alternate


def exec_fuel(ctx, inputs, params):
    flight = inputs.get("flight")
    route_in = inputs.get("route")
    if not (flight and route_in):
        raise ValueError("需要连接『飞行任务输入』和『航路规划』节点")
    route = route_in.get("route", route_in) if isinstance(route_in, dict) else route_in
    ac = flight["aircraft"]
    dist_nm = route["distance_nm"]
    cruise = ac["cruise_speed_kt"]
    ff = ac["fuel_flow_kg_h"]
    holding = ac.get("holding_flow_kg_h", ff * 1.2)
    warnings = []

    # 审查修复：显式 0 不再被 or 回退默认
    _taxi = params.get("taxi_kg")
    taxi = float(ac.get("taxi_kg", 120)) if _taxi in (None, "") else float(_taxi)

    cw = params.get("cruise_wind_kt")
    if cw not in (None, "", 0):
        cw = float(cw)
        wind_factor = 1 + max(-0.15, min(0.15, cw / cruise))
        wind_note = f", 巡航风修正 ×{wind_factor:.2f}"
    else:
        wind_factor = 1.0
        wind_note = ", 未提供巡航风数据, 不修正"

    trip_h = dist_nm / cruise
    trip = trip_h * ff * wind_factor

    # 121.657(b)(3): max(10% 航程油, 目的地 1500ft 等待 15min)
    _pct = params.get("contingency_pct")
    pct = float(config.CONTINGENCY_PCT) if _pct in (None, "") else float(_pct)
    contingency = max(trip * pct / 100, config.CONTINGENCY_MIN_H * holding)

    # 121.657(b)(4): 备降场选择（weather 评分）；燃油须覆盖最远备降场
    override = (params.get("alternate") or "").upper()
    alt_ap = None
    if override:
        alt_ap = ctx.data.airport(override)
        if alt_ap is None:
            raise ValueError(f"手填备降场 {override} 不在数据库中，请核实 ICAO")
    if alt_ap is None:
        alt_ap = pick_alternate(ctx, flight, route, inputs.get("weather"))
    # 审查修复：手填备降场优先且只用它计油；未手填才在航路备降场中取最远者
    if override:
        far_ap, far_dist = alt_ap, haversine_nm(flight["dest"], alt_ap) * config.ALTERNATE_DETOUR
    else:
        far_ap, far_dist = alt_ap, 0.0
        for a in (route.get("alternates_dest") or []):
            ap = ctx.data.airport(a)
            if ap and ap["icao"] not in (flight["dep"]["icao"], flight["dest"]["icao"]):
                d = haversine_nm(flight["dest"], ap) * config.ALTERNATE_DETOUR
                if d > far_dist:
                    far_dist, far_ap = d, ap
    alt_fuel, alt_note = 0.0, ""
    if far_ap:
        ad = far_dist or haversine_nm(flight["dest"], far_ap) * config.ALTERNATE_DETOUR
        alt_fuel = ad / cruise * ff * config.ALT_PHASE_FACTOR \
            + ac.get("go_around_kg", 0)
        alt_note = f", 最远备降 {far_ap['icao']} {ad:.0f}NM×{config.ALT_PHASE_FACTOR}"
    else:
        warnings.append({"text": "无可用目的地备降场，需特殊放行授权",
                         "severity": "high"})

    # 121.657(b)(5)/(c): 30min 等待，型别流量×预计落地重量修正（教学简化）
    traffic = flight["pax"] * 84 + flight["cargo_kg"]
    est_ldw = ac["oew_kg"] + traffic + (taxi + trip) * 0.1
    wfactor = min(1.2, max(0.8, est_ldw / ac["mlw_kg"]))
    reserve = config.FINAL_RESERVE_H * holding * wfactor

    # 121.663(b) 运行因素（结构化，部分默认评估）
    atc_delay_min = float(params.get("atc_delay_min") or 0)
    ops_fuel = atc_delay_min / 60 * ff
    ops_factors = {
        "forecast_wind": "已计入（巡航风widget）" if cw not in (None, "", 0)
        else "未提供，按静风（需签派员补充）",
        "expected_weight": f"储备油按落地重量因子 ×{wfactor:.2f}",
        "notam": "见 NOTAM 节点",
        "obs_plus_forecast": "见气象节点（METAR+TAF ETA 窗口）",
        "atc_delay": f"{atc_delay_min:.0f}min",
        "mel": "默认无 MEL 保留（演示）",
        "pressurization_engine_inop": "未计入（演示范围外，需签派员评估）",
    }

    total = taxi + trip + contingency + alt_fuel + reserve + ops_fuel
    if total > ac["max_fuel_kg"]:
        over = total - ac["max_fuel_kg"]
        warnings.append({"text": f"总需油 {total:.0f}kg 超机型最大燃油 "
                                 f"{ac['max_fuel_kg']}kg（超 {over:.0f}kg），需减载或经停",
                         "severity": "high"})

    plan = {
        "taxi_kg": round(taxi),
        "trip_kg": round(trip),
        "trip_hours": round(trip_h, 2),
        # 审查修复：存储风修正因子，供监控/改航 fuel_to_dest 同口径计算
        "wind_factor": round(wind_factor, 3),
        "contingency_kg": round(contingency),
        "contingency_basis": f"max({pct}%×航程, "
                             f"{config.CONTINGENCY_MIN_H*60:.0f}min×{holding}kg/h)",
        "alternate_kg": round(alt_fuel),
        "alternate_icao": far_ap["icao"] if far_ap else None,
        "final_reserve_kg": round(reserve),
        "reserve_basis": f"30min×{holding}kg/h×落地重量因子{wfactor:.2f}",
        "ops_kg": round(ops_fuel),
        "ops_factors": ops_factors,
        "total_kg": round(total),
        "max_fuel_kg": ac["max_fuel_kg"],
        "wind_note": wind_note,
        "alt_note": alt_note,
        # 审查修复：主输出内嵌 warnings，直连数据插槽也携带告警
        "warnings": warnings,
    }
    return {"fuel": plan, "warnings": warnings,
            "logs": [f"航程油 {plan['trip_kg']}kg（{plan['trip_hours']}h{wind_note}{alt_note}）",
                     f"应急油 {plan['contingency_kg']}kg（{plan['contingency_basis']}）",
                     f"总加油量 {plan['total_kg']}kg / 上限 {plan['max_fuel_kg']}kg"]}


register(NodeDef(
    type="fuel_node", title="油量计算", category="计算",
    description="CCAR-121.657/663 教学简化；备降覆盖最远场；储备按落地重量修正；非法备降报错",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route"),
            Socket("weather", "气象报告", "weather")],
    outputs=[Socket("fuel", "燃油计划", "fuel"), Socket("warnings", "告警", "list")],
    widgets=[Widget("taxi_kg", "滑行油 kg(空=机型默认)", "number", None),
             Widget("contingency_pct", "应急油 %(覆盖默认)", "number", None),
             Widget("cruise_wind_kt", "巡航顶风分量 kt(空=不修正)", "number", None),
             Widget("atc_delay_min", "ATC 延误 min", "number", 0),
             Widget("alternate", "备降场覆盖(可空, 须真实存在)", "str", "")],
    execute=exec_fuel,
))