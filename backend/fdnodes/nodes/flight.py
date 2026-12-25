# -*- coding: utf-8 -*-
"""飞行计划基础节点：任务输入、航路规划、气象情报。

v1.2.0 审查修复：
  · 引入 OBT/ETA 时间轴（flight_date + STD），气象/TAF 按 ETA 窗口评估；
  · pax=0 不再被 or 改写为默认值；
  · 最低标准分相校核（起飞/目的地/备降），TAF 结构化窗口评估。
"""
import math
from datetime import datetime, timedelta, timezone

from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register
from ..services import minima
from ..services.weather import fetch_many, fetch_taf, taf_window_assess


# ---------------- 节点 1：飞行任务输入 ----------------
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

    # pax=0 是合法输入（全货机），不能被 or 吞掉
    p_raw = params.get("pax")
    pax = int(p_raw) if p_raw not in (None, "", 0) or str(p_raw) != "" else \
        int(ac["pax"] * 0.85)
    if p_raw in (None, ""):
        pax = int(ac["pax"] * 0.85)

    # OBT/ETA 时间轴：flight_date + STD（北京时），缺省用当前时刻
    flight_date = (params.get("flight_date") or "").strip()
    std = (params.get("std") or "").strip()
    std_utc = None
    if flight_date and std:
        try:
            local = datetime.strptime(f"{flight_date} {std}", "%Y-%m-%d %H%M")
            std_utc = local - timedelta(hours=8)   # 北京时→UTC（演示固定 +8）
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
    description="放行任务基础信息：呼号/起降/机型/载荷 + OBT 时间轴（日期/STD）",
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
        Widget("pax", "旅客人数", "number", 160),
        Widget("cargo_kg", "货邮重量 kg", "number", 800),
        Widget("alternate", "备降场 (ICAO, 可空)", "str", ""),
    ],
    execute=exec_flight_input,
))


# ---------------- 节点 2：航路规划 ----------------
def haversine_nm(a, b):
    """两点大圆距离（海里）。地球半径取 3440.065 NM，结果即为 NM。"""
    la1, lo1, la2, lo2 = map(math.radians,
                             (a["lat"], a["lon"], b["lat"], b["lon"]))
    d = 2 * math.asin(math.sqrt(
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))
    return round(d * 3440.065)


