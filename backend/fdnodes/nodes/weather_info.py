# -*- coding: utf-8 -*-
"""节点：气象情报（METAR/TAF、ETA 窗口、分相最低标准、备降场天气）。

审查修复：
  · 自动把 fuel 选定的目的地备降场纳入抓取与校核（此前只取起降+手填备降）；
  · 备降场用其自身 ILS/跑道数分档（此前误用目的地 ILS）。
"""
from datetime import datetime, timedelta, timezone

from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register
from ..services import minima
from ..services.weather import fetch_many, fetch_taf, taf_window_assess
from .common import inner, pick_alternate


def _best_ils(airport):
    cats = [r.get("ils", "CAT I") for r in airport.get("runways", [])]
    return "CAT II" if "CAT II" in cats else "CAT I"


def _ils_degraded(ctx, ref=None):
    """审查修复：NOTAM 参与计算 —— 航班时间窗内 ILS/NAV 检修通告的机场进近设施降级。

    审查修复2：时间窗改用航班 STD~+12h（而非 now~now+12h），未来航班不漏判。
    """
    from .notam import _parse_iso
    ref = ref or datetime.now(timezone.utc)
    aff = set()
    for n in ctx.data.notams():
        vf, vt = _parse_iso(n.get("valid_from")), _parse_iso(n.get("valid_to"))
        if vt and vt < ref:
            continue
        if vf and vf > ref + timedelta(hours=12):
            continue
        if n.get("type") in ("NAV", "ILS") or "ILS" in \
                (n.get("text_cn", "") + n.get("text_en", "")):
            aff.update(n.get("affected", []))
    return aff


def exec_weather(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    route_in = inputs.get("route")
    route = inner(route_in, "route")

    icaos = [flight["dep"]["icao"], flight["dest"]["icao"]]
    if flight.get("alternate"):
        icaos.append(flight["alternate"])
    # 审查修复：先抓全部候选备降场天气，再评分选择（此前候选不在 weather 字典，
    # 天气罚分恒为 0，评分形同虚设）
    cand = []
    for a in (route.get("alternates_dest") or []):
        if a and a not in icaos and ctx.data.airport(a):
            cand.append(a)
    if flight.get("alternate") and flight["alternate"] not in icaos:
        cand.append(flight["alternate"])
    weather = fetch_many(icaos + cand)   # 并发抓取（含候选备降场）

    alt_ap = None
    if flight.get("alternate") and ctx.data.airport(flight["alternate"]):
        alt_ap = ctx.data.airport(flight["alternate"])
    else:
        alt_ap = pick_alternate(ctx, flight, route, weather)

    warnings = []
    sources = {}
    ils_aff = _ils_degraded(ctx, flight.get("std_utc"))
    dest_ils = _best_ils(flight["dest"])
    # 审查修复：NOTAM ILS 检修使目的地进近设施降级（CAT II→CAT I），航班时间窗
    if dest_ils == "CAT II" and flight["dest"]["icao"] in ils_aff:
        dest_ils = "CAT I"
    alt_degraded = bool(alt_ap and alt_ap["icao"] in ils_aff)

    for icao, m in weather.items():
        if icao.startswith("_"):      # 跳过 _meta 等非机场键
            continue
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
                has_takeoff_alternate=bool(flight.get("takeoff_alternate")))
        elif icao == flight["dest"]["icao"]:
            warnings += minima.check_approach(p, icao, dest_ils)
        elif alt_ap and icao == alt_ap["icao"]:
            # 审查修复：只校"选定"备降场；NOTAM ILS 检修也作用于备降场（降级）
            warnings += minima.check_alternate(p, icao, ctx.data.airport(icao),
                                               force_cat1=alt_degraded)

    # ETA 时间轴
    # 审查修复：与燃油共用 performance.ground_time 同一公式（gs=v−cw），
    # 不再用线性 15% 截断，消除 ETA 与航程油两套口径。
    from ..services import performance as perf
    cw_w = float(params.get("cruise_wind_kt") or 0)
    eta_utc = flight.get("std_utc")
    if eta_utc and route.get("distance_nm"):
        ac = flight["aircraft"]
        trip_h, gs, clamped = perf.ground_time(
            route["distance_nm"], ac["cruise_speed_kt"], cw_w)
        eta_utc = eta_utc + timedelta(hours=trip_h)
        eta_note = "ETA 按 STD+航程时间(gs=v−cw, 与燃油同口径)计算"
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
            # 审查修复：TAF 云底也参与判定
            mc = assess.get("min_ceiling_ft")
            ceil_lim = 100 if dest_ils == "CAT II" else config.DEST_CEIL_FT
            if mc is not None and mc < ceil_lim:
                warnings.append({"text": f"{flight['dest']['icao']} TAF 云底 {mc}ft 低于参考云高 "
                                         f"{ceil_lim}ft", "severity": "medium"})
        else:
            warnings.append({"text": f"{flight['dest']['icao']} TAF 有效期不覆盖 ETA 窗口，"
                                     f"以当前 METAR 替代评估",
                             "severity": "low"})
    else:
        warnings.append({"text": f"{flight['dest']['icao']} 无 TAF 数据，落地时段以当前实况替代评估",
                         "severity": "low"})

    # 审查修复：起飞场与备降场 TAF 也抓取并评估（此前只取目的地、抓了不评）
    taf_all = {flight["dest"]["icao"]: taf}
    taf_assess_all = {"dest": assess}
    # 审查修复：起飞场 TAF 用 STD 窗口（而非 ETA 窗口），长航线不再错位
    std_utc = flight.get("std_utc") or eta_utc
    dep_win = (std_utc - timedelta(hours=1), std_utc + timedelta(hours=1))
    for extra, phase in ((flight["dep"]["icao"], "dep"),
                         (alt_ap["icao"] if alt_ap else None, "alt")):
        if not extra:
            continue
        t = fetch_taf(extra)
        taf_all[extra] = t
        if t:
            w_start, w_end = dep_win if phase == "dep" else \
                (eta_utc - timedelta(hours=1), eta_utc + timedelta(hours=3))
            a = taf_window_assess(t["parsed"], w_start, w_end)
            taf_assess_all[phase] = a
            if a["in_window"] and (a["has_ts"] or
                                   (a["worst_visibility_m"] is not None and
                                    a["worst_visibility_m"] < config.DEST_VIS_MED_M)):
                warnings.append({"text": f"{extra}（{phase}）TAF 窗口内预报恶劣天气 "
                                         f"(TS={a['has_ts']}, vis={a['worst_visibility_m']})",
                                 "severity": "medium"})

    # 审查修复：把溯源/ TAF 评估内嵌进 weather 主输出(_meta)，
    # 使直连 weather 插槽的下游（release）也能正确溯源
    weather["_meta"] = {"sources": sources, "taf_assess": taf_assess_all,
                        "alternate_icao": alt_ap["icao"] if alt_ap else None,
                        # 审查修复：_meta 携带 warnings，直连 weather 插槽的
                        # release 也能拿到气象告警（不必额外接 warnings 线）
                        "warnings": warnings}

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
    widgets=[Widget("cruise_wind_kt", "巡航顶风分量 kt(空=不修正, ETA同口径)",
                    "number", None)],
    execute=exec_weather,
    cacheable=False,   # 网络+时间依赖，不缓存
))