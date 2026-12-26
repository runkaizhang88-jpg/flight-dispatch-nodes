/* 签派节点系统前端 —— 参考 ComfyUI 交互：节点库、拖拽连线、参数面板、执行反馈。
 * v1.9.0：SSE 流式逐节点回传、状态色分级、可视化/可操作化升级
 * （视图控制、节点库搜索+拖放、节点复制、连线提示与高亮、放行单可视化、HUD）。 */
"use strict";

// ---------------- 全局状态 ----------------
const state = {
  defs: {},            // type -> NodeDef 元数据
  nodes: [],           // {id, type, x, y, params}
  edges: [],           // {from, from_socket, to, to_socket}
  selected: null,      // 选中节点 id
  panX: 40, panY: 30, zoom: 1,
  results: null,       // 最近一次执行结果
  nextId: 1,
  paletteFilter: "",
};
const NODE_W = 230, HEADER_H = 32, ROW_H = 24, BODY_PAD = 6;

const $ = (s) => document.querySelector(s);
const canvas = $("#canvas"), wrap = $("#canvas-wrap");
const wiresSvg = $("#wires"), nodesLayer = $("#nodes-layer");
const hud = $("#hud"), edgeTip = $("#edge-tip");

const CAT_COLORS = { "计划": "#4f8ef7", "情报": "#9b6ef3", "计算": "#3fb967", "决策": "#e5534b", "监控": "#d29922" };
window.__fd = state; // 调试钩子：控制台可用 __fd 查看图状态

// ---------------- 初始化 ----------------
async function init() {
  const defs = await (await fetch("/api/node_types")).json();
  for (const d of defs) state.defs[d.type] = d;
  renderPalette();
  applyTransform();
  bindCanvasEvents();
  bindToolbar();
  buildComfyUI();   // ComfyUI 式右键菜单 + 节点搜索
  loadWorkflowList();
  loadSample(true); // 首次进入直接载入示例，方便演示
}

// ---------------- 节点库（搜索 + 点击/拖放添加） ----------------
function renderPalette() {
  const box = $("#palette-list");
  box.innerHTML = "";
  const q = state.paletteFilter.trim().toLowerCase();
  const byCat = {};
  for (const d of Object.values(state.defs)) {
    if (q && !(d.title.toLowerCase().includes(q) || (d.description || "").toLowerCase().includes(q))) continue;
    (byCat[d.category] ||= []).push(d);
  }
  for (const [cat, list] of Object.entries(byCat)) {
    const h = document.createElement("div");
    h.className = "palette-cat"; h.textContent = cat;
    box.appendChild(h);
    for (const d of list) {
      const el = document.createElement("div");
      el.className = "palette-item";
      el.innerHTML = `<div class="t"><span class="cat-dot" style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${CAT_COLORS[cat] || "#888"};margin-right:6px"></span>${esc(d.title)}</div><div class="d">${esc(d.description)}</div>`;
      el.onclick = () => addNode(d.type);
      el.addEventListener("pointerdown", (e) => startPaletteDrag(e, d));
      box.appendChild(el);
    }
  }
  if (!Object.keys(byCat).length) {
    box.innerHTML = `<div class="empty-hint">无匹配节点</div>`;
  }
}

// 从节点库拖拽到画布落点放置
function startPaletteDrag(e, def) {
  if (e.button !== undefined && e.button !== 0) return;
  const startX = e.clientX, startY = e.clientY;
  let ghost = null, moved = false;
  const move = (ev) => {
    if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 6) return;
    moved = true;
    if (!ghost) {
      ghost = document.createElement("div");
      ghost.className = "drag-ghost";
      ghost.textContent = def.title;
      document.body.appendChild(ghost);
    }
    ghost.style.left = ev.clientX + 12 + "px";
    ghost.style.top = ev.clientY + 12 + "px";
  };
  const up = (ev) => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
    if (ghost) ghost.remove();
    if (moved) {
      const r = wrap.getBoundingClientRect();
      if (ev.clientX >= r.left && ev.clientX <= r.right && ev.clientY >= r.top && ev.clientY <= r.bottom) {
        const p = screenToWorld(ev.clientX, ev.clientY);
        addNode(def.type, Math.round(p.x - NODE_W / 2), Math.round(p.y - 20));
      }
    }
    // 未移动时不处理：click 事件会走点击添加
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
}

function addNode(type, x, y, params) {
  const id = "n" + (state.nextId++);
  // 新增节点放在视口中心对应的世界坐标（避免平移后坐标重复计入 pan/zoom）
  const r = wrap.getBoundingClientRect();
  const c = screenToWorld(r.left + r.width / 2, r.top + r.height / 2);
  state.nodes.push({
    id, type,
    x: x ?? Math.round(c.x - NODE_W / 2 + (Math.random() * 60 - 30)),
    y: y ?? Math.round(c.y - 60 + (Math.random() * 60 - 30)),
    params: params || {},
  });
  renderAll();
  selectNode(id);
}