def exec_route_plan(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    dep, dest = flight["dep"]["icao"], flight["dest"]["icao"]
    route = ctx.data.route(dep, dest)
    if route is None:
        dist = haversine_nm(flight["dep"], flight["dest"]) \
            * float(params.get("detour_factor", 1.06))
        route = {
            "dep": dep, "arr": dest,
            "distance_nm": round(dist),
            "cruise_fl": 340 if dist < 700 else 360,
            "segments": ["(估算航路)"],
            "alternates_dest": [],
            "estimated": True,
        }
    tag = "（估算航路）" if route.get("estimated") else ""
    return {"route": route,
            "logs": [f"航路 {dep}→{dest}: {route['distance_nm']} NM, "
                     f"FL{route['cruise_fl']}, 航路点 {'-'.join(route['segments'])} {tag}"]}


register(NodeDef(
    type="route_plan", title="航路规划", category="计划",
    description="查询航路/距离/巡航高度层（半球规则奇偶层+公制高度）；无数据时大圆估算",
    inputs=[Socket("flight", "航班信息", "flight")],
    outputs=[Socket("route", "航路信息", "route")],
    widgets=[Widget("detour_factor", "绕航系数(估算用)", "number", 1.06)],
    execute=exec_route_plan,
))


# ---------------- 节点 3：气象情报 ----------------
def _best_ils(airport):
    cats = [r.get("ils", "CAT I") for r in airport.get("runways", [])]
    return "CAT II" if "CAT II" in cats else "CAT I"


def exec_weather(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    route_in = inputs.get("route")
    route = route_in.get("route", route_in) if isinstance(route_in, dict) else (route_in or {})

    icaos = [flight["dep"]["icao"], flight["dest"]["icao"]]
    alt = flight.get("alternate")
    if alt and alt not in icaos:
        icaos.append(alt)

    weather = fetch_many(icaos)          # 并发抓取
    warnings = []
    sources = {}

    # ETA 时间轴：STD + 航程时间（缺 STD 时用当前时刻并降级标注）
    eta_utc = flight.get("std_utc")
    if eta_utc and route.get("distance_nm"):
        ac = flight["aircraft"]
        trip_h = route["distance_nm"] / ac["cruise_speed_kt"]
        eta_utc = eta_utc + timedelta(hours=trip_h)
        eta_note = "ETA 按 STD+航程时间计算"
    else:
        eta_utc = datetime.now(timezone.utc)
        eta_note = "无 STD/航路数据，ETA 退化为当前时刻"

    for icao, m in weather.items():
        sources[icao] = m["source"]
        p = m["parsed"]
        if m["source"] == "simulated":
            warnings.append({"text": f"{icao} 使用模拟气象，非实况数据",
                             "severity": "medium"})
        if p.get("wind_gust_kt") and p["wind_gust_kt"] > 30:
            warnings.append({"text": f"{icao} 阵风 {p['wind_gust_kt']}kt，注意风切变",
                             "severity": "medium"})
        # 分相最低标准校核
        if icao == flight["dep"]["icao"]:
            warnings += minima.check_departure(p, icao, has_takeoff_alternate=False)
        elif icao == flight["dest"]["icao"]:
            warnings += minima.check_approach(p, icao, _best_ils(flight["dest"]))
        else:
            warnings += minima.check_alternate(p, icao, _best_ils(flight["dest"]))

    # TAF：按 ETA±1h 窗口评估（修复"20h 后 TEMPO TS 也判当前 NO-GO"）
    dest_icao = flight["dest"]["icao"]
    taf = fetch_taf(dest_icao)
    assess = None
    if taf:
        assess = taf_window_assess(taf["parsed"],
                                   eta_utc - timedelta(hours=1),
                                   eta_utc + timedelta(hours=1))
        if assess["in_window"]:
            if assess["has_ts"]:
                warnings.append({"text": f"{dest_icao} ETA 窗口内 TAF 预报雷暴",
                                 "severity": "high"})
            if assess["worst_visibility_m"] is not None and \
                    assess["worst_visibility_m"] < config.DEST_VIS_MED_M:
                warnings.append({"text": f"{dest_icao} ETA 窗口内 TAF 最差能见度 "
                                         f"{assess['worst_visibility_m']}m",
                                 "severity": "medium"})
            if assess["tempo_low"]:
                warnings.append({"text": f"{dest_icao} ETA 窗口 TEMPO 低能见度 "
                                         f"{assess['tempo_low']}",
                                 "severity": "medium"})
        else:
            warnings.append({"text": f"{dest_icao} TAF 有效期不覆盖 ETA 窗口，"
                                     f"以当前 METAR 替代评估",
                             "severity": "low"})
    else:
        warnings.append({"text": f"{dest_icao} 无 TAF 数据，落地时段以当前实况替代评估",
                         "severity": "low"})

    return {"weather": weather, "taf": taf, "taf_assess": assess,
            "sources": sources, "eta_utc": eta_utc.isoformat(),
            "warnings": warnings,
            "logs": [f"并发获取 {len(weather)} 个机场 METAR + 目的地 TAF（{eta_note}），"
                     f"{sum(1 for w in warnings if w['severity'] == 'high')} 条 high 告警"]}


register(NodeDef(
    type="weather_node", title="气象情报 (METAR/TAF)", category="情报",
    description="并发抓取 METAR+TAF；TAF 按 ETA±1h 窗口评估；分相最低标准校核；source 透传",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route")],
    outputs=[Socket("weather", "气象报告", "weather"),
             Socket("warnings", "告警", "list")],
    widgets=[],
    execute=exec_weather,
))