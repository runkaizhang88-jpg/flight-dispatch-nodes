# -*- coding: utf-8 -*-
"""图执行引擎 —— 参考 ComfyUI 的工作流执行模型。

一张图（WorkflowGraph）= 节点列表 + 连线列表（有向无环图）。
执行流程：
  1. 校验连线合法性与环路检测（拓扑排序）；
  2. 按拓扑序逐节点执行，上游输出注入下游 inputs；
  3. 每个节点记录状态 / 日志 / 耗时 / 输出，任何节点失败
     则其下游标记为 skipped（与 ComfyUI 行为一致）。
"""
import hashlib
import json
from collections import deque
from dataclasses import dataclass, field

from .registry import get_node_def


_CACHE_MAX = 256   # 节点结果缓存上限（FIFO 淘汰）


def _hash_obj(obj) -> str:
    """稳定哈希（用于节点结果缓存键）。"""
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, default=str, ensure_ascii=False)
        .encode("utf-8")).hexdigest()


@dataclass
class NodeResult:
    node_id: str
    status: str = "pending"     # pending / ok / error / skipped
    outputs: dict = field(default_factory=dict)
    logs: list = field(default_factory=list)
    duration_ms: float = 0.0
    error: str = ""


class ExecutionContext:
    """执行上下文：数据源（DataProvider 协议）、节点结果缓存等跨节点资源。

    Step 1：data 改为 DataProvider（默认 JsonProvider），节点不依赖具体存储；
    Step 3：cache 用于节点结果缓存（类型+参数+上游哈希），改一个参数只重算下游。
    """

    def __init__(self, provider=None, cache=None):
        self._provider = provider
        self.cache = cache if cache is not None else {}

    @property
    def data(self):
        if self._provider is None:
            from ..providers import JsonProvider
            self._provider = JsonProvider()
        return self._provider

    def log(self, collector: list, msg: str):
        collector.append(msg)


