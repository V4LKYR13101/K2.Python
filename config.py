"""Configuration for the K2 autonomous agent / OpenClaw voice chat client."""
import json, os, platform

_SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "k2_settings.json")

# Gateway connection
GATEWAY_URI = "ws://100.105.157.108:18789"
AUTH_TOKEN = os.environ.get("K2_AUTH_TOKEN", os.environ.get("OPENCLAW_AUTH_TOKEN", ""))  # overridden by load_settings() if in k2_settings.json

# Agent / session
AGENT_ID = "wabot"
SESSION_KEY = "agent:wabot:solace"

# Client identity (must match gateway schema constants)
CLIENT_ID = "cli"
CLIENT_VERSION = "2026.4.15"
CLIENT_PLATFORM = "linux"

# Audio capture settings
SAMPLE_RATE = 16000       # 16kHz for STT
CHANNELS = 1              # mono
BLOCK_DURATION_MS = 30    # VAD frame size (10, 20, or 30 ms)
SILENCE_TIMEOUT_S = 1.5   # seconds of silence before sending
ENERGY_THRESHOLD = 500    # RMS energy threshold for voice activity

# Audio playback
PLAYBACK_SAMPLE_RATE = 24000  # typical TTS output rate

# TTS settings
TTS_SPEED = 0.5  # 0.5 to 2.0 (1.0 = normal speed)

# Speech-to-text (local Whisper)
WHISPER_MODEL = "base"  # tiny, base, small, medium, large

# Speaker enrollment
SPEAKERS_DIR = "speakers"  # directory to store voice profiles
SPEAKER_SIMILARITY_THRESHOLD = 0.75  # cosine similarity threshold for identification
ENROLL_DURATION_S = 5  # seconds of speech to capture for enrollment

# Device identity keypair file
DEVICE_KEY_PATH = "device_key.pem"
DEVICE_TOKEN_PATH = "device_token.json"

# Session history storage
SESSIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sessions", "history")

# ── Tool / Agent settings ────────────────────────────────────────────────
WORKSPACE_ROOT = os.getcwd()  # default to CWD; overridden by settings
MAX_TOOL_ITERATIONS = 25      # max consecutive tool calls per turn
ALLOWED_DIRECTORIES: list[str] = []  # if empty, tools are unrestricted
AUTO_APPROVE_READS = True      # auto-approve read-only tool ops
AUTO_APPROVE_WRITES = False    # require confirmation for writes
TOOL_TIMEOUT = 30              # seconds per tool execution
AGENT_RESPONSE_TIMEOUT = 600  # max total seconds waiting for agent response
AGENT_IDLE_TIMEOUT = 120      # seconds of no streaming activity before giving up
MAX_OUTPUT_CHARS = 4000        # truncate tool output beyond this
MAX_CONTEXT_MESSAGES = 50      # max conversation messages before summarizing

# System prompt prepended to the first message of each session.
# Uses fenced markdown code blocks (```tool:name / ```run) which the server
# passes through as plain text — unlike XML <invoke> which the server intercepts.
_TOOL_INSTRUCTIONS = (
    "You have tools on the user's local machine. To use them, put a fenced "
    "code block in your reply.\n\n"
    "IMPORTANT FORMAT RULES:\n"
    "- ONLY use markdown fenced blocks. NEVER use XML tags like <invoke>, "
    "<parameter>, <tool_call>, <function_call>, or <invoke>.\n"
    "- Do NOT nest XML inside fenced blocks or vice versa.\n"
    "- Do NOT wrap tool commands in powershell -Command or bash -c.\n\n"
    "For shell commands use a ```run block:\n"
    "```run\n<shell command here>\n```\n\n"
    "For other tools use ```tool:<name> with a JSON body:\n"
    "```tool:file_read\n"
    '{"path": "src/main.py", "start_line": 1, "end_line": 50}\n'
    "```\n\n"
    "Prefer tools over shell commands when possible:\n"
    "  - To read a file, use file_read — NOT cat, type, or Get-Content\n"
    "  - To search, use search — NOT grep, findstr, or Select-String\n"
    "  - To list files, use file_list or tree — NOT ls, dir, or Get-ChildItem\n"
    "  - To edit a file, use file_edit — NOT sed, powershell replacements, etc.\n\n"
    "Available tools:\n"
    "  file_read      — Read file contents (path, start_line?, end_line?)\n"
    "  file_write     — Write/create a file (path, content)\n"
    "  file_edit      — Replace text in file (path, old_text, new_text)\n"
    "  file_line_edit — Replace line range (path, start_line, end_line, content)\n"
    "  file_list      — List directory (path?)\n"
    "  terminal       — Run a shell command (command, timeout?)\n"
    "  git            — Run a git command (args)\n"
    "  search         — Search files by text (pattern, path?, regex?)\n"
    "  glob           — Find files by pattern (pattern, path?)\n"
    "  http_request   — HTTP request (url, method?, headers?, body?, timeout?)\n"
    "  python_exec    — Execute Python code in-process (code) — like a REPL\n"
    "  diff           — Unified diff (file_a?, file_b?, content_a?, content_b?, context?)\n"
    "  web_fetch      — Fetch URL and extract readable text (url, raw?, timeout?)\n"
    "  tree           — Directory tree view (path?, depth?, pattern?, size?, hidden?)\n"
    "  json_query     — Query JSON with dot-paths (file? or data?, query)\n\n"
    "Rules:\n"
    "- Read-only tools (file_read, file_list, search, glob, tree) run automatically.\n"
    "- Write tools need user approval unless auto-approve is on.\n"
    "- You may chain multiple tool blocks in one response.\n"
    "- After each tool you'll see the result as [tool_name ok/ERROR].\n"
    "- Keep reads focused — don't read entire large files.\n"
    "- For small fixes, prefer file_line_edit or file_edit over file_write (avoid full rewrites).\n"
    "- When done, give a brief summary. Do NOT emit tool blocks when summarizing.\n"
)

