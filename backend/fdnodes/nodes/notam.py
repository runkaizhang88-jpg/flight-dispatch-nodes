# -*- coding: utf-8 -*-
"""NOTAM（航行通告）节点：按机场集合 + 有效期窗口筛查通告。

筛查逻辑：影响机场交集 → 有效期过滤（未生效/已过期剔除）→
medium/high 级别生成结构化告警。数据为本地模拟库，接口对齐真实
NOTAM 系统（含 FIR/类型/有效期字段），便于日后替换真实数据源。
"""
from datetime import datetime, timezone

from ..engine.registry import NodeDef, Socket, register


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def exec_notam(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    icaos = [flight["dep"]["icao"], flight["dest"]["icao"]]
    if flight.get("alternate"):
        icaos.append(flight["alternate"])
    icao_set = set(icaos)

    now = datetime.now(timezone.utc)
    hits, expired, future = [], 0, 0
    for n in ctx.data.notams():
        if not (set(n.get("affected", [])) & icao_set):
            continue
        vf, vt = _parse_iso(n.get("valid_from")), _parse_iso(n.get("valid_to"))
        if vf and now < vf:
            future += 1
            continue
        if vt and now > vt:
            expired += 1
            continue
        hits.append(n)

    warnings = [{"text": f"[{n['id']}] {n.get('impact', '')}",
                 "severity": n.get("severity", "low")}
                for n in hits if n.get("severity") in ("high", "medium")]
    return {
        "notams": hits,
        "warnings": warnings,
        "logs": [f"NOTAM 筛查: 命中 {len(hits)} 条有效期内通告，"
                 f"剔除已过期 {expired} 条 / 未生效 {future} 条"],
    }


register(NodeDef(
    type="notam_node", title="NOTAM 核查", category="情报",
    description="按影响机场集合 + 有效期窗口筛查航行通告，medium/high 生成结构化告警",
    inputs=[Socket("flight", "航班信息", "flight")],
    outputs=[Socket("notams", "通告列表", "list"), Socket("warnings", "告警", "list")],
    widgets=[],
    execute=exec_notam,
))