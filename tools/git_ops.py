"""Git operations tool."""

import subprocess

import config
from tools import Tool, ToolResult, register


class Git(Tool):
    name = "git"
    description = "Run a git command"
    read_only = False

    _READ_CMDS = ("status", "log", "diff", "show", "branch", "tag", "remote", "blame", "shortlog")

    def is_read_only(self, params):
        args = params.get("args", "").strip()
        first_arg = args.split()[0] if args.split() else ""
        return first_arg in self._READ_CMDS

    def execute(self, params):
        args = params.get("args", "").strip()
        if not args:
            return ToolResult("No git arguments provided", success=False)

        cmd = f"git {args}"
        try:
            result = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                timeout=config.TOOL_TIMEOUT,
                cwd=config.WORKSPACE_ROOT,
            )
            parts = []
            if result.stdout:
                parts.append(result.stdout.rstrip())
            if result.stderr:
                parts.append(result.stderr.rstrip())
            if result.returncode != 0 and not parts:
                parts.append(f"Exit code: {result.returncode}")
            output = "\n".join(parts) if parts else "(no output)"
            if len(output) > 60_000:
                output = output[:60_000] + "\n... (truncated)"
            return ToolResult(output, success=result.returncode == 0)
        except subprocess.TimeoutExpired:
            return ToolResult("Git command timed out", success=False)
        except Exception as e:
            return ToolResult(f"Git error: {e}", success=False)


register(Git())
