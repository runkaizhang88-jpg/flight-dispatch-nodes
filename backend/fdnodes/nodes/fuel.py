# -*- coding: utf-8 -*-
"""油量计算与载重平衡节点（CCAR-121.657/663 教学简化实现）。

v1.2.0 审查修复，条款映射：
  · 121.657(b)(3) 不可预期燃油 = max(航程油×10%, 目的地1500ft等待15min)；
  · 121.657(b)(4) 备降燃油覆盖复飞/爬升/巡航/下降/进近 → 巡航段×ALT_PHASE_FACTOR
    + 复飞油（机型字段 go_around_kg）；
  · 121.657(b)(5)/(c) 最后储备 = 30min 等待，流量按**型别**等待流量
    （aircraft.holding_flow_kg_h）确定；重量相关性为教学简化，见文档；
  · 121.663(b) 运行因素：ATC 延误分钟数可配（widget），MEL/释压/单发失效
    等以结构化 ops_factors 列出默认评估状态（完整评估超出演示范围，显式声明）。

载重平衡修复：cargo 超 max_cargo_kg、pax 超座位数 → high 告警。
"""
from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register
from .flight import haversine_nm


def _pick_alternate(ctx, flight, route):
    """目的地备降场选择（121.639 教学简化）：库内候选按 距离+进近设施 评分。"""
    cands = []
    for a in route.get("alternates_dest", []) or []:
        ap = ctx.data.airport(a)
        if ap and a not in (flight["dep"]["icao"], flight["dest"]["icao"]):
            cands.append(ap)
    if not cands:
        return None
    def score(ap):
        d = haversine_nm(flight["dest"], ap)
        ils = 0 if any(r.get("ils") == "CAT II" for r in ap["runways"]) else 50
        return d + ils
    return min(cands, key=score)


def exec_fuel(ctx, inputs, params):
    flight = inputs.get("flight")
    route_in = inputs.get("route")
    if not (flight and route_in):
        raise ValueError("需要连接『飞行任务输入』和『航路规划』节点")
    r = route_in.get("route", route_in) if isinstance(route_in, dict) else route_in
    ac = flight["aircraft"]
    dist_nm = r["distance_nm"]
    cruise = ac["cruise_speed_kt"]
    ff = ac["fuel_flow_kg_h"]
    holding = ac.get("holding_flow_kg_h", ff * 1.2)
    warnings = []

    taxi = float(params.get("taxi_kg") or ac.get("taxi_kg", 120))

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

    # 121.657(b)(3): max(10% 航程油, 目的地 1500ft 等待 15min)，widget 可覆盖百分比
    pct = float(params.get("contingency_pct") or config.CONTINGENCY_PCT)
    contingency = max(trip * pct / 100,
                      config.CONTINGENCY_MIN_H * holding)

    # 121.657(b)(4): 备降场（目的地侧）+ 复飞/进近相因子
    override = (params.get("alternate") or "").upper()
    alt_ap = ctx.data.airport(override) if override else None
    if alt_ap is None:
        alt_ap = _pick_alternate(ctx, flight, r)
    alt_fuel, alt_note = 0.0, ""
    if alt_ap:
        ad = haversine_nm(flight["dest"], alt_ap) * config.ALTERNATE_DETOUR
        alt_fuel = ad / cruise * ff * config.ALT_PHASE_FACTOR \
            + ac.get("go_around_kg", 0)
        alt_note = f", 备降 {alt_ap['icao']} {ad:.0f}NM×{config.ALT_PHASE_FACTOR}"
    else:
        warnings.append({"text": "无可用目的地备降场，需特殊放行授权",
                         "severity": "high"})

    # 121.657(b)(5)/(c): 30min 等待，按型别等待流量
    reserve = config.FINAL_RESERVE_H * holding

    # 121.663(b) 运行因素（结构化，部分默认评估）
    atc_delay_min = float(params.get("atc_delay_min") or 0)
    ops_fuel = atc_delay_min / 60 * ff
    ops_factors = {
        "forecast_wind": "已计入（巡航风widget）" if cw not in (None, "", 0)
        else "未提供，按静风（需签派员补充）",
        "expected_weight": "教学简化：航程油未按重量修正",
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
        "contingency_kg": round(contingency),
        "contingency_basis": f"max({config.CONTINGENCY_PCT}%×航程, "
                             f"{config.CONTINGENCY_MIN_H*60:.0f}min×{holding}kg/h)",
        "alternate_kg": round(alt_fuel),
        "alternate_icao": alt_ap["icao"] if alt_ap else None,
        "final_reserve_kg": round(reserve),
        "reserve_basis": f"30min×型别等待流量 {holding}kg/h",
        "ops_kg": round(ops_fuel),
        "ops_factors": ops_factors,
        "total_kg": round(total),
        "max_fuel_kg": ac["max_fuel_kg"],
        "wind_note": wind_note,
        "alt_note": alt_note,
    }
    return {"fuel": plan, "warnings": warnings,
            "logs": [f"航程油 {plan['trip_kg']}kg（{plan['trip_hours']}h{wind_note}{alt_note}）",
                     f"应急油 {plan['contingency_kg']}kg（{plan['contingency_basis']}）",
                     f"总加油量 {plan['total_kg']}kg / 上限 {plan['max_fuel_kg']}kg"]}


