# -*- coding: utf-8 -*-
"""节点：气象情报（METAR/TAF、ETA 窗口、分相最低标准、备降场天气）。

审查修复：
  · 自动把 fuel 选定的目的地备降场纳入抓取与校核（此前只取起降+手填备降）；
  · 备降场用其自身 ILS/跑道数分档（此前误用目的地 ILS）。
"""
from datetime import datetime, timedelta, timezone

from .. import config
from ..engine.registry import NodeDef, Socket, register
from ..services import minima
from ..services.weather import fetch_many, fetch_taf, taf_window_assess
from .common import inner, pick_alternate


def _best_ils(airport):
    cats = [r.get("ils", "CAT I") for r in airport.get("runways", [])]
    return "CAT II" if "CAT II" in cats else "CAT I"


def exec_weather(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    route_in = inputs.get("route")
    route = inner(route_in, "route")

    icaos = [flight["dep"]["icao"], flight["dest"]["icao"]]
    if flight.get("alternate"):
        icaos.append(flight["alternate"])

    weather = fetch_many(icaos)          # 并发抓取
    # 备降场：手填优先，否则按航路表+天气评分选择，并纳入抓取（审查修复）
    alt_ap = None
    if flight.get("alternate") and ctx.data.airport(flight["alternate"]):
        alt_ap = ctx.data.airport(flight["alternate"])
    else:
        alt_ap = pick_alternate(ctx, flight, route, weather)
    if alt_ap and alt_ap["icao"] not in weather:
        weather[alt_ap["icao"]] = fetch_many([alt_ap["icao"]])[alt_ap["icao"]]

    warnings = []
    sources = {}
    dest_ils = _best_ils(flight["dest"])

    for icao, m in weather.items():
        sources[icao] = m["source"]
        p = m["parsed"]
        if m["source"] == "simulated":
            # 审查修复：模拟标注降为 low（信息性），离线/接口失败时不再必然 CAUTION
            warnings.append({"text": f"{icao} 使用模拟气象，非实况数据",
                             "severity": "low"})
        if p.get("wind_gust_kt") and p["wind_gust_kt"] > 30:
            warnings.append({"text": f"{icao} 阵风 {p['wind_gust_kt']}kt，注意风切变",
                             "severity": "medium"})
        if icao == flight["dep"]["icao"]:
            warnings += minima.check_departure(
                p, icao, engines=flight["aircraft"].get("engines", 2),
                has_takeoff_alternate=False)
        elif icao == flight["dest"]["icao"]:
            warnings += minima.check_approach(p, icao, dest_ils)
        else:  # 备降场：用其自身机场数据分档（审查修复）
            warnings += minima.check_alternate(p, icao, ctx.data.airport(icao))

    # ETA 时间轴
    eta_utc = flight.get("std_utc")
    if eta_utc and route.get("distance_nm"):
        ac = flight["aircraft"]
        trip_h = route["distance_nm"] / ac["cruise_speed_kt"]
        eta_utc = eta_utc + timedelta(hours=trip_h)
        eta_note = "ETA 按 STD+航程时间计算"
    else:
        eta_utc = datetime.now(timezone.utc)
        eta_note = "无 STD/航路数据，ETA 退化为当前时刻"

    # TAF：按 ETA±1h 窗口评估
    taf = fetch_taf(flight["dest"]["icao"])
    assess = None
    if taf:
        assess = taf_window_assess(taf["parsed"],
                                   eta_utc - timedelta(hours=1),
                                   eta_utc + timedelta(hours=1))
        if assess["in_window"]:
            if assess["has_ts"]:
                warnings.append({"text": f"{flight['dest']['icao']} ETA 窗口内 TAF 预报雷暴",
                                 "severity": "high"})
            wv = assess["worst_visibility_m"]
            if wv is not None and wv < config.DEST_VIS_M:
                # 审查修复：TAF 预报低于落地最低标准 → high（此前 medium 只到 CAUTION）
                warnings.append({"text": f"{flight['dest']['icao']} ETA 窗口内 TAF 最差能见度 "
                                         f"{wv}m 低于落地最低标准",
                                 "severity": "high"})
            elif wv is not None and wv < config.DEST_VIS_MED_M:
                warnings.append({"text": f"{flight['dest']['icao']} ETA 窗口内 TAF 最差能见度 "
                                         f"{wv}m", "severity": "medium"})
            if any(v < config.DEST_VIS_M for v in assess["tempo_low"]):
                warnings.append({"text": f"{flight['dest']['icao']} ETA 窗口 TEMPO 低能见度 "
                                         f"{assess['tempo_low']} 低于落地最低标准",
                                 "severity": "high"})
            elif assess["tempo_low"]:
                warnings.append({"text": f"{flight['dest']['icao']} ETA 窗口 TEMPO 低能见度 "
                                         f"{assess['tempo_low']}",
                                 "severity": "medium"})
        else:
            warnings.append({"text": f"{flight['dest']['icao']} TAF 有效期不覆盖 ETA 窗口，"
                                     f"以当前 METAR 替代评估",
                             "severity": "low"})
    else:
        warnings.append({"text": f"{flight['dest']['icao']} 无 TAF 数据，落地时段以当前实况替代评估",
                         "severity": "low"})

    # 审查修复：起飞场与备降场 TAF 也抓取并随报告输出（此前只取目的地）
    taf_all = {flight["dest"]["icao"]: taf}
    for extra in (flight["dep"]["icao"], alt_ap["icao"] if alt_ap else None):
        if extra and extra not in taf_all:
            taf_all[extra] = fetch_taf(extra)

    return {"weather": weather, "taf": taf, "taf_all": taf_all,
            "taf_assess": assess,
            "sources": sources, "eta_utc": eta_utc.isoformat(),
            "alternate_icao": alt_ap["icao"] if alt_ap else None,
            "warnings": warnings,
            "logs": [f"并发获取 {len(weather)} 个机场 METAR + "
                     f"{len(taf_all)} 个机场 TAF（{eta_note}），"
                     f"{sum(1 for w in warnings if w['severity'] == 'high')} 条 high 告警"]}


register(NodeDef(
    type="weather_node", title="气象情报 (METAR/TAF)", category="情报",
    description="并发抓取 METAR+TAF（含自动选定的备降场）；ETA±1h 窗口评估；分相最低标准",
    inputs=[Socket("flight", "航班信息", "flight"),
            Socket("route", "航路信息", "route")],
    outputs=[Socket("weather", "气象报告", "weather"),
             Socket("warnings", "告警", "list")],
    widgets=[],
    execute=exec_weather,
))