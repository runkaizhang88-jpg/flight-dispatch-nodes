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
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from fdnodes import config
from fdnodes import nodes  # noqa: F401  导入即注册全部节点
from fdnodes.engine.graph import ExecutionContext, WorkflowGraph
from fdnodes.engine.registry import registry_summary

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("fd.nodes")

config.WORKFLOW_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="FlightDispatch Nodes", version="1.0.0",
              description="Node-graph flight dispatch workflow engine")

_ctx = ExecutionContext()


# ---------------- 请求模型 ----------------
class NodeIn(BaseModel):
    id: str
    type: str
    x: float = 0
    y: float = 0
    params: dict = Field(default_factory=dict)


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


# ---------------- 工作流模板 ----------------
_SAFE = re.compile(r"^[\w一-鿿\-]{1,60}$")


def _wf_path(name: str) -> Path:
    if not _SAFE.match(name):
        raise HTTPException(400, "模板名只允许中英文、数字、下划线、连字符")
    return config.WORKFLOW_DIR / f"{name}.json"


@app.get("/api/workflows")
def list_workflows():
    return sorted(p.stem for p in config.WORKFLOW_DIR.glob("*.json"))


@app.post("/api/workflows")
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


@app.delete("/api/workflows/{name}")
def delete_workflow(name: str):
    p = _wf_path(name)
    if p.exists():
        p.unlink()
        logger.info("deleted workflow %s", name)
    return {"ok": True}


# ---------------- 前端静态文件 ----------------
@app.get("/")
def index():
    return FileResponse(config.FRONTEND_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(config.FRONTEND_DIR)), name="static")