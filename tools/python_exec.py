"""Python execution tool — run Python code snippets in-process."""

import io
import contextlib
import traceback

from tools import Tool, ToolResult, register


class PythonExec(Tool):
    name = "python_exec"
    description = "Execute a Python code snippet and return its output"
    read_only = False  # can modify state

    # Shared namespace across calls within a session (like a REPL)
    _namespace: dict = {}

    def execute(self, params):
        code = params.get("code", "").strip()
        if not code:
            return ToolResult("No code provided", success=False)

        timeout = int(params.get("timeout", 30))

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        # Seed namespace with useful builtins
        if not self._namespace:
            import os, sys, json, math, re, datetime, pathlib
            self._namespace.update({
                "__builtins__": __builtins__,
                "os": os, "sys": sys, "json": json, "math": math,
                "re": re, "datetime": datetime, "pathlib": pathlib,
            })

        try:
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                # Try exec first (statements), fall back to eval (expressions)
                try:
                    compiled = compile(code, "<k2_exec>", "exec")
                    exec(compiled, self._namespace)
                except SyntaxError:
                    # Might be a single expression
                    try:
                        result = eval(code, self._namespace)
                        if result is not None:
                            print(repr(result))
                    except Exception:
                        raise

        except Exception:
            tb = traceback.format_exc()
            stderr_buf.write(tb)

        stdout = stdout_buf.getvalue()
        stderr = stderr_buf.getvalue()

        parts = []
        if stdout:
            parts.append(stdout.rstrip())
        if stderr:
            parts.append(f"STDERR:\n{stderr.rstrip()}")
        output = "\n".join(parts) if parts else "(no output)"

        if len(output) > 60_000:
            output = output[:60_000] + "\n... (truncated)"

        success = not stderr
        return ToolResult(output, success=success)


register(PythonExec())
