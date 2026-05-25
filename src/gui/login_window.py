"""Login window — authenticates the user and opens the role-specific window."""

from __future__ import annotations

import logging
import threading
import time

import FreeSimpleGUI as sg

from src.auth import Session, login
from src.gui.theme import (
    BTN_DANGER,
    BTN_PRIMARY,
    BTN_SIZE_NORMAL,
    COLOR_DOWN,
    FONT_BODY,
    FONT_TITLE,
    ICON_LOCK,
    PAD_OUTER,
    spinner_frame,
)

logger = logging.getLogger(__name__)

TITLE = "TelcoOps-Mini — Acceso"
# Timeout in ms for window.read() — keeps UI responsive while login is in flight
_POLL_MS = 200
# Maximum seconds to wait for a login response before re-enabling the form
_LOGIN_TIMEOUT_S = 15


def open_login_window() -> Session | None:
    """Show the login dialog and return a Session on success, None on cancel.

    The window uses a timeout-based read loop so a slow backend call (bcrypt
    hash comparison) does not freeze the GUI.  The login() call runs in a
    daemon thread; the result is delivered via a threading.Event + shared list.

    Keyboard shortcuts:
      - Return  : submit credentials (bound via bind_return_key=True)
      - Escape  : close / cancel (bound via window.bind)

    Returns:
        Session if login succeeded, None if cancelled or closed.
    """
    layout = [
        [
            sg.Text(
                f"{ICON_LOCK} TelcoOps-Mini",
                font=FONT_TITLE,
                justification="center",
                expand_x=True,
                pad=((0, 0), (12, 4)),
            )
        ],
        [
            sg.Text(
                "Sistema de Monitoreo de Red",
                font=FONT_BODY,
                justification="center",
                expand_x=True,
                text_color="#aaaacc",
                pad=((0, 0), (0, 10)),
            )
        ],
        [sg.HorizontalSeparator()],
        [sg.Text("", size=(1, 1))],  # spacer
        [
            sg.Text("Usuario:", size=(10, 1), font=FONT_BODY),
            sg.Input(
                key="-USER-",
                size=(24, 1),
                font=FONT_BODY,
                tooltip="Nombre de usuario",
                enable_events=True,  # fires -USER- on every keystroke
            ),
        ],
        [
            sg.Text("Contrasena:", size=(10, 1), font=FONT_BODY),
            sg.Input(
                key="-PASS-",
                password_char="*",
                size=(24, 1),
                font=FONT_BODY,
                tooltip="Contrasena",
                enable_events=True,  # fires -PASS- on every keystroke
            ),
        ],
        [
            sg.Text(
                "",
                key="-CAPS_HINT-",
                text_color="#ffaa00",
                size=(36, 1),
                font=("Helvetica", 9),
                justification="center",
                expand_x=True,
            )
        ],
        [sg.Text("", size=(1, 1))],  # spacer
        [
            sg.Text(
                "",
                key="-MSG-",
                text_color=COLOR_DOWN,
                size=(36, 1),
                font=FONT_BODY,
                justification="center",
                expand_x=True,
            )
        ],
        [
            sg.Button(
                "Ingresar",
                key="-LOGIN-",
                bind_return_key=True,
                size=BTN_SIZE_NORMAL,
                button_color=BTN_PRIMARY,
                font=FONT_BODY,
                pad=PAD_OUTER,
                disabled=True,  # enabled once user+password are non-empty
            ),
            sg.Button(
                "Salir",
                key="-EXIT-",
                size=BTN_SIZE_NORMAL,
                button_color=BTN_DANGER,
                font=FONT_BODY,
                pad=PAD_OUTER,
            ),
        ],
        [
            sg.Text(
                "",
                key="-STATUS-",
                text_color="#aaaacc",
                size=(36, 1),
                font=("Helvetica", 9),
                justification="center",
                expand_x=True,
                pad=((0, 0), (2, 6)),
            )
        ],
    ]

    window = sg.Window(
        TITLE,
        layout,
        finalize=True,
        element_justification="center",
        no_titlebar=False,
        grab_anywhere=False,
        keep_on_top=False,
        margins=(20, 10),
        size=(420, 360),
    )
    # Bring to front momentarily so the window is not buried under the IDE,
    # then release topmost so it does not steal focus from other apps later.
    try:
        window.TKroot.attributes("-topmost", True)
        window.TKroot.lift()
        window.TKroot.focus_force()
        window.TKroot.after(300, lambda: window.TKroot.attributes("-topmost", False))
    except Exception as exc:  # noqa: BLE001
        logger.debug("front-raise skipped: %s", exc)
    logger.info("Login window displayed and brought to front.")

    # Bind Escape key to a custom event
    window.bind("<Escape>", "-ESCAPE-")

    # CapsLock detection: bind KeyRelease on the password field so we can
    # read the modifier state from the underlying tk event.  We use a
    # mutable holder so the handler can communicate with the main loop.
    _caps_state = {"on": False}

    def _on_pass_key(tk_event) -> None:
        # state bit 0x0002 == CapsLock active on Windows/Linux tk builds.
        _caps_state["on"] = bool(tk_event.state & 0x0002)

    try:
        window["-PASS-"].Widget.bind("<KeyRelease>", _on_pass_key, add="+")
        window["-USER-"].Widget.bind("<KeyRelease>", _on_pass_key, add="+")
    except Exception as exc:  # noqa: BLE001
        logger.debug("CapsLock binding skipped: %s", exc)

    try:
        window["-USER-"].set_focus()
    except Exception:
        pass

    session: Session | None = None
    # Shared state for the background login thread
    _result_holder: list[Session | None] = []
    _done_event = threading.Event()
    _login_in_flight = False
    _spin_tick = 0
    _flight_start: float = 0.0

    def _do_login(username: str, password: str) -> None:
        """Run login() in a background thread and signal completion."""
        result = login(username, password)
        _result_holder.clear()
        _result_holder.append(result)
        _done_event.set()

    while True:
        event, values = window.read(timeout=_POLL_MS)

        # ---------- quit events ----------
        if event in (sg.WIN_CLOSED, "-EXIT-", "-ESCAPE-"):
            logger.info("Login window closed by user (event=%s).", event)
            break

        # ---------- per-cycle UX refresh ----------
        # Dynamic enable of the Ingresar button — both fields non-empty.
        if values is not None and not _login_in_flight:
            has_user = bool(values.get("-USER-", "").strip())
            has_pass = bool(values.get("-PASS-", "").strip())
            window["-LOGIN-"].update(disabled=not (has_user and has_pass))

        # CapsLock hint
        if _caps_state["on"]:
            window["-CAPS_HINT-"].update("⚠ CapsLock activo")
        else:
            window["-CAPS_HINT-"].update("")

        # Ignore the synthetic input-change events — they exist only to drive
        # the dynamic button enable / CapsLock hint above.
        if event in ("-USER-", "-PASS-"):
            continue

        # ---------- submit ----------
        if event == "-LOGIN-" and not _login_in_flight:
            username = values["-USER-"].strip()
            password = values["-PASS-"].strip()
            if not username or not password:
                window["-MSG-"].update("Ingresa usuario y contrasena.")
                continue

            # Disable form while waiting for backend
            window["-MSG-"].update("")
            window["-LOGIN-"].update(disabled=True)
            window["-EXIT-"].update(disabled=True)
            window["-USER-"].update(disabled=True)
            window["-PASS-"].update(disabled=True)
            window["-STATUS-"].update("Verificando credenciales...")

            _result_holder.clear()
            _done_event.clear()
            _login_in_flight = True
            _spin_tick = 0
            _flight_start = time.monotonic()

            t = threading.Thread(
                target=_do_login,
                args=(username, password),
                daemon=True,
                name="login-worker",
            )
            t.start()

        # ---------- timeout tick — poll for login result ----------
        if event == sg.TIMEOUT_EVENT and _login_in_flight:
            _spin_tick += 1
            frame = spinner_frame(_spin_tick)
            window["-STATUS-"].update(f"{frame} Verificando...")

            # Check for timeout
            elapsed = time.monotonic() - _flight_start
            if elapsed > _LOGIN_TIMEOUT_S and not _done_event.is_set():
                logger.warning("Login timed out after %.1f s", elapsed)
                _login_in_flight = False
                window["-MSG-"].update("El servidor tardo demasiado. Intenta de nuevo.")
                window["-STATUS-"].update("")
                _re_enable_form(window)
                continue

            if _done_event.is_set():
                _login_in_flight = False
                result = _result_holder[0] if _result_holder else None
                window["-STATUS-"].update("")
                if result is None:
                    window["-MSG-"].update("Credenciales invalidas. Intenta de nuevo.")
                    window["-PASS-"].update("", disabled=False)
                    _re_enable_form(window)
                else:
                    logger.info(
                        "Login OK: %s (%s)", result.username, result.role
                    )
                    session = result
                    break

    window.close()
    return session


def _re_enable_form(window: sg.Window) -> None:
    """Re-enable all form elements after a failed or timed-out login attempt."""
    window["-LOGIN-"].update(disabled=False)
    window["-EXIT-"].update(disabled=False)
    window["-USER-"].update(disabled=False)
    window["-PASS-"].update(disabled=False)
    try:
        window["-PASS-"].set_focus()
    except Exception:
        pass
