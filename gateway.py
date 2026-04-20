"""OpenClaw Gateway WebSocket client — handles protocol, RPC, events, and auto-reconnect."""

import asyncio
import json
import os
import uuid
import base64
import time

import websockets

import config
from device import build_connect_params, save_device_token, load_device_token, get_device_id


class GatewayClient:
    """Manages the WebSocket connection to the OpenClaw gateway with auto-reconnect."""

    def __init__(self, on_agent_text=None, on_agent_done=None, on_tool_request=None):
        self.ws = None
        self._req_id = 0
        self._pending: dict[str, asyncio.Future] = {}
        self._on_agent_text = on_agent_text    # callback(text_chunk)
        self._on_agent_done = on_agent_done    # callback(full_text)
        self._on_tool_request = on_tool_request  # callback(tool_name, params) — for agent tool calls
        self._event_task = None
        self._reconnect_task = None
        self._response_buffer: dict[str, str] = {}  # session_key -> accumulated text
        self._subscribed_session: str | None = None
        self._subscription_confirmed = False
        self._pending_events: list[dict] = []  # events queued before subscription confirmed
        self._connected = False
        self._should_reconnect = True
        self._reconnect_delay = 1.0  # exponential backoff start
        self._max_reconnect_delay = 60.0
        self._on_status = None  # callback(status_str) for UI

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def connect(self):
        auth_token = config.AUTH_TOKEN or os.environ.get("OPENCLAW_AUTH_TOKEN", "")
        while True:
            try:
                await self._do_connect(auth_token, include_device=True)
                self._connected = True
                self._reconnect_delay = 1.0  # reset backoff on success
                return
            except RuntimeError as e:
                err_str = str(e)
                if "PAIRING_REQUIRED" in err_str or "pairing required" in err_str.lower():
                    print()
                    print("=" * 60)
                    print("  DEVICE PAIRING REQUIRED")
                    print("  Approve this device from the OpenClaw Control UI,")
                    print("  then press Enter here to retry.")
                    print("=" * 60)
                    await asyncio.get_event_loop().run_in_executor(None, input)
                    continue
                raise

    async def _do_connect(self, auth_token: str, include_device: bool):
        self.ws = await websockets.connect(
            config.GATEWAY_URI,
            max_size=10 * 1024 * 1024,
            ping_interval=30,
            ping_timeout=20,
        )

        # 1. Wait for connect.challenge
        challenge_raw = await self.ws.recv()
        challenge = json.loads(challenge_raw)
        if challenge.get("type") != "event" or challenge.get("event") != "connect.challenge":
            raise RuntimeError(f"Expected connect.challenge, got: {challenge}")

        nonce = challenge["payload"]["nonce"]

        # 2. Send connect request
        params = build_connect_params(nonce, auth_token, include_device=include_device)
        connect_req = {
            "type": "req",
            "id": self._next_id(),
            "method": "connect",
            "params": params,
        }
        await self.ws.send(json.dumps(connect_req))

        # 3. Wait for hello-ok
        hello_raw = await self.ws.recv()
        hello = json.loads(hello_raw)

        if hello.get("type") == "res" and hello.get("ok"):
            payload = hello.get("payload", {})
            # Persist device token if issued
            auth_resp = payload.get("auth", {})
            dt = auth_resp.get("deviceToken")
            if dt:
                save_device_token(dt)
            protocol = payload.get("protocol", "?")
            role = auth_resp.get("role", "?")
            scopes = auth_resp.get("scopes", [])
            print(f"[gateway] Connected (protocol {protocol}, role={role}, scopes={scopes})")
        else:
            error = hello.get("error", hello)
            raise RuntimeError(f"Gateway connect failed: {error}")

        # 4. Start background event listener
        self._event_task = asyncio.create_task(self._event_loop())

    async def _reconnect_loop(self):
        """Auto-reconnect with exponential backoff when connection drops."""
        while self._should_reconnect:
            delay = self._reconnect_delay
            if self._on_status:
                self._on_status(f"Reconnecting in {delay:.0f}s...")
            print(f"[gateway] Reconnecting in {delay:.1f}s...")
            await asyncio.sleep(delay)
            self._reconnect_delay = min(self._reconnect_delay * 2, self._max_reconnect_delay)

            try:
                await self.connect()
                # Re-subscribe to session if we had one
                if self._subscribed_session:
                    await self.subscribe_session(self._subscribed_session)
                if self._on_status:
                    self._on_status("Connected")
                print("[gateway] Reconnected successfully")
                return
            except Exception as e:
                print(f"[gateway] Reconnect failed: {e}")

    async def disconnect(self):
        self._should_reconnect = False
        self._connected = False
        if self._reconnect_task:
            self._reconnect_task.cancel()
        if self._event_task:
            self._event_task.cancel()
        if self.ws:
            await self.ws.close()

    # ------------------------------------------------------------------
    # RPC helpers
    # ------------------------------------------------------------------

    def _next_id(self) -> str:
        self._req_id += 1
        return f"k2-{self._req_id}"

    async def rpc(self, method: str, params: dict | None = None, timeout: float = 60) -> dict:
        req_id = self._next_id()
        fut = asyncio.get_event_loop().create_future()
        self._pending[req_id] = fut

        msg = {"type": "req", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        await self.ws.send(json.dumps(msg))

        try:
            result = await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)
        return result

    # ------------------------------------------------------------------
    # Agent / session methods
    # ------------------------------------------------------------------

    async def subscribe_session(self, session_key: str):
        """Subscribe to message events for a session."""
        await self.rpc("sessions.messages.subscribe", {"key": session_key})
        self._subscribed_session = session_key
        self._subscription_confirmed = True
        # Flush any events that arrived before subscription was confirmed
        pending = self._pending_events
        self._pending_events = []
        for evt in pending:
            self._handle_event(evt)

    async def send_text(self, text: str, session_key: str | None = None):
        """Send a text message to the agent via chat.send."""
        sk = session_key or config.SESSION_KEY
        self._response_buffer[sk] = ""
        idempotency_key = str(uuid.uuid4())
        result = await self.rpc("chat.send", {
            "sessionKey": sk,
            "message": text,
            "idempotencyKey": idempotency_key,
        })
        return result

    async def send_audio(self, wav_bytes: bytes, session_key: str | None = None, speaker_label: str | None = None):
        """Send audio for transcription + agent processing via chat.send with media."""
        sk = session_key or config.SESSION_KEY
        self._response_buffer[sk] = ""
        idempotency_key = str(uuid.uuid4())
        audio_b64 = base64.b64encode(wav_bytes).decode()
        # If speaker identified, prepend label so the agent knows who's talking
        message = f"[Speaker: {speaker_label}]" if speaker_label else ""
        result = await self.rpc("chat.send", {
            "sessionKey": sk,
            "message": message,
            "media": [{
                "data": audio_b64,
                "mimeType": "audio/wav",
                "filename": "voice.wav",
            }],
            "idempotencyKey": idempotency_key,
        })
        return result

    async def fetch_thread(self, session_key: str | None = None) -> dict:
        """Fetch the full message history for the current session using chat.history."""
        sk = session_key or config.SESSION_KEY
        result = await self.rpc("chat.history", {"sessionKey": sk}, timeout=15)
        return result

    async def send_command(self, message: str, session_key: str | None = None) -> dict:
        """Send a raw message (e.g. /status) as a plain chat message."""
        sk = session_key or config.SESSION_KEY
        self._response_buffer[sk] = ""
        idempotency_key = str(uuid.uuid4())
        result = await self.rpc("chat.send", {
            "sessionKey": sk,
            "message": message,
            "idempotencyKey": idempotency_key,
        })
        return result

    async def tts_convert(self, text: str) -> dict:
        """Call tts.convert to synthesize speech from text (returns audioPath — local only)."""
        return await self.rpc("tts.convert", {"text": text}, timeout=30)

    async def talk_speak(self, text: str, speed: float | None = None) -> dict:
        """Call talk.speak to synthesize speech and get audio inline as base64."""
        params = {"text": text}
        if speed is not None:
            params["speed"] = speed
        return await self.rpc("talk.speak", params, timeout=30)

    async def tts_status(self) -> dict:
        """Get TTS status."""
        return await self.rpc("tts.status")

    async def reset_session(self, session_key: str | None = None) -> dict | None:
        """Reset the session on OpenClaw by sending /reset via chat.send.

        This creates a new sessionId for the same sessionKey, effectively
        clearing the conversation history on the server.
        """
        try:
            return await self.send_command("/reset", session_key)
        except Exception:
            return None

    async def unsubscribe_session(self, session_key: str) -> dict | None:
        """Attempt to unsubscribe from a session. Returns None on failure."""
        try:
            return await self.rpc("sessions.messages.unsubscribe", {"key": session_key}, timeout=10)
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Background event loop
    # ------------------------------------------------------------------

    async def _event_loop(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                msg_type = msg.get("type")

                if msg_type == "res":
                    req_id = msg.get("id")
                    fut = self._pending.get(req_id)
                    if fut and not fut.done():
                        if msg.get("ok"):
                            fut.set_result(msg.get("payload", {}))
                        else:
                            fut.set_exception(
                                RuntimeError(f"RPC error: {msg.get('error', msg)}")
                            )

                elif msg_type == "event":
                    await self._handle_event(msg)

        except websockets.exceptions.ConnectionClosed:
            print("[gateway] Connection closed")
            self._connected = False
            if self._should_reconnect:
                self._reconnect_task = asyncio.create_task(self._reconnect_loop())
        except asyncio.CancelledError:
            pass

    async def _handle_event(self, msg: dict):
        event = msg.get("event", "")
        payload = msg.get("payload", {})

        if event == "tick":
            pass  # keepalive

        elif event == "chat":
            session_key = payload.get("sessionKey", "")
            state = payload.get("state", "")

            # Strict session filtering: drop events not matching our subscription
            if not self._subscription_confirmed:
                # Queue events until we have a confirmed subscription
                self._pending_events.append(msg)
                return
            if session_key != self._subscribed_session:
                return

            if state == "delta":
                text = payload.get("text", "")
                if text:
                    self._response_buffer.setdefault(session_key, "")
                    self._response_buffer[session_key] += text
                    if self._on_agent_text:
                        self._on_agent_text(text)

            elif state == "final":
                message = payload.get("message")
                text = self._extract_message_text(message)
                # If we had no deltas, the full text is in the final message
                buffered = self._response_buffer.get(session_key, "")
                if text and not buffered:
                    if self._on_agent_text:
                        self._on_agent_text(text)
                    buffered = text
                if self._on_agent_done:
                    self._on_agent_done(buffered or text or "")
                self._response_buffer[session_key] = ""

            elif state == "error":
                error_msg = payload.get("errorMessage", "Unknown error")
                if self._on_agent_text:
                    self._on_agent_text(f"[error] {error_msg}")
                if self._on_agent_done:
                    self._on_agent_done(f"[error] {error_msg}")
                self._response_buffer[session_key] = ""

        elif event == "session.message":
            # Session transcript update — may also carry response text
            pass

        elif event == "presence":
            pass

        elif event == "shutdown":
            print("[gateway] Server shutting down")

        # else: unhandled event

    @staticmethod
    def _extract_message_text(message) -> str:
        """Extract text from a transcript message object."""
        if not message or not isinstance(message, dict):
            return ""
        content = message.get("content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
            return "".join(parts)
        return ""