if platform.system() == "Windows":
    SYSTEM_CONTEXT = (
        "[System] You are K2, an autonomous coding agent on the user's Windows PC. "
        "Use PowerShell syntax for shell commands.\n\n"
        + _TOOL_INSTRUCTIONS
    )
else:
    SYSTEM_CONTEXT = (
        "[System] You are K2, an autonomous coding agent on the user's Linux machine. "
        "Use bash syntax for shell commands.\n\n"
        + _TOOL_INSTRUCTIONS
    )


def load_settings():
    """Load saved settings from k2_settings.json, overriding defaults."""
    global GATEWAY_URI, AUTH_TOKEN, AGENT_ID, SESSION_KEY, TTS_SPEED
    global WORKSPACE_ROOT, MAX_TOOL_ITERATIONS, ALLOWED_DIRECTORIES
    global AUTO_APPROVE_READS, AUTO_APPROVE_WRITES, TOOL_TIMEOUT
    global MAX_OUTPUT_CHARS, MAX_CONTEXT_MESSAGES
    if not os.path.exists(_SETTINGS_FILE):
        return
    try:
        with open(_SETTINGS_FILE, "r") as f:
            data = json.load(f)
        if "gateway_uri" in data:
            GATEWAY_URI = data["gateway_uri"]
        if "auth_token" in data:
            AUTH_TOKEN = data["auth_token"]
        if "agent_id" in data:
            AGENT_ID = data["agent_id"]
        if "session_key" in data:
            SESSION_KEY = data["session_key"]
        if "tts_speed" in data:
            TTS_SPEED = float(data["tts_speed"])
        if "workspace_root" in data:
            WORKSPACE_ROOT = data["workspace_root"]
        if "max_tool_iterations" in data:
            MAX_TOOL_ITERATIONS = int(data["max_tool_iterations"])
        if "allowed_directories" in data:
            ALLOWED_DIRECTORIES = data["allowed_directories"]
        if "auto_approve_reads" in data:
            AUTO_APPROVE_READS = bool(data["auto_approve_reads"])
        if "auto_approve_writes" in data:
            AUTO_APPROVE_WRITES = bool(data["auto_approve_writes"])
        if "tool_timeout" in data:
            TOOL_TIMEOUT = int(data["tool_timeout"])
        if "agent_response_timeout" in data:
            AGENT_RESPONSE_TIMEOUT = int(data["agent_response_timeout"])
        if "agent_idle_timeout" in data:
            AGENT_IDLE_TIMEOUT = int(data["agent_idle_timeout"])
        if "max_output_chars" in data:
            MAX_OUTPUT_CHARS = int(data["max_output_chars"])
        if "max_context_messages" in data:
            MAX_CONTEXT_MESSAGES = int(data["max_context_messages"])
    except Exception:
        pass


def save_settings():
    """Persist current configurable settings to k2_settings.json."""
    data = {
        "gateway_uri": GATEWAY_URI,
        "auth_token": AUTH_TOKEN,
        "agent_id": AGENT_ID,
        "session_key": SESSION_KEY,
        "tts_speed": TTS_SPEED,
        "workspace_root": WORKSPACE_ROOT,
    }
    try:
        with open(_SETTINGS_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


# Auto-load on import
load_settings()