function duplicateNode(id) {
  const src = state.nodes.find((n) => n.id === id);
  if (!src) return;
  const nid = "n" + (state.nextId++);
  state.nodes.push({ ...src, id: nid, x: src.x + 36, y: src.y + 36, params: { ...src.params } });
  renderAll();
  selectNode(nid);
}

// ---------------- 渲染 ----------------
function applyTransform() {
  canvas.style.transform = `translate(${state.panX}px,${state.panY}px) scale(${state.zoom})`;
  updateHud();
}

function updateHud() {
  if (hud) hud.textContent = `节点 ${state.nodes.length} · 连线 ${state.edges.length} · 缩放 ${Math.round(state.zoom * 100)}%`;
}

function nodeGeometry(node) {
  const def = state.defs[node.type];
  const rows = Math.max(def.inputs.length, def.outputs.length, 1);
  const height = HEADER_H + BODY_PAD * 2 + rows * ROW_H + 6;
  return { rows, height };
}

function portPos(node, kind, socketId, isOutput) {
  const def = state.defs[node.type];
  const list = isOutput ? def.outputs : def.inputs;
  let idx = list.findIndex((s) => s.id === socketId);
  if (idx < 0) idx = 0;
  const y = node.y + HEADER_H + BODY_PAD + idx * ROW_H + 12;
  const x = isOutput ? node.x + NODE_W : node.x;
  return { x, y };
}

function renderAll() { renderNodes(); renderWires(); updateHud(); }

function renderNodes() {
  nodesLayer.innerHTML = "";
  for (const node of state.nodes) {
    const def = state.defs[node.type];
    const { rows, height } = nodeGeometry(node);
    const el = document.createElement("div");
    el.className = "node" + (state.selected === node.id ? " selected" : "");
    el.style.cssText = `left:${node.x}px;top:${node.y}px;height:${height}px;--cat:${CAT_COLORS[def.category] || "#888"}`;
    el.dataset.id = node.id;

    const res = state.results && state.results.results ? state.results.results[node.id] : null;
    if (res) el.classList.add("st-" + res.status);

    const color = CAT_COLORS[def.category] || "#888";
    let html = `<div class="node-header"><span class="ttl" title="${esc(def.title)}">${esc(def.title)}</span>` +
      `<span class="node-actions"><span class="dup" title="复制节点">⧉</span><span class="del" title="删除节点">✕</span></span></div>`;
    if (res) html += `<span class="node-badge ${res.status}">${{ ok: "完成", error: "错误", skipped: "跳过" }[res.status] || res.status}</span>`;
    html += `<div class="node-body">`;
    for (let i = 0; i < rows; i++) {
      const ins = def.inputs[i], outs = def.outputs[i];
      html += `<div class="socket-row in">`;
      if (ins) html += `<span class="port in" data-node="${esc(node.id)}" data-socket="${esc(ins.id)}" data-kind="in" title="${esc(ins.desc || ins.name)}"></span>${esc(ins.name)}`;
      html += `</div><div class="socket-row out" style="position:absolute;left:0;right:0;top:${BODY_PAD + i * ROW_H}px">`;
      if (outs) html += `${esc(outs.name)}<span class="port out" data-node="${esc(node.id)}" data-socket="${esc(outs.id)}" data-kind="out"></span>`;
      html += `</div>`;
    }
    html += `</div>`;
    el.innerHTML = html;

    // 事件：拖动 / 选中 / 删除 / 复制 / 连线（Pointer Events，兼容鼠标+触屏+触控笔）
    el.querySelector(".node-header").addEventListener("pointerdown", (e) => startNodeDrag(e, node));
    el.querySelector(".del").addEventListener("click", () => deleteNode(node.id));
    el.querySelector(".dup").addEventListener("click", () => duplicateNode(node.id));
    el.addEventListener("pointerdown", (e) => {
      if (!e.target.classList.contains("port")) { e.stopPropagation(); selectNode(node.id); }
    });
    el.querySelectorAll(".port.out").forEach((p) =>
      p.addEventListener("pointerdown", (e) => { e.stopPropagation(); startConnect(e, node.id, p.dataset.socket); }));
    nodesLayer.appendChild(el);
  }
}

