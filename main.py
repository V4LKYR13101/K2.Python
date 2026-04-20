"""
K2 — OpenClaw Autonomous Agent / Voice Chat Client
Talk to your 'wabot' agent via text or voice.
Includes autonomous coding tools: file ops, terminal, git, search.

Usage:
    python main.py

Controls (type these in the input line):
    /voice or /v  — switch to voice mode
    /text  or /t  — switch to text mode
    /tts          — toggle TTS playback on/off
    /speed <0.5-2.0> — set TTS speech speed
    /enroll <name>   — record a voice sample to identify a speaker
    /speakers        — list enrolled speakers
    /unenroll <name> — remove a speaker profile
    /status       — show connection + TTS status
    /workspace <path> — set workspace root for tools
    /stop         — cancel the running tool chain
    /new          — start a fresh session (new conversation)
    /undo         — revert last file change
    /help         — show all commands
    /quit or exit — quit
"""

import asyncio
import base64
import json
import os
import platform
import re
import subprocess
import sys
import threading
import uuid
from collections import deque
from datetime import datetime

import config
from gateway import GatewayClient
from audio import MicCapture, play_audio_auto, transcribe_wav
from speakers import enroll_speaker, identify_speaker, list_speakers, delete_speaker
from orb import OrbDisplay, OrbState
from tools import parse_tool_calls, get_tool, all_tools, ToolCall, ToolResult, _strip_tool_blocks
from session_store import save_session as _save_session_to_disk
from session_picker import pick_session


# ── Thread-safe lock for shared mutable state ────────────────────────────
_state_lock = threading.Lock()

# ── Undo stack — stores (path, original_content) before each write ───────
_undo_stack: deque[tuple[str, bytes]] = deque(maxlen=50)

# ── Loaded session filepath — set when resuming a saved session ──────────
_loaded_session_filepath: str | None = None


def push_undo(path: str):
    """Snapshot a file before modifying it. Call from file tools before any write."""
    try:
        if os.path.isfile(path):
            with open(path, "rb") as f:
                _undo_stack.append((path, f.read()))
    except OSError:
        pass


def pop_undo() -> tuple[str, bytes] | None:
    """Pop the most recent file snapshot, or None."""
    try:
        return _undo_stack.pop()
    except IndexError:
        return None


# ── Application state ────────────────────────────────────────────────────
class AppState:
    mode: str = "text"        # "text" or "voice"
    tts_enabled: bool = False
    thinking: bool = False
    speaking: bool = False
    listening: bool = False
    auto_approve: bool = False
    show_output: bool = True
    debug: bool = False       # show raw responses and parse results
    system_prompt_sent: bool = False  # only send system prompt once per session


state = AppState()

loop: asyncio.AbstractEventLoop = None
client: GatewayClient = None
mic: MicCapture = None
orb: OrbDisplay = None
agent_done_event: asyncio.Event = None
_shutdown_event: asyncio.Event = None
last_full_response: str = ""

# Pending state (guarded by _state_lock)
_pending_tool_calls: list[ToolCall] = []
_tool_cancel = False
_tool_chain_task: asyncio.Task | None = None
_pending_command: str | None = None

# Streaming buffer for live token display
_streaming_buffer: str = ""
_last_activity_time: float = 0.0  # monotonic timestamp of last streaming chunk


def _build_message(text: str) -> str:
    """Wrap user text, prepending system prompt only on the first message."""
    if not state.system_prompt_sent:
        state.system_prompt_sent = True
        return f"{config.SYSTEM_CONTEXT}\n\nUser: {text}"
    return text


# ── Agent callbacks ──────────────────────────────────────────────────────

def on_agent_text(chunk: str):
    """Streaming text chunk from wabot — show tokens live in the UI."""
    global _streaming_buffer, _last_activity_time
    _streaming_buffer += chunk
    import time
    _last_activity_time = time.monotonic()
    if orb:
        display = _strip_tool_blocks(_streaming_buffer)
        if display:
            orb.state.set_response(display[:200])


def on_agent_done(full_text: str):
    """Full response from wabot."""
    global last_full_response, _streaming_buffer, _last_activity_time
    import time
    _last_activity_time = time.monotonic()
    with _state_lock:
        last_full_response = full_text
    _streaming_buffer = ""

    if orb:
        display_text = _strip_tool_blocks(full_text)
        if display_text:
            orb.state.add_message("K2", display_text, "bright_cyan")
        orb.state.set_response((display_text or full_text)[:200])

    if state.debug and orb:
        raw_preview = full_text[:500].replace("\n", "\\n")
        orb.state.add_message("dbg", f"RAW[{len(full_text)}]: {raw_preview}", "dim magenta")

    if agent_done_event and loop:
        loop.call_soon_threadsafe(agent_done_event.set)


async def _wait_for_agent(label: str = "agent"):
    """Wait for agent_done_event with activity-aware timeout.

    Instead of a single hard deadline, this uses two timeouts:
      - AGENT_RESPONSE_TIMEOUT: absolute maximum wait (default 600s / 10 min)
      - AGENT_IDLE_TIMEOUT: max silence with no streaming chunks (default 120s)

    As long as the agent is streaming tokens, the idle timer resets.
    """
    import time
    global _last_activity_time
    _last_activity_time = time.monotonic()

    max_deadline = time.monotonic() + config.AGENT_RESPONSE_TIMEOUT
    poll_interval = 2.0  # check every 2 seconds

    while not agent_done_event.is_set():
        now = time.monotonic()

        # Hard ceiling
        if now >= max_deadline:
            raise asyncio.TimeoutError(f"{label}: max timeout ({config.AGENT_RESPONSE_TIMEOUT}s)")

        # Idle check — only fire if no streaming activity recently
        idle = now - _last_activity_time
        if idle >= config.AGENT_IDLE_TIMEOUT:
            raise asyncio.TimeoutError(f"{label}: idle timeout ({config.AGENT_IDLE_TIMEOUT}s, no activity)")

        # Wait a short interval, break early if event fires
        remaining = min(poll_interval, max_deadline - now)
        try:
            await asyncio.wait_for(agent_done_event.wait(), timeout=remaining)
            return  # event fired
        except asyncio.TimeoutError:
            continue  # loop back and recheck activity


