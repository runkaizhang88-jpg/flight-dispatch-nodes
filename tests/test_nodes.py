# -*- coding: utf-8 -*-
"""节点计算逻辑单元测试：METAR 解析、风分量、全链路决策、对抗场景。"""
import pytest

from fdnodes import nodes  # noqa: F401
from fdnodes.engine.graph import ExecutionContext, WorkflowGraph
from fdnodes.nodes.common import haversine_nm
from fdnodes.services.weather import (crosswind_component, headwind_component,
                                      parse_metar, simulate_metar, translate_wx)

SAMPLE = "ZBAA 250300Z 32013G19MPS CAVOK M05/M24 Q1041 NOSIG"


def test_parse_metar_basic():
    p = parse_metar(SAMPLE)
    assert p["wind_dir"] == 320
    assert p["wind_gust_kt"] == pytest.approx(36.9, abs=0.5)   # 19mps × 1.944
    assert p["cavok"] is True
    assert p["visibility_m"] == 10000      # CAVOK 应给出 ≥10km
    assert p["temp_c"] == -5
    assert p["qnh_hpa"] == 1041


def test_parse_metar_cloud_base_x100():
    p = parse_metar("ZSSS 250300Z 33009MPS 1200 FG BKN008 08/M00 Q1029 NOSIG")
    assert p["visibility_m"] == 1200
    assert any("雾" in w for w in p["wx"])
    bkn = [c for c in p["clouds"] if "多云" in c["cover"]][0]
    assert bkn["base_ft"] == 800           # BKN008 = 800ft，不是 8ft


def test_parse_metar_a_group_hpa():
    p = parse_metar("KMEM 250300Z 33008KT 10SM FEW040 08/M00 A3001")
    assert p["qnh_hpa"] == pytest.approx(1016.3, abs=0.5)   # 30.01 inHg
    assert p["visibility_m"] == 16090      # 10SM


def test_parse_metar_three_digit_visibility_and_shower():
    p = parse_metar("ZSSS 250300Z 30010KT 800 -SHRA BKN010 10/09 Q1005 NOSIG")
    assert p["visibility_m"] == 800
    assert any("雨" in w and "阵性" in w for w in p["wx"])


def test_translate_wx_shra():
    assert translate_wx("-SHRA") == "弱阵性雨"


def test_headwind_crosswind():
    assert headwind_component(360, 20, 360) == pytest.approx(20.0, abs=0.1)
    assert headwind_component(180, 20, 360) == pytest.approx(-20.0, abs=0.1)
    assert crosswind_component(270, 20, 360) == pytest.approx(20.0, abs=0.1)


def test_haversine_known_distance():
    ap = {a["icao"]: a for a in ExecutionContext().data.airports()}
    d = haversine_nm(ap["ZBAA"], ap["ZSSS"])
    assert 575 <= d <= 588                 # 大圆距离约 581 NM


def test_simulate_metar_deterministic():
    assert simulate_metar("ZBAA") == simulate_metar("ZBAA")


def _chain_graph(pax=150):
    return WorkflowGraph(
        nodes=[
            {"id": "f", "type": "flight_input",
             "params": {"callsign": "TEST1", "dep": "ZBAA", "dest": "ZSSS",
                        "aircraft": "B737-800", "pax": pax, "cargo_kg": 500,
                        "alternate": ""}},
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
            {"from": "fu", "from_socket": "warnings", "to": "rl", "to_socket": "fuel"},
            {"from": "fu", "from_socket": "fuel", "to": "rl", "to_socket": "fuel_plan"},
            {"from": "wb", "from_socket": "warnings", "to": "rl", "to_socket": "weights"},
            {"from": "ra", "from_socket": "warnings", "to": "rl", "to_socket": "analysis"},
            {"from": "f", "from_socket": "flight", "to": "rl", "to_socket": "flight"},
            {"from": "w", "from_socket": "weather", "to": "rl", "to_socket": "wx_full"},
            {"from": "f", "from_socket": "flight", "to": "n", "to_socket": "flight"},
            {"from": "n", "from_socket": "notams", "to": "rl", "to_socket": "notams"},
            {"from": "n", "from_socket": "warnings", "to": "rl", "to_socket": "notam_warnings"},
        ])


