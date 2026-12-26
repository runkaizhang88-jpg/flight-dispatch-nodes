# -*- coding: utf-8 -*-
"""节点：飞行任务输入（OBT 时间轴 + 载荷规范化）。"""
from datetime import datetime, timedelta, timezone

from ..data.store import DataStore
from ..engine.registry import NodeDef, Socket, Widget, register


def _aircraft_options():
    return [a["type"] for a in DataStore().aircraft_types()]


def _first_aircraft():
    opts = _aircraft_options()
    return opts[0] if opts else "B737-800"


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

    # pax=0 与 pax=null 都要正确处理；负值拒绝（审查修复）
    p_raw = params.get("pax")
    if p_raw in (None, ""):
        pax = int(ac["pax"] * 0.85)   # 空值 → 按 85% 客座估算
    else:
        pax = int(p_raw)
    if pax < 0:
        raise ValueError(f"旅客人数不能为负: {pax}")

    c_raw = params.get("cargo_kg")
    cargo = 0.0 if c_raw in (None, "") else float(c_raw)
    if cargo < 0:
        raise ValueError(f"货邮重量不能为负: {cargo}")

    # OBT/ETA 时间轴：flight_date + STD（本地时，时区可配）
    from .. import config as _cfg
    tz_off = float(getattr(_cfg, "TZ_OFFSET_H", 8))
    flight_date = (params.get("flight_date") or "").strip()
    std = (params.get("std") or "").strip()
    std_utc = None
    if std:
        # 审查修复：只填 STD 时用"本地时区当天"日期（北京 00:00-08:00 不再取到前一天）
        now_local = datetime.now(timezone(timedelta(hours=tz_off)))
        date_part = flight_date or now_local.strftime("%Y-%m-%d")
        try:
            local = datetime.strptime(f"{date_part} {std}", "%Y-%m-%d %H%M") \
                .replace(tzinfo=timezone(timedelta(hours=tz_off)))
            std_utc = local.astimezone(timezone.utc)
        except ValueError:
            raise ValueError(f"STD 格式应为 HHMM，收到 '{std}'")

    flight = {
        "callsign": params.get("callsign") or "DEMO1234",
        "dep": a_dep, "dest": a_dest,
        "aircraft": ac,
        "pax": pax,
        "cargo_kg": cargo,
        "alternate": (params.get("alternate") or "").upper(),
        # 审查修复：起飞备降场不再是死参数，可显式指定
        "takeoff_alternate": (params.get("takeoff_alternate") or "").upper() or None,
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
        # 审查修复：机型下拉从数据动态读取，新增机型自动出现在前端
        Widget("aircraft", "机型", "select", _first_aircraft(),
               _aircraft_options()),
        Widget("flight_date", "飞行日期 YYYY-MM-DD(可空)", "str", ""),
        Widget("std", "预计起飞时刻 HHMM(北京时, 可空)", "str", ""),
        Widget("reg", "机尾号(可空)", "str", ""),
        Widget("crew", "机组(可空)", "str", ""),
        Widget("pax", "旅客人数(空=85%客座)", "number", None),
        Widget("cargo_kg", "货邮重量 kg", "number", 800),
        Widget("alternate", "目的地备降场 (ICAO, 可空)", "str", ""),
        # 审查修复：起飞备降场提供 Widget，前端可设置
        Widget("takeoff_alternate", "起飞备降场 (ICAO, 可空)", "str", ""),
    ],
    execute=exec_flight_input,
))