function renderWires(tempWire) {
  wiresSvg.innerHTML = "";
  const draw = (x1, y1, x2, y2, cls, delEdge) => {
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    const dx = Math.max(40, Math.abs(x2 - x1) / 2);
    path.setAttribute("d", `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`);
    path.setAttribute("stroke", cls === "temp" ? "#8b93a3" : "#4f8ef7");
    path.setAttribute("stroke-width", "2");
    path.setAttribute("fill", "none");
    if (cls === "edge" && delEdge) { path.classList.add("edge"); }
    wiresSvg.appendChild(path);
    if (delEdge) {
      path.dataset.from = delEdge.from; path.dataset.to = delEdge.to;
      // 不可见的加粗命中带：让"点击删除连线"更容易点中
      const hit = document.createElementNS("http://www.w3.org/2000/svg", "path");
      hit.setAttribute("d", path.getAttribute("d"));
      hit.setAttribute("stroke", "rgba(0,0,0,0)");
      hit.setAttribute("stroke-width", "14");
      hit.setAttribute("fill", "none");
      hit.style.pointerEvents = "stroke";
      hit.style.cursor = "pointer";
      hit.addEventListener("click", () => {
        state.edges = state.edges.filter((e) => e !== delEdge);
        renderAll();
      });
      const label = `${state.defs[state.nodes.find(n => n.id === delEdge.from)?.type]?.title || delEdge.from}.${delEdge.from_socket} → ${state.defs[state.nodes.find(n => n.id === delEdge.to)?.type]?.title || delEdge.to}.${delEdge.to_socket}`;
      hit.addEventListener("mouseenter", (ev) => {
        path.setAttribute("stroke", "#e5534b");
        if (edgeTip) {
          edgeTip.textContent = label + "（点击删除）";
          edgeTip.style.display = "block";
          edgeTip.style.left = ev.clientX + 14 + "px";
          edgeTip.style.top = ev.clientY + 14 + "px";
        }
      });
      hit.addEventListener("mousemove", (ev) => {
        if (edgeTip) { edgeTip.style.left = ev.clientX + 14 + "px"; edgeTip.style.top = ev.clientY + 14 + "px"; }
      });
      hit.addEventListener("mouseleave", () => {
        path.setAttribute("stroke", "#4f8ef7");
        if (edgeTip) edgeTip.style.display = "none";
      });
      wiresSvg.appendChild(hit);
    }
  };
  for (const e of state.edges) {
    const a = state.nodes.find((n) => n.id === e.from), b = state.nodes.find((n) => n.id === e.to);
    if (!a || !b) continue;
    const p1 = portPos(a, "out", e.from_socket, true);
    const p2 = portPos(b, "in", e.to_socket, false);
    draw(p1.x, p1.y, p2.x, p2.y, "edge", e);
  }
  if (tempWire) draw(tempWire.x1, tempWire.y1, tempWire.x2, tempWire.y2, "temp");
}

// 节点悬停 → 高亮关联连线
function bindHoverHighlight() {
  nodesLayer.addEventListener("mouseover", (e) => {
    const el = e.target.closest(".node");
    if (!el) return;
    wiresSvg.querySelectorAll("path.edge").forEach((p) => {
      p.classList.toggle("hl", p.dataset.from === el.dataset.id || p.dataset.to === el.dataset.id);
    });
  });
  nodesLayer.addEventListener("mouseout", (e) => {
    if (e.target.closest(".node")) {
      wiresSvg.querySelectorAll("path.edge.hl").forEach((p) => p.classList.remove("hl"));
    }
  });
}

// ---------------- 交互：拖动 / 平移 / 缩放 ----------------
function screenToWorld(cx, cy) {
  const r = wrap.getBoundingClientRect();
  return { x: (cx - r.left - state.panX) / state.zoom, y: (cy - r.top - state.panY) / state.zoom };
}

function startNodeDrag(e, node) {
  e.preventDefault();
  selectNode(node.id);
  const start = screenToWorld(e.clientX, e.clientY);
  const ox = node.x - start.x, oy = node.y - start.y;
  const move = (ev) => {
    const p = screenToWorld(ev.clientX, ev.clientY);
    node.x = Math.round(p.x + ox); node.y = Math.round(p.y + oy);
    const el = nodesLayer.querySelector(`[data-id="${node.id}"]`);
    if (el) { el.style.left = node.x + "px"; el.style.top = node.y + "px"; }
    renderWires();
  };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); window.removeEventListener("pointercancel", up); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up); window.addEventListener("pointercancel", up);
}