def test_full_chain_produces_decision(monkeypatch):
    """正常气象 + 正常载荷 → 链路跑通并产出决策。"""
    import fdnodes.nodes.weather_info as flight_mod

    def fake_fetch(icao):
        raw = "ZBAA 250300Z 32005KT 9999 FEW040 00/M10 Q1020 NOSIG"
        return {"raw": raw, "source": "simulated",
                "obs_time": "2026-01-01T00:00:00Z",
                "parsed": parse_metar(raw)}

    monkeypatch.setattr(flight_mod, "fetch_many",
                        lambda icaos: {i: fake_fetch(i) for i in icaos})
    monkeypatch.setattr(flight_mod, "fetch_taf", lambda icao: None)
    r = _chain_graph().run(ExecutionContext())
    assert r["ok"], r["errors"]
    report = r["results"]["rl"]["outputs"]["report"]
    # 决策级断言（此前恒真条件漏测）：正常天气+正常载荷不应 NO-GO
    assert report["decision"] in ("GO", "CAUTION"), report["decision"]
    assert len(report["checklist"]) == 6


def test_adversarial_scenario_forces_no_go(monkeypatch):
    """500 旅客(超MTOW/MZFW) + 800m + 雷暴 + 阵风 → 必须 NO-GO 且告警进入报告。"""
    import fdnodes.nodes.weather_info as flight_mod

    def bad_fetch(icao):
        raw = f"{icao} 250300Z 27035G45KT 0800 +TSRA BKN008 15/M14 Q995 NOSIG"
        return {"raw": raw, "source": "simulated",
                "obs_time": "2026-01-01T00:00:00Z",
                "parsed": parse_metar(raw)}

    monkeypatch.setattr(flight_mod, "fetch_many",
                        lambda icaos: {i: bad_fetch(i) for i in icaos})
    monkeypatch.setattr(flight_mod, "fetch_taf", lambda icao: None)
    r = _chain_graph(pax=500).run(ExecutionContext())
    assert r["ok"], r["errors"]
    report = r["results"]["rl"]["outputs"]["report"]
    assert report["decision"] == "NO-GO"
    assert len(report["warnings"]) > 0          # 告警确实进入了放行报告
    assert any(w["severity"] == "high" for w in report["warnings"])
    assert r["results"]["rl"]["outputs"]["report"]["checklist"]
    # 重量限制项必须 FAIL（超 MTOW/MZFW）
    weight_item = [c for c in report["checklist"] if c["item"] == "重量限制"][0]
    assert weight_item["status"] == "FAIL"
    # 121.696 放行单要素
    rec = report["release_record"]
    assert rec["operator"] and rec["operation_type"] == "IFR"
    assert rec["weather_attachments"]          # 随附 METAR 原文


def test_metar_tempo_not_merged_into_current(monkeypatch):
    """TEMPO 组不再并入主导实况：20h 后的低能见度/雷暴不应判当前 high。"""
    from fdnodes.services.weather import parse_metar, taf_window_assess, parse_taf
    p = parse_metar("ZBAA 250300Z 30008KT 9999 FEW030 TEMPO 2000 TSRA BKN010")
    assert p["visibility_m"] == 10000
    assert p["wx"] == []                      # 当前无雷暴/低能见度
    assert p["tempo"] and p["tempo"][0]["vis"] == 2000
    assert any("雷暴" in w for w in p["tempo"][0]["wx"])

    # TAF 窗口：以分段自身时间为基准（与时钟无关），雷暴在 TEMPO 子组。
    # 对齐真实 rawTAF 格式（DDHH/DDHH 有效期 + TEMPO 时段 + FMddhhmm）。
    raw = ("TAF ZSSS 250230Z 2503/2512 33005MPS 9999 FEW030 "
           "TEMPO 2504/2508 1200 TSRA FM250800 33006MPS 9999 NOSIG")
    taf = parse_taf(raw)
    import datetime as _dt
    p0, p1 = taf["periods"][0], taf["periods"][1]
    assert p0["start"] is not None and p1["start"] is not None  # 时间解析修复
    # 窗口覆盖首段（含 TEMPO 雷暴/低能见度）→ 触发
    wA = taf_window_assess(taf, p0["start"], p0["end"])
    assert wA["has_ts"] is True and wA["worst_visibility_m"] == 1200
    # 窗口仅覆盖 FM 后段 → 不触发雷暴、能见度 10000
    wB = taf_window_assess(taf, p1["start"] + _dt.timedelta(minutes=1),
                           p1["start"] + _dt.timedelta(hours=2))
    assert wB["has_ts"] is False and wB["worst_visibility_m"] == 10000


