# -*- coding: utf-8 -*-
"""节点包：自动发现注册。

审查修复：此前需手动修改本文件导入每个节点，"加一个节点文件=加一种能力"不成立。
现用 pkgutil 自动导入本目录下所有节点模块（common 为共享助手，跳过），
新增签派能力只需新建一个节点文件，无需改动任何其他代码。
"""
import importlib
import pkgutil

for _m in pkgutil.iter_modules(__path__):
    if _m.name in ("common",):
        continue
    importlib.import_module(f"{__name__}.{_m.name}")