let connectState = null;
function startConnect(e, nodeId, socketId) {
  e.preventDefault();
  const node = state.nodes.find((n) => n.id === nodeId);
  const p1 = portPos(node, "out", socketId, true);
  connectState = { from: nodeId, from_socket: socketId, x1: p1.x, y1: p1.y };
  const move = (ev) => {
    const p = screenToWorld(ev.clientX, ev.clientY);
    connectState.x2 = p.x; connectState.y2 = p.y;
    renderWires(connectState);
  };
  const up = (ev) => {
    window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); window.removeEventListener("pointercancel", up);
    // 判断是否落在输入端口上；落到已占用端口时替换旧连线（"改连线"直接拖新线即可）
    const t = document.elementFromPoint(ev.clientX, ev.clientY);
    if (t && t.classList.contains("port") && t.dataset.kind === "in") {
      const to = t.dataset.node, toS = t.dataset.socket;
      if (to !== nodeId) {
        state.edges = state.edges.filter((e) => !(e.to === to && e.to_socket === toS));
        state.edges.push({ from: nodeId, from_socket: socketId, to, to_socket: toS });
      }
    }
    connectState = null;
    renderAll();
  };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up); window.addEventListener("pointercancel", up);
}

function bindCanvasEvents() {
  wrap.addEventListener("pointerdown", (e) => {
    if (e.target !== wrap && e.target !== canvas && e.target !== nodesLayer && e.target !== wiresSvg) return;
    selectNode(null);
    const sx = e.clientX - state.panX, sy = e.clientY - state.panY;
    const move = (ev) => { state.panX = ev.clientX - sx; state.panY = ev.clientY - sy; applyTransform(); };
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  });
  wrap.addEventListener("wheel", (e) => {
    e.preventDefault();
    const before = screenToWorld(e.clientX, e.clientY);
    state.zoom = Math.min(2, Math.max(0.35, state.zoom * (e.deltaY < 0 ? 1.1 : 0.9)));
    applyTransform();
    const after = screenToWorld(e.clientX, e.clientY);
    state.panX += (after.x - before.x) * state.zoom;
    state.panY += (after.y - before.y) * state.zoom;
    applyTransform();
  }, { passive: false });
  window.addEventListener("keydown", (e) => {
    if (e.key === "Delete" && state.selected && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "SELECT") {
      deleteNode(state.selected);
    }
  });
  bindHoverHighlight();
}

// ---------------- 视图控制：缩放按钮 / 适应窗口 / 自动布局 ----------------
function zoomBy(f) {
  state.zoom = Math.min(2, Math.max(0.35, state.zoom * f));
  applyTransform();
}

function fitView() {
  if (!state.nodes.length) return;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const n of state.nodes) {
    const h = nodeGeometry(n).height;
    minX = Math.min(minX, n.x); minY = Math.min(minY, n.y);
    maxX = Math.max(maxX, n.x + NODE_W); maxY = Math.max(maxY, n.y + h);
  }
  const r = wrap.getBoundingClientRect();
  const bw = maxX - minX + 80, bh = maxY - minY + 80;
  state.zoom = Math.min(1.5, Math.max(0.35, Math.min(r.width / bw, r.height / bh)));
  state.panX = (r.width - (maxX - minX) * state.zoom) / 2 - minX * state.zoom;
  state.panY = (r.height - (maxY - minY) * state.zoom) / 2 - minY * state.zoom;
  applyTransform();
}

function autoLayout() {
  if (!state.nodes.length) return;
  // 拓扑分层（最长路径层），层内按当前 y 排序
  const depth = {}; const indeg = {};
  for (const n of state.nodes) { indeg[n.id] = 0; depth[n.id] = 0; }
  for (const e of state.edges) if (indeg[e.to] !== undefined) indeg[e.to]++;
  const queue = state.nodes.filter((n) => indeg[n.id] === 0).map((n) => n.id);
  const order = [];
  const adj = {};
  for (const n of state.nodes) adj[n.id] = [];
  for (const e of state.edges) if (adj[e.from]) adj[e.from].push(e.to);
  while (queue.length) {
    const id = queue.shift(); order.push(id);
    for (const nxt of adj[id]) {
      depth[nxt] = Math.max(depth[nxt], depth[id] + 1);
      if (--indeg[nxt] === 0) queue.push(nxt);
    }
  }
  for (const n of state.nodes) if (!order.includes(n.id)) order.push(n.id); // 环路兜底
  const byLayer = {};
  for (const id of order) {
    const d = depth[id] || 0;
    (byLayer[d] ||= []).push(id);
  }
  for (const d of Object.keys(byLayer)) {
    byLayer[d].sort((a, b) => {
      const na = state.nodes.find((n) => n.id === a), nb = state.nodes.find((n) => n.id === b);
      return (na?.y || 0) - (nb?.y || 0);
    });
  }
  for (const d of Object.keys(byLayer)) {
    byLayer[d].forEach((id, i) => {
      const n = state.nodes.find((x) => x.id === id);
      n.x = 40 + Number(d) * 300;
      n.y = 40 + i * 170;
    });
  }
  renderAll();
  fitView();
}

function deleteNode(id) {
  state.nodes = state.nodes.filter((n) => n.id !== id);
  state.edges = state.edges.filter((e) => e.from !== id && e.to !== id);
  if (state.selected === id) selectNode(null);
  renderAll();
}