def test_fzra_contaminated_and_rvr_vv():
    from fdnodes.services.weather import parse_metar, surface_state, translate_wx
    assert translate_wx("FZRA") == "冻雨"
    p = parse_metar("ZBAA 250300Z 30010KT 0800 -FZRA BKN008 "
                    "R36L/0700 VV008 M05/M08 Q1005 NOSIG")
    assert surface_state(p) == "contaminated"
    assert p["rvr"].get("36L") == 700
    assert p["vertical_visibility_ft"] == 800


def test_simulate_metar_time_group_valid():
    import re
    from fdnodes.services.weather import simulate_metar
    s = simulate_metar("ZBAA")
    assert re.search(r"\d{6}Z", s)            # 合法 DDHHMMZ


def test_fuel_policy_floors(monkeypatch):
    """应急油 ≥ 10% 航程 且 ≥ 15min 等待；备降含复飞油；储备按型别流量。"""
    from fdnodes.engine.graph import ExecutionContext, WorkflowGraph
    import fdnodes.nodes.weather_info as flight_mod

    def fake_fetch(icao):
        raw = "ZBAA 250300Z 32005KT 9999 FEW040 00/M10 Q1020 NOSIG"
        return {"raw": raw, "source": "simulated", "obs_time": "x",
                "parsed": parse_metar(raw)}

    monkeypatch.setattr(flight_mod, "fetch_many",
                        lambda icaos: {i: fake_fetch(i) for i in icaos})
    monkeypatch.setattr(flight_mod, "fetch_taf", lambda icao: None)
    r = _chain_graph().run(ExecutionContext())
    assert r["ok"], r["errors"]
    plan = r["results"]["fu"]["outputs"]["fuel"]
    assert plan["contingency_kg"] >= 0.10 * plan["trip_kg"] - 1
    assert plan["contingency_kg"] >= 0.25 * 3200 - 1      # 15min×型别等待流量
    assert plan["alternate_kg"] > 0 and plan["alternate_icao"]
    # 储备=30min×型别流量×落地重量因子(0.8~1.2)，不再是纯常数
    assert 0.5 * 3200 * 0.8 - 1 <= plan["final_reserve_kg"] <= 0.5 * 3200 * 1.2 + 1


def test_performance_not_degraded_with_weather(monkeypatch):
    """接好气象/载重后不得再退化为标准日+MTOW/MLW 空转。"""
    from fdnodes.engine.graph import ExecutionContext
    import fdnodes.nodes.weather_info as flight_mod

    def fake_fetch(icao):
        raw = f"{icao} 250300Z 27012G28KT 3000 -RA BKN010 10/08 Q1002 NOSIG"
        return {"raw": raw, "source": "simulated", "obs_time": "x",
                "parsed": parse_metar(raw)}

    monkeypatch.setattr(flight_mod, "fetch_many",
                        lambda icaos: {i: fake_fetch(i) for i in icaos})
    monkeypatch.setattr(flight_mod, "fetch_taf", lambda icao: None)
    r = _chain_graph().run(ExecutionContext())
    assert r["ok"], r["errors"]
    an = r["results"]["ra"]["outputs"]["analysis"]
    wt = r["results"]["wb"]["outputs"]["weights"]
    assert an["degraded"] is False
    assert an["tow_kg"] == wt["tow_kg"] != 79000   # 不再默认 MTOW
    assert an["surface_state"] == "wet"
    assert an["pressure_altitude_ft"] != 116       # QNH 参与了压力高度


def test_divert_uses_current_position(monkeypatch):
    """改航需油按当前位置→备降场计算，而非目的地→备降场。"""
    from fdnodes.engine.graph import ExecutionContext
    from fdnodes.nodes.divert import exec_divert
    import fdnodes.nodes.divert as monitor_mod

    def fake_fetch(icao):
        raw = "ZGGG 250300Z 30005KT 9999 FEW030 20/15 Q1010 NOSIG"
        return {"raw": raw, "source": "simulated", "obs_time": "x",
                "parsed": parse_metar(raw)}

    monkeypatch.setattr(monitor_mod, "fetch_metar", fake_fetch)
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "T1", "dep": ap.airport("ZBAA"), "dest": ap.airport("ZGSZ"),
              "aircraft": ap.aircraft("B737-800"), "pax": 100, "cargo_kg": 0,
              "alternate": ""}
    route = {"route": {"distance_nm": 1120, "alternates_dest": ["ZGGG"]}}
    # 飞到 55%：当前位置距 ZGGG 应远大于 ZGSZ→ZGGG（约 53NM 级）
    pos = {"lat": 40.08 + (22.64 - 40.08) * 0.55, "lon": 116.58 + (113.81 - 116.58) * 0.55}
    watch = {"watch": {"callsign": "T1", "position": pos,
                       "fuel_remaining_kg": 100, "final_reserve_kg": 1600,
                       "contingency_kg": 800, "dest_weather_bad": True}}
    out = exec_divert(ctx, {"watch": watch, "flight": flight, "route": route}, {})
    rep = out["divert"]
    assert rep["alternates"][0]["dist_from_now_nm"] > 300
    assert rep["action"] == "NO-FEASIBLE-ALT"   # 100kg 剩油不可达任何备降场


