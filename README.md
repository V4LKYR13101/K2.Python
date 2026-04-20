# K2 — OpenClaw Autonomous Agent / Voice Chat Client

K2 is a terminal-based AI agent client that connects to an **OpenClaw gateway** over WebSocket. It supports both text and voice interaction, streams responses from a remote agent, and gives the agent a rich set of local tools to autonomously perform coding tasks — file editing, terminal commands, git operations, web requests, and more.

---

## Features

- **Text & Voice modes** — switch between typed chat and hands-free voice input at any time
- **Streaming responses** — agent replies render in real-time as they arrive
- **Local tool execution** — the agent can use tools on your machine (file I/O, terminal, git, search, HTTP, etc.)
- **Text-to-Speech (TTS)** — agent responses can be spoken aloud with adjustable speed
- **Speech-to-Text (STT)** — local Whisper transcription, no cloud required
- **Speaker identification** — enroll voice profiles; K2 identifies who is speaking
- **Session history** — conversations are saved locally and can be resumed
- **Undo support** — revert the last file change made by the agent
- **Fullscreen terminal UI** — Rich-powered orb display in voice mode, chat log in text mode
- **Device pairing** — Ed25519 keypair authentication with the OpenClaw gateway

---

## Requirements

- Python **3.11+**
- A running **OpenClaw gateway** instance (WebSocket endpoint)
- A microphone (for voice mode)
- Audio output device (for TTS playback)

### Python Dependencies

```
numpy
sounddevice
openai-whisper
cryptography
websockets
resemblyzer
rich
```

Install them:

```bash
pip install -r requirements.txt
```

Or install the package directly:

```bash
pip install -e .
```

---

## Configuration

Settings are loaded from `k2_settings.json` in the project root (created automatically on first run or manually). You can also override values via environment variables.

### `k2_settings.json` (example)

```json
{
  "gateway_uri": "ws://192.168.1.100:18789",
  "auth_token": "your_auth_token_here",
  "agent_id": "wabot",
  "session_key": "agent:wabot:my_session",
  "tts_speed": 1.0,
  "workspace_root": "C:\\Projects\\MyProject"
}
```

| Key | Description | Default |
|---|---|---|
| `gateway_uri` | WebSocket URI of the OpenClaw gateway | `ws://100.105.157.108:18789` |
| `auth_token` | Authentication token for the gateway | `""` (env: `K2_AUTH_TOKEN`) |
| `agent_id` | Agent identifier on the gateway | `wabot` |
| `session_key` | Conversation session key | `agent:wabot:solace` |
| `tts_speed` | TTS playback speed (0.5 – 2.0) | `0.5` |
| `workspace_root` | Root directory exposed to agent tools | Current working directory |

### Environment Variables

| Variable | Purpose |
|---|---|
| `K2_AUTH_TOKEN` | Gateway authentication token |
| `OPENCLAW_AUTH_TOKEN` | Alternative token env var |

---

## Usage

```bash
python main.py
```

Or, if installed as a package:

```bash
k2
```

On first launch, the device is registered with the gateway using an Ed25519 keypair stored in `device_key.pem`. If the gateway requires approval, you will be prompted to authorize the device from the OpenClaw Control UI before continuing.

---

## In-App Commands

Type any of these commands in the input line:

| Command | Description |
|---|---|
| `/voice` or `/v` | Switch to voice (microphone) mode |
| `/text` or `/t` | Switch to text input mode |
| `/tts` | Toggle TTS playback on/off |
| `/speed <0.5–2.0>` | Set TTS speech speed |
| `/enroll <name>` | Record a 5-second voice sample to create a speaker profile |
| `/speakers` | List all enrolled speaker profiles |
| `/unenroll <name>` | Delete a speaker profile |
| `/status` | Show connection and TTS status |
| `/workspace <path>` | Set the workspace root for agent tools |
| `/stop` | Cancel the currently running tool chain |
| `/new` | Start a fresh conversation session |
| `/undo` | Revert the last file change made by the agent |
| `/help` | Show all commands |
| `/quit` or `exit` | Quit K2 |