function selectNode(id) {
  state.selected = id;
  // 只切换样式类、不重建 DOM：避免拖拽/连线过程中指针捕获被打断
  nodesLayer.querySelectorAll(".node").forEach((el) =>
    el.classList.toggle("selected", el.dataset.id === id));
  renderParams();
}

// ---------------- 参数面板 ----------------
function renderParams() {
  const box = $("#params-box");
  const node = state.nodes.find((n) => n.id === state.selected);
  if (!node) { box.innerHTML = `<div class="empty-hint">选中一个节点以编辑参数</div>`; return; }
  const def = state.defs[node.type];
  let html = `<div class="node-title-big">${esc(def.title)}</div><div class="node-desc">${esc(def.description)}</div>`;
  for (const w of def.widgets) {
    const val = node.params[w.id] ?? w.default ?? "";
    html += `<div class="widget-row"><label>${esc(w.name)}</label>`;
    if (w.type === "select") {
      html += `<select data-w="${w.id}">` + w.options.map((o) =>
        `<option value="${esc(o)}"${String(o) === String(val) ? " selected" : ""}>${esc(o)}</option>`).join("") + `</select>`;
    } else if (w.type === "number") {
      html += `<input type="number" data-w="${w.id}" value="${esc(val)}">`;
    } else {
      html += `<input type="text" data-w="${w.id}" value="${esc(val)}">`;
    }
    html += `</div>`;
  }
  if (!def.widgets.length) html += `<div class="empty-hint">该节点无可调参数</div>`;
  box.innerHTML = html;
  box.querySelectorAll("[data-w]").forEach((inp) => {
    inp.addEventListener("change", () => {
      // 审查修复：数字框清空应为 null（走默认/85%客座），而非 Number("")=0
      node.params[inp.dataset.w] = inp.type === "number"
        ? (inp.value === "" ? null : Number(inp.value))
        : inp.value;
    });
  });
}

// ---------------- 执行 ----------------
async function runGraph() {
  const status = $("#status");
  const btn = $("#btn-run");
  // 审查修复：执行中禁用按钮，避免连点起多条 SSE 流交错写 state.results
  if (btn.disabled) return;
  btn.disabled = true;
  status.textContent = "执行中…"; status.className = "status";
  wiresSvg.classList.add("flowing");
  state.results = { ok: true, results: {} };
  try {
    const r = await fetch("/api/run_stream", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ graph: { nodes: state.nodes, edges: state.edges } }),
    });
    if (!r.body) throw new Error("no stream");
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    // 逐节点事件 → 实时点亮节点（审查修复：此前为同步阻塞一次返回）
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf("\n\n")) >= 0) {
        const line = buf.slice(0, idx).trim(); buf = buf.slice(idx + 2);
        if (!line.startsWith("data: ")) continue;
        const ev = JSON.parse(line.slice(6));
        if (ev.final) {
          state.results = ev.final;
          renderResults();
        } else if (ev.id) {
          state.results.results[ev.id] = {
            status: ev.status, logs: ev.logs || [],
            duration_ms: ev.duration_ms, error: ev.error, outputs: {},
          };
        }
        renderNodes();
      }
    }
    // 状态色分级：全 ok 绿 / 有跳过 黄 / 有错误或校验失败 红
    const res = state.results.results || {};
    const vals = Object.values(res);
    const ok = vals.filter((x) => x.status === "ok").length;
    const err = vals.filter((x) => x.status === "error").length;
    const skip = vals.filter((x) => x.status === "skipped").length;
    if (!state.results.ok && (state.results.errors || []).length) {
      status.textContent = "✗ " + state.results.errors[0]; status.className = "status err";
      $("#result-box").innerHTML = `<div class="res-node"><div class="rh">图校验错误</div><div class="rb"><div class="err">${state.results.errors.map(esc).join("<br>")}</div></div></div>`;
    } else if (err) {
      status.textContent = `✗ ${ok}/${state.nodes.length} 完成, ${err} 错误`; status.className = "status err";
    } else if (skip) {
      status.textContent = `⚠ ${ok}/${state.nodes.length} 完成, ${skip} 跳过`; status.className = "status warn";
    } else {
      status.textContent = `✓ ${ok}/${state.nodes.length} 节点完成`; status.className = "status ok";
    }
  } catch (err) {
    status.textContent = "✗ 请求失败"; status.className = "status err";
  } finally {
    wiresSvg.classList.remove("flowing");
    $("#btn-run").disabled = false;
    renderNodes();
  }
}

