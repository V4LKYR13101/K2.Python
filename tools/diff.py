"""Diff tool — unified diffs between files or content strings."""

import difflib
import os

import config
from tools import Tool, ToolResult, register, safe_path


class Diff(Tool):
    name = "diff"
    description = "Show unified diff between two files, or between a file and provided content"
    read_only = True

    def execute(self, params):
        file_a = params.get("file_a", "")
        file_b = params.get("file_b", "")
        content_a = params.get("content_a")
        content_b = params.get("content_b")
        context_lines = int(params.get("context", 3))

        # Resolve sources
        label_a, lines_a = self._resolve(file_a, content_a, "a")
        label_b, lines_b = self._resolve(file_b, content_b, "b")

        if lines_a is None:
            return ToolResult(f"Cannot read source A: {label_a}", success=False)
        if lines_b is None:
            return ToolResult(f"Cannot read source B: {label_b}", success=False)

        diff = list(difflib.unified_diff(
            lines_a, lines_b,
            fromfile=label_a, tofile=label_b,
            lineterm="",
            n=context_lines,
        ))

        if not diff:
            return ToolResult("No differences found.")

        output = "\n".join(diff)
        if len(output) > 60_000:
            output = output[:60_000] + "\n... (truncated)"
        return ToolResult(output)

    def _resolve(self, path: str, content: str | None, label: str):
        """Return (label, lines) from a file path or inline content."""
        if content is not None:
            return (f"<{label}>", content.splitlines())
        if path:
            try:
                resolved = safe_path(path)
                with open(resolved, "r", encoding="utf-8", errors="replace") as f:
                    return (path, f.read().splitlines())
            except Exception as e:
                return (str(e), None)
        return (f"<empty {label}>", [])


register(Diff())