class WorkflowGraph:
    def __init__(self, nodes: list, edges: list):
        """
        nodes: [{"id": "n1", "type": "flight_input", "params": {...}}, ...]
        edges: [{"from": "n1", "from_socket": "out", "to": "n2", "to_socket": "in"}, ...]
        """
        self.nodes_list = list(nodes)
        self.nodes = {n["id"]: n for n in nodes}
        self.edges = edges or []

    # ---------- 校验 ----------
    def validate(self) -> list:
        errors = []
        # 重复节点 id 检测（dict 会静默覆盖，必须显式报错）
        ids = [n["id"] for n in self.nodes_list]
        for nid in set(ids):
            if ids.count(nid) > 1:
                errors.append(f"重复的节点 id: {nid}")
        for nid, node in self.nodes.items():
            if not get_node_def(node["type"]):
                errors.append(f"节点 {nid}: 未知节点类型 '{node['type']}'")
        for e in self.edges:
            for key in ("from", "to"):
                if e[key] not in self.nodes:
                    errors.append(f"连线引用了不存在的节点: {e}")
                    break
            else:
                for node_key, socket_key in (("from", "from_socket"), ("to", "to_socket")):
                    ndef = get_node_def(self.nodes[e[node_key]]["type"])
                    if ndef is None:      # 未知类型已在前面报错，跳过插槽检查
                        continue
                    sockets = ndef.outputs if node_key == "from" else ndef.inputs
                    if sockets and not any(s.id == e[socket_key] for s in sockets):
                        errors.append(
                            f"连线插槽不存在: {e[node_key]}.{e[socket_key]}")
                # 插槽类型校验：双方均非 any 且类型不同 → 报错
                fdef = get_node_def(self.nodes[e["from"]]["type"])
                tdef = get_node_def(self.nodes[e["to"]]["type"])
                if fdef and tdef:
                    fs = next((s for s in fdef.outputs
                               if s.id == e["from_socket"]), None)
                    ts = next((s for s in tdef.inputs
                               if s.id == e["to_socket"]), None)
                    if fs and ts and fs.type != "any" and ts.type != "any" \
                            and fs.type != ts.type:
                        errors.append(
                            f"类型不匹配: {e['from']}.{fs.name}({fs.type}) → "
                            f"{e['to']}.{ts.name}({ts.type})")
        # 一个输入插槽只允许一条连线（简化策略，与 ComfyUI 多数节点一致）
        seen = set()
        for e in self.edges:
            key = (e["to"], e["to_socket"])
            if key in seen:
                errors.append(f"输入插槽重复连线: {key[0]}.{key[1]}")
            seen.add(key)
        return errors

    def topo_order(self) -> list:
        """Kahn 拓扑排序；若存在环则抛出 ValueError。"""
        indeg = {nid: 0 for nid in self.nodes}
        adj = {nid: [] for nid in self.nodes}
        for e in self.edges:
            if e["from"] in adj and e["to"] in indeg:
                adj[e["from"]].append(e["to"])
                indeg[e["to"]] += 1
        queue = deque([n for n, d in indeg.items() if d == 0])
        order = []
        while queue:
            nid = queue.popleft()
            order.append(nid)
            for nxt in adj[nid]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    queue.append(nxt)
        if len(order) != len(self.nodes):
            cyclic = set(self.nodes) - set(order)
            raise ValueError(f"检测到环路，涉及节点: {sorted(cyclic)}")
        return order

    # ---------- 执行 ----------
    def run(self, ctx: ExecutionContext, on_node=None) -> dict:
        """on_node(nid, payload)：逐节点完成回调，供 SSE 流式回传（审查修复：
        此前 /api/run 同步阻塞、"实时回传"不成立）。"""
        errors = self.validate()
        if errors:
            return {"ok": False, "errors": errors, "results": {}}
        try:
            order = self.topo_order()
        except ValueError as exc:
            return {"ok": False, "errors": [str(exc)], "results": {}}

        import time
        results: dict[str, NodeResult] = {}
        # 收集每个节点的入边
        incoming: dict[str, list] = {nid: [] for nid in self.nodes}
        for e in self.edges:
            incoming[e["to"]].append(e)

        skipped = set()

        def emit(nid, res):
            if on_node:
                on_node(nid, {"id": nid, "status": res.status,
                              "duration_ms": res.duration_ms,
                              "error": res.error, "logs": res.logs})

        for nid in order:
            node = self.nodes[nid]
            res = NodeResult(node_id=nid)
            results[nid] = res

            if nid in skipped:
                res.status = "skipped"
                res.error = "上游节点失败，本节点跳过"
                emit(nid, res)
                continue

            ndef = get_node_def(node["type"])
            # 组装输入
            inputs = {}
            up_hashes = []
            for e in incoming[nid]:
                up = results.get(e["from"])
                if up is None or up.status != "ok":
                    res.status = "skipped"   # 上游失败 → 下游跳过（而非 error）
                    res.error = f"上游节点 {e['from']} 无有效输出，本节点跳过"
                    skipped.add(nid)
                    emit(nid, res)   # 审查修复：skipped 也实时推送
                    break
                inputs[e["to_socket"]] = up.outputs.get(e["from_socket"])
                up_hashes.append(_hash_obj(up.outputs.get(e["from_socket"])))
            else:
                params = dict(node.get("params") or {})
                for w in ndef.widgets:
                    params.setdefault(w.id, w.default)
                # Step 3：节点结果缓存键 = (数据版本, 类型, 参数, 上游哈希)。
                # 审查修复：有副作用/时间依赖的节点（cacheable=False）不参与缓存，
                # 避免旧气象/旧放行单被重复使用。
                from .. import config as _cfg
                cacheable = getattr(ndef, "cacheable", True)
                ckey = _hash_obj({"d": _cfg.DATA_VERSION, "t": node["type"],
                                  "p": params, "u": sorted(up_hashes)}) \
                    if cacheable else None
                t0 = time.perf_counter()
                if ckey is not None and ckey in ctx.cache:
                    res.outputs = ctx.cache[ckey]
                    res.logs = [f"[{ndef.title}] 缓存命中（输入未变，跳过重算）"]
                    res.status = "ok"
                    res.duration_ms = round((time.perf_counter() - t0) * 1000, 2)
                    emit(nid, res)
                    continue
                try:
                    if ndef.execute is None:
                        raise RuntimeError("节点未实现执行函数")
                    res.outputs = ndef.execute(ctx, inputs, params) or {}
                    res.logs = list(res.outputs.pop("logs", None) or [])
                    res.logs.append(f"[{ndef.title}] 执行完成")
                    res.status = "ok"
                    if ckey is not None:
                        # 审查修复：缓存设上限+FIFO 淘汰，防内存无限增长
                        ctx.cache[ckey] = res.outputs
                        while len(ctx.cache) > _CACHE_MAX:
                            ctx.cache.pop(next(iter(ctx.cache)))
                except Exception as exc:  # noqa: BLE001
                    res.status = "error"
                    res.error = f"{type(exc).__name__}: {exc}"
                    skipped.add(nid)
                res.duration_ms = round((time.perf_counter() - t0) * 1000, 2)
                emit(nid, res)

        # 只要存在 error 即整体失败；skipped 仅作为失败的下游传播标记
        ok = all(r.status == "ok" for r in results.values())
        return {
            "ok": ok,
            "errors": [],
            "results": {
                nid: {
                    "status": r.status, "outputs": r.outputs,
                    "logs": r.logs, "duration_ms": r.duration_ms, "error": r.error,
                } for nid, r in results.items()
            },
        }