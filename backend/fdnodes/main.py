# -*- coding: utf-8 -*-
"""FlightDispatch Nodes 后端入口。

API 一览：
  GET  /api/node_types        节点类型元数据（前端画布据此生成节点）
  POST /api/run               执行一张工作流图（严格 pydantic 校验）
  GET  /api/workflows         已保存的工作流模板列表
  POST /api/workflows         保存工作流模板
  GET  /api/workflows/{name}  读取模板
  DELETE /api/workflows/{name} 删除模板
  GET  /api/airports|aircraft|routes  基础数据查询
"""
import json
import logging
import queue
import re
import threading
import time
from pathlib import Path

import anyio
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from fdnodes import config
from fdnodes import nodes  # noqa: F401  导入即注册全部节点
from fdnodes.engine.graph import ExecutionContext, WorkflowGraph
from fdnodes.engine.registry import registry_summary

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("fd.nodes")

config.WORKFLOW_DIR.mkdir(parents=True, exist_ok=True)

import os
STREAM_TIMEOUT = float(os.getenv("FD_STREAM_TIMEOUT", "60"))

app = FastAPI(title="FlightDispatch Nodes", version="1.9.0",
              description="Node-graph flight dispatch workflow engine")

_ctx = ExecutionContext()


def _require_token(x_api_token: str = Header(default="")):
    """变更类接口鉴权：设置 FD_API_TOKEN 后，保存/删除模板须带 X-API-Token。"""
    if config.API_TOKEN and x_api_token != config.API_TOKEN:
        raise HTTPException(401, "缺少或错误的 X-API-Token，拒绝变更操作")


# ---------------- 请求模型 ----------------
_NODE_ID_SAFE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class NodeIn(BaseModel):
    id: str
    type: str
    x: float = 0
    y: float = 0
    params: dict = Field(default_factory=dict)

    # 审查修复：节点 ID 白名单校验，阻断存储型 XSS（恶意 ID 注入前端 innerHTML）
    @field_validator("id")
    @classmethod
    def _safe_id(cls, v: str) -> str:
        if not _NODE_ID_SAFE.match(v or ""):
            raise ValueError("节点 ID 只允许字母/数字/下划线/连字符(≤32)")
        return v


class EdgeIn(BaseModel):
    from_: str = Field(alias="from")
    from_socket: str
    to: str
    to_socket: str


class GraphIn(BaseModel):
    name: str | None = None
    nodes: list[NodeIn] = Field(default_factory=list)
    edges: list[EdgeIn] = Field(default_factory=list)


class RunRequest(BaseModel):
    graph: GraphIn


# ---------------- 元数据 ----------------
@app.get("/api/node_types")
def node_types():
    return registry_summary()


@app.get("/api/airports")
def airports():
    return _ctx.data.airports()


@app.get("/api/aircraft")
def aircraft():
    return _ctx.data.aircraft_types()


@app.get("/api/routes")
def routes():
    return _ctx.data.routes()


# ---------------- 执行 ----------------
@app.post("/api/run")
def run_graph(req: RunRequest):
    g = req.graph
    wf = WorkflowGraph(
        [n.model_dump() for n in g.nodes],
        [e.model_dump(by_alias=True) for e in g.edges])
    result = wf.run(_ctx)
    logger.info("run nodes=%d edges=%d ok=%s",
                len(g.nodes), len(g.edges), result["ok"])
    return result


@app.post("/api/run_stream")
async def run_stream(req: RunRequest, request: Request):
    """SSE 流式回传：每个节点完成即推送一条事件，最后推送 final 完整结果。

    审查修复：此前"逐节点状态/耗时实时回传"不成立（同步阻塞一次返回）。
    执行放在后台线程，主线程用队列把 on_node 事件转成 SSE；
    客户端断开/超时即设置 cancel，后台线程停止，不再空跑。
    """
    g = req.graph
    wf = WorkflowGraph(
        [n.model_dump() for n in g.nodes],
        [e.model_dump(by_alias=True) for e in g.edges])
    q: queue.Queue = queue.Queue()
    cancel = threading.Event()   # 审查修复：可取消 + 超时，避免无限 daemon 线程

    def on_node(nid, payload):
        if cancel.is_set():
            raise RuntimeError("stream cancelled")
        q.put(payload)

    def worker():
        try:
            res = wf.run(_ctx, on_node=on_node)
            q.put({"final": res})
        except Exception as exc:  # noqa: BLE001
            q.put({"final": {"ok": False, "errors": [str(exc)], "results": {}}})

    threading.Thread(target=worker, daemon=True).start()

    async def gen():
        deadline = time.monotonic() + STREAM_TIMEOUT
        while True:
            # 审查修复：客户端断开即取消，后台线程停止
            if await request.is_disconnected():
                cancel.set()
                break
            remain = deadline - time.monotonic()
            try:
                item = await anyio.to_thread.run_sync(
                    lambda: q.get(timeout=max(0.1, remain)))
            except queue.Empty:
                cancel.set()
                yield (f"data: {json.dumps({'final': {'ok': False, 'errors': ['stream timeout'], 'results': {}}})}\n\n")
                break
            # default=str：TAF/flight 输出含 datetime，SSE 需可序列化
            yield f"data: {json.dumps(item, ensure_ascii=False, default=str)}\n\n"
            if "final" in item:
                break

    logger.info("run_stream nodes=%d edges=%d", len(g.nodes), len(g.edges))
    return StreamingResponse(gen(), media_type="text/event-stream")


# ---------------- 工作流模板 ----------------
_SAFE = re.compile(r"^[\w一-鿿\-]{1,60}$")


def _wf_path(name: str) -> Path:
    if not _SAFE.match(name):
        raise HTTPException(400, "模板名只允许中英文、数字、下划线、连字符")
    return config.WORKFLOW_DIR / f"{name}.json"


@app.get("/api/workflows")
def list_workflows():
    return sorted(p.stem for p in config.WORKFLOW_DIR.glob("*.json"))


@app.post("/api/workflows", dependencies=[Depends(_require_token)])
def save_workflow(req: RunRequest):
    g = req.graph
    if not g.name:
        raise HTTPException(400, "缺少模板名 graph.name")
    path = _wf_path(g.name)
    payload = {
        "name": g.name,
        "nodes": [n.model_dump() for n in g.nodes],
        "edges": [e.model_dump(by_alias=True) for e in g.edges],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    logger.info("saved workflow %s", g.name)
    return {"ok": True, "name": g.name}


@app.get("/api/workflows/{name}")
def get_workflow(name: str):
    p = _wf_path(name)
    if not p.exists():
        raise HTTPException(404, "模板不存在")
    return json.loads(p.read_text(encoding="utf-8"))


@app.delete("/api/workflows/{name}", dependencies=[Depends(_require_token)])
def delete_workflow(name: str):
    p = _wf_path(name)
    if p.exists():
        p.unlink()
        logger.info("deleted workflow %s", name)
    return {"ok": True}


# ---------------- 前端静态文件 ----------------
# 审查修复：pip 安装时 frontend 不在包内，避免 StaticFiles 启动即崩；
# 前端需从仓库目录运行，或设置 FD_FRONTEND 指向仓库 frontend。
@app.get("/")
def index():
    idx = config.FRONTEND_DIR / "index.html"
    if not idx.exists():
        return {"service": "FlightDispatch Nodes API",
                "frontend": "未找到 frontend 目录（pip 安装请从仓库运行或设 FD_FRONTEND）",
                "docs": "/docs"}
    return FileResponse(idx)


if config.FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(config.FRONTEND_DIR)),
              name="static")