# -*- coding: utf-8 -*-
"""线上冒烟检查：正常链 + 超载对抗链（pax=500 应 NO-GO）。"""
import httpx

BASE = "http://127.0.0.1:8000"


def graph(pax):
    nodes = [
        {"id": "f1", "type": "flight_input", "params": {
            "callsign": "CES2131", "dep": "ZBAA", "dest": "ZSSS",
            "aircraft": "B737-800", "pax": pax, "cargo_kg": 800, "alternate": ""}},
        {"id": "r1", "type": "route_plan", "params": {}},
        {"id": "w1", "type": "weather_node", "params": {}},
        {"id": "n1", "type": "notam_node", "params": {}},
        {"id": "fu", "type": "fuel_node", "params": {}},
        {"id": "wb", "type": "weight_balance", "params": {}},
        {"id": "ra", "type": "runway_analysis", "params": {}},
        {"id": "rl", "type": "release_node", "params": {}},
    ]
    edges = [
        ("f1", "flight", "r1", "flight"), ("f1", "flight", "w1", "flight"),
        ("r1", "route", "w1", "route"), ("f1", "flight", "n1", "flight"),
        ("f1", "flight", "fu", "flight"), ("r1", "route", "fu", "route"),
        ("w1", "weather", "fu", "weather"), ("f1", "flight", "wb", "flight"),
        ("fu", "fuel", "wb", "fuel"), ("f1", "flight", "ra", "flight"),
        ("w1", "weather", "ra", "weather"), ("wb", "weights", "ra", "weights"),
        ("r1", "route", "rl", "route"), ("w1", "warnings", "rl", "weather"),
        ("n1", "notams", "rl", "notams"), ("fu", "warnings", "rl", "fuel"),
        ("fu", "fuel", "rl", "fuel_plan"),
        ("wb", "warnings", "rl", "weights"),
        ("ra", "warnings", "rl", "analysis"), ("f1", "flight", "rl", "flight"),
        ("w1", "weather", "rl", "wx_full"),
    ]
    return {"nodes": nodes,
            "edges": [{"from": a, "from_socket": b, "to": c, "to_socket": d}
                      for a, b, c, d in edges]}


def main():
    c = httpx.Client(trust_env=False, timeout=90)
    for pax in (160, 500):
        d = c.post(BASE + "/api/run", json={"graph": graph(pax)}).json()
        rep = d["results"]["rl"]["outputs"]["report"]
        rec = rep["release_record"]
        print("pax=%s ok=%s decision=%s warnings=%d rec_keys=%d alt=%s fuel=%s"
              % (pax, d["ok"], rep["decision"], len(rep["warnings"]),
                 len(rec), rec["alternate"], rec["takeoff_min_fuel_kg"]))
        if pax == 500:
            assert rep["decision"] == "NO-GO"
            assert any(w["severity"] == "high" for w in rep["warnings"])
    print("LIVE CHECK OK")


if __name__ == "__main__":
    main()