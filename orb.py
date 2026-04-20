"""Fullscreen pulsating orb display for both text and voice modes.

TEXT mode:  fullscreen chat log with input line at the bottom (no orb graphic).
VOICE mode: large orb centred, status + transcript below.
Keyboard input is captured via msvcrt (Windows) so we don't fight Rich Live.
"""

import math
import os
import platform
import re
import sys
import time
_IS_WINDOWS = platform.system() == "Windows"
if _IS_WINDOWS:
    import msvcrt
else:
    import tty
    import termios
    import select
import shutil
import textwrap
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.text import Text

# ── Orb characters ──────────────────────────────────────────────────────
_FULL = "\u2588"   # █
_DARK = "\u2593"   # ▓
_MED  = "\u2592"   # ▒
_LITE = "\u2591"   # ░

# ── Message roles → visual config ──────────────────────────────────────
_ROLE_CONFIG = {
    "You":  {"icon": "›", "label_style": "bold bright_white",   "text_style": "white",          "accent": "bright_green"},
    "K2":   {"icon": "◆", "label_style": "bold bright_cyan",    "text_style": "bright_cyan",    "accent": "bright_cyan"},
    "sys":  {"icon": "•", "label_style": "bold yellow",         "text_style": "yellow",         "accent": "dim yellow"},
    "tool": {"icon": "⚡","label_style": "bold bright_yellow",  "text_style": "dim white",      "accent": "dim yellow"},
    "dbg":  {"icon": "⊙", "label_style": "dim magenta",        "text_style": "dim magenta",    "accent": "dim magenta"},
}
_DEFAULT_ROLE = {"icon": "·", "label_style": "white", "text_style": "white", "accent": "white"}


@dataclass
class ChatMessage:
    """A single chat message with metadata."""
    role: str
    text: str
    style: str          # legacy style (fallback)
    timestamp: float = field(default_factory=time.time)


class OrbState:
    """Thread-safe state shared between the render thread and the app."""
    # phases
    LISTENING    = "listening"
    SPEAKING_IN  = "speaking_in"
    PROCESSING   = "processing"
    SPEAKING_OUT = "speaking_out"
    TEXT_IDLE     = "text_idle"
    TEXT_THINKING = "text_thinking"
    TEXT_SPEAKING = "text_speaking"

    def __init__(self):
        self._lock = threading.Lock()
        self.phase = self.TEXT_IDLE
        self.energy = 0.0
        self.status_text = ""
        self.transcript = ""
        self.response = ""
        self._start_time = time.time()
        # Chat log — rich message objects
        self.messages: deque[ChatMessage] = deque(maxlen=200)
        # Keyboard input buffer (for text mode)
        self.input_buffer = ""
        self.cursor_pos = 0          # cursor position within input_buffer
        self.show_input = True
        self.scroll_offset = 0
        # Input history (for up/down arrow recall)
        self.input_history: list[str] = []
        self.history_index = -1      # -1 = not browsing history
        self._stashed_input = ""     # stash current input when browsing history
        # Extra UI state
        self.session_key = ""        # current session key for status bar
        self.auto_approve = False    # whether auto-approve is on

    # ── setters ──────────────────────────────────────────────────────
    def set_phase(self, phase: str, status: str = ""):
        with self._lock:
            self.phase = phase
            if status:
                self.status_text = status

    def set_energy(self, energy: float):
        with self._lock:
            self.energy = min(1.0, max(0.0, energy))

    def set_transcript(self, text: str):
        with self._lock:
            self.transcript = text

    def set_response(self, text: str):
        with self._lock:
            self.response = text[:200] + ("..." if len(text) > 200 else "")

    def add_message(self, role: str, text, style: str = "white"):
        if not isinstance(text, str):
            text = str(text)
        with self._lock:
            self.messages.append(ChatMessage(role=role, text=text, style=style))
            self.scroll_offset = 0  # auto-scroll to bottom on new message

    def scroll_up(self, n=1):
        with self._lock:
            self.scroll_offset += n

    def scroll_down(self, n=1):
        with self._lock:
            self.scroll_offset = max(0, self.scroll_offset - n)

    def set_input(self, buf: str, cursor: int | None = None):
        with self._lock:
            self.input_buffer = buf
            self.cursor_pos = cursor if cursor is not None else len(buf)

    def snapshot(self):
        with self._lock:
            return {
                "phase": self.phase,
                "energy": self.energy,
                "status_text": self.status_text,
                "transcript": self.transcript,
                "response": self.response,
                "elapsed": time.time() - self._start_time,
                "messages": list(self.messages),
                "input_buffer": self.input_buffer,
                "cursor_pos": self.cursor_pos,
                "show_input": self.show_input,
                "scroll_offset": self.scroll_offset,
                "session_key": self.session_key,
                "auto_approve": self.auto_approve,
            }


