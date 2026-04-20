"""Tree tool — recursive directory tree view (inspired by the `tree` command)."""

import os

import config
from tools import Tool, ToolResult, register, safe_path

_SKIP_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".tox",
    ".mypy_cache", ".pytest_cache", "bin", "obj", ".vs", ".idea",
    "dist", "build", ".next", ".nuxt", "coverage",
})


class Tree(Tool):
    name = "tree"
    description = "Show a directory tree with optional depth limit and file filtering"
    read_only = True

    def execute(self, params):
        path = params.get("path", ".")
        path = safe_path(path)
        max_depth = int(params.get("depth", 4))
        pattern = params.get("pattern", "")  # optional fnmatch filter
        show_size = params.get("size", False)
        show_hidden = params.get("hidden", False)

        if not os.path.isdir(path):
            return ToolResult(f"Not a directory: {path}", success=False)

        lines = []
        file_count = 0
        dir_count = 0
        max_entries = 500  # safety cap

        import fnmatch as fnmod

        def _walk(dirpath: str, prefix: str, depth: int):
            nonlocal file_count, dir_count

            if len(lines) >= max_entries:
                return

            try:
                entries = sorted(os.listdir(dirpath))
            except PermissionError:
                lines.append(f"{prefix}[permission denied]")
                return

            # Separate dirs and files
            dirs = []
            files = []
            for name in entries:
                if not show_hidden and name.startswith("."):
                    continue
                full = os.path.join(dirpath, name)
                if os.path.isdir(full):
                    if name not in _SKIP_DIRS:
                        dirs.append(name)
                else:
                    if pattern and not fnmod.fnmatch(name, pattern):
                        continue
                    files.append(name)

            all_items = [(d, True) for d in dirs] + [(f, False) for f in files]

            for i, (name, is_dir) in enumerate(all_items):
                if len(lines) >= max_entries:
                    lines.append(f"{prefix}... (truncated at {max_entries} entries)")
                    return

                is_last = (i == len(all_items) - 1)
                connector = "└── " if is_last else "├── "
                extension = "    " if is_last else "│   "

                full = os.path.join(dirpath, name)

                if is_dir:
                    dir_count += 1
                    lines.append(f"{prefix}{connector}{name}/")
                    if depth < max_depth:
                        _walk(full, prefix + extension, depth + 1)
                else:
                    file_count += 1
                    size_str = ""
                    if show_size:
                        try:
                            sz = os.path.getsize(full)
                            size_str = f"  ({sz:,} bytes)"
                        except OSError:
                            size_str = ""
                    lines.append(f"{prefix}{connector}{name}{size_str}")

        rel_root = os.path.relpath(path, config.WORKSPACE_ROOT) if path != config.WORKSPACE_ROOT else "."
        lines.append(f"{rel_root}/")
        _walk(path, "", 1)

        summary = f"\n{dir_count} directories, {file_count} files"
        if len(lines) >= max_entries:
            summary += " (output truncated)"

        return ToolResult("\n".join(lines) + summary)


register(Tree())