# ── TTS ──────────────────────────────────────────────────────────────────

async def speak_response(text: str):
    if not state.tts_enabled or not text.strip():
        return
    clean = _strip_tool_blocks(text)
    if not clean:
        return
    state.speaking = True
    if orb:
        phase = OrbState.SPEAKING_OUT if state.mode == "voice" else OrbState.TEXT_SPEAKING
        orb.state.set_phase(phase, "Speaking...")
    try:
        speed = config.TTS_SPEED if config.TTS_SPEED != 1.0 else None
        result = await client.talk_speak(clean, speed=speed)
        audio_b64 = result.get("audioBase64")
        content_type = result.get("mimeType", "audio/mpeg")
        if audio_b64:
            audio_bytes = base64.b64decode(audio_b64)
            await asyncio.to_thread(play_audio_auto, audio_bytes, content_type)
    except Exception as e:
        if orb:
            orb.state.add_message("sys", f"TTS error: {e}", "red")
    finally:
        state.speaking = False
        if orb:
            if state.mode == "voice":
                orb.state.set_phase(OrbState.LISTENING, "Listening...")
            else:
                orb.state.set_phase(OrbState.TEXT_IDLE, "Text Mode")


# ── Unified send-and-process pipeline ────────────────────────────────────

async def _send_and_process(
    text: str,
    *,
    show_user_message: bool = True,
    user_label: str = "You",
    use_system_prefix: bool = True,
    phase_label: str = "Thinking...",
):
    """Unified pipeline: send message -> wait for response -> dispatch tools or speak.

    Replaces the old separate _handle_text, _handle_voice, _handle_followup.
    """
    global last_full_response, _streaming_buffer

    state.thinking = True
    agent_done_event.clear()
    with _state_lock:
        last_full_response = ""
    _streaming_buffer = ""
    tools_dispatched = False

    if orb:
        if show_user_message:
            orb.state.add_message(user_label, text, "bright_white")
        thinking_phase = OrbState.PROCESSING if state.mode == "voice" else OrbState.TEXT_THINKING
        orb.state.set_phase(thinking_phase, phase_label)

    try:
        message = _build_message(text) if use_system_prefix else text
        await client.send_text(message)
        await _wait_for_agent("send_and_process")

        if _check_for_command(last_full_response):
            tools_dispatched = True
            return

        if last_full_response:
            await speak_response(last_full_response)
    except asyncio.TimeoutError as te:
        if orb:
            orb.state.add_message("sys", f"Timeout — {te}", "red")
    except Exception as e:
        if orb:
            orb.state.add_message("sys", f"Error: {e}", "red")
    finally:
        if not tools_dispatched:
            state.thinking = False
            if orb and state.mode == "text":
                orb.state.set_phase(OrbState.TEXT_IDLE, "Text Mode")
            elif state.mode == "voice":
                state.listening = True
                if orb:
                    orb.state.set_phase(OrbState.LISTENING, "Listening...")


# ── Voice pipeline ───────────────────────────────────────────────────────

def on_voice_utterance(wav_bytes: bytes):
    if state.thinking or state.speaking:
        return
    speaker_name = None
    try:
        speaker_name, confidence = identify_speaker(wav_bytes)
    except Exception:
        pass

    if orb:
        orb.state.set_phase(OrbState.PROCESSING, "Transcribing...")
    state.thinking = True
    asyncio.run_coroutine_threadsafe(_handle_voice(wav_bytes, speaker_name), loop)


async def _handle_voice(wav_bytes: bytes, speaker_name: str | None = None):
    try:
        transcript = await asyncio.to_thread(transcribe_wav, wav_bytes)
        if not transcript:
            state.thinking = False
            if orb:
                orb.state.set_phase(OrbState.LISTENING, "Listening...")
            return

        if orb:
            orb.state.set_transcript(transcript)
            label = speaker_name or "You"
            orb.state.add_message(label, transcript, "bright_white")

        message = f"[Speaker: {speaker_name}] {transcript}" if speaker_name else transcript
        state.thinking = False  # _send_and_process will set it
        await _send_and_process(
            message,
            show_user_message=False,
            user_label=speaker_name or "You",
            phase_label="Waiting for K2...",
        )
    except Exception as e:
        state.thinking = False
        if orb:
            orb.state.add_message("sys", f"Voice error: {e}", "red")
            if state.mode == "voice":
                orb.state.set_phase(OrbState.LISTENING, "Listening...")


# ── Tool dispatcher ──────────────────────────────────────────────────────

def _check_for_command(response: str) -> bool:
    """Parse tool calls from the agent response. Returns True if tools were dispatched."""
    global _tool_chain_task
    calls = parse_tool_calls(response)

    if state.debug and orb:
        orb.state.add_message("dbg",
            f"PARSE: {len(calls)} tool call(s) found"
            + (f" -> {', '.join(c.name for c in calls)}" if calls else ""),
            "dim magenta")

    if not calls:
        return False

    with _state_lock:
        global _tool_cancel
        _tool_cancel = False
    _tool_chain_task = asyncio.run_coroutine_threadsafe(
        _run_tool_chain(calls), loop
    )
    return True