function renderResults() {
  const box = $("#result-box");
  const data = state.results;
  if (!data) return;
  let html = "";
  // 放行决策横幅 + 严重度统计
  for (const node of state.nodes) {
    const r = data.results[node.id];
    const rep = r && r.outputs && r.outputs.report;
    if (rep) {
      const hi = (rep.warnings || []).filter((w) => (w.severity || w) === "high" || w === "high").length;
      const med = (rep.warnings || []).filter((w) => (typeof w === "object" ? w.severity : "") === "medium").length;
      html += `<div class="decision-banner ${rep.decision}">${rep.decision === "GO" ? "✅" : rep.decision === "CAUTION" ? "⚠️" : "⛔"} ${rep.decision} · ${esc(rep.label)}` +
        `<span class="sev-chips"><span class="chip high">high ${hi}</span><span class="chip med">medium ${med}</span></span></div>`;
      html += `<div class="res-node"><div class="rb">` + rep.checklist.map((c) =>
        `<div class="checklist-row"><span>${esc(c.item)}</span><span class="st-${c.status}">${c.status}</span></div>`).join("") + `</div></div>`;
      // 放行单可视化（121.695 签派单要素）
      const rr = rep.release_record;
      if (rr) {
        const rows = [
          ["公司", rr.operator], ["航班", rr.flight_no], ["机型/机号", `${rr.aircraft_type || "—"} / ${rr.registration || "—"}`],
          ["机组", rr.crew || "—"], ["运行类型", rr.operation_type], ["日期", rr.flight_date || "—"],
          ["航路", `${rr.departure || "—"} → ${rr.destination || "—"}`], ["备降场", rr.alternate || "—"],
          ["最低油量", rr.takeoff_min_fuel_kg != null ? rr.takeoff_min_fuel_kg + " kg" : "—"],
          ["生成(UTC)", rep.generated_at || "—"],
        ];
        html += `<div class="res-node"><div class="rh">放行单（121.695 签派单要素）</div><div class="rb rr-grid">` +
          rows.map(([k, v]) => `<div class="rr-k">${esc(k)}</div><div class="rr-v">${esc(v)}</div>`).join("") +
          Object.entries(rr.weather_attachments || {}).map(([icao, a]) =>
            `<div class="rr-k">天气 ${esc(icao)}</div><div class="rr-v"><span class="chip ${a.source === "live" ? "ok" : "sim"}">${esc(a.source)}</span> ${esc(a.obs_time || "")}</div>`).join("") +
          `</div></div>`;
      }
    }
  }
  for (const node of state.nodes) {
    const def = state.defs[node.type];
    const r = data.results[node.id];
    if (!r) continue;
    html += `<div class="res-node"><div class="rh"><span><span class="cat-dot" style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${CAT_COLORS[def.category] || "#888"};margin-right:6px"></span>${esc(def.title)}</span><span>${r.status === "ok" ? r.duration_ms + " ms" : r.status}</span></div><div class="rb">`;
    for (const l of r.logs || []) html += `<div class="log">· ${esc(l)}</div>`;
    const warns = (r.outputs && r.outputs.warnings) || [];
    for (const w of warns) {
      const sev = (typeof w === "object" && w && w.severity) || "";
      const txt = typeof w === "string" ? w : (w.text || JSON.stringify(w));
      html += `<div class="warn sev-${sev}">⚠${sev ? ` [${sev}]` : ""} ${esc(txt)}</div>`;
    }
    if (r.error) html += `<div class="err">✗ ${esc(r.error)}</div>`;
    // 输出摘要（排除大对象）
    const out = {};
    for (const [k, v] of Object.entries(r.outputs || {})) {
      if (k === "logs" || k === "warnings") continue;
      out[k] = v;
    }
    if (Object.keys(out).length) {
      html += `<details><summary style="cursor:pointer;color:var(--muted);margin-top:4px">输出数据</summary><pre>${esc(JSON.stringify(out, null, 1))}</pre></details>`;
    }
    html += `</div></div>`;
  }
  box.innerHTML = html;
}

// ---------------- 工具栏 ----------------
function bindToolbar() {
  $("#btn-run").onclick = runGraph;
  $("#btn-clear").onclick = () => { state.nodes = []; state.edges = []; state.results = null; renderAll(); $("#result-box").innerHTML = `<div class="empty-hint">点击「▶ 执行」运行工作流</div>`; };
  $("#btn-sample").onclick = () => loadSample(false);
  $("#btn-save").onclick = saveWorkflow;
  $("#btn-delete-wf").onclick = deleteWorkflow;
  $("#wf-select").onchange = loadWorkflow;
  $("#btn-zoom-in").onclick = () => zoomBy(1.2);
  $("#btn-zoom-out").onclick = () => zoomBy(0.85);
  $("#btn-fit").onclick = fitView;
  $("#btn-layout").onclick = autoLayout;
  $("#palette-search").addEventListener("input", (e) => {
    state.paletteFilter = e.target.value;
    renderPalette();
  });
}

