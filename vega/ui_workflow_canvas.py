"""Interactive n8n-style HTML/SVG Workflow Canvas renderer for Streamlit."""

from __future__ import annotations

import html
import json
from typing import Any

NODE_W = 208
NODE_H = 102

CATEGORY_META = {
    "trigger": {"color": "#a855f7", "icon": "⚡", "label": "TRIGGER"},
    "agent": {"color": "#3b82f6", "icon": "🤖", "label": "AI AGENT"},
    "logic": {"color": "#f59e0b", "icon": "⑂", "label": "IF / LOGIC"},
    "approval": {"color": "#f97316", "icon": "🛡️", "label": "APPROVAL"},
    "report": {"color": "#10b981", "icon": "📊", "label": "REPORT"},
}

STATUS_META = {
    "idle": {"bg": "#1e293b", "border": "#334155", "pill_bg": "#334155", "pill_fg": "#cbd5e1", "text": "IDLE"},
    "running": {"bg": "#0f2942", "border": "#38bdf8", "pill_bg": "#0284c7", "pill_fg": "#ffffff", "text": "RUNNING..."},
    "success": {"bg": "#0b2922", "border": "#10b981", "pill_bg": "#059669", "pill_fg": "#ffffff", "text": "SUCCESS"},
    "waiting_approval": {"bg": "#2d1b0e", "border": "#f97316", "pill_bg": "#ea580c", "pill_fg": "#ffffff", "text": "APPROVAL REQ"},
    "skipped": {"bg": "#111827", "border": "#374151", "pill_bg": "#374151", "pill_fg": "#9ca3af", "text": "SKIPPED"},
    "error": {"bg": "#311014", "border": "#ef4444", "pill_bg": "#dc2626", "pill_fg": "#ffffff", "text": "ERROR"},
}


def build_idle_snapshot(workflow: dict[str, Any]) -> dict[str, Any]:
    """Create an idle canvas snapshot from a WorkflowDefinition dict."""
    return {
        "run_id": None,
        "workflow": workflow,
        "run_status": "idle",
        "current_node_id": None,
        "node_states": {
            n["id"]: {
                "node_id": n["id"],
                "node_name": n["name"],
                "node_type": n["category"],
                "status": "idle",
                "duration_ms": 0,
                "items_count": 0,
                "input_summary": n.get("description", ""),
                "output": {},
            }
            for n in workflow["nodes"]
        },
        "active_edges": [],
    }


