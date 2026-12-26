# -*- coding: utf-8 -*-
"""放行决策节点：汇总全链路结构化告警 + 生成可审计放行单。

审查修复：
  · 输入完备性门禁：核心计算输入（flight/fuel_plan/weights/analysis）缺失时
    直接 NO-GO"输入不完整"，杜绝"漏接告警线仍输出 GO"；
  · 备降场取值空安全（不再对空列表取下标崩溃）；
  · 121.696 要素、UTC 时间戳、provenance 修正（见 v1.2.0）。
"""
import hashlib
import json
import uuid
from datetime import datetime, timezone

from .. import config
from ..engine.registry import NodeDef, Socket, Widget, register

SOURCE_CHECK = {
    "weather": "气象标准",
    "fuel": "燃油裕度",
    "weights": "重量限制",
    "analysis": "跑道性能",
}
# 审查修复：门禁补 route/weather(wx_full)/notams，漏接不得输出 GO
CORE_INPUTS = ("flight", "fuel_plan", "weights", "analysis", "wx_full",
               "notams", "route")


def _norm(w):
    if isinstance(w, str):
        return {"text": w, "severity": "low"}
    if isinstance(w, dict):
        return {"text": w.get("text", str(w)),
                "severity": w.get("severity", "low")}
    return {"text": str(w), "severity": "low"}