---

## Agent Tools

The agent can use the following tools on your local machine. Tools are invoked via fenced code blocks in the agent's responses.

| Tool | Description |
|---|---|
| `file_read` | Read a file (with optional line range) |
| `file_write` | Write/overwrite a file |
| `file_edit` | Replace a specific string in a file |
| `file_line_edit` | Edit specific lines in a file |
| `file_list` | List directory contents |
| `tree` | Render a directory tree |
| `diff` | Show a unified diff between two texts or files |
| `search` | Grep/regex search across files |
| `glob` | Find files matching a glob pattern |
| `terminal` | Execute shell commands |
| `git` | Run git operations |
| `python_exec` | Execute a Python snippet |
| `http_request` | Make HTTP requests (GET, POST, etc.) |
| `web_fetch` | Fetch and extract readable text from a URL |
| `json_query` | Query JSON data with a path expression |

### Tool Approval

- **Read-only tools** (`file_read`, `search`, `glob`, `tree`, `diff`, `json_query`, `web_fetch`) are auto-approved.
- **Write tools** (`file_write`, `file_edit`, `terminal`, `git`, etc.) require confirmation unless `AUTO_APPROVE_WRITES` is enabled in `config.py`.

---

## Voice Mode

In voice mode, K2 continuously listens for speech using your microphone. When silence is detected after an utterance, the audio is transcribed locally using **OpenAI Whisper** and sent to the agent.

If speaker profiles are enrolled, K2 uses **Resemblyzer** (voice embeddings) to identify who is speaking before sending the message.

TTS responses are played back automatically if TTS is enabled (`/tts` to toggle).

### Enrolling a Speaker

```
/enroll Alice
```

Speak for ~5 seconds when prompted. The voice profile is saved to `speakers/Alice.json`.

---

## Session History

All conversations are saved automatically to `sessions/history/` as JSON files. When starting K2, you can pick a previous session to resume from a scrollable menu.

Sessions are named by agent ID, date, and a short unique suffix, e.g.:
```
agent_wabot_20260420_193152_3ba8_1776706506.json
```

---

## Project Structure

```
main.py            # Entry point, UI loop, command handling
config.py          # All configuration constants and settings loader
gateway.py         # WebSocket client for the OpenClaw gateway
audio.py           # Microphone capture, VAD, STT (Whisper), TTS playback
speakers.py        # Speaker enrollment and identification (Resemblyzer)
orb.py             # Fullscreen Rich terminal UI (orb + chat log)
device.py          # Ed25519 device keypair and token management
session_store.py   # Save/load conversation history to disk
session_picker.py  # Interactive session resume picker
k2_settings.json   # Runtime settings (gateway URI, token, etc.)
tools/
  __init__.py      # Tool base class, registry, dispatcher, parser
  file_ops.py      # file_read, file_write, file_edit, file_list, file_line_edit
  terminal.py      # terminal (shell execution)
  git_ops.py       # git operations
  search.py        # search (grep) and glob
  diff.py          # diff
  tree.py          # directory tree
  python_exec.py   # python_exec
  http_request.py  # http_request
  web_fetch.py     # web_fetch
  json_query.py    # json_query
speakers/          # Stored voice profiles (JSON per speaker)
sessions/
  history/         # Saved conversation sessions (JSON)
```

---

## Security Notes

- The `auth_token` in `k2_settings.json` grants access to your gateway — keep this file private and do not commit it to source control.
- `device_key.pem` contains your private Ed25519 key — treat it like a password file.
- Write-capable tools (`file_write`, `terminal`, `git`) can modify your filesystem. Review the `AUTO_APPROVE_WRITES` setting and tool approval prompts carefully.
- `ALLOWED_DIRECTORIES` in `config.py` can restrict which paths agent tools may access (empty list = unrestricted).

---

## License

MIT — see `pyproject.toml`.