def _cancel_tool_chain():
    """Cancel any running tool chain and reset state."""
    with _state_lock:
        global _tool_cancel, _pending_tool_calls
        _tool_cancel = True
        _pending_tool_calls = []
    state.thinking = False
    if orb:
        orb.state.add_message("sys", "Tool chain stopped.", "yellow")
        if state.mode == "text":
            orb.state.set_phase(OrbState.TEXT_IDLE, "Text Mode")
        elif state.mode == "voice":
            state.listening = True
            orb.state.set_phase(OrbState.LISTENING, "Listening...")


async def _run_tool_chain(calls: list[ToolCall], pre_approved: bool = False):
    """Execute tool calls in a loop, sending results back to the agent."""
    global last_full_response, _streaming_buffer
    iteration = 0

    state.thinking = True
    if orb:
        orb.state.set_phase(OrbState.TEXT_THINKING, "Running tools...")

    try:
        while calls and not _tool_cancel:
            iteration += 1
            if iteration > config.MAX_TOOL_ITERATIONS:
                _msg(f"Tool iteration limit ({config.MAX_TOOL_ITERATIONS}) reached — stopping", "yellow")
                break

            results, stopped_for_approval = _execute_calls_sync(calls, iteration, pre_approved=pre_approved)
            pre_approved = False

            if stopped_for_approval or _tool_cancel:
                return

            if not results:
                break

            # Send results and wait for next response
            agent_done_event.clear()
            with _state_lock:
                last_full_response = ""
            _streaming_buffer = ""

            if orb:
                orb.state.set_phase(OrbState.TEXT_THINKING, "Agent processing results...")

            parts = []
            for tool_name, result in results:
                output = result.output
                if len(output) > config.MAX_OUTPUT_CHARS:
                    half = config.MAX_OUTPUT_CHARS // 2
                    output = output[:half] + f"\n[...truncated {len(result.output) - config.MAX_OUTPUT_CHARS} chars...]\n" + output[-half:]
                status = "ok" if result.success else "ERROR"
                parts.append(f"[{tool_name} {status}]\n{output}")

            followup = "\n\n".join(parts)
            followup += (
                "\n\n[Reminder] Follow the system message instructions. "
                "Use ONLY markdown fenced blocks for tool calls (```run or ```tool:name). "
                "NEVER use XML tags. When done, summarize briefly with NO tool blocks."
            )

            try:
                await client.send_text(followup)
                await _wait_for_agent("tool_chain")
            except asyncio.TimeoutError as te:
                if orb:
                    orb.state.add_message("sys", f"Agent response timeout — {te}", "red")
                break
            except Exception as e:
                if orb:
                    orb.state.add_message("sys", f"Error sending results: {e}", "red")
                break

            if _tool_cancel or not last_full_response:
                break

            calls = parse_tool_calls(last_full_response)
            if not calls and last_full_response:
                await speak_response(last_full_response)
    except Exception as e:
        if orb:
            orb.state.add_message("sys", f"Tool chain error: {e}", "red")
    finally:
        if not _tool_cancel:
            state.thinking = False
            if orb and state.mode == "text":
                orb.state.set_phase(OrbState.TEXT_IDLE, "Text Mode")
            elif state.mode == "voice":
                state.listening = True
                if orb:
                    orb.state.set_phase(OrbState.LISTENING, "Listening...")


def _execute_calls_sync(
    calls: list[ToolCall], base_iteration: int, pre_approved: bool = False
) -> tuple[list[tuple[str, ToolResult]], bool]:
    """Execute a batch of tool calls, stopping at approval gates."""
    results: list[tuple[str, ToolResult]] = []

    for i, call in enumerate(calls):
        if _tool_cancel:
            return results, False

        tool = get_tool(call.name)
        if not tool:
            _msg(f"Unknown tool: {call.name}", "red")
            results.append((call.name, ToolResult(f"Unknown tool: {call.name}", success=False)))
            continue

        # Approval logic
        is_ro = tool.is_read_only(call.params)
        needs_approval = not is_ro and not state.auto_approve and not pre_approved
        if is_ro and config.AUTO_APPROVE_READS:
            needs_approval = False
        if not is_ro and config.AUTO_APPROVE_WRITES:
            needs_approval = False

        if needs_approval:
            with _state_lock:
                global _pending_tool_calls
                _pending_tool_calls = calls[i:]
            desc = _describe_tool_call(call)
            diff = _preview_diff(call)
            if orb:
                msg = f"⚙ {call.name} — {desc}"
                if diff:
                    msg += f"\n{diff}"
                msg += "\n  ► yes / no / auto"
                orb.state.add_message("sys", msg, "bold yellow")
            return results, True

        # Execute
        if orb:
            orb.state.add_message("tool", f"⚡ {call.name}", "bright_yellow")
            orb.state.set_phase(OrbState.TEXT_THINKING, f"Running {call.name}...")

        try:
            result = tool.execute(call.params)
        except Exception as e:
            result = ToolResult(f"Tool error: {e}", success=False)

        results.append((call.name, result))

        if orb and state.show_output:
            lines = result.output.split("\n")
            preview = "\n".join(lines[:8])
            if len(lines) > 8:
                preview += f"\n... ({len(lines) - 8} more lines)"
            style = "dim white" if result.success else "red"
            orb.state.add_message("tool", preview, style)

    return results, False


