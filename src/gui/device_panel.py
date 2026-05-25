"""Shared device-status helpers for all role windows."""

from __future__ import annotations

from src.gui.theme import COLOR_DOWN, COLOR_UP, COLOR_WARNING, status_dot


def device_status_summary(devices: list[dict]) -> tuple[str, str]:
    """Return (formatted_text, hex_color) for a compact device overview.

    Args:
        devices: List of dicts with keys ``id``, ``name``, ``status``.

    Returns:
        Tuple of (text, colour hex) suitable for updating a Text element.
    """
    up = sum(1 for d in devices if d.get("status") == "up")
    down = sum(1 for d in devices if d.get("status") == "down")
    unknown = sum(1 for d in devices if d.get("status") in ("unknown", None))
    total = len(devices)
    text = (
        f"● {up} activos    "
        f"● {down} caidos    "
        f"○ {unknown} desconocidos    "
        f"Total: {total}"
    )
    color = COLOR_DOWN if down > 0 else (COLOR_WARNING if unknown > 0 else COLOR_UP)
    return text, color


def device_status_lines(devices: list[dict]) -> str:
    """Return a multi-line string with per-device status dots.

    Args:
        devices: List of dicts with keys ``id``, ``name``, ``status``.

    Returns:
        One device per line: "● Name [status]".
    """
    lines: list[str] = []
    for d in devices:
        dot, colour = status_dot(d.get("status", "unknown"))
        name = d.get("name", d.get("id", "?"))
        lines.append(f"{dot} {name}")
    return "\n".join(lines)
