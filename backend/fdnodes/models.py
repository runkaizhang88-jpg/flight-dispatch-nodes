# -*- coding: utf-8 -*-
"""数据契约（Step 1）：Airport/Runway/Aircraft/Route/NOTAM/WeatherSnapshot。

字段全部可选并带 missing_reason，节点不再假设"必须有 runways 才不崩"。
这些模型是数据层与节点层之间的稳定契约；JSON/NAVDATA 等数据源
实现 DataProvider 协议产出这些模型（见 providers.py）。
"""
from typing import Optional

from pydantic import BaseModel, Field


class Runway(BaseModel):
    name: str = ""
    length_m: Optional[int] = None
    surface: Optional[str] = None          # 沥青/混凝土/...
    ils: Optional[str] = None              # CAT I / CAT II
    displaced_threshold_m: Optional[int] = None
    displaced_heading: Optional[int] = None
    stopway_m: Optional[int] = None
    missing_reason: Optional[str] = None


class Airport(BaseModel):
    icao: str = ""
    iata: Optional[str] = None
    name: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    elevation_ft: Optional[int] = None
    mag_variance_deg: Optional[float] = None
    runways: list = Field(default_factory=list)
    missing_reason: Optional[str] = None


class Aircraft(BaseModel):
    type: str = ""
    name: Optional[str] = None
    engines: Optional[int] = None
    mtow_kg: Optional[int] = None
    mlw_kg: Optional[int] = None
    mzf_kg: Optional[int] = None
    oew_kg: Optional[int] = None
    max_fuel_kg: Optional[int] = None
    fuel_capacity_l: Optional[int] = None
    taxi_kg: Optional[int] = None
    holding_flow_kg_h: Optional[int] = None
    go_around_kg: Optional[int] = None
    xwind_limit_kt: Optional[float] = None
    pax: Optional[int] = None
    max_cargo_kg: Optional[int] = None
    cruise_speed_kt: Optional[float] = None
    fuel_flow_kg_h: Optional[float] = None
    takeoff_base_m: Optional[int] = None
    landing_base_m: Optional[int] = None
    alt_penalty_per_1000ft: Optional[float] = None
    temp_penalty_per_10c: Optional[float] = None
    missing_reason: Optional[str] = None


class Route(BaseModel):
    dep: str = ""
    arr: str = ""
    distance_nm: Optional[int] = None
    cruise_fl: Optional[int] = None
    cruise_alt_m: Optional[int] = None
    segments: list = Field(default_factory=list)
    alternates_dest: list = Field(default_factory=list)
    estimated: bool = False
    missing_reason: Optional[str] = None


class Notam(BaseModel):
    id: str = ""
    affected: list = Field(default_factory=list)
    type: Optional[str] = None
    severity: Optional[str] = None
    impact: Optional[str] = None
    valid_from: Optional[str] = None
    valid_to: Optional[str] = None
    text_cn: Optional[str] = None
    text_en: Optional[str] = None
    source: Optional[str] = None
    missing_reason: Optional[str] = None


class WeatherSnapshot(BaseModel):
    icao: str = ""
    raw: Optional[str] = None
    source: Optional[str] = None           # live / simulated / estimated
    obs_time: Optional[str] = None
    visibility_m: Optional[int] = None
    missing_reason: Optional[str] = None