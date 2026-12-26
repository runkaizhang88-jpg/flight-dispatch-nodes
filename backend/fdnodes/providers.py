# -*- coding: utf-8 -*-
"""DataProvider 协议（Step 1）：JSON 只是一个实现，"换源不改节点"。

节点层通过 ctx.data 访问数据；ctx.data 现在是 DataProvider。
JsonProvider 包装现有 DataStore + 气象服务；NavdataProvider 为 AIP/NAVDATA
适配器占位（读取外部文件/接口），便于日后替换数据源而不改节点。
"""
from typing import Optional, Protocol, runtime_checkable

from .services.weather import fetch_metar, fetch_taf


@runtime_checkable
class DataProvider(Protocol):
    """数据源协议：节点只依赖这些方法，不依赖具体存储。"""

    def airports(self) -> list: ...
    def airport(self, icao: str): ...
    def aircraft_types(self) -> list: ...
    def aircraft(self, type_code: str): ...
    def routes(self) -> list: ...
    def route(self, dep: str, arr: str): ...
    def notams(self) -> list: ...
    def weather(self, icao: str): ...
    def taf(self, icao: str): ...


class JsonProvider:
    """JSON 数据源实现（现有 DataStore + 公开气象接口）。"""

    def __init__(self, store=None):
        from .data.store import DataStore
        self._store = store or DataStore()

    def airports(self):
        return self._store.airports()

    def airport(self, icao):
        return self._store.airport(icao)

    def aircraft_types(self):
        return self._store.aircraft_types()

    def aircraft(self, type_code):
        return self._store.aircraft(type_code)

    def routes(self):
        return self._store.routes()

    def route(self, dep, arr):
        return self._store.route(dep, arr)

    def notams(self):
        return self._store.notams()

    def weather(self, icao):
        return fetch_metar(icao)

    def taf(self, icao) -> Optional[dict]:
        return fetch_taf(icao)


class NavdataProvider:
    """AIP/NAVDATA 适配器占位：从外部文件读取，字段对齐 models.py。

    真实接入时实现 airports/notams 等读取 NAVDATA/AIP 报文并产出 models；
    当前为占位，抛错提示未配置，避免静默用错数据。
    """

    def __init__(self, base_path: str = ""):
        self._base = base_path

    def _unavailable(self, name):
        raise NotImplementedError(
            f"NavdataProvider.{name} 未配置：请提供 NAVDATA/AIP 数据路径 "
            f"或改用 JsonProvider")

    def airports(self):
        return self._unavailable("airports")

    def airport(self, icao):
        return self._unavailable("airport")

    def aircraft_types(self):
        return self._unavailable("aircraft_types")

    def aircraft(self, type_code):
        return self._unavailable("aircraft")

    def routes(self):
        return self._unavailable("routes")

    def route(self, dep, arr):
        return self._unavailable("route")

    def notams(self):
        return self._unavailable("notams")

    def weather(self, icao):
        return self._unavailable("weather")

    def taf(self, icao):
        return self._unavailable("taf")


def get_provider(name: str = "json", **kw) -> DataProvider:
    if name == "navdata":
        return NavdataProvider(**kw)
    return JsonProvider(**kw)