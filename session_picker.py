"""Interactive session picker — arrow-key navigable, paginated list in the terminal."""

import platform
import sys

_IS_WINDOWS = platform.system() == "Windows"
if _IS_WINDOWS:
    import msvcrt
else:
    import tty
    import termios

from rich.console import Console
from rich.text import Text

from session_store import SessionMeta, list_sessions, load_session


def _read_key() -> str:
    """Read a single keypress, returning a normalised name.

    Returns one of: 'up', 'down', 'enter', 'q', or the character itself.
    """
    if _IS_WINDOWS:
        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            return "enter"
        if ch in ("\x00", "\xe0"):  # special key prefix
            ch2 = msvcrt.getwch()
            if ch2 == "H":
                return "up"
            if ch2 == "P":
                return "down"
            return ""
        if ch == "\x1b":
            return "q"
        return ch.lower()
    else:
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            ch = sys.stdin.read(1)
            if ch == "\r" or ch == "\n":
                return "enter"
            if ch == "\x1b":
                ch2 = sys.stdin.read(1)
                if ch2 == "[":
                    ch3 = sys.stdin.read(1)
                    if ch3 == "A":
                        return "up"
                    if ch3 == "B":
                        return "down"
                return "q"
            return ch.lower()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)


class _PickerItem:
    """One row in the picker."""
    def __init__(self, label: str, style: str = "", meta: SessionMeta | None = None, action: str = ""):
        self.label = label
        self.style = style
        self.meta = meta
        self.action = action  # "new", "load", "more", "quit"


def pick_session() -> tuple[str, dict | None]:
    """Show the interactive session picker.

    Returns:
        ("new", None)          — user chose to start a new session
        ("load", session_dict) — user chose an existing session (full data loaded)
        ("quit", None)         — user pressed q to quit
    """
    console = Console()
    page = 0
    page_size = 10

    while True:
        sessions, has_more = list_sessions(page=page, page_size=page_size)

        # Build the item list
        items: list[_PickerItem] = []
        items.append(_PickerItem("✦  New Session", style="bold bright_green", action="new"))

        for s in sessions:
            # Extract short name from session key (last segment after ':')
            short = s.session_key.rsplit(":", 1)[-1] if ":" in s.session_key else s.session_key
            preview = s.last_message_preview[:60].replace("\n", " ") if s.last_message_preview else ""
            label = f"   {short} — {s.relative_time()} ({s.message_count} msgs)"
            if preview:
                label += f"  \"{preview}...\""
            items.append(_PickerItem(label, style="white", meta=s, action="load"))

        if has_more:
            items.append(_PickerItem("▾  More...", style="dim cyan", action="more"))

        if page > 0:
            items.append(_PickerItem("▴  Back...", style="dim cyan", action="back"))

        items.append(_PickerItem("✕  Quit", style="dim red", action="quit"))

        selected = 0

        # Render loop
        while True:
            _render(console, items, selected)
            key = _read_key()
            if key == "up":
                selected = max(0, selected - 1)
            elif key == "down":
                selected = min(len(items) - 1, selected + 1)
            elif key == "enter":
                item = items[selected]
                if item.action == "new":
                    _clear(console)
                    return ("new", None)
                elif item.action == "load":
                    _clear(console)
                    data = load_session(item.meta.filepath)
                    data["_filepath"] = item.meta.filepath
                    return ("load", data)
                elif item.action == "more":
                    page += 1
                    break  # rebuild items for next page
                elif item.action == "back":
                    page = max(0, page - 1)
                    break
                elif item.action == "quit":
                    _clear(console)
                    return ("quit", None)
            elif key == "q":
                _clear(console)
                return ("quit", None)


def _render(console: Console, items: list[_PickerItem], selected: int):
    """Render the picker to the terminal."""
    console.clear()
    console.print()
    console.print("  [bold bright_cyan]◆ K2 Sessions[/bold bright_cyan]", highlight=False)
    console.print("  [dim]↑↓ navigate  ·  Enter select  ·  q quit[/dim]", highlight=False)
    console.print("  [dim]━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━[/dim]", highlight=False)
    console.print()

    for i, item in enumerate(items):
        if i == selected:
            pointer = " ▸ "
            line = Text(f"{pointer}{item.label}")
            line.stylize("bold reverse")
        else:
            pointer = "   "
            line = Text(f"{pointer}{item.label}")
            line.stylize(item.style)
        console.print(line, highlight=False)

    console.print()


def _clear(console: Console):
    """Clear the picker display."""
    console.clear()
