# -*- coding: utf-8 -*-
"""节点：NOTAM 核查（有效期窗口 + 数据源标注）。

审查修复：数据为模拟库时显式标注 source=simulated；
库内无有效期内通告时发出 medium 告警，不再静默归零当作"无通告"。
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
    if not hits:
        warnings.append({"text": "NOTAM 库无有效期内通告（可能已过期或未接入真实源），"
                                 "请人工确认航行通告状态",
                         "severity": "medium"})
    return {
        "notams": hits,
        "source": "simulated",   # 模拟库标注（与天气 source 同约定）
        "warnings": warnings,
        "logs": [f"NOTAM 筛查: 命中 {len(hits)} 条有效期内通告，"
                 f"剔除已过期 {expired} 条 / 未生效 {future} 条（数据源: 模拟库）"],
    }


register(NodeDef(
    type="notam_node", title="NOTAM 核查", category="情报",
    description="影响机场集合 + 有效期窗口筛查；模拟数据源显式标注；全过期时告警",
    inputs=[Socket("flight", "航班信息", "flight")],
    outputs=[Socket("notams", "通告列表", "list"), Socket("warnings", "告警", "list")],
    widgets=[],
    execute=exec_notam,
))