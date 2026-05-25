"""Topology graph helpers for embedding in FreeSimpleGUI windows."""

from __future__ import annotations

import math

import FreeSimpleGUI as sg

from src.gui.theme import (
    COLOR_DOWN,
    COLOR_UNKNOWN,
    COLOR_UP,
    FONT_BODY,
    FONT_SUBTITLE,
    PAD_SECTION,
)
from src.topology import get_graph_data

NODE_RADIUS = 22
_COLORS = {"up": COLOR_UP, "down": COLOR_DOWN, "unknown": COLOR_UNKNOWN}


def layout_nodes(
    nodes: list[dict], cx: int = 280, cy: int = 240, radius: int = 170,
) -> dict[str, tuple[float, float]]:
    positions: dict[str, tuple[float, float]] = {}
    n = len(nodes)
    for i, node in enumerate(nodes):
        angle = 2 * math.pi * i / n - math.pi / 2
        x = cx + radius * math.cos(angle)
        y = cy + radius * math.sin(angle)
        positions[node["id"]] = (x, y)
    return positions


def draw_topology_on_canvas(
    tk_canvas,
    nodes: list[dict],
    edges: list[dict],
    selected_id: str | None = None,
) -> dict[str, tuple[float, float]]:
    """Draw the full topology graph on a Tk Canvas widget.

    Args:
        tk_canvas: The Tkinter Canvas widget (window["-KEY-"].Widget).
        nodes: List of node dicts (id, label, status, ...).
        edges: List of edge dicts (from, to, status, ...).
        selected_id: Optional node id to highlight.

    Returns:
        Position map {node_id: (x, y)} for hit-testing.
    """
    tk_canvas.delete("all")
    positions = layout_nodes(nodes)

    for edge in edges:
        src = positions.get(edge["from"])
        tgt = positions.get(edge["to"])
        if not src or not tgt:
            continue
        color = COLOR_DOWN if edge.get("status") == "down" else "#444466"
        tk_canvas.create_line(
            src[0], src[1], tgt[0], tgt[1],
            fill=color, width=2, tags="edge",
        )

    for node in nodes:
        pos = positions.get(node["id"])
        if not pos:
            continue
        x, y = pos
        color = _COLORS.get(node["status"], COLOR_UNKNOWN)
        sel = node["id"] == selected_id
        outline = "#ffffff" if sel else color
        width = 3 if sel else 2
        tk_canvas.create_oval(
            x - NODE_RADIUS, y - NODE_RADIUS,
            x + NODE_RADIUS, y + NODE_RADIUS,
            fill=color, outline=outline, width=width,
            tags=("node", node["id"]),
        )
        tk_canvas.create_text(
            x, y + NODE_RADIUS + 14,
            text=node.get("label", node["id"]),
            fill="#cccccc", font=("Helvetica", 8),
            tags=("label", node["id"]),
        )
        status_text = node.get("status", "?").upper()
        tk_canvas.create_text(
            x, y, text=status_text[:4],
            fill="white", font=("Helvetica", 8, "bold"),
            tags=("status", node["id"]),
        )
    return positions


def topology_summary() -> sg.Column:
    """Return a read-only Column with current topology stats.

    Useful for dashboards or overview panels.
    """
    data = get_graph_data()
    nodes = data.get("nodes", [])
    edges = data.get("edges", [])
    down_count = sum(1 for n in nodes if n["status"] == "down")

    layout = [
        [sg.Text("Topologia de Red", font=FONT_SUBTITLE, pad=PAD_SECTION)],
        [
            sg.Text(f"Nodos: {len(nodes)}", font=FONT_BODY),
            sg.Text(f"Enlaces: {len(edges)}", font=FONT_BODY),
            sg.Text(
                f"Caidos: {down_count}",
                text_color=COLOR_DOWN if down_count > 0 else COLOR_UP,
                font=FONT_BODY,
            ),
        ],
    ]
    return sg.Column(layout, pad=PAD_SECTION)
