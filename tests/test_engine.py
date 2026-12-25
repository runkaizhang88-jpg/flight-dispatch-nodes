# -*- coding: utf-8 -*-
"""DAG 引擎单元测试：环路检测、校验、拓扑执行、失败传播。"""
import pytest

from fdnodes import nodes  # noqa: F401
from fdnodes.engine.graph import ExecutionContext, WorkflowGraph
from fdnodes.engine.registry import NodeDef, Socket, register

register(NodeDef(
    type="t_const", title="TConst", category="测试",
    inputs=[], outputs=[Socket("v", "值", "num")], widgets=[],
    execute=lambda ctx, i, p: {"v": p.get("value", 0)},
))

register(NodeDef(
    type="t_add", title="TAdd", category="测试",
    inputs=[Socket("a", "A", "num"), Socket("b", "B", "num")],
    outputs=[Socket("s", "和", "num")], widgets=[],
    execute=lambda ctx, i, p: {"s": (i.get("a") or 0) + (i.get("b") or 0)},
))


def test_topo_execution_order():
    g = WorkflowGraph(
        nodes=[{"id": "a", "type": "t_const", "params": {"value": 2}},
               {"id": "b", "type": "t_const", "params": {"value": 3}},
               {"id": "c", "type": "t_add", "params": {}}],
        edges=[{"from": "a", "from_socket": "v", "to": "c", "to_socket": "a"},
               {"from": "b", "from_socket": "v", "to": "c", "to_socket": "b"}])
    r = g.run(ExecutionContext())
    assert r["ok"]
    assert r["results"]["c"]["outputs"]["s"] == 5


def test_cycle_detected():
    g = WorkflowGraph(
        nodes=[{"id": "a", "type": "t_add", "params": {}},
               {"id": "b", "type": "t_add", "params": {}}],
        edges=[{"from": "a", "from_socket": "s", "to": "b", "to_socket": "a"},
               {"from": "b", "from_socket": "s", "to": "a", "to_socket": "b"}])
    r = g.run(ExecutionContext())
    assert not r["ok"]
    assert any("环" in e for e in r["errors"])


def test_unknown_node_type():
    g = WorkflowGraph(
        nodes=[{"id": "a", "type": "nope", "params": {}}], edges=[])
    r = g.run(ExecutionContext())
    assert not r["ok"]
    assert any("nope" in e for e in r["errors"])


def test_upstream_failure_marks_downstream_skipped():
    """上游运行期失败 → 下游必须标记 skipped，且整体 ok=False。"""
    g = WorkflowGraph(
        nodes=[{"id": "bad", "type": "flight_input",
                "params": {"dep": "ZZZZ", "dest": "ZSSS", "aircraft": "B737-800"}},
               {"id": "down", "type": "route_plan", "params": {}}],
        edges=[{"from": "bad", "from_socket": "flight",
                "to": "down", "to_socket": "flight"}])
    r = g.run(ExecutionContext())
    assert not r["ok"]
    assert r["results"]["bad"]["status"] == "error"
    assert r["results"]["down"]["status"] == "skipped"


def test_duplicate_node_id_rejected():
    g = WorkflowGraph(
        nodes=[{"id": "a", "type": "t_const", "params": {}},
               {"id": "a", "type": "t_const", "params": {}}], edges=[])
    r = g.run(ExecutionContext())
    assert not r["ok"]
    assert any("重复" in e for e in r["errors"])


def test_type_mismatch_rejected():
    """flight 输出接到 route 类型插槽（不同且均非 any）应被校验拦截。"""
    g = WorkflowGraph(
        nodes=[{"id": "f", "type": "flight_input",
                "params": {"dep": "ZBAA", "dest": "ZSSS", "aircraft": "B737-800"}},
               {"id": "fu", "type": "fuel_node", "params": {}}],
        edges=[{"from": "f", "from_socket": "flight",
                "to": "fu", "to_socket": "route"}])
    r = g.run(ExecutionContext())
    assert not r["ok"]
    assert any("类型不匹配" in e for e in r["errors"])