function loadWorkflowList() {
  fetch("/api/workflows").then((r) => r.json()).then((names) => {
    const sel = $("#wf-select");
    sel.innerHTML = `<option value="">— 载入模板 —</option>` +
      names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
  });
}

async function saveWorkflow() {
  const name = prompt("模板名称（中文/英文均可）：", "我的签派流程");
  if (!name) return;
  const r = await fetch("/api/workflows", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ graph: { name, nodes: state.nodes, edges: state.edges } }),
  });
  if (r.ok) { loadWorkflowList(); $("#status").textContent = `✓ 已保存「${name}」`; $("#status").className = "status ok"; }
  else alert("保存失败");
}

async function loadWorkflow() {
  const name = $("#wf-select").value;
  if (!name) return;
  const wf = await (await fetch(`/api/workflows/${encodeURIComponent(name)}`)).json();
  setGraph(wf.nodes || [], wf.edges || []);
}

async function deleteWorkflow() {
  const name = $("#wf-select").value;
  if (!name) { alert("先在下拉框选择要删除的模板"); return; }
  if (!confirm(`删除模板「${name}」？`)) return;
  await fetch(`/api/workflows/${encodeURIComponent(name)}`, { method: "DELETE" });
  loadWorkflowList();
}

function setGraph(nodes, edges) {
  state.nodes = nodes.map((n) => ({ ...n, params: n.params || {} }));
  state.edges = edges.map((e) => ({ ...e }));
  state.nextId = state.nodes.length + 100;
  state.selected = null; state.results = null;
  state.panX = 40; state.panY = 30; state.zoom = 1;
  applyTransform(); renderAll(); renderParams();
  $("#result-box").innerHTML = `<div class="empty-hint">点击「▶ 执行」运行工作流</div>`;
}

// ---------------- 示例工作流 ----------------
function loadSample(silent) {
  const nodes = [
    { id: "f1", type: "flight_input", x: 20, y: 40, params: { callsign: "CES2131", dep: "ZBAA", dest: "ZSSS", aircraft: "B737-800", pax: 160, cargo_kg: 800, alternate: "" } },
    { id: "r1", type: "route_plan", x: 320, y: 20, params: {} },
    { id: "w1", type: "weather_node", x: 320, y: 160, params: {} },
    { id: "n1", type: "notam_node", x: 320, y: 300, params: {} },
    { id: "fu", type: "fuel_node", x: 620, y: 60, params: {} },
    { id: "wb", type: "weight_balance", x: 620, y: 250, params: {} },
    { id: "ra", type: "runway_analysis", x: 620, y: 400, params: {} },
    { id: "rl", type: "release_node", x: 920, y: 180, params: {} },
  ];
  const edges = [
    { from: "f1", from_socket: "flight", to: "r1", to_socket: "flight" },
    { from: "f1", from_socket: "flight", to: "w1", to_socket: "flight" },
    { from: "r1", from_socket: "route", to: "w1", to_socket: "route" },
    { from: "f1", from_socket: "flight", to: "n1", to_socket: "flight" },
    { from: "f1", from_socket: "flight", to: "fu", to_socket: "flight" },
    { from: "r1", from_socket: "route", to: "fu", to_socket: "route" },
    { from: "w1", from_socket: "weather", to: "fu", to_socket: "weather" },
    { from: "f1", from_socket: "flight", to: "wb", to_socket: "flight" },
    { from: "fu", from_socket: "fuel", to: "wb", to_socket: "fuel" },
    { from: "f1", from_socket: "flight", to: "ra", to_socket: "flight" },
    { from: "w1", from_socket: "weather", to: "ra", to_socket: "weather" },
    { from: "wb", from_socket: "weights", to: "ra", to_socket: "weights" },
    { from: "r1", from_socket: "route", to: "rl", to_socket: "route" },
    { from: "w1", from_socket: "warnings", to: "rl", to_socket: "weather" },
    { from: "n1", from_socket: "notams", to: "rl", to_socket: "notams" },
    { from: "fu", from_socket: "warnings", to: "rl", to_socket: "fuel" },
    { from: "fu", from_socket: "fuel", to: "rl", to_socket: "fuel_plan" },
    { from: "wb", from_socket: "warnings", to: "rl", to_socket: "weights" },
    { from: "ra", from_socket: "warnings", to: "rl", to_socket: "analysis" },
    { from: "f1", from_socket: "flight", to: "rl", to_socket: "flight" },
    { from: "w1", from_socket: "weather", to: "rl", to_socket: "wx_full" },
  ];
  setGraph(nodes, edges);
  if (!silent) { /* 用户手动点击时可自动执行 */ }
}