def _describe_tool_call(call: ToolCall) -> str:
    """Short human-readable description of a tool call for approval prompt."""
    p = call.params
    if call.name == "terminal":
        return p.get("command", "")[:80]
    if call.name == "file_write":
        return f"write {p.get('path', '?')}"
    if call.name in ("file_edit", "file_line_edit"):
        return f"edit {p.get('path', '?')}"
    if call.name == "git":
        return f"git {p.get('args', '')[:60]}"
    return json.dumps(p)[:80]


def _preview_diff(call: ToolCall) -> str:
    """Generate a short diff preview for file modification tools."""
    p = call.params
    path = p.get("path", "")
    if not path:
        return ""
    try:
        from tools import safe_path
        resolved = safe_path(path)
    except (ValueError, Exception):
        return ""

    if call.name == "file_edit" and os.path.isfile(resolved):
        old = p.get("old_text", "")
        new = p.get("new_text", "")
        if old:
            old_preview = old[:120].replace("\n", "\\n")
            new_preview = new[:120].replace("\n", "\\n")
            return f"  - {old_preview}\n  + {new_preview}"

    if call.name == "file_line_edit" and os.path.isfile(resolved):
        start = p.get("start_line")
        end = p.get("end_line")
        if start and end:
            try:
                with open(resolved, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
                s, e = int(start) - 1, int(end)
                old_lines = lines[s:e]
                old_preview = "".join(old_lines)[:120].replace("\n", "\\n")
                new_preview = p.get("content", "")[:120].replace("\n", "\\n")
                return f"  - L{start}-{end}: {old_preview}\n  + {new_preview}"
            except Exception:
                pass

    if call.name == "file_write":
        if os.path.isfile(resolved):
            try:
                size = os.path.getsize(resolved)
                return f"  ⚠ Overwriting existing file ({size:,} bytes)"
            except OSError:
                pass
        else:
            return "  Creating new file"

    return ""


# ── Server command execution ─────────────────────────────────────────────

async def _run_server_command(raw_command: str):
    """Send a slash command to the server and wait for response."""
    global last_full_response, _streaming_buffer
    state.thinking = True
    agent_done_event.clear()
    with _state_lock:
        last_full_response = ""
    _streaming_buffer = ""

    if orb:
        orb.state.add_message("You", raw_command, "bright_white")
        orb.state.set_phase(OrbState.TEXT_THINKING, "Running server command...")
    try:
        await client.send_command(raw_command)
        await _wait_for_agent("server_command")
        if last_full_response:
            await speak_response(last_full_response)
    except asyncio.TimeoutError as te:
        if orb:
            orb.state.add_message("sys", f"Timeout — {te}", "red")
    except Exception as e:
        if orb:
            orb.state.add_message("sys", f"Server command error: {e}", "red")
    finally:
        state.thinking = False
        if orb and state.mode == "text":
            orb.state.set_phase(OrbState.TEXT_IDLE, "Text Mode")


# ── Command handling ─────────────────────────────────────────────────────

def _msg(text: str, style: str = "dim white"):
    """Show a system message via the orb UI."""
    if orb:
        orb.state.add_message("sys", text, style)


def _sync_session_key():
    """Push the current session key to the orb status bar."""
    if orb:
        orb.state.session_key = config.SESSION_KEY


def _generate_new_session_key() -> str:
    """Generate a unique session key in the format agent:<agent_id>:<name>.

    Uses a short timestamp + 4-char UUID suffix for uniqueness.
    """
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    short_id = uuid.uuid4().hex[:4]
    return f"agent:{config.AGENT_ID}:{ts}_{short_id}"


def handle_input_line(line: str):
    """Called from the orb's keyboard thread when the user presses Enter."""
    global _pending_command, _pending_tool_calls

    if not line:
        return

    # Pending tool call confirmation
    with _state_lock:
        pending_tools = list(_pending_tool_calls)

    if pending_tools:
        lower = line.lower().strip()
        if lower in ("/yes", "yes", "y"):
            with _state_lock:
                calls = list(_pending_tool_calls)
                _pending_tool_calls = []
            asyncio.run_coroutine_threadsafe(_run_tool_chain(calls, pre_approved=True), loop)
            return
        elif lower in ("/auto", "auto"):
            state.auto_approve = True
            if orb:
                orb.state.auto_approve = True
            with _state_lock:
                calls = list(_pending_tool_calls)
                _pending_tool_calls = []
            _msg("Auto-approve ON — /manual to turn off", "green")
            asyncio.run_coroutine_threadsafe(_run_tool_chain(calls, pre_approved=True), loop)
            return
        elif lower in ("/no", "no", "n"):
            with _state_lock:
                _pending_tool_calls = []
            _msg("Tool call denied.")
            state.thinking = False
            if orb and state.mode == "text":
                orb.state.set_phase(OrbState.TEXT_IDLE, "Text Mode")
            return
        # Fall through to normal handling
        with _state_lock:
            _pending_tool_calls = []

    # Pending legacy command confirmation
    if _pending_command:
        lower = line.lower().strip()
        if lower in ("/yes", "yes", "y"):
            cmd = _pending_command
            _pending_command = None
            asyncio.run_coroutine_threadsafe(
                _send_and_process(
                    f"Run this command and report the result: {cmd}",
                    show_user_message=False,
                    phase_label="Running command...",
                ), loop
            )
            return
        elif lower in ("/auto", "auto"):
            state.auto_approve = True
            if orb:
                orb.state.auto_approve = True
            cmd = _pending_command
            _pending_command = None
            _msg("Auto-approve ON — /manual to turn off", "green")
            asyncio.run_coroutine_threadsafe(
                _send_and_process(
                    f"Run this command and report the result: {cmd}",
                    show_user_message=False,
                    phase_label="Running command...",
                ), loop
            )
            return
        elif lower in ("/no", "no", "n"):
            _pending_command = None
            _msg("Command denied.")
            return
        _pending_command = None

    # Slash commands
    if line.startswith("/") or line.lower() in ("exit", "quit"):
        _handle_command(line)
        return

    # Regular chat message
    if state.mode == "text":
        asyncio.run_coroutine_threadsafe(_send_and_process(line), loop)
    else:
        if orb:
            orb.state.add_message("sys", "Type /text to switch to text mode, or just speak", "dim yellow")


_HELP_TEXT = """── Commands ──────────────────────────────
 Chat
  /text, /t ··········· Switch to text mode
  /voice, /v ·········· Switch to voice mode
  /new ················ Start a fresh conversation
  /sessions ··········· Browse & load past sessions

 Tools
  /auto ··············· Auto-approve all tool calls
  /manual ············· Require approval for writes
  /stop ··············· Cancel running tool chain
  /undo ··············· Revert last file change
  /run <cmd> ·········· Run a shell command

 Audio
  /tts ················ Toggle TTS playback
  /speed <0.5-2.0> ···· Set TTS speed
  /enroll <name> ······ Enroll a voice profile
  /speakers ··········· List voice profiles
  /unenroll <name> ···· Remove a voice profile

 Config
  /workspace <dir> ···· Set workspace root
  /tools ·············· List available tools
  /settings ··········· Show/change settings
  /debug ·············· Toggle debug output
  /output ············· Toggle tool output display
  /status ············· Show connection status
  /run <cmd>       Run a shell command directly
  /server <cmd>    Send a command to the gateway
  /help            Show this help
  /quit, exit      Exit K2"""


def _handle_command(cmd: str):
    global _pending_command
    parts = cmd.strip().split(maxsplit=1)
    name = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if name in ("/voice", "/v"):
        state.mode = "voice"
        state.listening = True
        mic.start()
        if orb:
            orb.state.set_phase(OrbState.LISTENING, "Listening...")
            orb.state.set_transcript("")
            orb.state.set_response("")
            orb.state.show_input = False
            orb.state.add_message("sys", "Voice mode — speak into your microphone", "green")

    elif name in ("/text", "/t"):
        state.mode = "text"
        state.listening = False
        mic.stop()
        if orb:
            orb.state.set_phase(OrbState.TEXT_IDLE, "Text Mode")
            orb.state.show_input = True
            orb.state.add_message("sys", "Text mode — type your messages below", "green")

    elif name == "/tts":
        state.tts_enabled = not state.tts_enabled
        _msg(f"TTS {'enabled' if state.tts_enabled else 'disabled'}", "green")

    elif name == "/speed":
        if arg:
            try:
                speed = float(arg)
                if 0.5 <= speed <= 2.0:
                    config.TTS_SPEED = speed
                    _msg(f"Speed set to {speed}", "green")
                else:
                    _msg("Speed must be 0.5-2.0", "red")
            except ValueError:
                _msg("Usage: /speed <0.5-2.0>", "yellow")
        else:
            _msg(f"Current speed: {config.TTS_SPEED}", "green")

    elif name == "/new":
        # Save current session before switching
        asyncio.run_coroutine_threadsafe(_save_current_session(), loop)
        # Reset loaded filepath so the new session doesn't overwrite the old file
        _loaded_session_filepath = None
        # Start a fresh session — increment session key suffix
        state.system_prompt_sent = False
        _undo_stack.clear()
        with _state_lock:
            global _pending_tool_calls
            _pending_tool_calls = []
        _cancel_tool_chain()
        new_key = _generate_new_session_key()
        config.SESSION_KEY = new_key
        config.save_settings()
        _sync_session_key()
        asyncio.run_coroutine_threadsafe(_resubscribe(new_key), loop)
        if orb:
            orb.state.messages.clear()
        _msg(f"New session: {new_key}", "green")

    elif name == "/sessions":
        # Open the session picker in a background coroutine
        asyncio.run_coroutine_threadsafe(_switch_session_interactive(), loop)

    elif name == "/undo":
        entry = pop_undo()
        if entry:
            path, content = entry
            try:
                with open(path, "wb") as f:
                    f.write(content)
                rel = os.path.relpath(path, config.WORKSPACE_ROOT)
                _msg(f"Reverted: {rel}", "green")
            except OSError as e:
                _msg(f"Undo failed: {e}", "red")
        else:
            _msg("Nothing to undo.", "yellow")

    elif name == "/help":
        _msg(_HELP_TEXT, "green")

    elif name == "/enroll":
        if not arg:
            _msg("Usage: /enroll <name>", "yellow")
            return
        _start_enrollment(arg)

    elif name == "/speakers":
        names = list_speakers()
        if names:
            _msg(f"Enrolled: {', '.join(names)}", "green")
        else:
            _msg("No speakers enrolled. Use /enroll <name>", "yellow")

    elif name == "/unenroll":
        if not arg:
            _msg("Usage: /unenroll <name>", "yellow")
            return
        if delete_speaker(arg):
            _msg(f"Removed speaker '{arg}'", "green")
        else:
            _msg(f"Speaker '{arg}' not found", "red")

    elif name == "/status":
        asyncio.run_coroutine_threadsafe(_print_status(), loop)

    elif name in ("/quit", "/exit", "exit", "quit"):
        asyncio.run_coroutine_threadsafe(_shutdown(), loop)

    elif name == "/yes":
        _msg("Nothing to approve.")

    elif name == "/no":
        _pending_command = None

    elif name == "/auto":
        state.auto_approve = True
        if orb:
            orb.state.auto_approve = True
        _msg("Auto-approve ON — commands run without confirmation", "green")

    elif name == "/manual":
        state.auto_approve = False
        if orb:
            orb.state.auto_approve = False
        _msg("Auto-approve OFF — commands need confirmation", "green")

    elif name == "/stop":
        _cancel_tool_chain()

    elif name == "/debug":
        state.debug = not state.debug
        _msg(f"Debug {'ON — raw responses shown' if state.debug else 'OFF'}", "green")

    elif name == "/output":
        state.show_output = not state.show_output
        label = "ON — command output shown" if state.show_output else "OFF — command output hidden"
        _msg(f"Output display {label}", "green")

    elif name == "/run":
        if arg:
            asyncio.run_coroutine_threadsafe(
                _send_and_process(
                    f"Run this shell command and report the output:\n```run\n{arg}\n```",
                    show_user_message=True,
                    user_label="You",
                    phase_label="Running command...",
                ), loop
            )
        else:
            _msg("Usage: /run <command>", "yellow")

    elif name == "/server":
        if arg:
            asyncio.run_coroutine_threadsafe(_run_server_command("/" + arg), loop)
        else:
            _msg("Usage: /server <command>", "yellow")

    elif name == "/cmd":
        if arg:
            asyncio.run_coroutine_threadsafe(_run_server_command("/" + arg), loop)
        else:
            _msg("Usage: /cmd <command>  (e.g. /cmd status)", "yellow")

    elif name == "/settings":
        if not arg:
            token_display = f"{config.AUTH_TOKEN[:8]}...{config.AUTH_TOKEN[-4:]}" if config.AUTH_TOKEN else "(not set)"
            _msg(f"Gateway: {config.GATEWAY_URI}", "green")
            _msg(f"Token: {token_display}", "green")
            _msg(f"Agent: {config.AGENT_ID} | Session: {config.SESSION_KEY}", "green")
            _msg(f"TTS Speed: {config.TTS_SPEED}", "green")
            _msg(f"Workspace: {config.WORKSPACE_ROOT}", "green")
            _msg(f"Undo stack: {len(_undo_stack)} entries", "green")
            _msg("Usage: /settings <key> <value>", "green")
            _msg("Keys: gateway, token, agent, session, speed", "green")
        else:
            sparts = arg.split(maxsplit=1)
            skey = sparts[0].lower()
            sval = sparts[1].strip() if len(sparts) > 1 else ""
            if not sval:
                _msg(f"Usage: /settings {skey} <value>", "yellow")
            elif skey == "gateway":
                config.GATEWAY_URI = sval
                config.save_settings()
                _msg(f"Gateway set to {sval} (restart to apply)", "green")
            elif skey == "token":
                config.AUTH_TOKEN = sval
                config.save_settings()
                _msg("Token updated (restart to apply)", "green")
            elif skey == "agent":
                config.AGENT_ID = sval
                config.SESSION_KEY = f"agent:{sval}:main"
                config.save_settings()
                _msg(f"Agent set to {sval} (restart to apply)", "green")
            elif skey == "session":
                config.SESSION_KEY = sval
                config.save_settings()
                _msg(f"Session set to {sval} (restart to apply)", "green")
            elif skey == "speed":
                try:
                    sp = float(sval)
                    if 0.5 <= sp <= 2.0:
                        config.TTS_SPEED = sp
                        config.save_settings()
                        _msg(f"Speed set to {sp}", "green")
                    else:
                        _msg("Speed must be 0.5-2.0", "red")
                except ValueError:
                    _msg("Invalid speed value", "red")
            else:
                _msg(f"Unknown setting: {skey}", "yellow")

    elif name == "/workspace":
        if arg:
            p = os.path.realpath(arg)
            if os.path.isdir(p):
                config.WORKSPACE_ROOT = p
                config.save_settings()
                _msg(f"Workspace root: {p}", "green")
            else:
                _msg(f"Not a directory: {arg}", "red")
        else:
            _msg(f"Workspace root: {config.WORKSPACE_ROOT}", "green")

    elif name == "/tools":
        tools = all_tools()
        _msg(f"Available tools ({len(tools)}):", "green")
        for t in tools.values():
            ro = "read-only" if t.read_only else "write"
            _msg(f"  {t.name} — {t.description} [{ro}]", "dim green")

    else:
        # Unknown local command — forward to server
        full_cmd = cmd.strip()
        asyncio.run_coroutine_threadsafe(_run_server_command(full_cmd), loop)


# ── Session management ───────────────────────────────────────────────────

async def _resubscribe(new_session_key: str):
    """Re-subscribe to a new session on the gateway."""
    try:
        await client.subscribe_session(new_session_key)
        _msg(f"Subscribed to {new_session_key}", "dim green")
    except Exception as e:
        _msg(f"Subscribe error: {e}", "red")


async def _switch_session_interactive():
    """Show the session picker and switch to the chosen session."""
    # Save current session first
    await _save_current_session()

    # Stop the orb so its Live display and key loop don't fight the picker
    if orb:
        orb.stop()

    # The picker uses blocking terminal I/O, so run in a thread
    result = await asyncio.get_event_loop().run_in_executor(None, pick_session)
    action, data = result

    if action == "quit":
        # Restart the orb and return
        if orb:
            orb.start(input_callback=handle_input_line)
            orb.state.session_key = config.SESSION_KEY
            orb.state.auto_approve = state.auto_approve
        return

    if action == "new":
        # Same logic as /new command
        state.system_prompt_sent = False
        _undo_stack.clear()
        with _state_lock:
            global _pending_tool_calls
            _pending_tool_calls = []
        _cancel_tool_chain()
        new_key = _generate_new_session_key()
        config.SESSION_KEY = new_key
        config.save_settings()
        _sync_session_key()
        await _resubscribe(new_key)
        if orb:
            orb.state.messages.clear()
            orb.start(input_callback=handle_input_line)
            orb.state.session_key = config.SESSION_KEY
            orb.state.auto_approve = state.auto_approve
        _msg(f"New session: {new_key}", "green")
        return

    if action == "load" and data:
        session_key = data.get("session_key", "")
        messages = data.get("messages", [])
        if not session_key:
            if orb:
                orb.start(input_callback=handle_input_line)
            _msg("Invalid session data", "red")
            return
        config.SESSION_KEY = session_key
        config.save_settings()
        _sync_session_key()
        state.system_prompt_sent = True  # system prompt was already sent in this session
        _undo_stack.clear()
        await _resubscribe(session_key)
        if orb:
            orb.state.messages.clear()
            # Display loaded history
            orb.state.add_message("sys", f"── Loaded session: {session_key} ({len(messages)} messages) ──", "dim cyan")
            for msg in messages:
                if isinstance(msg, dict):
                    role = msg.get("role", msg.get("sender", "?"))
                    text = GatewayClient._extract_message_text(msg)
                    if not text:
                        raw_content = msg.get("text", msg.get("content", ""))
                        if isinstance(raw_content, list):
                            parts = []
                            for block in raw_content:
                                if isinstance(block, dict) and block.get("type") == "text":
                                    parts.append(block.get("text", ""))
                                elif isinstance(block, str):
                                    parts.append(block)
                            text = "".join(parts)
                        elif isinstance(raw_content, str):
                            text = raw_content
                    if not text:
                        continue
                    display = text[:500] + "..." if len(text) > 500 else text
                    if role in ("assistant", "agent", "bot"):
                        orb.state.add_message("K2", display, "bright_cyan")
                    elif role in ("user", "human"):
                        orb.state.add_message("You", display, "bright_white")
                    else:
                        orb.state.add_message(role, display, "dim white")
            orb.state.add_message("sys", "── End of history ──", "dim cyan")
            orb.start(input_callback=handle_input_line)
            orb.state.session_key = config.SESSION_KEY
            orb.state.auto_approve = state.auto_approve
        _msg(f"Resumed session: {session_key}", "green")


# ── Enrollment ───────────────────────────────────────────────────────────

_enrollment_name: str | None = None
_enrollment_active: bool = False


def _start_enrollment(name: str):
    global _enrollment_name, _enrollment_active
    _enrollment_name = name
    _enrollment_active = True
    _msg(f"Recording voice sample for '{name}'...", "green")
    _msg(f"Speak naturally for ~{config.ENROLL_DURATION_S}s, then go silent.", "green")
    if mic._running:
        mic.stop()
    enrollment_mic = MicCapture(on_utterance=_on_enrollment_utterance)
    enrollment_mic.start()
    state._enrollment_mic = enrollment_mic


def _on_enrollment_utterance(wav_bytes: bytes):
    global _enrollment_active
    if not _enrollment_active:
        return
    _enrollment_active = False
    if hasattr(state, '_enrollment_mic'):
        state._enrollment_mic.stop()
        delattr(state, '_enrollment_mic')
    try:
        enroll_speaker(_enrollment_name, wav_bytes)
        _msg(f"Speaker '{_enrollment_name}' enrolled!", "green")
    except Exception as e:
        _msg(f"Enroll failed: {e}", "red")
    if state.mode == "voice":
        mic.start()


async def _print_status():
    try:
        tts = await client.tts_status()
        _msg(f"Mode: {state.mode} | TTS: {state.tts_enabled} | Provider: {tts}", "green")
        _msg(f"Session: {config.SESSION_KEY} | Auto-approve: {state.auto_approve}", "green")
        _msg(f"Undo stack: {len(_undo_stack)} | Debug: {state.debug}", "green")
    except Exception as e:
        _msg(f"Mode: {state.mode} | TTS: {state.tts_enabled} | Error: {e}", "yellow")


async def _save_current_session():
    """Fetch current thread from server and save locally."""
    global _loaded_session_filepath
    if not client:
        return
    try:
        raw = await client.fetch_thread(config.SESSION_KEY)
        messages = _extract_messages_from_thread(raw)
        if messages:
            saved_path = _save_session_to_disk(config.SESSION_KEY, messages, filepath=_loaded_session_filepath)
            _loaded_session_filepath = saved_path
    except Exception as e:
        print(f"[session] Could not save session: {e}")


def _extract_messages_from_thread(raw_thread) -> list[dict]:
    """Extract the message list from a raw chat.history response."""
    if isinstance(raw_thread, dict):
        for key in ("messages", "items", "transcript", "history", "data", "results", "rows"):
            if key in raw_thread and isinstance(raw_thread[key], list):
                return raw_thread[key]
    elif isinstance(raw_thread, list):
        return raw_thread
    return []


async def _shutdown():
    # Save current session history locally before exiting
    await _save_current_session()
    # Unsubscribe from the session (don't reset — preserve server history for resume)
    if client:
        await client.unsubscribe_session(config.SESSION_KEY)
    if orb:
        orb.stop()
    if mic:
        mic.stop()
    if client:
        await client.disconnect()
    # Signal the main loop to exit cleanly
    if _shutdown_event:
        _shutdown_event.set()


# ── Main ─────────────────────────────────────────────────────────────────

async def main():
    global loop, client, mic, orb, agent_done_event, _shutdown_event

    loop = asyncio.get_event_loop()
    agent_done_event = asyncio.Event()
    _shutdown_event = asyncio.Event()

    # Print startup banner BEFORE the orb takes over the screen
    print("=" * 60)
    print("  K2 — OpenClaw Autonomous Agent")
    print(f"  Gateway: {config.GATEWAY_URI}")
    print(f"  Workspace: {config.WORKSPACE_ROOT}")
    tools = all_tools()
    print(f"  Tools: {', '.join(tools.keys())}")
    print("=" * 60)
    print()

    # Connect to gateway
    client = GatewayClient(on_agent_text=on_agent_text, on_agent_done=on_agent_done)

    print("[gateway] Connecting...")
    try:
        await client.connect()
    except Exception as e:
        print(f"[gateway] Failed to connect: {e}")
        print(f"\n  1. Is the gateway running at {config.GATEWAY_URI}?")
        print("  2. Is AUTH_TOKEN correct?")
        return

    # ── Clear terminal before UI ──────────────────────────────────────
    import shutil as _shutil
    os.system("cls" if platform.system() == "Windows" else "clear")

    # ── Session picker ────────────────────────────────────────────────
    from session_store import list_sessions as _list_saved_sessions
    saved, _ = _list_saved_sessions(page=0, page_size=1)
    session_messages_from_file: list[dict] = []

    if saved:
        # There are saved sessions — show the interactive picker
        print()
        action, data = await loop.run_in_executor(None, pick_session)
        if action == "quit":
            await client.disconnect()
            return
        elif action == "load" and data:
            global _loaded_session_filepath
            session_key = data.get("session_key", "")
            session_messages_from_file = data.get("messages", [])
            _loaded_session_filepath = data.get("_filepath")
            if session_key:
                config.SESSION_KEY = session_key
                config.save_settings()
                state.system_prompt_sent = True
                print(f"[session] Resuming session: {session_key}")
        elif action == "new":
            # Generate a unique new session key
            new_key = _generate_new_session_key()
            config.SESSION_KEY = new_key
            config.save_settings()
            state.system_prompt_sent = False
            print(f"[session] Starting new session: {new_key}")
    else:
        print("[session] No saved sessions found — starting fresh.")

    try:
        await client.subscribe_session(config.SESSION_KEY)
        print(f"[session] Subscribed to '{config.SESSION_KEY}'")
    except Exception as e:
        print(f"[session] Warning: {e}")

    # Fetch existing thread history from server (used when no local file loaded)
    thread_messages = []
    if not session_messages_from_file:
        raw_thread = None
        try:
            raw_thread = await client.fetch_thread(config.SESSION_KEY)
            thread_messages = _extract_messages_from_thread(raw_thread)
        except Exception as e:
            print(f"[session] Could not fetch thread: {e}")
    else:
        thread_messages = session_messages_from_file

    try:
        tts = await client.tts_status()
        print(f"[tts] Status: {tts}")
    except Exception as e:
        print(f"[tts] Warning: {e}")

    # Clear terminal before launching the orb UI
    os.system("cls" if platform.system() == "Windows" else "clear")

    # Create and start the orb
    orb = OrbDisplay()

    def _on_mic_energy(energy: float):
        orb.state.set_energy(energy)
        if energy > 0.3 and state.listening and not state.thinking:
            orb.state.set_phase(OrbState.SPEAKING_IN, "Hearing you...")
        elif state.listening and not state.thinking and not state.speaking:
            orb.state.set_phase(OrbState.LISTENING, "Listening...")

    mic = MicCapture(on_utterance=on_voice_utterance, on_energy=_on_mic_energy)

    orb.start(input_callback=handle_input_line)
    orb.state.set_phase(OrbState.TEXT_IDLE, "Ready")
    orb.state.session_key = config.SESSION_KEY
    orb.state.auto_approve = state.auto_approve

    # Display thread history
    if thread_messages:
        orb.state.add_message("sys", f"── Thread history ({len(thread_messages)} messages) ──", "dim cyan")
        for msg in thread_messages:
            if isinstance(msg, dict):
                role = msg.get("role", msg.get("sender", "?"))
                text = GatewayClient._extract_message_text(msg)
                if not text:
                    raw_content = msg.get("text", msg.get("content", ""))
                    if isinstance(raw_content, list):
                        parts = []
                        for block in raw_content:
                            if isinstance(block, dict) and block.get("type") == "text":
                                parts.append(block.get("text", ""))
                            elif isinstance(block, str):
                                parts.append(block)
                        text = "".join(parts)
                    elif isinstance(raw_content, str):
                        text = raw_content
                if not text:
                    continue
                display = text[:500] + "..." if len(text) > 500 else text
                if role in ("assistant", "agent", "bot"):
                    orb.state.add_message("K2", display, "bright_cyan")
                elif role in ("user", "human"):
                    orb.state.add_message("You", display, "bright_white")
                else:
                    orb.state.add_message(role, display, "dim white")
        orb.state.add_message("sys", "── End of history ──", "dim cyan")

    _msg("Type /help for commands", "dim green")

    # Keep the async loop alive until shutdown is requested
    try:
        await _shutdown_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        try:
            await _save_current_session()
        except Exception as e:
            print(f"[session] Could not save on exit: {e}")
        try:
            if client:
                await client.unsubscribe_session(config.SESSION_KEY)
        except Exception:
            pass
        if orb:
            orb.stop()
        if mic:
            mic.stop()
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass
        print("\n[K2] Goodbye!")


def cli_entry():
    """Sync entry point for console_scripts."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[K2] Goodbye!")


if __name__ == "__main__":
    cli_entry()
