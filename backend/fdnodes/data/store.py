# -*- coding: utf-8 -*-
"""静态数据仓库：加载机场 / 机型 / 航路 / NOTAM 模拟数据，提供查询接口。

真实系统中这些数据来自 NAVDATA / 公司航行通告系统 / OOOI 报文等，
本系统用本地 JSON 模拟同样的查询接口，便于日后替换真实数据源。
"""
import json
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).parent


@lru_cache(maxsize=1)
def _load(name: str) -> list:
    with open(DATA_DIR / f"{name}.json", encoding="utf-8") as f:
        return json.load(f)


class DataStore:
    # ---------- 机场 ----------
    @staticmethod
    def airports() -> list:
        return _load("airports")

    @staticmethod
    def airport(icao: str):
        icao = (icao or "").upper()
        for a in _load("airports"):
            if a["icao"] == icao or a["iata"] == icao:
                return a
        return None

    # ---------- 机型 ----------
    @staticmethod
    def aircraft_types() -> list:
        return _load("aircraft")

    @staticmethod
    def aircraft(type_code: str):
        for a in _load("aircraft"):
            if a["type"] == type_code:
                return a
        return None

    # ---------- 航路 ----------
    @staticmethod
    def routes() -> list:
        return _load("routes")

    @staticmethod
    def route(dep: str, arr: str):
        dep, arr = (dep or "").upper(), (arr or "").upper()
        for r in _load("routes"):
            if r["dep"] == dep and r["arr"] == arr:
                return r
        return None

    # ---------- NOTAM ----------
    @staticmethod
    def notams() -> list:
        return _load("notams")

    @staticmethod
    def notams_for(icaos: list) -> list:
        s = {(i or "").upper() for i in icaos}
        return [n for n in _load("notams") if s & set(n["affected"])]