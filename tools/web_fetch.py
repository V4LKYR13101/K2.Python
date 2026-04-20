"""Web fetch tool — retrieve and extract readable text from URLs."""

import html
import re
import urllib.error
import urllib.request

from tools import Tool, ToolResult, register


def _strip_html(raw_html: str) -> str:
    """Extract readable text from HTML, stripping tags and scripts."""
    # Remove script and style blocks
    cleaned = re.sub(r"<script[^>]*>.*?</script>", "", raw_html, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<style[^>]*>.*?</style>", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    # Remove HTML comments
    cleaned = re.sub(r"<!--.*?-->", "", cleaned, flags=re.DOTALL)
    # Convert block elements to newlines
    cleaned = re.sub(r"<(?:br|p|div|h[1-6]|li|tr|blockquote)[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
    # Strip remaining tags
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    # Decode entities
    cleaned = html.unescape(cleaned)
    # Collapse whitespace
    lines = [line.strip() for line in cleaned.splitlines()]
    lines = [l for l in lines if l]
    return "\n".join(lines)


class WebFetch(Tool):
    name = "web_fetch"
    description = "Fetch a URL and extract readable text content"
    read_only = True

    def execute(self, params):
        url = params.get("url", "").strip()
        if not url:
            return ToolResult("No URL provided", success=False)

        raw_mode = params.get("raw", False)
        timeout = int(params.get("timeout", 30))
        max_bytes = 1_000_000  # 1MB cap

        headers = {
            "User-Agent": "K2-Agent/1.0 (coding assistant)",
            "Accept": "text/html,application/xhtml+xml,text/plain,application/json",
        }

        req = urllib.request.Request(url, headers=headers)

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                content_type = resp.headers.get("Content-Type", "")
                raw = resp.read(max_bytes)

                # Determine encoding
                encoding = "utf-8"
                if "charset=" in content_type:
                    charset = content_type.split("charset=")[-1].split(";")[0].strip()
                    encoding = charset

                try:
                    text = raw.decode(encoding, errors="replace")
                except (LookupError, UnicodeDecodeError):
                    text = raw.decode("utf-8", errors="replace")

                # Extract readable text from HTML unless raw mode
                if not raw_mode and "html" in content_type.lower():
                    text = _strip_html(text)

                if len(text) > 60_000:
                    text = text[:60_000] + "\n... (truncated)"

                return ToolResult(f"[{url}]\n{text}")

        except urllib.error.HTTPError as e:
            return ToolResult(f"HTTP {e.code} {e.reason}", success=False)
        except urllib.error.URLError as e:
            return ToolResult(f"Connection error: {e.reason}", success=False)
        except TimeoutError:
            return ToolResult(f"Request timed out after {timeout}s", success=False)
        except Exception as e:
            return ToolResult(f"Fetch error: {e}", success=False)


register(WebFetch())
