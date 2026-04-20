"""K2 Tool Framework — base class, registry, and dispatcher."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

import config


# ── Base class ────────────────────────────────────────────────────────────

@dataclass
class ToolResult:
    output: str
    success: bool = True
    needs_approval: bool = False  # set by dispatcher, not tool


class Tool:
    """Base class for all K2 tools."""

    name: str = ""
    description: str = ""
    read_only: bool = True  # read-only tools auto-approve

    def is_read_only(self, params: dict[str, Any]) -> bool:
        """Check if a specific invocation is read-only. Override for dynamic tools like git."""
        return self.read_only

    def execute(self, params: dict[str, Any]) -> ToolResult:
        raise NotImplementedError


# ── Registry ──────────────────────────────────────────────────────────────

_registry: dict[str, Tool] = {}

# Common aliases the AI might use instead of the canonical tool names
_ALIASES: dict[str, str] = {
    "write": "file_write",
    "read": "file_read",
    "edit": "file_edit",
    "list": "file_list",
    "ls": "file_list",
    "grep": "search",
    "find": "glob",
    "line_edit": "file_line_edit",
    "run": "terminal",
    "bash": "terminal",
    "shell": "terminal",
    "exec": "terminal",
    "cmd": "terminal",
    # New tool aliases
    "curl": "http_request",
    "fetch": "web_fetch",
    "http": "http_request",
    "request": "http_request",
    "python": "python_exec",
    "py": "python_exec",
    "repl": "python_exec",
    "compare": "diff",
    "jq": "json_query",
    "json": "json_query",
}


def register(tool: Tool):
    _registry[tool.name] = tool


def get_tool(name: str) -> Tool | None:
    canonical = _ALIASES.get(name, name)
    return _registry.get(canonical)


def all_tools() -> dict[str, Tool]:
    return dict(_registry)


# ── Parsing ───────────────────────────────────────────────────────────────

# Format 1: ```tool:<name>\n{json}\n```
_TOOL_BLOCK_RE = re.compile(
    r"```tool:(\w+)\s*\n(.*?)```",
    re.DOTALL,
)

# Format 2: ```run\n<command>\n```  (legacy)
_RUN_BLOCK_RE = re.compile(
    r"```run\s*\n(.*?)```",
    re.DOTALL,
)

# Format 2b: unclosed ```run block — agent started fenced block but never closed it
# Captures everything after ```run until end of string
_RUN_BLOCK_UNCLOSED_RE = re.compile(
    r"```run\s*\n(.+)",
    re.DOTALL,
)

# Format 1b: unclosed ```tool:<name> block
_TOOL_BLOCK_UNCLOSED_RE = re.compile(
    r"```tool:(\w+)\s*\n(.+)",
    re.DOTALL,
)

# Format 3: XML-style <invoke name="tool"><parameter name="key">value</parameter></invoke>
#   Also matches: <tool_call>, <function_call>, <tool_use>, <invoke>, etc.
_XML_INVOKE_RE = re.compile(
    r"<(?:antml:)?invoke\s+name=[\"'](\w+)[\"']\s*>(.*?)</(?:antml:)?invoke>",
    re.DOTALL,
)
_XML_PARAM_RE = re.compile(
    r'<(?:antml:)?parameter\s+name=["\']([^"\']+)["\']\s*>(.*?)</(?:antml:)?param' + r'eter>',
    re.DOTALL,
)
# Alternate wrapper: <tool_call name="...">...</tool_call>
_XML_TOOLCALL_RE = re.compile(
    r"<(?:tool_call|function_call|tool_use)\s+name=[\"'](\w+)[\"']\s*>(.*?)</(?:tool_call|function_call|tool_use)>",
    re.DOTALL,
)


@dataclass
class ToolCall:
    name: str
    params: dict[str, Any]
    raw_block: str  # original matched text for removal/display


def _strip_tool_blocks(text: str) -> str:
    """Remove all tool invocation blocks from text for clean display."""
    cleaned = _TOOL_BLOCK_RE.sub("", text)
    cleaned = _RUN_BLOCK_RE.sub("", cleaned)
    cleaned = _XML_INVOKE_RE.sub("", cleaned)
    cleaned = _XML_TOOLCALL_RE.sub("", cleaned)
    # Remove stray wrapper tags like <function_calls>, </minimax:tool_call>, etc.
    cleaned = re.sub(r"</?[\w:]+_?(?:calls?|function_calls?|tool_use)>", "", cleaned)
    return cleaned.strip()


# Regex to strip XML tags that may bleed into fenced blocks
_XML_TAG_JUNK_RE = re.compile(
    r"</?\s*(?:antml:)?(?:invoke|parameter|function_calls?|tool_call|tool_use)[^>]*>",
    re.IGNORECASE,
)


def _sanitize_command(cmd: str) -> str:
    """Clean up a shell command extracted from a run block.

    Strips XML tag garbage that the agent sometimes mixes in.
    """
    # Strip XML tags
    cleaned = _XML_TAG_JUNK_RE.sub("", cmd)
    # Strip stray XML wrapper lines
    cleaned = re.sub(r"</?[\w:]+>", "", cleaned)
    # Collapse resulting blank lines
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _rewrite_shell_to_tool(cmd: str) -> ToolCall | None:
    """Detect shell commands that should be native tool calls and rewrite them.

    Returns a ToolCall if the command is better served by a built-in tool,
    or None to let it run as a shell command.
    """
    stripped = cmd.strip()

    # Detect: Get-Content / cat / type used to read files → file_read
    m = re.match(
        r"""(?:Get-Content|cat|type)\s+['"]?([^'"|\n]+?)['"]?\s*$""",
        stripped, re.IGNORECASE,
    )
    if m:
        return ToolCall(
            name="file_read",
            params={"path": m.group(1).strip()},
            raw_block=cmd,
        )

    # Detect: Get-Content with Select-Object line range → file_read with lines
    m = re.match(
        r"""(?:Get-Content|cat|type)\s+['"]?([^'"|\n]+?)['"]?\s*\|\s*Select-Object\s+-Index\s+\(?(\d+)\)?""",
        stripped, re.IGNORECASE,
    )
    if m:
        line = int(m.group(2)) + 1  # Select-Object -Index is 0-based
        return ToolCall(
            name="file_read",
            params={"path": m.group(1).strip(), "start_line": line, "end_line": line},
            raw_block=cmd,
        )

    # Detect: powershell -Command "Get-Content ..." wrapper → unwrap and retry
    m = re.match(
        r"""powershell\s+(?:-NoProfile\s+)?-Command\s+["'](.+?)["']\s*$""",
        stripped, re.IGNORECASE,
    )
    if m:
        inner = m.group(1)
        return _rewrite_shell_to_tool(inner)

    return None


