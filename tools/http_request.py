"""HTTP request tool — make API calls without shelling out to curl."""

import json
import urllib.error
import urllib.parse
import urllib.request

from tools import Tool, ToolResult, register


class HttpRequest(Tool):
    name = "http_request"
    description = "Make an HTTP request (GET, POST, PUT, DELETE, PATCH)"
    read_only = True  # network calls don't modify local files

    def execute(self, params):
        url = params.get("url", "").strip()
        if not url:
            return ToolResult("No URL provided", success=False)

        method = params.get("method", "GET").upper()
        headers = params.get("headers") or {}
        body = params.get("body")
        timeout = int(params.get("timeout", 30))

        # Encode body
        data = None
        if body is not None:
            if isinstance(body, dict):
                data = json.dumps(body).encode("utf-8")
                headers.setdefault("Content-Type", "application/json")
            elif isinstance(body, str):
                data = body.encode("utf-8")
            else:
                data = str(body).encode("utf-8")

        req = urllib.request.Request(url, data=data, headers=headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = resp.status
                resp_headers = dict(resp.getheaders())
                raw = resp.read(512_000)  # cap at 500KB
                content_type = resp_headers.get("Content-Type", "")

                # Try to decode as text
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    text = f"(binary response, {len(raw)} bytes)"

                # Pretty-print JSON responses
                if "json" in content_type:
                    try:
                        parsed = json.loads(text)
                        text = json.dumps(parsed, indent=2, ensure_ascii=False)
                    except json.JSONDecodeError:
                        pass

                if len(text) > 60_000:
                    text = text[:60_000] + "\n... (truncated)"

                parts = [
                    f"HTTP {status}",
                    f"Content-Type: {content_type}",
                    "",
                    text,
                ]
                return ToolResult("\n".join(parts))

        except urllib.error.HTTPError as e:
            body_text = ""
            try:
                body_text = e.read(64_000).decode("utf-8", errors="replace")
            except Exception:
                pass
            return ToolResult(
                f"HTTP {e.code} {e.reason}\n{body_text}",
                success=False,
            )
        except urllib.error.URLError as e:
            return ToolResult(f"Connection error: {e.reason}", success=False)
        except TimeoutError:
            return ToolResult(f"Request timed out after {timeout}s", success=False)
        except Exception as e:
            return ToolResult(f"Request error: {e}", success=False)


register(HttpRequest())