def _mk(icao, icao2):
    return WorkflowGraph(
        nodes=[
            {"id": "f", "type": "flight_input",
             "params": {"callsign": "T2", "dep": icao, "dest": icao2,
                        "aircraft": "B737-800", "pax": 150, "cargo_kg": 500,
                        "alternate": ""}},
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
            {"from": "fu", "from_socket": "warnings", "to": "rl", "to_socket": "fuel"},
            {"from": "fu", "from_socket": "fuel", "to": "rl", "to_socket": "fuel_plan"},
            {"from": "wb", "from_socket": "warnings", "to": "rl", "to_socket": "weights"},
            {"from": "ra", "from_socket": "warnings", "to": "rl", "to_socket": "analysis"},
            {"from": "f", "from_socket": "flight", "to": "rl", "to_socket": "flight"},
            {"from": "w", "from_socket": "weather", "to": "rl", "to_socket": "wx_full"},
            {"from": "f", "from_socket": "flight", "to": "n", "to_socket": "flight"},
            {"from": "n", "from_socket": "notams", "to": "rl", "to_socket": "notams"},
            {"from": "n", "from_socket": "warnings", "to": "rl", "to_socket": "notam_warnings"},
        ])


def test_release_standalone_no_go():
    """审查项3：单独挂载 release_node（无输入）不得输出 GO。"""
    g = WorkflowGraph(nodes=[{"id": "rl", "type": "release_node", "params": {}}],
                      edges=[])
    r = g.run(ExecutionContext())
    assert r["ok"]
    rep = r["results"]["rl"]["outputs"]["report"]
    assert rep["decision"] == "NO-GO"
    assert "不完整" in rep["label"]


def test_estimated_route_alternate_fallback(monkeypatch):
    """审查项4：表外城市对不崩溃，备降场回退到库内最近机场。"""
    import fdnodes.nodes.weather_info as wmod

    def fake_fetch(icao):
        raw = f"{icao} 250300Z 32005KT 9999 FEW040 00/M10 Q1020 NOSIG"
        return {"raw": raw, "source": "simulated", "obs_time": "x",
                "parsed": parse_metar(raw)}

    monkeypatch.setattr(wmod, "fetch_many", lambda icaos: {i: fake_fetch(i) for i in icaos})
    monkeypatch.setattr(wmod, "fetch_taf", lambda icao: None)
    r = _mk("ZBAA", "ZUUU").run(ExecutionContext())   # ZBAA-ZUUU 不在航路表
    assert r["ok"], r["errors"]
    plan = r["results"]["fu"]["outputs"]["fuel"]
    # 审查修复：库内无 250NM 内备降场时保守返回 None 并发 high 告警，
    # 不再静默把 300+NM 外机场当目的地备降
    assert plan["alternate_icao"] is None
    assert any(w["severity"] == "high" for w in
               r["results"]["fu"]["outputs"]["warnings"])


def test_invalid_alternate_raises(monkeypatch):
    """审查项8：手填备降 ICAO 不存在 → 报错而非静默替换。"""
    from fdnodes.nodes.fuel import exec_fuel
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "T3", "dep": ap.airport("ZBAA"), "dest": ap.airport("ZSSS"),
              "aircraft": ap.aircraft("B737-800"), "pax": 100, "cargo_kg": 0,
              "alternate": ""}
    route = {"route": {"distance_nm": 616, "alternates_dest": ["ZSPD"]}}
    with pytest.raises(ValueError):
        exec_fuel(ctx, {"flight": flight, "route": route}, {"alternate": "ZZZZ"})


