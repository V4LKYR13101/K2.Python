"""Terminal tool — execute shell commands."""

import os
import platform
import subprocess
import tempfile

import config
from tools import Tool, ToolResult, register


class Terminal(Tool):
    name = "terminal"
    description = "Run a shell command"
    read_only = False

    def execute(self, params):
        command = params.get("command", "").strip()
        if not command:
            return ToolResult("No command provided", success=False)

        timeout = params.get("timeout", config.TOOL_TIMEOUT)
        if isinstance(timeout, str):
            try:
                timeout = int(timeout)
            except ValueError:
                timeout = config.TOOL_TIMEOUT

        is_windows = platform.system() == "Windows"

        # For long commands, write to a temp script file to avoid arg-length limits
        if len(command) > 8000:
            return self._run_via_tempfile(command, timeout, is_windows)

        if is_windows:
            shell_cmd = ["powershell", "-NoProfile", "-Command", command]
        else:
            shell_cmd = ["/bin/bash", "-c", command]

        return self._run_subprocess(shell_cmd, timeout)

    def _run_via_tempfile(self, command: str, timeout: int, is_windows: bool) -> ToolResult:
        """Write command to a temp script file and execute it."""
        ext = ".ps1" if is_windows else ".sh"
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=ext, dir=config.WORKSPACE_ROOT,
                delete=False, encoding="utf-8"
            ) as f:
                f.write(command)
                tmp_path = f.name

            if is_windows:
                shell_cmd = [
                    "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", tmp_path,
                ]
            else:
                shell_cmd = ["/bin/bash", tmp_path]

            result = self._run_subprocess(shell_cmd, timeout)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return result

    def _run_subprocess(self, shell_cmd: list[str], timeout: int) -> ToolResult:
        try:
            result = subprocess.run(
                shell_cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=config.WORKSPACE_ROOT,
            )
            parts = []
            if result.stdout:
                parts.append(result.stdout.rstrip())
            if result.stderr:
                parts.append(f"STDERR: {result.stderr.rstrip()}")
            if result.returncode != 0:
                parts.append(f"Exit code: {result.returncode}")
            output = "\n".join(parts) if parts else "(no output)"

            # Truncate large output
            if len(output) > 60_000:
                output = output[:60_000] + "\n... (truncated)"

            return ToolResult(output, success=result.returncode == 0)
        except subprocess.TimeoutExpired:
            return ToolResult(f"Command timed out after {timeout}s", success=False)
        except Exception as e:
            return ToolResult(f"Exec error: {e}", success=False)


register(Terminal())