// ---------------- ComfyUI 式右键菜单 + 节点搜索 ----------------
let ctxMenuEl = null, searchEl = null;
function buildComfyUI() {
  // 右键菜单
  ctxMenuEl = document.createElement("div");
  ctxMenuEl.className = "ctx-menu";
  document.body.appendChild(ctxMenuEl);
  const closeCtx = () => { ctxMenuEl.style.display = "none"; };
  window.addEventListener("pointerdown", (e) => {
    if (ctxMenuEl.style.display === "block" && !ctxMenuEl.contains(e.target)) closeCtx();
  });

  const item = (label, key, fn) => {
    const d = document.createElement("div");
    d.className = "item";
    d.innerHTML = `<span>${esc(label)}</span><span class="k">${key || ""}</span>`;
    d.onclick = () => { closeCtx(); fn(); };
    return d;
  };

  // 节点右键
  nodesLayer.addEventListener("contextmenu", (e) => {
    const el = e.target.closest(".node");
    if (!el) return;
    e.preventDefault();
    const id = el.dataset.id;
    ctxMenuEl.innerHTML = "";
    ctxMenuEl.appendChild(item("查看参数", "", () => selectNode(id)));
    ctxMenuEl.appendChild(item("复制节点", "Ctrl+D", () => duplicateNode(id)));
    ctxMenuEl.appendChild(item("删除节点", "Del", () => deleteNode(id)));
    showCtx(e);
  });
  // 画布右键
  wrap.addEventListener("contextmenu", (e) => {
    if (e.target.closest(".node")) return;
    e.preventDefault();
    ctxMenuEl.innerHTML = "";
    ctxMenuEl.appendChild(item("添加节点…", "Tab", openSearch));
    ctxMenuEl.appendChild(item("执行工作流", "Ctrl+↵", runGraph));
    const sep = document.createElement("div"); sep.className = "sep2"; ctxMenuEl.appendChild(sep);
    ctxMenuEl.appendChild(item("适应画布", "", fitView));
    ctxMenuEl.appendChild(item("自动布局", "", autoLayout));
    ctxMenuEl.appendChild(item("清空画布", "", () => $("#btn-clear").click()));
    showCtx(e);
  });
  function showCtx(e) {
    ctxMenuEl.style.display = "block";
    const w = ctxMenuEl.offsetWidth, h = ctxMenuEl.offsetHeight;
    ctxMenuEl.style.left = Math.min(e.clientX, innerWidth - w - 8) + "px";
    ctxMenuEl.style.top = Math.min(e.clientY, innerHeight - h - 8) + "px";
  }

  // 节点搜索浮层
  searchEl = document.createElement("div");
  searchEl.className = "node-search";
  searchEl.innerHTML = `<input type="text" placeholder="搜索节点类型…（Esc 关闭）">` +
    `<div class="list"></div>`;
  document.body.appendChild(searchEl);
  const sInput = searchEl.querySelector("input"), sList = searchEl.querySelector(".list");
  let sActive = 0, sItems = [];
  function renderSearch() {
    const q = sInput.value.trim().toLowerCase();
    sItems = Object.values(state.defs).filter((d) =>
      !q || d.title.toLowerCase().includes(q) || d.type.toLowerCase().includes(q));
    sActive = 0;
    sList.innerHTML = sItems.map((d, i) =>
      `<div class="ns-item${i === 0 ? " active" : ""}" data-t="${esc(d.type)}">` +
      `<div>${esc(d.title)}</div><div class="d">${esc(d.description || d.type)}</div></div>`).join("");
    sList.querySelectorAll(".ns-item").forEach((it) => {
      it.onclick = () => { addNode(it.dataset.t); closeSearch(); };
    });
  }
  function openSearch() {
    searchEl.style.display = "flex";
    sInput.value = ""; renderSearch(); sInput.focus();
    const r = wrap.getBoundingClientRect();
    searchEl.style.left = (r.left + r.width / 2 - 190) + "px";
    searchEl.style.top = (r.top + 80) + "px";
  }
  function closeSearch() { searchEl.style.display = "none"; }
  sInput.addEventListener("input", renderSearch);
  sInput.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeSearch();
    if (e.key === "Enter" && sItems[sActive]) { addNode(sItems[sActive].type); closeSearch(); }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      sActive = (sActive + (e.key === "ArrowDown" ? 1 : -1) + sItems.length) % sItems.length;
      sList.querySelectorAll(".ns-item").forEach((it, i) =>
        it.classList.toggle("active", i === sActive));
    }
  });
  // Tab / 双击画布打开搜索
  window.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !e.target.closest("input,textarea,select")) {
      e.preventDefault(); openSearch();
    }
  });
  wrap.addEventListener("dblclick", (e) => {
    if (!e.target.closest(".node")) openSearch();
  });
}

// ---------------- 工具函数 ----------------
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

init();