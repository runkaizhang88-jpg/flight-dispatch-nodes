# -*- coding: utf-8 -*-
"""节点：飞行任务输入（OBT 时间轴 + 载荷规范化）。"""
from datetime import datetime, timedelta, timezone

from ..engine.registry import NodeDef, Socket, Widget, register


def exec_flight_input(ctx, inputs, params):
    dep = (params.get("dep") or "").upper()
    dest = (params.get("dest") or "").upper()
    a_dep = ctx.data.airport(dep)
    a_dest = ctx.data.airport(dest)
    ac = ctx.data.aircraft(params.get("aircraft", ""))
    logs = []
    if not a_dep:
        raise ValueError(f"起飞机场 {dep} 不在数据库中（可选: "
                         f"{', '.join(a['icao'] for a in ctx.data.airports())}）")
    if not a_dest:
        raise ValueError(f"目的机场 {dest} 不在数据库中")
    if not ac:
        raise ValueError(f"机型 {params.get('aircraft')} 不存在")

    # pax=0 与 pax=null 都要正确处理（审查修复：此前 int(None) 抛 TypeError）
    p_raw = params.get("pax")
    if p_raw in (None, ""):
        pax = int(ac["pax"] * 0.85)   # 空值 → 按 85% 客座估算
    else:
        pax = int(p_raw)

    # OBT/ETA 时间轴：flight_date + STD（北京时），缺省用当前时刻
    flight_date = (params.get("flight_date") or "").strip()
    std = (params.get("std") or "").strip()
    std_utc = None
    if flight_date and std:
        try:
            # 审查修复：必须带时区（aware），否则与 TAF 分段比较抛 TypeError
            local = datetime.strptime(f"{flight_date} {std}", "%Y-%m-%d %H%M") \
                .replace(tzinfo=timezone(timedelta(hours=8)))
            std_utc = local.astimezone(timezone.utc)
        except ValueError:
            raise ValueError(f"STD 格式应为 HHMM，收到 '{std}'")

    flight = {
        "callsign": params.get("callsign") or "DEMO1234",
        "dep": a_dep, "dest": a_dest,
        "aircraft": ac,
        "pax": pax,
        "cargo_kg": float(params.get("cargo_kg") or 0),
        "alternate": (params.get("alternate") or "").upper(),
        "flight_date": flight_date or None,
        "std_utc": std_utc,
        "reg": (params.get("reg") or "").upper() or None,
        "crew": (params.get("crew") or "").strip() or None,
    }
    logs.append(f"任务 {flight['callsign']}: {a_dep['icao']} → {a_dest['icao']}, "
                f"{ac['type']}, {pax} 人 / {flight['cargo_kg']:.0f} kg 货"
                + (f", STD(UTC) {std_utc.strftime('%d%H%M')}Z" if std_utc else ""))
    return {"flight": flight, "logs": logs}


register(NodeDef(
    type="flight_input", title="飞行任务输入", category="计划",
    description="放行任务基础信息：呼号/起降/机型/载荷 + OBT 时间轴（日期/STD）校验与规范化",
    inputs=[],
    outputs=[Socket("flight", "航班信息", "flight")],
    widgets=[
        Widget("callsign", "呼号", "str", "CES2131"),
        Widget("dep", "起飞机场 (ICAO)", "str", "ZBAA"),
        Widget("dest", "目的机场 (ICAO)", "str", "ZSSS"),
        Widget("aircraft", "机型", "select", "B737-800",
               ["B737-800", "A320-200", "A321neo", "B77W"]),
        Widget("flight_date", "飞行日期 YYYY-MM-DD(可空)", "str", ""),
        Widget("std", "预计起飞时刻 HHMM(北京时, 可空)", "str", ""),
        Widget("reg", "机尾号(可空)", "str", ""),
        Widget("crew", "机组(可空)", "str", ""),
        Widget("pax", "旅客人数(空=85%客座)", "number", None),
        Widget("cargo_kg", "货邮重量 kg", "number", 800),
        Widget("alternate", "备降场 (ICAO, 可空)", "str", ""),
    ],
    execute=exec_flight_input,
))