def test_weight_without_fuel_warns():
    """审查项9：未连接油量节点 → high 告警而非静默按 0 油。"""
    from fdnodes.nodes.weight_balance import exec_weight_balance
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "T4", "dep": ap.airport("ZBAA"), "dest": ap.airport("ZSSS"),
              "aircraft": ap.aircraft("B737-800"), "pax": 150, "cargo_kg": 0,
              "alternate": ""}
    out = exec_weight_balance(ctx, {"flight": flight}, {})
    assert any(w["severity"] == "high" for w in out["warnings"])


# ---------------- v1.6.0 第五轮审查修复测试 ----------------
def test_cruise_level_east_west_tables():
    """#1：东行 0-179° 用东行表，西行 180-359° 用西行表（不再奇偶劈分）。"""
    from fdnodes.nodes.common import cruise_level_for, EAST_LEVELS, WEST_LEVELS
    fe, ae = cruise_level_for(155, 616)      # ZBAA→ZSSS 东行
    assert ae in EAST_LEVELS and ae not in WEST_LEVELS
    fw, aw = cruise_level_for(338, 616)      # ZSSS→ZBAA 西行
    assert aw in WEST_LEVELS and aw not in EAST_LEVELS
    # 190° 西行长航线不得落回东行层 11300
    _, aw2 = cruise_level_for(190, 1077)
    assert aw2 in WEST_LEVELS


def test_taf_real_format_parse():
    """#3：对齐真实 rawTAF（TAF/icao/issued/DDHH/DDHH、TEMPO 时段）。"""
    from fdnodes.services.weather import parse_taf
    raw = ("TAF ZBAA 202102Z 2100/2206 36004MPS 9999 FEW030 "
           "TEMPO 2104/2108 1200 TSRA BKN010")
    taf = parse_taf(raw)
    assert taf["valid_from"] is not None and taf["valid_to"] is not None
    p0 = taf["periods"][0]
    assert p0["vis"] == 10000
    assert p0["tempo"] and p0["tempo"][0]["vis"] == 1200
    assert any("雷暴" in w or "雨" in w for w in p0["tempo"][0]["wx"])


def test_std_utc_is_aware():
    """#2：std_utc 必须带时区，否则与 TAF 比较抛 TypeError。"""
    from fdnodes.nodes.flight_input import exec_flight_input
    ctx = ExecutionContext()
    out = exec_flight_input(ctx, {}, {"dep": "ZBAA", "dest": "ZSSS",
                                      "aircraft": "B737-800",
                                      "flight_date": "2026-01-01", "std": "0800"})
    assert out["flight"]["std_utc"].tzinfo is not None


def test_release_missing_weather_notam_no_go():
    """#4：漏接气象/NOTAM 不得输出 GO。"""
    from fdnodes.nodes.release import exec_release
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "T5", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 100, "cargo_kg": 0, "alternate": ""}
    out = exec_release(ctx, {"flight": flight}, {})
    rep = out["report"]
    assert rep["decision"] == "NO-GO"
    assert "不完整" in rep["label"]


def test_override_alternate_used_for_fuel():
    """#6：手填备降场 ZBAD 必须按 ZBAD 计油，不被最远备降场替换。"""
    from fdnodes.nodes.fuel import exec_fuel
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "T6", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 150, "cargo_kg": 500, "alternate": ""}
    route = {"route": {"distance_nm": 616, "alternates_dest": ["ZSPD", "ZBAD"]}}
    out = exec_fuel(ctx, {"flight": flight, "route": route}, {"alternate": "ZBAD"})
    assert out["fuel"]["alternate_icao"] == "ZBAD"


def test_cg_out_of_envelope_triggers():
    """#1： aft-heavy 载荷应触发重心越限告警（此前死代码）。"""
    from fdnodes.nodes.weight_balance import exec_weight_balance
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "T7", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 50, "cargo_kg": 6000, "alternate": ""}
    out = exec_weight_balance(ctx, {"flight": flight},
                              {"cargo_arm_mac": 1.0, "pax_fwd_pct": 0})
    assert any("重心" in w["text"] for w in out["warnings"])


def test_cruise_level_uses_multiple_bands():
    """#2：不同航程应落不同档，且西行用西行表。"""
    from fdnodes.nodes.common import cruise_level_for, EAST_LEVELS, WEST_LEVELS
    _, a_short = cruise_level_for(10, 200)     # 东行短程
    _, a_long = cruise_level_for(10, 2500)     # 东行长程
    assert a_short != a_long and a_short in EAST_LEVELS and a_long in EAST_LEVELS
    _, w = cruise_level_for(200, 1000)
    assert w in WEST_LEVELS


