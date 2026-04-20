"""File operation tools — read, write, edit, list."""

import os

import config
from tools import Tool, ToolResult, register, safe_path


def _push_undo(path: str):
    """Backup file before modifying — imports push_undo from main lazily."""
    try:
        from main import push_undo
        push_undo(path)
    except ImportError:
        pass


class FileRead(Tool):
    name = "file_read"
    description = "Read file contents"
    read_only = True

    def execute(self, params):
        path = safe_path(params.get("path", ""))
        start = params.get("start_line")
        end = params.get("end_line")

        if not os.path.isfile(path):
            return ToolResult(f"File not found: {path}", success=False)

        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except Exception as e:
            return ToolResult(f"Read error: {e}", success=False)

        total = len(lines)
        if start is not None or end is not None:
            s = max(0, (int(start) - 1)) if start else 0
            e = int(end) if end else total
            lines = lines[s:e]
            header = f"[{path}] lines {s+1}-{min(e, total)} of {total}\n"
        else:
            header = f"[{path}] {total} lines\n"

        content = "".join(lines)
        # Truncate very large reads
        if len(content) > 60_000:
            content = content[:60_000] + "\n... (truncated)"
        return ToolResult(header + content)


class FileWrite(Tool):
    name = "file_write"
    description = "Write or create a file"
    read_only = False

    def execute(self, params):
        path = safe_path(params.get("path", ""))
        content = params.get("content", "")

        try:
            _push_undo(path)
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            return ToolResult(f"Wrote {len(content)} bytes to {path}")
        except Exception as e:
            return ToolResult(f"Write error: {e}", success=False)


class FileEdit(Tool):
    name = "file_edit"
    description = "Replace text in a file"
    read_only = False

    def execute(self, params):
        path = safe_path(params.get("path", ""))
        old_text = params.get("old_text", "")
        new_text = params.get("new_text", "")

        if not os.path.isfile(path):
            return ToolResult(f"File not found: {path}", success=False)
        if not old_text:
            return ToolResult("old_text is required", success=False)

        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            return ToolResult(f"Read error: {e}", success=False)

        count = content.count(old_text)
        if count == 0:
            return ToolResult("old_text not found in file", success=False)
        if count > 1:
            return ToolResult(f"old_text matches {count} locations — be more specific", success=False)

        new_content = content.replace(old_text, new_text, 1)
        try:
            _push_undo(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write(new_content)
            return ToolResult(f"Edited {path} (replaced 1 occurrence)")
        except Exception as e:
            return ToolResult(f"Write error: {e}", success=False)


class FileList(Tool):
    name = "file_list"
    description = "List directory contents"
    read_only = True

    def execute(self, params):
        path = params.get("path", ".")
        path = safe_path(path)

        if not os.path.isdir(path):
            return ToolResult(f"Not a directory: {path}", success=False)

        try:
            entries = sorted(os.listdir(path))
            lines = []
            for e in entries:
                full = os.path.join(path, e)
                if os.path.isdir(full):
                    lines.append(f"  {e}/")
                else:
                    size = os.path.getsize(full)
                    lines.append(f"  {e}  ({size:,} bytes)")
            return ToolResult(f"[{path}] {len(entries)} items\n" + "\n".join(lines))
        except Exception as e:
            return ToolResult(f"List error: {e}", success=False)


class FileLineEdit(Tool):
    name = "file_line_edit"
    description = "Replace a range of lines in a file with new content"
    read_only = False

    def execute(self, params):
        path = safe_path(params.get("path", ""))
        start = params.get("start_line")
        end = params.get("end_line")
        new_text = params.get("content", "")

        if not os.path.isfile(path):
            return ToolResult(f"File not found: {path}", success=False)
        if start is None or end is None:
            return ToolResult("start_line and end_line are required", success=False)

        start = int(start)
        end = int(end)
        if start < 1:
            return ToolResult("start_line must be >= 1", success=False)
        if end < start:
            return ToolResult("end_line must be >= start_line", success=False)

        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except Exception as e:
            return ToolResult(f"Read error: {e}", success=False)

        total = len(lines)
        if start > total + 1:
            return ToolResult(f"start_line {start} beyond file length ({total})", success=False)

        # Clamp end to file length
        end = min(end, total)

        # Ensure new_text ends with newline if replacing mid-file
        if new_text and not new_text.endswith("\n"):
            new_text += "\n"

        # Replace lines[start-1:end] with new_text
        new_lines = new_text.splitlines(keepends=True) if new_text else []
        lines[start - 1:end] = new_lines

        try:
            _push_undo(path)
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(lines)
        except Exception as e:
            return ToolResult(f"Write error: {e}", success=False)

        removed = end - start + 1
        added = len(new_lines)
        return ToolResult(
            f"Edited {path}: replaced lines {start}-{end} ({removed} lines) "
            f"with {added} lines. File now {len(lines)} lines."
        )


# Register
register(FileRead())
register(FileWrite())
register(FileEdit())
register(FileLineEdit())
register(FileList())
