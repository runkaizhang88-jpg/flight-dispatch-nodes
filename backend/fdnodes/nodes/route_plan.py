# -*- coding: utf-8 -*-
"""节点：航路规划（半球规则高度层 + 表外城市对大圆估算）。"""
from ..engine.registry import NodeDef, Socket, Widget, register
from .common import cruise_level_for, haversine_nm, initial_bearing


def exec_route_plan(ctx, inputs, params):
    flight = inputs.get("flight")
    if not flight:
        raise ValueError("需要连接『飞行任务输入』节点")
    dep, dest = flight["dep"]["icao"], flight["dest"]["icao"]
    route = ctx.data.route(dep, dest)
    if route is None:
        dist = haversine_nm(flight["dep"], flight["dest"]) \
            * float(params.get("detour_factor", 1.06))
        route = {
            "dep": dep, "arr": dest,
            "distance_nm": round(dist),
            "segments": ["(估算航路)"],
            "alternates_dest": [],
            "estimated": True,
        }
    # 审查修复：存量 routes.json 已有高度层则尊重之，不覆盖；仅缺失时按半球规则计算
    bearing = initial_bearing(flight["dep"], flight["dest"])
    route = dict(route)
    if route.get("cruise_alt_m") is None or route.get("cruise_fl") is None:
        fl, alt_m = cruise_level_for(bearing, route["distance_nm"])
        route["cruise_fl"] = fl
        route["cruise_alt_m"] = alt_m
    else:
        fl, alt_m = route["cruise_fl"], route["cruise_alt_m"]
    route["bearing"] = round(bearing, 1)
    tag = "（估算航路）" if route.get("estimated") else ""
    dirn = "东行" if bearing % 360 < 180 else "西行"
    return {"route": route,
            "logs": [f"航路 {dep}→{dest}: {route['distance_nm']} NM, "
                     f"{dirn} FL{fl}({alt_m}m), 航路点 "
                     f"{'-'.join(route['segments'])} {tag}"]}


register(NodeDef(
    type="route_plan", title="航路规划", category="计划",
    description="查询航路/距离；高度层按半球规则(东行奇数/西行偶数)+公制高度计算；表外城市对大圆估算",
    inputs=[Socket("flight", "航班信息", "flight")],
    outputs=[Socket("route", "航路信息", "route")],
    widgets=[Widget("detour_factor", "绕航系数(估算用)", "number", 1.06)],
    execute=exec_route_plan,
))