def test_divert_uses_contingency_from_watch(monkeypatch):
    """#5：divert 应读取 watch 的 contingency_kg 而非恒 0。"""
    from fdnodes.nodes.divert import exec_divert
    import fdnodes.nodes.divert as dmod
    monkeypatch.setattr(dmod, "fetch_metar",
                        lambda icao: {"raw": "", "source": "simulated",
                                      "obs_time": "x",
                                      "parsed": parse_metar("ZSPD 250300Z 30005KT 9999 FEW030 20/15 Q1010 NOSIG")})
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "T8", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 100, "cargo_kg": 0, "alternate": ""}
    route = {"route": {"distance_nm": 616, "alternates_dest": ["ZSPD"]}}
    watch = {"watch": {"callsign": "T8", "position": {"lat": 36, "lon": 119},
                       "fuel_remaining_kg": 500, "final_reserve_kg": 1600,
                       "contingency_kg": 400, "dist_to_dest_nm": 600,
                       "dest_weather_bad": False}}
    out = exec_divert(ctx, {"watch": watch, "flight": flight, "route": route}, {})
    # 500 < 1600+400 → 触发油量线，应进入改航/无可行备降分支
    assert out["divert"]["action"] in ("DIVERT", "NO-FEASIBLE-ALT")


def test_direct_data_socket_carries_warnings(monkeypatch):
    """#2：直连数据插槽(weights/analysis)也应携带告警，超载 500 应 NO-GO。"""
    import fdnodes.nodes.weather_info as wmod

    def good(icao):
        raw = f"{icao} 250300Z 32005KT 9999 FEW040 00/M10 Q1020 NOSIG"
        return {"raw": raw, "source": "simulated", "obs_time": "x",
                "parsed": parse_metar(raw)}

    monkeypatch.setattr(wmod, "fetch_many", lambda icaos: {i: good(i) for i in icaos})
    monkeypatch.setattr(wmod, "fetch_taf", lambda icao: None)
    g = WorkflowGraph(
        nodes=[
            {"id": "f", "type": "flight_input", "params": {
                "dep": "ZBAA", "dest": "ZSSS", "aircraft": "B737-800",
                "pax": 500, "cargo_kg": 500, "alternate": ""}},
            {"id": "r", "type": "route_plan", "params": {}},
            {"id": "w", "type": "weather_node", "params": {}},
            {"id": "n", "type": "notam_node", "params": {}},
            {"id": "fu", "type": "fuel_node", "params": {}},
            {"id": "wb", "type": "weight_balance", "params": {}},
            {"id": "rl", "type": "release_node", "params": {}},
        ],
        edges=[
            {"from": "f", "from_socket": "flight", "to": "r", "to_socket": "flight"},
            {"from": "f", "from_socket": "flight", "to": "w", "to_socket": "flight"},
            {"from": "r", "from_socket": "route", "to": "w", "to_socket": "route"},
            {"from": "f", "from_socket": "flight", "to": "n", "to_socket": "flight"},
            {"from": "f", "from_socket": "flight", "to": "fu", "to_socket": "flight"},
            {"from": "r", "from_socket": "route", "to": "fu", "to_socket": "route"},
            {"from": "w", "from_socket": "weather", "to": "fu", "to_socket": "weather"},
            {"from": "f", "from_socket": "flight", "to": "wb", "to_socket": "flight"},
            {"from": "fu", "from_socket": "fuel", "to": "wb", "to_socket": "fuel"},
            # 直连数据插槽（而非 warnings 口）
            {"from": "wb", "from_socket": "weights", "to": "rl", "to_socket": "weights"},
            {"from": "fu", "from_socket": "fuel", "to": "rl", "to_socket": "fuel_plan"},
            {"from": "w", "from_socket": "weather", "to": "rl", "to_socket": "wx_full"},
            {"from": "r", "from_socket": "route", "to": "rl", "to_socket": "route"},
            {"from": "n", "from_socket": "notams", "to": "rl", "to_socket": "notams"},
            {"from": "f", "from_socket": "flight", "to": "rl", "to_socket": "flight"},
        ])
    rep = g.run(ExecutionContext())["results"]["rl"]["outputs"]["report"]
    assert rep["decision"] == "NO-GO"          # 超载经直连插槽也应被拦截
    assert any(w["severity"] == "high" for w in rep["warnings"])


