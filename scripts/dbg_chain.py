# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, "backend")
from fdnodes.engine.graph import ExecutionContext, WorkflowGraph
import fdnodes.nodes  # noqa
from fdnodes.services.weather import parse_metar

def good(icao):
    raw = f"{icao} 250300Z 32005KT 9999 FEW040 00/M10 Q1020 NOSIG"
    return {"raw": raw, "source": "simulated", "obs_time": "x",
            "parsed": parse_metar(raw)}

import fdnodes.nodes.weather_info as wmod
wmod.fetch_many = lambda icaos: {i: good(i) for i in icaos}
wmod.fetch_taf = lambda icao: None

g = WorkflowGraph(
    nodes=[
        {"id": "f", "type": "flight_input", "params": {
            "callsign": "T", "dep": "ZBAA", "dest": "ZSSS",
            "aircraft": "B737-800", "pax": 150, "cargo_kg": 500, "alternate": ""}},
        {"id": "r", "type": "route_plan", "params": {}},
        {"id": "w", "type": "weather_node", "params": {}},
        {"id": "n", "type": "notam_node", "params": {}},
        {"id": "fu", "type": "fuel_node", "params": {}},
        {"id": "wb", "type": "weight_balance", "params": {}},
        {"id": "ra", "type": "runway_analysis", "params": {}},
        {"id": "rl", "type": "release_node", "params": {}},
    ],
    edges=[
        {"from": "f", "from_socket": "flight", "to": "r", "to_socket": "flight"},
        {"from": "f", "from_socket": "flight", "to": "w", "to_socket": "flight"},
        {"from": "r", "from_socket": "route", "to": "w", "to_socket": "route"},
        {"from": "f", "from_socket": "flight", "to": "n", "to_socket": "flight"},
        {"from": "r", "from_socket": "route", "to": "n", "to_socket": "route"},
        {"from": "f", "from_socket": "flight", "to": "fu", "to_socket": "flight"},
        {"from": "r", "from_socket": "route", "to": "fu", "to_socket": "route"},
        {"from": "w", "from_socket": "weather", "to": "fu", "to_socket": "weather"},
        {"from": "f", "from_socket": "flight", "to": "wb", "to_socket": "flight"},
        {"from": "fu", "from_socket": "fuel", "to": "wb", "to_socket": "fuel"},
        {"from": "f", "from_socket": "flight", "to": "ra", "to_socket": "flight"},
        {"from": "w", "from_socket": "weather", "to": "ra", "to_socket": "weather"},
        {"from": "wb", "from_socket": "weights", "to": "ra", "to_socket": "weights"},
        {"from": "r", "from_socket": "route", "to": "rl", "to_socket": "route"},
        {"from": "w", "from_socket": "warnings", "to": "rl", "to_socket": "weather"},
        {"from": "n", "from_socket": "notams", "to": "rl", "to_socket": "notams"},
        {"from": "fu", "from_socket": "warnings", "to": "rl", "to_socket": "fuel"},
        {"from": "fu", "from_socket": "fuel", "to": "rl", "to_socket": "fuel_plan"},
        {"from": "wb", "from_socket": "weights", "to": "rl", "to_socket": "weights"},
        {"from": "ra", "from_socket": "warnings", "to": "rl", "to_socket": "analysis"},
        {"from": "f", "from_socket": "flight", "to": "rl", "to_socket": "flight"},
        {"from": "w", "from_socket": "weather", "to": "rl", "to_socket": "wx_full"},
    ])
res = g.run(ExecutionContext())
for nid, r in res["results"].items():
    print(nid, r["status"], r.get("error", ""))