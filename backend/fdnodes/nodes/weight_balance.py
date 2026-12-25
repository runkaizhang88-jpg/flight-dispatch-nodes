# -*- coding: utf-8 -*-
"""节点：载重平衡（OEW/ZFW/TOW/LDW 与重量限制校核）。

审查修复：未连接油量节点时不再把 0 油当 TOW 静默计算，而是发 high 告警；
pax 超座位数、货邮超 max_cargo_kg 均发 high 告警。
"""
from ..engine.registry import NodeDef, Socket, Widget, register

PAX_KG = 84  # 旅客+行李标准重量（教学取值）


def exec_weight_balance(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    f_in = inputs.get("fuel")
    has_fuel = isinstance(f_in, dict)
    plan = f_in.get("fuel", f_in) if has_fuel else {}
    ac = flight["aircraft"]

    oew = ac["oew_kg"] + float(params.get("crew_ops_kg", 900))
    traffic = flight["pax"] * PAX_KG + flight["cargo_kg"]
    zfw = oew + traffic
    fuel_kg = plan.get("total_kg", 0)
    tow = zfw + fuel_kg
    burn = plan.get("taxi_kg", 0) + plan.get("trip_kg", 0)
    est_ldw = tow - burn

    warnings = []
    if not has_fuel:
        warnings.append({"text": "未连接油量节点，TOW/LDW 按 0 油计算不可靠",
                         "severity": "high"})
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
    description="OEW/ZFW/TOW/LDW 与 MTOW/MZFW/MLW/货邮限重/座位数校核；缺油量节点告警",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("fuel", "燃油计划", "fuel")],
    outputs=[Socket("weights", "重量数据", "weights"), Socket("warnings", "告警", "list")],
    widgets=[Widget("crew_ops_kg", "机组+勤务 kg", "number", 900)],
    execute=exec_weight_balance,
))