def test_single_bad_direction_not_global_nogo():
    """#1：单方向尾风/侧风超限只标记该方向，不应全局 NO-GO。"""
    from fdnodes.nodes.runway import exec_runway
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "T9", "dep": ap.airport("ZBAA"), "dest": ap.airport("ZSSS"),
              "aircraft": ap.aircraft("B737-800"), "pax": 150, "cargo_kg": 0,
              "alternate": ""}
    # 强风使一个方向尾风超限，但另一方向可用
    weather = {"weather": {
        "ZBAA": {"source": "simulated", "parsed": parse_metar("ZBAA 250300Z 36040G50KT 9999 FEW040 00/M10 Q1020 NOSIG")},
        "ZSSS": {"source": "simulated", "parsed": parse_metar("ZSSS 250300Z 36040G50KT 9999 FEW040 00/M10 Q1020 NOSIG")}}}
    out = exec_runway(ctx, {"flight": flight, "weather": weather}, {})
    an = out["analysis"]
    # 仍应推荐一个可用方向（不全局 high）
    assert an["recommended_takeoff"] or an["recommended_landing"]
    assert not any(w["severity"] == "high" and "方向" in w["text"] for w in out["warnings"])


def test_estimated_route_not_GO_and_consistent():
    """I-1：估算航路不得输出 GO，且 warnings 与 decision 一致。"""
    from fdnodes.nodes.release import exec_release
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "TA", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 150, "cargo_kg": 0, "alternate": ""}
    est_route = {"route": {"estimated": True, "distance_nm": 600,
                           "segments": ["(估算)"], "alternates_dest": [],
                           "cruise_fl": 330, "cruise_alt_m": 10100}}
    out = exec_release(ctx, {
        "flight": flight, "route": est_route,
        "fuel_plan": {"fuel": {"total_kg": 5000, "warnings": []}},
        "weights": {"weights": {"tow_kg": 60000, "warnings": []}},
        "analysis": {"analysis": {"warnings": []}},
        "wx_full": {"weather": {}, "sources": {"ZBAA": "live"},
                    "warnings": []},
        "notams": [],
    }, {})
    rep = out["report"]
    assert rep["decision"] != "GO"
    assert any("估算" in w["text"] for w in rep["warnings"])


def test_duplicate_warnings_deduped():
    """I-3：fuel 告警线与 fuel_plan 内嵌同一份 warnings 同接时去重。"""
    from fdnodes.nodes.release import exec_release
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "TB", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 150, "cargo_kg": 0, "alternate": ""}
    w = [{"text": "测试告警", "severity": "high"}]
    out = exec_release(ctx, {
        "flight": flight, "route": {"route": {"distance_nm": 600,
                           "alternates_dest": []}},
        "fuel": w,
        "fuel_plan": {"fuel": {"total_kg": 5000, "warnings": w}},
        "weights": {"weights": {"tow_kg": 60000, "warnings": []}},
        "analysis": {"analysis": {"warnings": []}},
        "wx_full": {"weather": {}, "sources": {}, "warnings": []},
        "notams": [],
    }, {})
    texts = [x["text"] for x in out["report"]["warnings"] if x["text"] == "测试告警"]
    assert len(texts) == 1


def test_release_checklist_maps_fuel_plan_source():
    """R1：fuel_plan 带 high 时 checklist 燃油裕度应 FAIL（源键归一）。"""
    from fdnodes.nodes.release import exec_release
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "TC", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 150, "cargo_kg": 0, "alternate": ""}
    out = exec_release(ctx, {
        "flight": flight, "route": {"route": {"distance_nm": 600,
                           "alternates_dest": []}},
        "fuel_plan": {"fuel": {"total_kg": 5000,
                     "warnings": [{"text": "超油", "severity": "high"}]}},
        "weights": {"weights": {"tow_kg": 60000, "warnings": []}},
        "analysis": {"analysis": {"warnings": []}},
        "wx_full": {"weather": {}, "sources": {}, "warnings": []},
        "notams": [],
    }, {})
    rep = out["report"]
    assert rep["decision"] == "NO-GO"
    fuel_item = [c for c in rep["checklist"] if c["item"] == "燃油裕度"][0]
    assert fuel_item["status"] == "FAIL"