def exec_release(ctx, inputs, params):
    inputs = inputs or {}
    warnings, notam_sevs, sources = [], [], {}
    notam_ids = []
    by_source = {k: [] for k in list(SOURCE_CHECK) + ["notams"]}

    flight = inputs.get("flight") or {}
    f_in = inputs.get("fuel_plan") or inputs.get("fuel") or {}
    plan = f_in.get("fuel", f_in) if isinstance(f_in, dict) else (f_in or {})
    wx_full = inputs.get("wx_full") or {}
    weather_dict = wx_full.get("weather", wx_full) if isinstance(wx_full, dict) else {}
    # 审查修复：溯源从 _meta 或逐场 source 推导（此前恒"未连接"）
    if isinstance(wx_full, dict):
        if wx_full.get("sources"):
            sources.update(wx_full["sources"])
        meta = weather_dict.get("_meta") if isinstance(weather_dict, dict) else None
        if isinstance(meta, dict) and meta.get("sources"):
            sources.update(meta["sources"])
    if isinstance(weather_dict, dict):
        for k, v in weather_dict.items():
            if not k.startswith("_") and isinstance(v, dict) and v.get("source"):
                sources.setdefault(k, v["source"])
    r_in = inputs.get("route") or {}
    route = r_in.get("route", r_in) if isinstance(r_in, dict) else (r_in or {})

    # 审查修复：源键归一，使 checklist 查 fuel/weather/notams 时能收到
    # fuel_plan/wx_full/notam_warnings 等插槽的告警
    SRC_MAP = {"fuel_plan": "fuel", "wx_full": "weather",
               "notam_warnings": "notams"}

    def _add(src, ws):
        src = SRC_MAP.get(src, src)
        for w in [_norm(x) for x in ws]:
            warnings.append(w)
            by_source.setdefault(src, []).append(w)

    no_valid_notam = False
    for key, val in inputs.items():
        if key == "flight":
            continue
        if key == "notams" and isinstance(val, list):
            notam_sevs = [n.get("severity", "low") for n in val
                          if isinstance(n, dict)]
            notam_ids = [n.get("id") for n in val if isinstance(n, dict)]
            continue
        if key == "wx_full":
            if isinstance(val, dict):
                if val.get("sources"):
                    sources.update(val["sources"])
                meta = val.get("_meta")
                if isinstance(meta, dict):
                    if meta.get("sources"):
                        sources.update(meta["sources"])
                    # 审查修复：wx_full 直连时从 _meta 取气象告警，不再丢失
                    if isinstance(meta.get("warnings"), list):
                        _add("wx_full", meta["warnings"])
                if isinstance(val.get("warnings"), list):
                    _add("wx_full", val["warnings"])
            continue
        if isinstance(val, dict):
            if val.get("sources"):
                sources.update(val["sources"])
            if isinstance(val.get("warnings"), list):
                _add(key, val["warnings"])
            # 审查修复：fuel_plan 的告警也可能嵌在 plan 内
            nested = val.get("fuel")
            if isinstance(nested, dict) and isinstance(nested.get("warnings"), list):
                _add(key, nested["warnings"])
        elif isinstance(val, list):
            _add(key, val)

    # 审查修复：notams 已接但无 notam_warnings 连线时，"无有效通告"也进决策与 checklist
    if "notams" in inputs and not notam_ids and "notam_warnings" not in inputs:
        _add("notams", [{"text": "无有效航行通告，请人工确认 NOTAM 状态",
                         "severity": "medium"}])
        no_valid_notam = True

    # 审查修复：告警去重（fuel 告警线与 fuel_plan 内嵌同一份 warnings 同接时）
    seen, dedup = set(), []
    for w in warnings:
        k = (w.get("text"), w.get("severity"))
        if k not in seen:
            seen.add(k)
            dedup.append(w)
    warnings = dedup
    by_source = {k: [w for w in v if (w.get("text"), w.get("severity")) in
                     {(x.get("text"), x.get("severity")) for x in dedup}]
                 for k, v in by_source.items()}

    # ---- 输入完备性门禁 ----
    # 审查修复：空 dict 不算已接；notams 空列表算已接（无通告）。
    def _present(k):
        if k not in inputs:
            return False
        v = inputs.get(k)
        if v is None:
            return False
        if k == "notams":
            return True
        if isinstance(v, dict):
            return bool(v)
        return True
    missing = [k for k in CORE_INPUTS if not _present(k)]

    # 审查修复：估算航路告警在决策"之前"追加，避免 decision=GO 却带 medium 的矛盾
    if route.get("estimated"):
        warnings.append({"text": "表外城市对使用大圆估算航路，数据可靠性低",
                         "severity": "medium"})

    strict = str(params.get("strict", "否")) in ("是", "yes", "true", "True")
    highs = [w for w in warnings if w["severity"] == "high"]
    mediums = [w for w in warnings if w["severity"] == "medium"]
    notam_high = any(s == "high" for s in notam_sevs)
    notam_bad = any(s in ("high", "medium") for s in notam_sevs) or no_valid_notam

    if missing:
        decision, label = "NO-GO", "禁止放行（放行单输入不完整: " + ",".join(missing) + "）"
    elif highs:
        decision, label = "NO-GO", "禁止放行（存在 high 级告警）"
    elif strict and warnings:
        decision, label = "NO-GO", "禁止放行（严格模式：存在任何告警）"
    # 审查修复：high 级 NOTAM 直接 NO-GO，不依赖是否额外接 notam_warnings 线
    elif notam_high:
        decision, label = "NO-GO", "禁止放行（存在 high 级 NOTAM）"
    elif mediums or notam_bad:
        decision, label = "CAUTION", "谨慎放行（附告警清单）"
    else:
        decision, label = "GO", "正常放行"

    # 审查修复：任一气象源为模拟即不得输出 GO（降级 CAUTION），避免"假数据放行"
    if decision == "GO" and sources and any(v == "simulated" for v in sources.values()):
        decision, label = "CAUTION", "谨慎放行（含模拟气象数据，建议接入实况后复核）"

    # 审查修复：模拟气象驱动的 NO-GO 不构成真实禁放行结论 → 降级 CAUTION 并明确标注，
    # 避免"断网时放行结论随机产生"。仅当全部 high 都来自模拟气象源时才降级；
    # 重量/燃油等真实计算导致的 NO-GO 不受影响。
    if decision == "NO-GO" and highs and sources and \
            all(v == "simulated" for v in sources.values()):
        weather_highs = [w for w in highs
                         if any(x is w or x.get("text") == w.get("text")
                                for x in by_source.get("weather", []))]
        if weather_highs and len(weather_highs) == len(highs):
            decision, label = "CAUTION", \
                "谨慎放行（NO-GO 由模拟气象驱动，非真实结论，接入实况后复核）"

    def _status(key):
        ws = by_source.get(key, [])
        if any(w.get("severity") == "high" for w in ws):
            return "FAIL"
        if any(w.get("severity") == "medium" for w in ws):
            return "CHECK"
        if key in missing:
            return "MISSING"
        return "PASS"

    checklist = [
        {"item": "航路可行性",
         "status": ("CHECK" if route.get("estimated")
                    else ("PASS" if route else "MISSING"))},
        {"item": "气象标准", "status": _status("weather")},
        {"item": "NOTAM 影响", "status": "CHECK" if notam_bad else "PASS"},
        {"item": "燃油裕度", "status": _status("fuel")},
        {"item": "重量限制", "status": _status("weights")},
        {"item": "跑道性能", "status": _status("analysis")},
    ]

    ac = flight.get("aircraft") or {}
    attachments = {}
    for icao, m in (weather_dict or {}).items():
        # 审查修复：跳过 _meta 等非机场键与非字典值，避免写进放行单
        if icao.startswith("_") or not isinstance(m, dict):
            continue
        attachments[icao] = {"raw": m.get("raw"), "obs_time": m.get("obs_time"),
                             "source": m.get("source")}

    if sources:
        sim = [k for k, v in sources.items() if v == "simulated"]
        prov_note = (f"其中 {len(sim)} 个机场为模拟气象: {', '.join(sim)}"
                     if sim else "全部气象为实况数据")
    else:
        prov_note = "未连接气象节点，无数据来源可溯源"
    # 审查修复：NOTAM 亦为模拟库，放行单须明示，避免误当真实通告
    notam_source = "simulated" if notam_ids else None
    prov_note += "；NOTAM 为模拟库(source=simulated)" if notam_ids else ""

    alts = route.get("alternates_dest") or []   # 空安全
    report = {
        "decision": decision, "label": label,
        "checklist": checklist,
        "warnings": warnings,
        "release_record": {
            "operator": config.OPERATOR,
            "flight_no": flight.get("callsign"),
            "aircraft_type": ac.get("type"),
            "registration": flight.get("reg") or "（未提供）",
            "crew": flight.get("crew") or "（未提供）",
            "operation_type": "IFR",
            "flight_date": flight.get("flight_date"),
            "departure": flight.get("dep", {}).get("icao") if flight.get("dep") else None,
            "destination": flight.get("dest", {}).get("icao") if flight.get("dest") else None,
            # 审查修复：优先用燃油计划实际计油的备降场，保证放行单与油量明细对应
            "alternate": (plan.get("alternate_icao") if isinstance(plan, dict)
                          else None) \
                or (wx_full.get("alternate_icao") if isinstance(wx_full, dict)
                    else None) \
                or flight.get("alternate") or (alts[0] if alts else None),
            "route": {"segments": route.get("segments"),
                      "distance_nm": route.get("distance_nm"),
                      "cruise_fl": route.get("cruise_fl"),
                      "cruise_alt_m": route.get("cruise_alt_m")},
            # 审查修复：起飞最低油量扣除滑行油（与 weight_balance TOW 同口径）
            "takeoff_min_fuel_kg": max(0, (plan.get("total_kg", 0) -
                                           plan.get("taxi_kg", 0))) \
                if isinstance(plan, dict) else plan.get("total_kg"),
            "fuel_breakdown": {k: plan.get(k) for k in
                               ("taxi_kg", "trip_kg", "contingency_kg",
                                "alternate_kg", "final_reserve_kg", "ops_kg")},
            "weather_attachments": attachments,
            # 121.695 签派单要素（审查修复：此前误引 121.696 且缺 ETD/NOTAM/签字）
            "regulation": "CCAR-121.695 签派单（定期载客运行）；121.677 机长与签派员共同签署",
            "etd_utc": (flight.get("std_utc").strftime("%Y-%m-%dT%H:%M:%SZ")
                        if flight.get("std_utc") else None),
            "attached_notams": notam_ids,
            "signatures": {
                "dispatcher": {"name": params.get("dispatcher") or "（待签署）",
                               "license": params.get("dispatcher_license") or "（执照号待填）"},
                "captain": {"name": flight.get("crew") or "（待签署）",
                            "license": params.get("captain_license") or "（执照号待填）"},
            },
        },
        "provenance": {"data_sources": sources or None, "note": prov_note},
        # Step 3：可复现性 —— run_id/规则版本/数据版本/输入快照/放行单哈希
        "exec_id": uuid.uuid4().hex[:8],
        "run_id": uuid.uuid4().hex[:12],
        "rule_version": config.RULE_VERSION,
        "data_version": config.DATA_VERSION,
        "input_snapshot": {
            "callsign": flight.get("callsign"),
            "dep": flight.get("dep", {}).get("icao"),
            "dest": flight.get("dest", {}).get("icao"),
            "aircraft": ac.get("type"),
            "pax": flight.get("pax"),
            "cargo_kg": flight.get("cargo_kg"),
            "route_distance_nm": route.get("distance_nm"),
        },
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": "教学演示系统：真实放行须由持照签派员按 CCAR-121 执行，本结果仅供参考",
    }
    # 放行单哈希归档（可审计/可追溯）
    report["record_hash"] = hashlib.sha256(
        json.dumps(report, sort_keys=True, default=str,
                   ensure_ascii=False).encode()).hexdigest()[:16]
    # 审查修复：放行单落盘审计（执行编号+决策+时间+哈希），不再只随响应返回
    try:
        audit_dir = config.WORKFLOW_DIR
        audit_dir.mkdir(parents=True, exist_ok=True)
        with open(audit_dir / "release_audit.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"exec_id": report["exec_id"],
                                "run_id": report["run_id"],
                                "record_hash": report["record_hash"],
                                "decision": decision,
                                "flight_no": flight.get("callsign"),
                                "generated_at": report["generated_at"]},
                               ensure_ascii=False) + "\n")
    except OSError:
        pass
    return {"report": report,
            "logs": [f"放行决策: {decision}（{len(highs)} high / "
                     f"{len(mediums)} medium），{len(warnings)} 条告警"]}


register(NodeDef(
    type="release_node", title="放行决策", category="决策",
    description="结构化告警→GO/CAUTION/NO-GO；输入不完整直接 NO-GO；生成 121.695 签派单",
    inputs=[Socket("route", "航路信息", "any"),
            Socket("weather", "气象+告警", "any"),
            Socket("notams", "NOTAM", "any"),
            Socket("notam_warnings", "NOTAM告警", "any"),
            Socket("fuel", "燃油告警", "any"),
            Socket("fuel_plan", "燃油计划", "any"),
            Socket("weights", "重量数据", "any"),
            Socket("analysis", "跑道分析", "any"),
            Socket("flight", "航班信息", "any"),
            Socket("wx_full", "气象报告(完整)", "any")],
    outputs=[Socket("report", "放行报告", "report")],
    widgets=[Widget("strict", "严格模式(任一告警即 NO-GO)", "select", "否", ["否", "是"]),
             Widget("dispatcher", "签派员姓名", "str", ""),
             Widget("dispatcher_license", "签派员执照号", "str", ""),
             Widget("captain_license", "机长执照号", "str", "")],
    execute=exec_release,
))