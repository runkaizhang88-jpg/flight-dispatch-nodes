# -*- coding: utf-8 -*-
"""节点：载重平衡（OEW/ZFW/TOW/LDW 与重量限制校核）。

审查修复：未连接油量节点时不再把 0 油当 TOW 静默计算，而是发 high 告警；
pax 超座位数、货邮超 max_cargo_kg 均发 high 告警。
"""
from .. import config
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
    # 审查修复：起飞重量应扣除开车前消耗的滑行油（total 含 taxi 是停机坪重量）
    taxi_kg = plan.get("taxi_kg", 0)
    fuel_kg = max(0.0, plan.get("total_kg", 0) - taxi_kg)   # 起飞时存油
    tow = zfw + fuel_kg
    burn = plan.get("trip_kg", 0)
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

    # 审查修复（#1 第六轮）：重心改为可变分布模型，使越限可达（此前固定三力臂
    # 加权平均恒落在 17-29%，<10/>40 恒假，是死代码）。
    # 客舱按前/后比例分布、货舱力臂可配，MAC 随装载分布移动。
    oew_arm = 0.17
    pax_fwd_frac = float(params.get("pax_fwd_pct", 30)) / 100.0
    cargo_arm = float(params.get("cargo_arm_mac", 0.30))
    fuel_arm = 0.25
    pax_kg = flight["pax"] * 84
    cargo_kg = flight["cargo_kg"]
    mac = (oew * oew_arm
           + pax_kg * (pax_fwd_frac * 0.18 + (1 - pax_fwd_frac) * 0.32)
           + cargo_kg * cargo_arm
           + fuel_kg * fuel_arm) / max(tow, 1)
    mac_pct = round(mac * 100, 1)
    lo, hi = config.CG_MAC_MIN * 100, config.CG_MAC_MAX * 100
    if mac_pct < lo or mac_pct > hi:
        # 审查修复：超包线属硬性限制 → high（此前 medium 只到 CAUTION）
        warnings.append({"text": f"重心 MAC {mac_pct}% 超出运行包线({lo:.0f}-{hi:.0f}%)，需配平",
                         "severity": "high"})

    weights = {
        "oew_kg": round(oew), "traffic_kg": round(traffic),
        "zfw_kg": round(zfw), "fuel_kg": round(fuel_kg),
        "tow_kg": round(tow), "est_ldw_kg": round(est_ldw),
        "mtow_kg": ac["mtow_kg"], "mzf_kg": ac["mzf_kg"], "mlw_kg": ac["mlw_kg"],
        "load_factor_pct": round(tow / ac["mtow_kg"] * 100, 1),
        "mac_pct": mac_pct,
        # 审查修复：主输出内嵌 warnings，直连数据插槽也携带告警
        "warnings": warnings,
        "balance_sheet": [
            {"item": "OEW", "kg": round(oew), "mac": oew_arm},
            {"item": "旅客", "kg": round(pax_kg),
             "mac": round(pax_fwd_frac * 0.18 + (1 - pax_fwd_frac) * 0.32, 3)},
            {"item": "货邮", "kg": round(cargo_kg), "mac": cargo_arm},
            {"item": "燃油", "kg": round(fuel_kg), "mac": fuel_arm},
            {"item": "TOW/MAC%", "kg": round(tow), "mac": round(mac, 3)},
        ],
        "note": "重心为教学简化力矩臂模型：实际系统需按机型力矩指数与平衡单计算",
    }
    return {"weights": weights, "warnings": warnings,
            "logs": [f"ZFW {weights['zfw_kg']}kg, TOW {weights['tow_kg']}kg "
                     f"({weights['load_factor_pct']}% MTOW), 预估LDW {weights['est_ldw_kg']}kg"]}


register(NodeDef(
    type="weight_balance", title="载重平衡", category="计算",
    description="OEW/ZFW/TOW/LDW 与重量/货邮/座位校核；可变分布重心 MAC%+平衡单",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("fuel", "燃油计划", "fuel")],
    outputs=[Socket("weights", "重量数据", "weights"), Socket("warnings", "告警", "list")],
    widgets=[Widget("crew_ops_kg", "机组+勤务 kg", "number", 900),
             Widget("pax_fwd_pct", "客舱前部占比 %", "number", 30),
             Widget("cargo_arm_mac", "货舱力臂(%MAC)", "number", 0.30)],
    execute=exec_weight_balance,
))