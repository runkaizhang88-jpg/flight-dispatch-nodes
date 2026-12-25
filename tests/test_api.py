# -*- coding: utf-8 -*-
"""HTTP API 冒烟测试（FastAPI TestClient，无需启动服务器）。"""
import fdnodes.nodes  # noqa: F401
from fastapi.testclient import TestClient

from fdnodes.main import app

client = TestClient(app)


def test_node_types_registered():
    r = client.get("/api/node_types")
    assert r.status_code == 200
    types = {d["type"] for d in r.json()}
    assert {"flight_input", "route_plan", "weather_node", "notam_node",
            "fuel_node", "weight_balance", "runway_analysis", "release_node",
            "flight_watch", "divert_decision"} <= types


def test_run_rejects_invalid_graph():
    r = client.post("/api/run", json={"graph": {"nodes": [
        {"id": "a", "type": "does_not_exist"}], "edges": []}})
    assert r.status_code == 200          # 引擎级校验返回 ok=False
    body = r.json()
    assert body["ok"] is False


def test_run_empty_graph_trivial_ok_no_decision():
    # 空图无节点，平凡 ok=True，但不应产生任何放行决策
    r = client.post("/api/run", json={"graph": {"nodes": [], "edges": []}})
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True
    assert body["results"] == {}


def test_workflow_crud_roundtrip():
    payload = {"graph": {"name": "api_test_wf", "nodes": [
        {"id": "f", "type": "flight_input", "params": {
            "callsign": "T1", "dep": "ZBAA", "dest": "ZSSS",
            "aircraft": "B737-800", "pax": 100, "cargo_kg": 0,
            "alternate": ""}}], "edges": []}}
    assert client.post("/api/workflows", json=payload).status_code == 200
    got = client.get("/api/workflows/api_test_wf").json()
    assert got["nodes"][0]["id"] == "f"
    assert client.delete("/api/workflows/api_test_wf").status_code == 200
    assert client.get("/api/workflows/api_test_wf").status_code == 404