def parse_tool_calls(text: str) -> list[ToolCall]:
    """Extract tool invocations from agent response text.

    Supports three formats:
      1) ```tool:<name>\n{json params}\n```
      2) ```run\n<command>\n```  (legacy, mapped to 'terminal' tool)
      3) <invoke name="tool"><parameter name="key">value</parameter></invoke>  (XML)
    """
    calls: list[ToolCall] = []

    # Format 1: fenced tool blocks
    for m in _TOOL_BLOCK_RE.finditer(text):
        name = m.group(1)
        body = m.group(2).strip()
        try:
            params = json.loads(body) if body else {}
        except json.JSONDecodeError:
            params = {"_raw": body}
        calls.append(ToolCall(name=name, params=params, raw_block=m.group(0)))

    # Format 2: legacy run blocks
    for m in _RUN_BLOCK_RE.finditer(text):
        cmd = m.group(1).strip()
        if cmd:
            # Sanitize XML garbage that may have bled in
            cmd = _sanitize_command(cmd)
            if not cmd:
                continue

            # Check if this shell command should be a native tool call instead
            rewrite = _rewrite_shell_to_tool(cmd)
            if rewrite:
                calls.append(rewrite)
            else:
                calls.append(ToolCall(
                    name="terminal",
                    params={"command": cmd},
                    raw_block=m.group(0),
                ))

    # Format 3: XML invoke blocks
    for m in _XML_INVOKE_RE.finditer(text):
        tool_name = m.group(1)
        body = m.group(2)
        params = {}
        for pm in _XML_PARAM_RE.finditer(body):
            key = pm.group(1).strip()
            val = pm.group(2).strip()
            # Try to parse as JSON value (numbers, bools)
            try:
                params[key] = json.loads(val)
            except (json.JSONDecodeError, ValueError):
                params[key] = val
        calls.append(ToolCall(name=tool_name, params=params, raw_block=m.group(0)))

    # Format 4: alternate XML wrappers (<tool_call>, <function_call>, <tool_use>)
    for m in _XML_TOOLCALL_RE.finditer(text):
        tool_name = m.group(1)
        body = m.group(2)
        params = {}
        for pm in _XML_PARAM_RE.finditer(body):
            key = pm.group(1).strip()
            val = pm.group(2).strip()
            try:
                params[key] = json.loads(val)
            except (json.JSONDecodeError, ValueError):
                params[key] = val
        calls.append(ToolCall(name=tool_name, params=params, raw_block=m.group(0)))

    # ── Fallback: unclosed fenced blocks ──────────────────────────────────
    # The agent sometimes opens ```run or ```tool:X but ends with XML junk
    # instead of closing ```.  The primary regexes above won't match these.
    # Only try if we found nothing so far to avoid double-parsing.
    if not calls:
        # Unclosed ```tool:<name> block
        for m in _TOOL_BLOCK_UNCLOSED_RE.finditer(text):
            name = m.group(1)
            body = _sanitize_command(m.group(2))
            if not body:
                continue
            try:
                params = json.loads(body) if body else {}
            except json.JSONDecodeError:
                params = {"_raw": body}
            calls.append(ToolCall(name=name, params=params, raw_block=m.group(0)))

        # Unclosed ```run block
        for m in _RUN_BLOCK_UNCLOSED_RE.finditer(text):
            cmd = _sanitize_command(m.group(1))
            if not cmd:
                continue
            rewrite = _rewrite_shell_to_tool(cmd)
            if rewrite:
                calls.append(rewrite)
            else:
                calls.append(ToolCall(
                    name="terminal",
                    params={"command": cmd},
                    raw_block=m.group(0),
                ))

    return calls


# ── Path security ─────────────────────────────────────────────────────────

def safe_path(path: str) -> str:
    """Resolve a path and ensure it's within the workspace root.

    Raises ValueError if the path escapes the sandbox.
    """
    import os
    resolved = os.path.realpath(os.path.join(config.WORKSPACE_ROOT, path))
    root = os.path.realpath(config.WORKSPACE_ROOT)

    if config.ALLOWED_DIRECTORIES:
        allowed = [os.path.realpath(d) for d in config.ALLOWED_DIRECTORIES]
        if not any(resolved.startswith(d) for d in allowed):
            raise ValueError(f"Path '{path}' is outside allowed directories")
    else:
        if not resolved.startswith(root):
            raise ValueError(f"Path '{path}' escapes workspace root")

    return resolved


# ── Auto-register built-in tools on import ────────────────────────────────

def _load_builtins():
    from tools import file_ops, terminal, git_ops, search  # noqa: F401
    from tools import http_request, python_exec, diff, web_fetch, tree, json_query  # noqa: F401


_load_builtins()
