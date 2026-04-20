"""JSON query tool — extract and transform JSON data (inspired by jq)."""

import json
import os

import config
from tools import Tool, ToolResult, register, safe_path


def _resolve_path(data, path: str):
    """Navigate a dotted path like 'users[0].name' or 'data.items[*].id'.

    Supports:
      .key       — object key access
      [n]        — array index
      [*]        — fan-out all elements
      [start:end] — array slice
    """
    import re

    if not path or path == ".":
        return data

    tokens = re.findall(r'\.?([^\.\[\]]+)|\[(\d+)\]|\[(\*)\]|\[(\d*:\d*)\]', path)

    current = [data]

    for key, index, star, slc in tokens:
        next_level = []
        for item in current:
            if key:
                if isinstance(item, dict) and key in item:
                    next_level.append(item[key])
                elif isinstance(item, list):
                    # Try numeric key on lists
                    try:
                        next_level.append(item[int(key)])
                    except (ValueError, IndexError):
                        pass
                # else: skip
            elif index:
                idx = int(index)
                if isinstance(item, (list, tuple)) and -len(item) <= idx < len(item):
                    next_level.append(item[idx])
            elif star:
                if isinstance(item, (list, tuple)):
                    next_level.extend(item)
                elif isinstance(item, dict):
                    next_level.extend(item.values())
            elif slc:
                parts = slc.split(":")
                s = int(parts[0]) if parts[0] else None
                e = int(parts[1]) if parts[1] else None
                if isinstance(item, (list, tuple)):
                    next_level.extend(item[s:e])
        current = next_level

    if len(current) == 1:
        return current[0]
    return current


class JsonQuery(Tool):
    name = "json_query"
    description = "Query/extract data from JSON files or strings using dot-path expressions"
    read_only = True

    def execute(self, params):
        # Source: file path or inline JSON
        file_path = params.get("file", "")
        inline = params.get("data")
        query = params.get("query", ".")

        if file_path:
            try:
                resolved = safe_path(file_path)
                with open(resolved, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except json.JSONDecodeError as e:
                return ToolResult(f"Invalid JSON in file: {e}", success=False)
            except FileNotFoundError:
                return ToolResult(f"File not found: {file_path}", success=False)
            except Exception as e:
                return ToolResult(f"Read error: {e}", success=False)
        elif inline is not None:
            if isinstance(inline, str):
                try:
                    data = json.loads(inline)
                except json.JSONDecodeError as e:
                    return ToolResult(f"Invalid JSON: {e}", success=False)
            else:
                data = inline
        else:
            return ToolResult("Provide 'file' path or 'data' JSON string", success=False)

        try:
            result = _resolve_path(data, query)
        except Exception as e:
            return ToolResult(f"Query error: {e}", success=False)

        # Format output
        try:
            if isinstance(result, (dict, list)):
                output = json.dumps(result, indent=2, ensure_ascii=False, default=str)
            elif result is None:
                output = "null"
            else:
                output = str(result)
        except Exception as e:
            output = repr(result)

        if len(output) > 60_000:
            output = output[:60_000] + "\n... (truncated)"

        return ToolResult(output)


register(JsonQuery())
