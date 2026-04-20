"""Local session history storage — saves full conversation histories as JSON files."""

import json
import os
import re
import time
from datetime import datetime, timezone
from dataclasses import dataclass


@dataclass
class SessionMeta:
    """Lightweight metadata about a saved session (no messages loaded)."""
    filepath: str
    session_key: str
    created_at: str
    ended_at: str
    message_count: int
    last_message_preview: str

    @property
    def ended_dt(self) -> datetime:
        try:
            return datetime.fromisoformat(self.ended_at)
        except Exception:
            return datetime.min.replace(tzinfo=timezone.utc)

    def relative_time(self) -> str:
        """Human-readable relative time like '2h ago', 'yesterday', '3 days ago'."""
        try:
            ended = datetime.fromisoformat(self.ended_at)
            now = datetime.now(timezone.utc)
            delta = now - ended
            seconds = int(delta.total_seconds())
            if seconds < 60:
                return "just now"
            elif seconds < 3600:
                m = seconds // 60
                return f"{m}m ago"
            elif seconds < 86400:
                h = seconds // 3600
                return f"{h}h ago"
            elif seconds < 172800:
                return "yesterday"
            else:
                d = seconds // 86400
                return f"{d} days ago"
        except Exception:
            return "unknown"


def _sessions_dir() -> str:
    """Return the sessions history directory, creating it if needed."""
    import config
    d = getattr(config, "SESSIONS_DIR", None)
    if not d:
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sessions", "history")
    os.makedirs(d, exist_ok=True)
    return d


def _sanitize_key(session_key: str) -> str:
    """Sanitize a session key for use as a filename component."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", session_key)


def save_session(session_key: str, messages: list[dict], created_at: str | None = None, filepath: str | None = None) -> str:
    """Save a session's full message history to a JSON file. Returns the filepath.

    If *filepath* is given (e.g. a previously-loaded session file), the file is
    overwritten in place instead of creating a new timestamped file.
    """
    now = datetime.now(timezone.utc).isoformat()
    preview = ""
    if messages:
        last = messages[-1]
        text = _extract_text(last)
        preview = text[:100] if text else ""

    # When overwriting, preserve the original created_at from the existing file
    if filepath and os.path.exists(filepath) and not created_at:
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                old = json.load(f)
            created_at = old.get("created_at")
        except Exception:
            pass

    data = {
        "session_key": session_key,
        "created_at": created_at or now,
        "ended_at": now,
        "message_count": len(messages),
        "last_message_preview": preview,
        "messages": messages,
    }

    if not filepath:
        safe_key = _sanitize_key(session_key)
        ts = int(time.time())
        filename = f"{safe_key}_{ts}.json"
        filepath = os.path.join(_sessions_dir(), filename)

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return filepath


def list_sessions(page: int = 0, page_size: int = 10) -> tuple[list[SessionMeta], bool]:
    """List saved sessions sorted by ended_at descending, paginated.

    Returns (sessions_on_page, has_more).
    """
    d = _sessions_dir()
    files = [f for f in os.listdir(d) if f.endswith(".json")]
    metas: list[SessionMeta] = []
    for f in files:
        fp = os.path.join(d, f)
        try:
            with open(fp, "r", encoding="utf-8") as fh:
                header = json.load(fh)
            metas.append(SessionMeta(
                filepath=fp,
                session_key=header.get("session_key", "?"),
                created_at=header.get("created_at", ""),
                ended_at=header.get("ended_at", ""),
                message_count=header.get("message_count", 0),
                last_message_preview=header.get("last_message_preview", ""),
            ))
        except Exception:
            continue

    metas.sort(key=lambda m: m.ended_at, reverse=True)
    start = page * page_size
    end = start + page_size
    page_items = metas[start:end]
    has_more = end < len(metas)
    return page_items, has_more


def load_session(filepath: str) -> dict:
    """Load a full session (with messages) from a JSON file."""
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def delete_session(filepath: str):
    """Delete a saved session file."""
    if os.path.exists(filepath):
        os.remove(filepath)


def _extract_text(msg: dict) -> str:
    """Extract displayable text from a message dict."""
    content = msg.get("content", msg.get("text", ""))
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts).strip()
    return str(content).strip()