# ── rendering helpers ────────────────────────────────────────────────────

def _draw_orb(snap: dict, width: int, orb_h: int) -> list[Text]:
    """Return *orb_h* Rich Text lines representing the orb."""
    phase  = snap["phase"]
    energy = snap["energy"]
    elapsed = snap["elapsed"]

    pulse = (math.sin(elapsed * 2.5) + 1.0) / 2.0
    max_r = min(width // 4, orb_h // 2 - 1)
    max_r = max(max_r, 3)

    # radius & pulse modifier per phase
    if phase == OrbState.SPEAKING_IN:
        radius = max_r * 0.5 + (max_r * 0.5) * energy
        pmod = 0.1
    elif phase == OrbState.SPEAKING_OUT:
        radius = max_r * (0.6 + 0.3 * pulse)
        pmod = 0.3
    elif phase in (OrbState.PROCESSING, OrbState.TEXT_THINKING):
        radius = max_r * (0.35 + 0.1 * pulse)
        pmod = 0.15
    elif phase == OrbState.TEXT_SPEAKING:
        radius = max_r * (0.5 + 0.2 * pulse)
        pmod = 0.25
    elif phase == OrbState.TEXT_IDLE:
        slow = (math.sin(elapsed * 1.2) + 1.0) / 2.0
        radius = max_r * (0.3 + 0.1 * slow)
        pmod = 0.08
    else:  # LISTENING
        radius = max_r * (0.4 + 0.15 * pulse)
        pmod = 0.2

    # colours
    if phase == OrbState.SPEAKING_OUT:
        cc, mc, ec, gc = "bright_cyan", "cyan", "dark_cyan", "blue"
    elif phase in (OrbState.PROCESSING, OrbState.TEXT_THINKING):
        cc, mc, ec, gc = "bright_yellow", "yellow", "dark_goldenrod", "yellow"
    elif phase == OrbState.TEXT_SPEAKING:
        cc, mc, ec, gc = "bright_cyan", "cyan", "dark_cyan", "blue"
    else:
        cc, mc, ec, gc = "bright_green", "green", "dark_green", "green"

    cx = width // 2
    cy = orb_h // 2
    lines: list[Text] = []
    for y in range(orb_h):
        row = Text()
        for x in range(width):
            dx = (x - cx) / 2.0
            dy = y - cy
            d = math.sqrt(dx * dx + dy * dy)
            rw = math.sin(d * 0.8 - elapsed * 3.0) * pmod
            if d < radius * 0.4:
                row.append(_FULL, style=f"bold {cc}")
            elif d < radius * 0.65:
                row.append(_DARK, style=mc)
            elif d < radius * 0.85 + rw:
                row.append(_MED, style=ec)
            elif d < radius * 1.0 + rw * 2:
                row.append(_LITE, style=f"dim {gc}")
            else:
                row.append(" ")
        lines.append(row)
    return lines


def _format_time(ts: float) -> str:
    """Format a timestamp as HH:MM."""
    dt = datetime.fromtimestamp(ts)
    return dt.strftime("%H:%M")


# Shared off-screen console for rendering Markdown to Text objects.
_md_console = Console(file=open(os.devnull, "w"), force_terminal=True, color_system="truecolor")


def _render_markdown_lines(text: str, width: int, indent: str = "   ") -> list[Text]:
    """Render markdown text via Rich and return a list of indented Text lines."""
    md = Markdown(text, code_theme="monokai")
    _md_console.width = max(20, width - len(indent))
    with _md_console.capture() as cap:
        _md_console.print(md, end="")
    rendered = Text.from_ansi(cap.get())
    lines: list[Text] = []
    for line in rendered.split(allow_blank=True):
        indented = Text(indent)
        indented.append_text(line)
        lines.append(indented)
    return lines


def _wrap_message(msg: ChatMessage, w: int) -> list[tuple]:
    """Word-wrap a single ChatMessage into display lines.

    Returns list of 4-tuples: (content, style, line_type, role).
    For K2 markdown lines the tuple is (Text_obj, "", "md", "K2").
    User messages are left-aligned; K2 messages are right-aligned.
    """
    cfg = _ROLE_CONFIG.get(msg.role, _DEFAULT_ROLE)
    icon = cfg["icon"]
    label_style = cfg["label_style"]
    text_style = cfg["text_style"]
    accent = cfg["accent"]
    is_agent = msg.role == "K2"
    role = msg.role

    ts = _format_time(msg.timestamp)

    if is_agent:
        # ── Right-aligned agent messages ─────────────────────────────
        # Header: right-aligned  "12:34  K2 ◆"
        header_text = f"{ts}  {msg.role} {icon}"
        pad = max(0, w - len(header_text) - 1)
        header_t = Text(" " * pad)
        header_t.append(f"{ts}  ", style="dim")
        header_t.append(f"{msg.role} {icon}", style=label_style)
        lines: list[tuple] = [(header_t, "", "header", role)]

        # Render markdown into ~60% of terminal width, right-aligned
        bubble_w = max(30, int(w * 0.6))
        md_lines = _render_markdown_lines(msg.text, bubble_w, indent="  ")
        for tobj in md_lines:
            plain_len = len(tobj.plain.rstrip())
            pad_needed = max(0, w - plain_len - 1)
            padded = Text(" " * pad_needed)
            padded.append_text(tobj)
            lines.append((padded, "", "md", role))
        return lines

    # ── Left-aligned user / system messages ──────────────────────────
    # Header: "▏ › You  12:34"
    header_t = Text()
    header_t.append("\u258f ", style=accent)
    header_t.append(f"{icon} {msg.role}", style=label_style)
    header_t.append(f"  {ts}", style="dim")
    lines: list[tuple] = [(header_t, "", "header", role)]

    indent = "\u258f   "  # accent bar + space indent for body lines
    indent_plain = 4      # visual width of indent

    # User messages use ~60% width; system/tool use full width
    if msg.role == "You":
        content_width = max(20, int(w * 0.6) - indent_plain)
    else:
        content_width = max(20, w - indent_plain - 1)
    paragraphs = msg.text.replace("\r", "").split("\n")
    for para in paragraphs:
        if not para.strip():
            line_t = Text()
            line_t.append("\u258f", style=accent)
            lines.append((line_t, "", "blank", role))
            continue
        wrapped = textwrap.wrap(para, width=content_width,
                                break_long_words=True,
                                break_on_hyphens=False)
        if not wrapped:
            wrapped = [""]
        for wl in wrapped:
            line_t = Text()
            line_t.append("\u258f   ", style=accent)
            line_t.append(wl, style=text_style)
            lines.append((line_t, "", "body", role))

    return lines


# ── Message rendering cache ──────────────────────────────────────────────
_msg_cache_key: tuple = ()          # (msg_count, last_msg_timestamp, terminal_width)
_msg_cache_lines: list[tuple] = []  # cached rendered lines


def _make_frame(st: OrbState) -> Text:
    global _msg_cache_key, _msg_cache_lines
    snap = st.snapshot()
    tw = shutil.get_terminal_size((80, 24))
    w, h = tw.columns, tw.lines
    phase = snap["phase"]
    is_text = phase in (OrbState.TEXT_IDLE, OrbState.TEXT_THINKING, OrbState.TEXT_SPEAKING)

    out = Text()

    if is_text:
        # ── TEXT mode layout ─────────────────────────────────────────
        # Row budget: status_bar(1) + separator(1) + chat(variable) + separator(1) + input(1)
        reserved = 4
        chat_rows = h - reserved

        # ── Status bar ───────────────────────────────────────────────
        # Left: phase icon + status   Center: session key   Right: mode badges
        if phase == OrbState.TEXT_THINKING:
            # Animated dots
            dots = "." * (int(snap["elapsed"] * 2) % 4)
            icon, dflt_status = "◇", f"Thinking{dots}"
            status_style = "bold bright_yellow on color(235)"
        elif phase == OrbState.TEXT_SPEAKING:
            icon, dflt_status = "◈", "Speaking..."
            status_style = "bold bright_cyan on color(235)"
        else:
            icon, dflt_status = "◆", "Ready"
            status_style = "bold bright_green on color(235)"

        status = snap["status_text"] or dflt_status
        left = f" {icon} {status}"

        # Session key (centered region)
        sk = snap.get("session_key", "")
        if sk:
            short_sk = sk.rsplit(":", 1)[-1] if ":" in sk else sk
            center = f"[{short_sk}]"
        else:
            center = ""

        # Right badges
        badges = []
        if snap.get("auto_approve"):
            badges.append("AUTO")
        badges.append("TEXT")
        right = " ".join(badges) + " "

        # Compose the status bar
        center_space = w - len(left) - len(right)
        if center and center_space > len(center) + 4:
            pad_left = (center_space - len(center)) // 2
            pad_right = center_space - len(center) - pad_left
            bar = left + " " * pad_left + center + " " * pad_right + right
        else:
            bar = left + " " * max(0, w - len(left) - len(right)) + right
        out.append(bar[:w], style=status_style)
        out.append("\n")

        # ── Top separator ────────────────────────────────────────────
        out.append("─" * w, style="dim color(238)")
        out.append("\n")

        # ── Chat log (word-wrapped + scrollable) ─────────────────────
        visible = chat_rows - 1

        # Build rendered lines from messages (cached to avoid re-rendering markdown every frame)
        msgs = snap["messages"]
        cache_key = (len(msgs), msgs[-1].timestamp if msgs else 0, w)
        if cache_key != _msg_cache_key:
            all_chat_lines: list[tuple] = []
            prev_role = None
            for msg in msgs:
                if prev_role is not None and (msg.role != prev_role or msg.role in ("sys", "tool")):
                    all_chat_lines.append(("", "", "sep", ""))
                wrapped = _wrap_message(msg, w)
                all_chat_lines.extend(wrapped)
                prev_role = msg.role
            _msg_cache_key = cache_key
            _msg_cache_lines = all_chat_lines
        all_chat_lines = _msg_cache_lines

        total = len(all_chat_lines)
        scroll = min(snap.get("scroll_offset", 0), max(0, total - visible))
        end = total - scroll
        start = max(0, end - visible)
        display_lines = all_chat_lines[start:end]

        for text_content, sty, ltype, role in display_lines:
            if ltype == "sep":
                out.append("\n")
            elif ltype == "md":
                out.append_text(text_content)
                out.append("\n")
            elif ltype in ("header", "body", "blank"):
                if isinstance(text_content, Text):
                    out.append_text(text_content)
                else:
                    out.append(str(text_content), style=sty)
                out.append("\n")
            else:
                out.append("\n")
        # Fill remaining space
        for _ in range(visible - len(display_lines)):
            out.append("\n")

        # Scroll indicator
        if scroll > 0:
            hint = f" ↓ {scroll} more lines "
            pad = max(0, (w - len(hint)) // 2)
            out.append(" " * pad)
            out.append(hint, style="bold on bright_black white")
            out.append("\n")
        elif total > visible:
            # Show position indicator
            pos = f" {start + 1}–{end}/{total} "
            pad = max(0, w - len(pos))
            out.append(" " * pad)
            out.append(pos, style="dim bright_black")
            out.append("\n")
        else:
            out.append("\n")

        # ── Bottom separator + input ─────────────────────────────────
        if snap["show_input"]:
            # Separator
            out.append("─" * w, style="dim color(238)")
            # Input line
            prefix = " › "
            cursor_ch = "▌"
            buf = snap["input_buffer"]
            cpos = snap.get("cursor_pos", len(buf))
            cpos = max(0, min(cpos, len(buf)))
            mx = w - len(prefix) - 2
            if len(buf) > mx:
                if cpos <= mx // 2:
                    vis_start = 0
                elif cpos >= len(buf) - mx // 2:
                    vis_start = len(buf) - mx
                else:
                    vis_start = cpos - mx // 2
                vis_start = max(0, vis_start)
                vis_buf = buf[vis_start:vis_start + mx]
                vis_cursor = cpos - vis_start
            else:
                vis_buf = buf
                vis_cursor = cpos
            out.append(prefix, style="bold bright_green")
            out.append(vis_buf[:vis_cursor], style="white")
            if vis_cursor < len(vis_buf):
                out.append(vis_buf[vis_cursor], style="on bright_green black")
                out.append(vis_buf[vis_cursor + 1:], style="white")
            else:
                out.append(cursor_ch, style="bold bright_green")
    else:
        # ── VOICE mode layout: big orb + status + transcript ─────────
        orb_h = max(6, h - 5)
        orb_lines = _draw_orb(snap, w, orb_h)
        for ln in orb_lines:
            out.append_text(ln); out.append("\n")

        icons = {
            OrbState.LISTENING: ("🎙", "Listening..."),
            OrbState.SPEAKING_IN: ("🗣", "Hearing you..."),
            OrbState.PROCESSING: ("⏳", "Processing..."),
            OrbState.SPEAKING_OUT: ("🔊", "Speaking..."),
        }
        icon, dflt = icons.get(phase, ("●", ""))
        status = snap["status_text"] or dflt
        sl = f" {icon}  {status} "
        pad = max(0, (w - len(sl)) // 2)
        sty = "bold bright_cyan" if phase == OrbState.SPEAKING_OUT else "bold bright_green"
        out.append(" " * pad); out.append(sl, style=sty); out.append("\n")

        if snap["transcript"]:
            tl = f'You: "{snap["transcript"]}"'
            out.append(" " * max(0, (w - len(tl)) // 2))
            out.append(tl, style="dim white"); out.append("\n")
        if snap["response"]:
            rl = f'K2: "{snap["response"]}"'
            out.append(" " * max(0, (w - len(rl)) // 2))
            out.append(rl, style="dim cyan")

    return out


# ── OrbDisplay ───────────────────────────────────────────────────────────

class OrbDisplay:
    """Always-on fullscreen orb with keyboard capture."""

    def __init__(self):
        self.state = OrbState()
        self._console = Console()
        self._running = False
        self._render_thread: threading.Thread | None = None
        self._input_thread: threading.Thread | None = None
        self._input_callback = None   # (line: str) -> None
        self._input_buffer = ""
        self._live: Live | None = None

    def start(self, input_callback=None):
        """Launch the orb. *input_callback(line)* fires on each Enter press."""
        self._running = True
        self._input_callback = input_callback
        self._input_buffer = ""
        self.state.set_input("")
        self.state._start_time = time.time()
        self._render_thread = threading.Thread(target=self._render_loop, daemon=True)
        self._render_thread.start()
        self._input_thread = threading.Thread(target=self._key_loop, daemon=True)
        self._input_thread.start()

    def stop(self):
        self._running = False
        if self._render_thread:
            self._render_thread.join(timeout=2)
            self._render_thread = None
        self._input_thread = None

    # ── render ───────────────────────────────────────────────────────
    def _render_loop(self):
        self._console.clear()
        is_voice = self.state.phase in (
            OrbState.LISTENING, OrbState.SPEAKING_IN,
            OrbState.PROCESSING, OrbState.SPEAKING_OUT,
        )
        with Live(
            _make_frame(self.state),
            console=self._console,
            refresh_per_second=15,
            transient=True,
            screen=is_voice,
        ) as live:
            self._live = live
            _last_msg_count = 0
            while self._running:
                try:
                    live.update(_make_frame(self.state))
                except Exception as e:
                    try:
                        self.state.add_message("sys", f"Render error: {e}", "red")
                    except Exception:
                        pass
                # Adaptive FPS: 15 during activity, 4 when idle
                snap = self.state.snapshot()
                is_active = snap["phase"] not in (OrbState.TEXT_IDLE,) or len(snap["messages"]) != _last_msg_count
                _last_msg_count = len(snap["messages"])
                time.sleep(1 / 15 if is_active else 1 / 4)
            self._live = None

    # ── keyboard ─────────────────────────────────────────────────────
    def _key_loop(self):
        if _IS_WINDOWS:
            self._key_loop_windows()
        else:
            self._key_loop_unix()

    def _key_loop_windows(self):
        while self._running:
            if not msvcrt.kbhit():
                time.sleep(0.02)
                continue
            try:
                ch = msvcrt.getwch()
            except Exception:
                continue
            # Windows special-key prefix (\xe0 = arrows/nav, \x00 = function keys)
            if ch in ("\xe0", "\x00"):
                try:
                    ch2 = msvcrt.getwch()
                except Exception:
                    continue
                self._handle_special_win(ch2)
            else:
                self._handle_key(ch)

    def _key_loop_unix(self):
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while self._running:
                if select.select([sys.stdin], [], [], 0.02)[0]:
                    try:
                        ch = os.read(fd, 1).decode("utf-8", errors="replace")
                    except Exception:
                        continue
                    if ch == "\x1b":
                        seq = ""
                        while select.select([sys.stdin], [], [], 0.05)[0]:
                            try:
                                seq += os.read(fd, 1).decode("utf-8", errors="replace")
                            except Exception:
                                break
                        self._handle_escape_unix(seq)
                    else:
                        self._handle_key(ch)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    # ── Unix escape sequences → nav actions ──────────────────────────
    def _handle_escape_unix(self, seq: str):
        _map = {
            "[A": "up", "[B": "down", "[C": "right", "[D": "left",
            "[H": "home", "[F": "end",
            "[1;5C": "ctrl_right", "[1;5D": "ctrl_left",
            "[1;5A": "ctrl_up", "[1;5B": "ctrl_down",
            "[5~": "page_up", "[6~": "page_down", "[3~": "delete",
        }
        action = _map.get(seq)
        if action:
            self._do_nav(action)

    # ── Windows special key codes → nav actions ──────────────────────
    def _handle_special_win(self, ch2: str):
        _map = {
            "H": "up", "P": "down", "K": "left", "M": "right",
            "G": "home", "O": "end",
            "s": "ctrl_left", "t": "ctrl_right",
            "\x8d": "ctrl_up", "\x91": "ctrl_down",
            "I": "page_up", "Q": "page_down", "S": "delete",
        }
        action = _map.get(ch2)
        if action:
            self._do_nav(action)

    # ── unified nav action handler ───────────────────────────────────
    def _do_nav(self, action: str):
        buf = self._input_buffer
        pos = self.state.cursor_pos

        if action == "left":
            if pos > 0:
                self.state.set_input(buf, pos - 1)
        elif action == "right":
            if pos < len(buf):
                self.state.set_input(buf, pos + 1)
        elif action == "home":
            self.state.set_input(buf, 0)
        elif action == "end":
            self.state.set_input(buf, len(buf))
        elif action == "ctrl_left":
            p = pos
            while p > 0 and buf[p - 1] == " ":
                p -= 1
            while p > 0 and buf[p - 1] != " ":
                p -= 1
            self.state.set_input(buf, p)
        elif action == "ctrl_right":
            p = pos
            while p < len(buf) and buf[p] != " ":
                p += 1
            while p < len(buf) and buf[p] == " ":
                p += 1
            self.state.set_input(buf, p)
        elif action == "delete":
            if pos < len(buf):
                self._input_buffer = buf[:pos] + buf[pos + 1:]
                self.state.set_input(self._input_buffer, pos)
        elif action == "up":
            # Scroll chat when input is empty, otherwise history
            if not buf:
                self.state.scroll_up(3)
            else:
                self._history_prev()
        elif action == "down":
            if not buf:
                self.state.scroll_down(3)
            else:
                self._history_next()
        elif action in ("ctrl_up", "page_up"):
            self.state.scroll_up(5)
        elif action in ("ctrl_down", "page_down"):
            self.state.scroll_down(5)

    # ── input history ────────────────────────────────────────────────
    def _history_prev(self):
        hist = self.state.input_history
        if not hist:
            return
        idx = self.state.history_index
        if idx == -1:
            self.state._stashed_input = self._input_buffer
            new_idx = len(hist) - 1
        elif idx > 0:
            new_idx = idx - 1
        else:
            return
        self.state.history_index = new_idx
        self._input_buffer = hist[new_idx]
        self.state.set_input(self._input_buffer, len(self._input_buffer))

    def _history_next(self):
        idx = self.state.history_index
        if idx == -1:
            return
        hist = self.state.input_history
        if idx < len(hist) - 1:
            self.state.history_index = idx + 1
            self._input_buffer = hist[idx + 1]
            self.state.set_input(self._input_buffer, len(self._input_buffer))
        else:
            self.state.history_index = -1
            self._input_buffer = self.state._stashed_input
            self.state.set_input(self._input_buffer, len(self._input_buffer))

    # ── printable / control key handler ──────────────────────────────
    def _handle_key(self, ch: str):
        pos = self.state.cursor_pos
        buf = self._input_buffer

        if ch in ("\r", "\n"):                   # Enter
            line = buf.strip()
            self._input_buffer = ""
            self.state.set_input("", 0)
            if line:
                hist = self.state.input_history
                if not hist or hist[-1] != line:
                    hist.append(line)
                    if len(hist) > 100:
                        hist.pop(0)
                self.state.history_index = -1
                if self._input_callback:
                    threading.Thread(target=self._input_callback,
                                     args=(line,), daemon=True).start()
        elif ch in ("\x08", "\x7f"):             # Backspace
            if pos > 0:
                self._input_buffer = buf[:pos - 1] + buf[pos:]
                self.state.set_input(self._input_buffer, pos - 1)
        elif ch == "\x03":                       # Ctrl-C
            if self._input_callback:
                threading.Thread(target=self._input_callback,
                                 args=("/quit",), daemon=True).start()
        elif ch == "\x01":                       # Ctrl-A → Home
            self.state.set_input(buf, 0)
        elif ch == "\x05":                       # Ctrl-E → End
            self.state.set_input(buf, len(buf))
        elif ch == "\x15":                       # Ctrl-U → clear line
            self._input_buffer = ""
            self.state.set_input("", 0)
        elif ch == "\x0b":                       # Ctrl-K → kill to end
            self._input_buffer = buf[:pos]
            self.state.set_input(self._input_buffer, pos)
        elif ch == "\x17":                       # Ctrl-W → delete word back
            p = pos
            while p > 0 and buf[p - 1] == " ":
                p -= 1
            while p > 0 and buf[p - 1] != " ":
                p -= 1
            self._input_buffer = buf[:p] + buf[pos:]
            self.state.set_input(self._input_buffer, p)
        elif ch.isprintable():
            self._input_buffer = buf[:pos] + ch + buf[pos:]
            self.state.set_input(self._input_buffer, pos + 1)