register(NodeDef(
    type="fuel_node", title="油量计算", category="计算",
    description="CCAR-121.657/663 教学简化：应急油10%+15min下限、备降相因子+复飞、"
                "型别等待流量储备、ATC延误因素、超油high告警",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route"),
            Socket("weather", "气象报告", "weather")],
    outputs=[Socket("fuel", "燃油计划", "fuel"), Socket("warnings", "告警", "list")],
    widgets=[Widget("taxi_kg", "滑行油 kg(空=机型默认)", "number", None),
             Widget("contingency_pct", "应急油 %(覆盖默认)", "number", None),
             Widget("cruise_wind_kt", "巡航顶风分量 kt(空=不修正)", "number", None),
             Widget("atc_delay_min", "ATC 延误 min", "number", 0),
             Widget("alternate", "备降场覆盖(可空)", "str", "")],
    execute=exec_fuel,
))


# ---------------- 载重平衡 ----------------
PAX_KG = 84  # 旅客+行李标准重量（教学取值）


def exec_weight_balance(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    f_in = inputs.get("fuel")
    plan = f_in.get("fuel", f_in) if isinstance(f_in, dict) else (f_in or {})
    ac = flight["aircraft"]

    oew = ac["oew_kg"] + float(params.get("crew_ops_kg", 900))
    traffic = flight["pax"] * PAX_KG + flight["cargo_kg"]
    zfw = oew + traffic
    fuel_kg = plan.get("total_kg", 0)
    tow = zfw + fuel_kg
    burn = plan.get("taxi_kg", 0) + plan.get("trip_kg", 0)
    est_ldw = tow - burn

    warnings = []
    if zfw > ac["mzf_kg"]:
        warnings.append({"text": f"无油重量 {zfw:.0f}kg 超 MZFW {ac['mzf_kg']}kg",
                         "severity": "high"})
    if tow > ac["mtow_kg"]:
        warnings.append({"text": f"起飞重量 {tow:.0f}kg 超 MTOW {ac['mtow_kg']}kg，必须减载",
                         "severity": "high"})
    if est_ldw > ac["mlw_kg"]:
        warnings.append({"text": f"预估落地重量 {est_ldw:.0f}kg 超 MLW {ac['mlw_kg']}kg，需减油/减载",
                         "severity": "high"})
    if flight["cargo_kg"] > ac["max_cargo_kg"]:
        warnings.append({"text": f"货邮 {flight['cargo_kg']:.0f}kg 超最大货邮 "
                                 f"{ac['max_cargo_kg']}kg", "severity": "high"})
    if flight["pax"] > ac["pax"]:
        warnings.append({"text": f"旅客 {flight['pax']} 人超座位数 {ac['pax']}",
                         "severity": "high"})

    weights = {
        "oew_kg": round(oew), "traffic_kg": round(traffic),
        "zfw_kg": round(zfw), "fuel_kg": round(fuel_kg),
        "tow_kg": round(tow), "est_ldw_kg": round(est_ldw),
        "mtow_kg": ac["mtow_kg"], "mzf_kg": ac["mzf_kg"], "mlw_kg": ac["mlw_kg"],
        "load_factor_pct": round(tow / ac["mtow_kg"] * 100, 1),
        "note": "重心计算为教学简化：实际系统需按力矩指数计算并生成平衡单",
    }
    return {"weights": weights, "warnings": warnings,
            "logs": [f"ZFW {weights['zfw_kg']}kg, TOW {weights['tow_kg']}kg "
                     f"({weights['load_factor_pct']}% MTOW), 预估LDW {weights['est_ldw_kg']}kg"]}


register(NodeDef(
    type="weight_balance", title="载重平衡", category="计算",
    description="OEW/ZFW/TOW/LDW 与 MTOW/MZFW/MLW/货邮限重/座位数校核（超限即 high）",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("fuel", "燃油计划", "fuel")],
    outputs=[Socket("weights", "重量数据", "weights"), Socket("warnings", "告警", "list")],
    widgets=[Widget("crew_ops_kg", "机组+勤务 kg", "number", 900)],
    execute=exec_weight_balance,
))