def render_n8n_canvas_html(snapshot: dict[str, Any], disabled_nodes: list[str] | None = None) -> str:
    """Render an interactive n8n-like node-and-edge canvas as self-contained HTML/SVG."""
    wf = snapshot["workflow"]
    nodes = wf["nodes"]
    edges = wf["edges"]
    node_states = snapshot.get("node_states", {})
    active_edges = set(snapshot.get("active_edges", []))
    disabled = set(disabled_nodes or [])

    max_x = max((n["x"] + NODE_W + 70 for n in nodes), default=900)
    max_y = max((n["y"] + NODE_H + 70 for n in nodes), default=360)
    canvas_w = max(920, max_x)
    canvas_h = max(340, max_y)

    node_by_id = {n["id"]: n for n in nodes}

    # Build SVG edges
    svg_edges: list[str] = []
    for edge in edges:
        src = node_by_id.get(edge["source"])
        tgt = node_by_id.get(edge["target"])
        if not src or not tgt:
            continue
        x1 = src["x"] + NODE_W
        y1 = src["y"] + NODE_H / 2
        x2 = tgt["x"]
        y2 = tgt["y"] + NODE_H / 2
        dx = max(55.0, abs(x2 - x1) * 0.48)
        path_d = f"M {x1} {y1} C {x1 + dx} {y1}, {x2 - dx} {y2}, {x2} {y2}"

        edge_key = f"{edge['source']}->{edge['target']}"
        src_state = node_states.get(edge["source"], {}).get("status", "idle")
        tgt_state = node_states.get(edge["target"], {}).get("status", "idle")
        is_active = edge_key in active_edges
        is_flowing = is_active and (tgt_state == "running" or src_state == "running" or snapshot.get("run_status") == "running")

        if is_active:
            stroke = "#38bdf8" if is_flowing else "#10b981"
            stroke_w = "3"
            cls = "edge-flow" if is_flowing else "edge-done"
        elif tgt_state == "skipped":
            stroke = "#334155"
            stroke_w = "2"
            cls = "edge-skipped"
        else:
            stroke = "#475569"
            stroke_w = "2.2"
            cls = "edge-idle"

        svg_edges.append(
            f'<path d="{path_d}" fill="none" stroke="{stroke}" stroke-width="{stroke_w}" '
            f'class="{cls}" marker-end="url(#arrow-{"active" if is_active else "idle"})" />'
        )
        if edge.get("label"):
            mx = (x1 + x2) / 2
            my = (y1 + y2) / 2 - 8
            lbl_bg = "#065f46" if edge["label"] == "true" else "#7c2d12"
            lbl_fg = "#a7f3d0" if edge["label"] == "true" else "#fed7aa"
            svg_edges.append(
                f'<g transform="translate({mx - 22},{my - 10})">'
                f'<rect width="44" height="20" rx="10" fill="{lbl_bg}" stroke="#1e293b" stroke-width="1"/>'
                f'<text x="22" y="14" text-anchor="middle" font-size="11" font-weight="700" '
                f'font-family="Inter,system-ui,sans-serif" fill="{lbl_fg}">{html.escape(edge["label"].upper())}</text>'
                f'</g>'
            )

    # Build HTML Node Cards
    node_cards: list[str] = []
    inspector_data: dict[str, Any] = {}
    for n in nodes:
        nid = n["id"]
        st_info = node_states.get(nid, {})
        status = st_info.get("status", "idle")
        if nid in disabled and status == "idle":
            status = "skipped"
        cat = CATEGORY_META.get(n["category"], CATEGORY_META["agent"])
        smeta = STATUS_META.get(status, STATUS_META["idle"])

        duration = st_info.get("duration_ms", 0)
        items_cnt = st_info.get("items_count", 0)
        pill_text = smeta["text"]
        if status == "success" and duration:
            pill_text = f"✓ {duration}ms"
        elif status == "waiting_approval":
            pill_text = "⏸ APPROVAL"
        elif status == "running":
            pill_text = "● RUNNING"

        items_badge = (
            f'<span class="items-badge">{items_cnt} item{"s" if items_cnt != 1 else ""}</span>'
            if status in ("success", "waiting_approval") and items_cnt is not None
            else ""
        )
        pulse_cls = "node-running" if status == "running" else ("node-skipped" if status == "skipped" else "")

        inspector_data[nid] = {
            "name": n["name"],
            "subtitle": n["subtitle"],
            "category": cat["label"],
            "status": status,
            "duration_ms": duration,
            "items_count": items_cnt,
            "input_summary": st_info.get("input_summary") or n.get("description", ""),
            "output": st_info.get("output", {}),
        }

        node_cards.append(
            f"""
            <div class="wf-node {pulse_cls}" data-node-id="{html.escape(nid)}"
                 onclick="selectNode('{html.escape(nid)}')"
                 style="left:{n['x']}px; top:{n['y']}px; width:{NODE_W}px; height:{NODE_H}px;
                        background:{smeta['bg']}; border-color:{smeta['border']};">
                <div class="node-accent" style="background:{cat['color']};"></div>
                <div class="port port-in"></div>
                <div class="port port-out"></div>
                <div class="node-header">
                    <span class="node-icon">{cat['icon']}</span>
                    <span class="node-cat" style="color:{cat['color']};">{cat['label']}</span>
                    <span class="status-pill" style="background:{smeta['pill_bg']}; color:{smeta['pill_fg']};">{pill_text}</span>
                </div>
                <div class="node-title" title="{html.escape(n['name'])}">{html.escape(n['name'])}</div>
                <div class="node-footer">
                    <span class="node-sub" title="{html.escape(n['subtitle'])}">{html.escape(n['subtitle'])}</span>
                    {items_badge}
                </div>
            </div>
            """
        )

    run_status = snapshot.get("run_status", "idle").upper()
    run_id_text = f"Run #{snapshot['run_id']}" if snapshot.get("run_id") else "Preview"

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
    <meta charset="utf-8" />
    <style>
      * {{ box-sizing: border-box; }}
      body {{
        margin: 0;
        padding: 0;
        font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        background: #0b1120;
        color: #e2e8f0;
      }}
      .studio-shell {{
        border: 1px solid #1e293b;
        border-radius: 12px;
        overflow: hidden;
        background: #0b1120;
      }}
      .studio-topbar {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 10px 16px;
        background: #111827;
        border-bottom: 1px solid #1e293b;
        font-size: 13px;
      }}
      .studio-title {{
        font-weight: 700;
        color: #f8fafc;
        display: flex;
        align-items: center;
        gap: 10px;
      }}
      .run-badge {{
        font-size: 11px;
        font-weight: 700;
        padding: 3px 9px;
        border-radius: 999px;
        background: #1e293b;
        color: #93c5fd;
        border: 1px solid #334155;
      }}
      .canvas-scroll {{
        overflow-x: auto;
        overflow-y: auto;
        max-height: 410px;
        background-color: #0b1120;
        background-image: radial-gradient(#1e293b 1.3px, transparent 1.3px);
        background-size: 20px 20px;
      }}
      .canvas-stage {{
        position: relative;
        width: {canvas_w}px;
        height: {canvas_h}px;
      }}
      svg.edges-layer {{
        position: absolute;
        top: 0;
        left: 0;
        width: 100%;
        height: 100%;
        pointer-events: none;
      }}
      .edge-flow {{
        stroke-dasharray: 8 6;
        animation: dashmove 0.7s linear infinite;
      }}
      .edge-skipped {{
        stroke-dasharray: 4 4;
        opacity: 0.45;
      }}
      @keyframes dashmove {{
        to {{ stroke-dashoffset: -28; }}
      }}
      .wf-node {{
        position: absolute;
        border: 2px solid #334155;
        border-radius: 10px;
        padding: 10px 12px;
        cursor: pointer;
        box-shadow: 0 8px 20px rgba(0,0,0,0.35);
        transition: transform 0.15s ease, box-shadow 0.15s ease;
        user-select: none;
      }}
      .wf-node:hover {{
        transform: translateY(-2px);
        box-shadow: 0 12px 24px rgba(0,0,0,0.5);
      }}
      .wf-node.selected {{
        outline: 2px solid #f8fafc;
        outline-offset: 2px;
      }}
      .node-running {{
        animation: pulseGlow 1.1s ease-in-out infinite;
      }}
      .node-skipped {{
        opacity: 0.48;
        border-style: dashed !important;
      }}
      @keyframes pulseGlow {{
        0%, 100% {{ box-shadow: 0 0 0 0 rgba(56, 189, 248, 0.55); }}
        50% {{ box-shadow: 0 0 0 8px rgba(56, 189, 248, 0.0); }}
      }}
      .node-accent {{
        position: absolute;
        top: 0;
        left: 0;
        right: 0;
        height: 4px;
        border-top-left-radius: 8px;
        border-top-right-radius: 8px;
      }}
      .port {{
        position: absolute;
        top: 50%;
        width: 10px;
        height: 10px;
        margin-top: -5px;
        border-radius: 50%;
        background: #94a3b8;
        border: 2px solid #0b1120;
      }}
      .port-in {{ left: -6px; }}
      .port-out {{ right: -6px; }}
      .node-header {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 4px;
        margin-top: 2px;
      }}
      .node-icon {{ font-size: 13px; }}
      .node-cat {{
        font-size: 10px;
        font-weight: 800;
        letter-spacing: 0.04em;
        margin-right: auto;
      }}
      .status-pill {{
        font-size: 10px;
        font-weight: 700;
        padding: 2px 6px;
        border-radius: 5px;
        white-space: nowrap;
      }}
      .node-title {{
        margin-top: 8px;
        font-size: 13.5px;
        font-weight: 700;
        color: #f8fafc;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }}
      .node-footer {{
        margin-top: 8px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
      }}
      .node-sub {{
        font-size: 11px;
        color: #94a3b8;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }}
      .items-badge {{
        font-size: 10px;
        font-weight: 700;
        background: rgba(148, 163, 184, 0.18);
        color: #e2e8f0;
        padding: 1px 6px;
        border-radius: 999px;
        white-space: nowrap;
      }}
      .inspector-bar {{
        padding: 10px 16px;
        background: #111827;
        border-top: 1px solid #1e293b;
        font-size: 12px;
        display: flex;
        flex-wrap: wrap;
        gap: 14px;
        align-items: center;
      }}
      .inspector-bar code {{
        background: #1e293b;
        padding: 2px 6px;
        border-radius: 4px;
        color: #7dd3fc;
      }}
    </style>
    </head>
    <body>
      <div class="studio-shell">
        <div class="studio-topbar">
          <div class="studio-title">
            <span>⚡ {html.escape(wf['name'])}</span>
            <span class="run-badge">{html.escape(run_id_text)} · {html.escape(run_status)}</span>
          </div>
          <div style="color:#94a3b8; font-size:12px;">Click any node to inspect execution details</div>
        </div>
        <div class="canvas-scroll">
          <div class="canvas-stage">
            <svg class="edges-layer" width="{canvas_w}" height="{canvas_h}">
              <defs>
                <marker id="arrow-idle" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                  <path d="M0,0 L8,4 L0,8 Z" fill="#64748b" />
                </marker>
                <marker id="arrow-active" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                  <path d="M0,0 L8,4 L0,8 Z" fill="#10b981" />
                </marker>
              </defs>
              {''.join(svg_edges)}
            </svg>
            {''.join(node_cards)}
          </div>
        </div>
        <div class="inspector-bar" id="inspector-bar">
          <span><strong>Inspector:</strong> Select a node on the canvas to preview its input/output state.</span>
        </div>
      </div>

      <script>
        const INSPECTOR = {json.dumps(inspector_data, default=str)};
        function selectNode(nodeId) {{
          document.querySelectorAll('.wf-node').forEach(el => el.classList.remove('selected'));
          const card = document.querySelector(`.wf-node[data-node-id="${{nodeId}}"]`);
          if (card) card.classList.add('selected');
          const info = INSPECTOR[nodeId];
          if (!info) return;
          const summary = (info.output && info.output.summary) ? info.output.summary : (info.input_summary || 'Ready');
          document.getElementById('inspector-bar').innerHTML =
            `<span><strong>${{info.name}}</strong> (<code>${{info.category}}</code>)</span>` +
            `<span>Status: <code>${{info.status}}</code></span>` +
            `<span>Duration: <code>${{info.duration_ms}}ms</code></span>` +
            `<span>Items: <code>${{info.items_count}}</code></span>` +
            `<span style="color:#cbd5e1;">${{String(summary).slice(0, 180)}}</span>`;
        }}
      </script>
    </body>
    </html>
    """
