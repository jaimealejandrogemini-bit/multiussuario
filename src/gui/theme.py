"""Visual theme constants for TelcoOps-Mini GUI.

Chosen base: DarkBlue3 (dark navy background, crisp contrast for monitoring dashboards).
Rationale: Telecoms operations centers traditionally use dark themes to reduce eye
strain during long shifts, and high-contrast coloured status indicators (green/amber/
red) are immediately readable against dark backgrounds.

Custom status colours follow ITU/NOC conventions:
  - Green  : operational / closed / resolved
  - Amber  : degraded / in_progress / warning
  - Red    : failure / open / critical
  - Grey   : unknown / idle
"""

from __future__ import annotations

import FreeSimpleGUI as sg

# ---------------------------------------------------------------------------
# Base theme
# ---------------------------------------------------------------------------
BASE_THEME = "DarkBlue3"

# ---------------------------------------------------------------------------
# Status colours (foreground text / indicator dot)
# ---------------------------------------------------------------------------
COLOR_UP = "#00cc66"       # green  — device up / ticket closed
COLOR_WARNING = "#ffaa00"  # amber  — in_progress / degraded
COLOR_DOWN = "#ff4444"     # red    — device down / ticket open
COLOR_UNKNOWN = "#888888"  # grey   — unknown state
COLOR_STREAMING = "#66c2ff"  # light blue — chat streaming-in-progress cursor

# Background row colours for tables (subtle tints against dark theme)
ROW_BG_OPEN = "#3a1a1a"       # dark red tint  — open tickets
ROW_BG_IN_PROGRESS = "#2e2800"  # dark amber tint — in-progress
ROW_BG_CLOSED = "#1a2e1a"     # dark green tint — closed tickets
ROW_BG_ALT = "#1e2a3a"        # alternate row   — even rows

# ---------------------------------------------------------------------------
# Status dot indicators (Unicode bullet with colour annotation)
# ---------------------------------------------------------------------------
DOT_UP = "●"       # displayed in COLOR_UP
DOT_WARNING = "●"  # displayed in COLOR_WARNING
DOT_DOWN = "●"     # displayed in COLOR_DOWN
DOT_UNKNOWN = "○"  # displayed in COLOR_UNKNOWN

# ---------------------------------------------------------------------------
# Action symbols (Unicode, no binary assets needed)
# ---------------------------------------------------------------------------
ICON_REFRESH = "⟳"
ICON_NEW = "➕"
ICON_CONFIRM = "✓"
ICON_ADMIN = "⚙"
ICON_CHAT = "💬"
ICON_LOGOUT = "⏏"
ICON_BACKUP = "💾"
ICON_DOWN = "⬇"
ICON_UP = "⬆"
ICON_WARNING = "⚠"
ICON_TICKET = "🎫"
ICON_LOCK = "🔒"
ICON_SPINNER = ["⟳", "↻", "↺", "⟲"]  # frames for rotation animation

# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------
FONT_TITLE = ("Helvetica", 15, "bold")
FONT_SUBTITLE = ("Helvetica", 12, "bold")
FONT_BODY = ("Helvetica", 11)
FONT_SMALL = ("Helvetica", 9)
FONT_MONO = ("Courier New", 10)   # logs, IDs, chat history

# ---------------------------------------------------------------------------
# Padding / margins
# ---------------------------------------------------------------------------
PAD_OUTER = (10, 8)     # outer window element padding
PAD_SECTION = (8, 4)    # between sections
PAD_BUTTON = (6, 4)     # inside buttons (horizontal, vertical)

# ---------------------------------------------------------------------------
# Sizes
# ---------------------------------------------------------------------------
BTN_SIZE_NORMAL = (14, 1)
BTN_SIZE_SMALL = (10, 1)
BTN_SIZE_WIDE = (18, 1)
INPUT_SIZE_NORMAL = (30, 1)
STATUS_BAR_SIZE = (80, 1)

# ---------------------------------------------------------------------------
# Colours for button states
# ---------------------------------------------------------------------------
BTN_PRIMARY = ("white", "#1a5276")       # dark blue
BTN_DANGER = ("white", "#a93226")        # dark red
BTN_SUCCESS = ("white", "#1e8449")       # dark green
BTN_WARNING = ("white", "#b7770d")       # dark amber
BTN_NEUTRAL = ("white", "#555555")       # grey
BTN_DISABLED = ("#888888", "#333333")    # greyed out


def apply_theme() -> None:
    """Apply the global FreeSimpleGUI theme and default font.

    Call once from main.py before creating any window.
    """
    sg.theme(BASE_THEME)
    sg.set_options(font=FONT_BODY)


def status_dot(status: str) -> tuple[str, str]:
    """Return (dot_char, hex_colour) for a given device/ticket status string.

    Args:
        status: One of 'up', 'down', 'unknown', 'open', 'in_progress', 'closed'.

    Returns:
        Tuple of (unicode dot, hex colour string).
    """
    mapping = {
        "up": (DOT_UP, COLOR_UP),
        "closed": (DOT_UP, COLOR_UP),
        "down": (DOT_DOWN, COLOR_DOWN),
        "open": (DOT_DOWN, COLOR_DOWN),
        "in_progress": (DOT_WARNING, COLOR_WARNING),
        "unknown": (DOT_UNKNOWN, COLOR_UNKNOWN),
    }
    return mapping.get(status, (DOT_UNKNOWN, COLOR_UNKNOWN))


def ticket_row_colors(tickets: list) -> list[tuple[int, str]]:
    """Build row_colors list for a sg.Table of tickets.

    Args:
        tickets: List of Ticket-like items. Each item may be a live Persistent
            Ticket (with ``.status`` attribute) OR a plain dict with key
            ``"status"`` — both are accepted, so the helper works on either
            side of the ZODB connection boundary.

    Returns:
        List of (row_index, background_colour) tuples for sg.Table row_colors.
    """
    colors: list[tuple[int, str]] = []
    for i, t in enumerate(tickets):
        if isinstance(t, dict):
            status = t.get("status", "unknown")
        else:
            status = getattr(t, "status", "unknown")
        if status == "open":
            colors.append((i, ROW_BG_OPEN))
        elif status == "in_progress":
            colors.append((i, ROW_BG_IN_PROGRESS))
        elif status == "closed":
            colors.append((i, ROW_BG_CLOSED))
        else:
            if i % 2 == 0:
                colors.append((i, ROW_BG_ALT))
    return colors


def spinner_frame(tick: int) -> str:
    """Return the current spinner character for an animation tick counter.

    Args:
        tick: Integer counter (increments each timeout cycle).

    Returns:
        A single spinner character.
    """
    return ICON_SPINNER[tick % len(ICON_SPINNER)]


def chat_bubble_colors(role: str) -> tuple[str, str]:
    """Return ``(text_color, prefix_color)`` for a chat message role.

    The chat area is a single Multiline widget, so we can't draw real bubbles;
    the returned colours are used for inline tagging or, for callers that want
    a single colour, the first element is the message-text colour.

    Args:
        role: Either ``"user"``, ``"assistant"`` or ``"system"``.

    Returns:
        Tuple of two hex colour strings.  The first is the body colour, the
        second is the speaker-prefix colour (slightly brighter).
    """
    mapping = {
        "user":      ("#e0e0e0", "#66c2ff"),  # neutral body, blue tag
        "assistant": ("#cce5d4", "#00cc66"),  # soft green body, green tag
        "system":    ("#aaaacc", "#ffaa00"),  # subdued lilac body, amber tag
    }
    return mapping.get(role, ("#e0e0e0", "#aaaacc"))