def test_divert_rejects_below_minima_alternate(monkeypatch):
    """R2：备降场天气低于最低标准时不可行，不推荐。"""
    from fdnodes.nodes.divert import exec_divert
    import fdnodes.nodes.divert as dmod
    # ZSPD 大雾 400m → 低于备降最低标准
    monkeypatch.setattr(dmod, "fetch_metar",
                        lambda icao: {"raw": "", "source": "simulated",
                                      "obs_time": "x",
                                      "parsed": parse_metar(
                                          "ZSPD 250300Z 30005KT 0400 FG BKN002 10/09 Q1005 NOSIG")})
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "TD", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 100, "cargo_kg": 0, "alternate": ""}
    route = {"route": {"distance_nm": 616, "alternates_dest": ["ZSPD"]}}
    watch = {"watch": {"callsign": "TD", "position": {"lat": 36, "lon": 119},
                       "fuel_remaining_kg": 9000, "final_reserve_kg": 1600,
                       "contingency_kg": 400, "dist_to_dest_nm": 600,
                       "dest_weather_bad": True}}
    out = exec_divert(ctx, {"watch": watch, "flight": flight, "route": route}, {})
    rep = out["divert"]
    zspd = [a for a in rep["alternates"] if a["icao"] == "ZSPD"][0]
    assert zspd["feasible"] is False


def test_missing_visibility_flags_incomplete():
    """R12-1：能见度缺失不再当作无风险，标记数据不完整。"""
    from fdnodes.services.minima import check_approach
    w = check_approach({"visibility_m": None, "wx": []}, "ZSSS", "CAT I")
    assert any("数据不完整" in x["text"] for x in w)


def test_p6sm_and_compound_wx_parsed():
    """R12-5：P6SM 与组合码 SHRASN/VCSH 可解析。"""
    from fdnodes.services.weather import parse_metar, translate_wx
    p = parse_metar("ZBAA 250300Z 30005KT P6SM FEW040 10/00 Q1020 NOSIG")
    assert p["visibility_m"] is not None
    assert translate_wx("SHRASN") and translate_wx("VCSH")


def test_release_high_notam_nogo():
    """R12-4：high 级 NOTAM 直接 NO-GO（不依赖 notam_warnings 连线）。"""
    from fdnodes.nodes.release import exec_release
    ctx = ExecutionContext()
    ap = ctx.data
    flight = {"callsign": "TE", "dep": ap.airport("ZBAA"),
              "dest": ap.airport("ZSSS"), "aircraft": ap.aircraft("B737-800"),
              "pax": 150, "cargo_kg": 0, "alternate": ""}
    out = exec_release(ctx, {
        "flight": flight, "route": {"route": {"distance_nm": 600,
                           "alternates_dest": []}},
        "fuel_plan": {"fuel": {"total_kg": 5000, "warnings": []}},
        "weights": {"weights": {"tow_kg": 60000, "warnings": []}},
        "analysis": {"analysis": {"warnings": []}},
        "wx_full": {"weather": {}, "sources": {}, "warnings": []},
        "notams": [{"id": "X1", "severity": "high", "impact": "ILS 关闭"}],
    }, {})
    assert out["report"]["decision"] == "NO-GO"


def test_side_effect_nodes_not_cached(monkeypatch):
    """R16：气象/放行节点 cacheable=False，重复执行不命中缓存。"""
    import fdnodes.nodes.weather_info as wmod
    from fdnodes.engine.graph import ExecutionContext, WorkflowGraph
    calls = {"n": 0}

    def fake_fetch(icaos):
        calls["n"] += 1
        return {i: {"raw": "", "source": "simulated", "obs_time": "x",
                    "parsed": parse_metar(f"{i} 250300Z 00000KT 9999 FEW040 10/00 Q1020 NOSIG")}
                for i in icaos}

    monkeypatch.setattr(wmod, "fetch_many", fake_fetch)
    monkeypatch.setattr(wmod, "fetch_taf", lambda icao: None)
    g = WorkflowGraph(
        nodes=[{"id": "f", "type": "flight_input", "params": {
            "callsign": "T", "dep": "ZBAA", "dest": "ZSSS",
            "aircraft": "B737-800", "pax": 100, "cargo_kg": 0, "alternate": ""}},
            {"id": "w", "type": "weather_node", "params": {}}],
        edges=[{"from": "f", "from_socket": "flight", "to": "w",
                "to_socket": "flight"}])
    ctx = ExecutionContext()
    g.run(ctx)
    g.run(ctx)
    assert calls["n"] == 2   # 两次执行都真实抓取，未命中缓存