"""Search tools — text search and file glob."""

import fnmatch
import os
import re

import config
from tools import Tool, ToolResult, register, safe_path


_BINARY_EXTENSIONS = frozenset({
    ".exe", ".dll", ".so", ".dylib", ".o", ".obj", ".a", ".lib",
    ".pyc", ".pyo", ".class", ".jar", ".war",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg",
    ".mp3", ".mp4", ".wav", ".avi", ".mkv", ".flac", ".ogg",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".woff", ".woff2", ".ttf", ".eot",
    ".db", ".sqlite", ".sqlite3",
    ".bin", ".dat", ".pak", ".nupkg",
})


def _is_likely_binary(filename: str) -> bool:
    """Return True if the file extension suggests a binary format."""
    _, ext = os.path.splitext(filename)
    return ext.lower() in _BINARY_EXTENSIONS


class Search(Tool):
    name = "search"
    description = "Search files for text patterns"
    read_only = True

    def execute(self, params):
        pattern = params.get("pattern", "")
        if not pattern:
            return ToolResult("No search pattern provided", success=False)

        search_path = params.get("path", ".")
        search_path = safe_path(search_path)
        use_regex = params.get("regex", False)

        if use_regex:
            try:
                regex = re.compile(pattern, re.IGNORECASE)
            except re.error as e:
                return ToolResult(f"Invalid regex: {e}", success=False)
        else:
            regex = None

        matches = []
        max_matches = 100
        max_context = 200  # chars around match

        for root, dirs, files in os.walk(search_path):
            # Skip hidden/binary dirs
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__", ".git", "bin", "obj")]
            for fname in files:
                if len(matches) >= max_matches:
                    break
                fpath = os.path.join(root, fname)
                # Skip binary files
                if _is_likely_binary(fname):
                    continue
                try:
                    with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                        for lineno, line in enumerate(f, 1):
                            if regex:
                                if regex.search(line):
                                    rel = os.path.relpath(fpath, config.WORKSPACE_ROOT)
                                    matches.append(f"{rel}:{lineno}: {line.rstrip()[:max_context]}")
                            else:
                                if pattern.lower() in line.lower():
                                    rel = os.path.relpath(fpath, config.WORKSPACE_ROOT)
                                    matches.append(f"{rel}:{lineno}: {line.rstrip()[:max_context]}")
                            if len(matches) >= max_matches:
                                break
                except (OSError, UnicodeDecodeError):
                    continue

        if not matches:
            return ToolResult(f"No matches for '{pattern}'")
        header = f"Found {len(matches)} matches"
        if len(matches) >= max_matches:
            header += f" (showing first {max_matches})"
        return ToolResult(header + "\n" + "\n".join(matches))


class Glob(Tool):
    name = "glob"
    description = "Find files matching a glob pattern"
    read_only = True

    def execute(self, params):
        pattern = params.get("pattern", "")
        if not pattern:
            return ToolResult("No glob pattern provided", success=False)

        search_path = params.get("path", ".")
        search_path = safe_path(search_path)

        matches = []
        max_matches = 200

        for root, dirs, files in os.walk(search_path):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__", ".git", "bin", "obj")]
            for fname in files:
                if fnmatch.fnmatch(fname, pattern):
                    rel = os.path.relpath(os.path.join(root, fname), config.WORKSPACE_ROOT)
                    matches.append(rel)
                    if len(matches) >= max_matches:
                        break

        if not matches:
            return ToolResult(f"No files matching '{pattern}'")
        return ToolResult(f"Found {len(matches)} files\n" + "\n".join(matches))


def _is_likely_binary(fname: str) -> bool:
    binary_exts = {
        ".pyc", ".pyo", ".so", ".dll", ".exe", ".bin", ".o", ".a",
        ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar",
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp",
        ".mp3", ".wav", ".ogg", ".mp4", ".avi", ".mov",
        ".pdf", ".doc", ".docx", ".xls", ".xlsx",
        ".woff", ".woff2", ".ttf", ".eot",
    }
    _, ext = os.path.splitext(fname)
    return ext.lower() in binary_exts


register(Search())
register(Glob())
