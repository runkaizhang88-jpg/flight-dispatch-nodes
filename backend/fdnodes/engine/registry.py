# -*- coding: utf-8 -*-
"""节点注册表 —— 参考 ComfyUI 的 NODE_CLASS_MAPPINGS 机制。

每种签派环节封装为一个节点类型（NodeDef）：声明它的输入/输出接口、
可调参数（widget）和执行函数。前端画布根据注册表自动生成节点外观与
参数面板，实现"加一个节点文件 = 系统多一种能力"的可插拔架构。
"""
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class Socket:
    """节点的一个输入或输出接口。"""
    id: str
    name: str
    type: str = "any"          # 类型标签，用于前端提示与连线校验
    desc: str = ""


@dataclass
class Widget:
    """节点的可调参数（对应 ComfyUI 节点上的控件）。"""
    id: str
    name: str
    type: str = "str"          # str / number / select / textarea
    default: Any = None
    options: list = field(default_factory=list)
    desc: str = ""


@dataclass
class NodeDef:
    """节点类型的完整定义。"""
    type: str                  # 唯一标识，图中节点引用它
    title: str                 # 画布上显示的标题
    category: str              # 分类（用于前端调色板分组与配色）
    inputs: list               # list[Socket]
    outputs: list              # list[Socket]
    widgets: list              # list[Widget]
    execute: Optional[Callable] = None   # fn(ctx, inputs, params) -> dict
    description: str = ""
    # 审查修复：有外部副作用/时间依赖的节点（气象抓取、NOTAM、放行单）不参与
    # 节点结果缓存，避免旧气象/旧放行单被重复使用。
    cacheable: bool = True


_REGISTRY: dict[str, NodeDef] = {}


def register(defn: NodeDef) -> NodeDef:
    """注册一个节点类型。重复注册同名类型会覆盖并告警（防静默覆盖）。"""
    if defn.type in _REGISTRY:
        import logging
        logging.getLogger("fdnodes.registry").warning(
            "节点类型重复注册被覆盖: %s", defn.type)
    _REGISTRY[defn.type] = defn
    return defn


def get_node_def(node_type: str) -> Optional[NodeDef]:
    return _REGISTRY.get(node_type)


def all_node_defs() -> list:
    return list(_REGISTRY.values())


def registry_summary() -> list:
    """给前端的节点类型元数据（不含执行函数）。"""
    out = []
    for d in _REGISTRY.values():
        out.append({
            "type": d.type,
            "title": d.title,
            "category": d.category,
            "description": d.description,
            "inputs": [{"id": s.id, "name": s.name, "type": s.type, "desc": s.desc} for s in d.inputs],
            "outputs": [{"id": s.id, "name": s.name, "type": s.type} for s in d.outputs],
            "widgets": [{"id": w.id, "name": w.name, "type": w.type,
                         "default": w.default, "options": w.options, "desc": w.desc} for w in d.widgets],
        })
    return out