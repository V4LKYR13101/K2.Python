"""Audio utilities: capture, VAD, and playback."""

import io
import os
import platform
import struct
import threading
import numpy as np
import sounddevice as sd

# Suppress HuggingFace Hub unauthenticated warning
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")

import config


# ---------------------------------------------------------------------------
# Voice Activity Detection (energy-based, no external VAD library needed)
# ---------------------------------------------------------------------------

def rms_energy(audio_chunk: np.ndarray) -> float:
    """Compute RMS energy of an int16 audio chunk."""
    if audio_chunk.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(audio_chunk.astype(np.float64) ** 2)))


class VoiceDetector:
    """Simple energy-based VAD with silence timeout."""

    def __init__(
        self,
        threshold: float = config.ENERGY_THRESHOLD,
        silence_timeout: float = config.SILENCE_TIMEOUT_S,
        frame_duration_ms: int = config.BLOCK_DURATION_MS,
        sample_rate: int = config.SAMPLE_RATE,
    ):
        self.threshold = threshold
        self.silence_timeout = silence_timeout
        self.frame_duration_ms = frame_duration_ms
        self.sample_rate = sample_rate
        self.frame_size = int(sample_rate * frame_duration_ms / 1000)

        self._speech_started = False
        self._silence_frames = 0
        self._max_silence_frames = int(
            silence_timeout / (frame_duration_ms / 1000)
        )
        self._buffer: list[bytes] = []

    def reset(self):
        self._speech_started = False
        self._silence_frames = 0
        self._buffer.clear()

    def feed(self, frame: np.ndarray) -> bytes | None:
        """Feed a frame of int16 audio. Returns complete utterance bytes (WAV)
        when speech ends, or None if still collecting."""
        energy = rms_energy(frame)
        raw = frame.tobytes()

        if energy >= self.threshold:
            self._speech_started = True
            self._silence_frames = 0
            self._buffer.append(raw)
        elif self._speech_started:
            self._silence_frames += 1
            self._buffer.append(raw)
            if self._silence_frames >= self._max_silence_frames:
                # Speech ended — build WAV and return
                wav = self._build_wav()
                self.reset()
                return wav
        # else: silence before any speech — ignore
        return None

    def _build_wav(self) -> bytes:
        raw = b"".join(self._buffer)
        buf = io.BytesIO()
        # Write minimal WAV header
        num_samples = len(raw) // 2  # int16
        data_size = num_samples * 2
        buf.write(b"RIFF")
        buf.write(struct.pack("<I", 36 + data_size))
        buf.write(b"WAVE")
        buf.write(b"fmt ")
        buf.write(struct.pack("<I", 16))           # chunk size
        buf.write(struct.pack("<H", 1))            # PCM
        buf.write(struct.pack("<H", 1))            # mono
        buf.write(struct.pack("<I", self.sample_rate))
        buf.write(struct.pack("<I", self.sample_rate * 2))  # byte rate
        buf.write(struct.pack("<H", 2))            # block align
        buf.write(struct.pack("<H", 16))           # bits per sample
        buf.write(b"data")
        buf.write(struct.pack("<I", data_size))
        buf.write(raw)
        return buf.getvalue()


# ---------------------------------------------------------------------------
# Microphone capture (runs in a background thread via sounddevice callback)
# ---------------------------------------------------------------------------

class MicCapture:
    """Continuous mic capture that feeds frames to a VoiceDetector."""

    def __init__(self, on_utterance, on_energy=None):
        """on_utterance(wav_bytes) is called from the audio thread when speech ends.
        on_energy(float) is called every frame with the normalized energy (0.0-1.0)."""
        self.on_utterance = on_utterance
        self.on_energy = on_energy
        self.detector = VoiceDetector()
        self._stream = None
        self._running = False
        # On Linux/ALSA the default device may not support 16kHz natively.
        # Capture at the device's native rate and resample in the callback.
        self._device_rate: int = config.SAMPLE_RATE
        self._need_resample = False

    def _pick_rate(self) -> int:
        """Return a sample rate the default input device actually supports."""
        target = config.SAMPLE_RATE
        try:
            sd.check_input_settings(samplerate=target, channels=config.CHANNELS, dtype="int16")
            return target
        except Exception:
            pass
        # Fall back to the device's default rate
        try:
            info = sd.query_devices(sd.default.device[0], "input")
            native = int(info["default_samplerate"])
            sd.check_input_settings(samplerate=native, channels=config.CHANNELS, dtype="int16")
            return native
        except Exception:
            return target

    def start(self):
        self._running = True
        self.detector.reset()
        self._device_rate = self._pick_rate()
        self._need_resample = self._device_rate != config.SAMPLE_RATE
        blocksize = int(self._device_rate * config.BLOCK_DURATION_MS / 1000)
        self._stream = sd.InputStream(
            samplerate=self._device_rate,
            channels=config.CHANNELS,
            dtype="int16",
            blocksize=blocksize,
            callback=self._audio_callback,
        )
        self._stream.start()

    def stop(self):
        self._running = False
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        self.detector.reset()

    def _resample(self, data: np.ndarray) -> np.ndarray:
        """Resample int16 mono from device rate to target rate."""
        ratio = config.SAMPLE_RATE / self._device_rate
        n_out = int(len(data) * ratio)
        indices = (np.arange(n_out) / ratio).astype(np.int64)
        indices = np.clip(indices, 0, len(data) - 1)
        return data[indices]

    def _audio_callback(self, indata, frames, time_info, status):
        if not self._running:
            return
        frame = indata[:, 0].copy()  # mono
        if self._need_resample:
            frame = self._resample(frame)
        # Report energy for visualisation (normalise to 0-1 range)
        if self.on_energy is not None:
            energy = rms_energy(frame)
            normalised = min(1.0, energy / max(self.detector.threshold * 3, 1))
            try:
                self.on_energy(normalised)
            except Exception:
                pass
        result = self.detector.feed(frame)
        if result is not None:
            # Dispatch off the audio thread
            threading.Thread(target=self.on_utterance, args=(result,), daemon=True).start()


# ---------------------------------------------------------------------------
# Audio playback
# ---------------------------------------------------------------------------

def play_audio_bytes(audio_data: bytes, sample_rate: int = config.PLAYBACK_SAMPLE_RATE):
    """Play raw PCM int16 mono audio bytes through speakers."""
    samples = np.frombuffer(audio_data, dtype=np.int16).astype(np.float32) / 32768.0
    sd.play(samples, samplerate=sample_rate, blocking=True)


def play_wav_bytes(wav_data: bytes):
    """Parse and play a WAV file from bytes, respecting its actual format."""
    import wave
    wf = wave.open(io.BytesIO(wav_data), "rb")
    rate = wf.getframerate()
    channels = wf.getnchannels()
    sampwidth = wf.getsampwidth()
    raw = wf.readframes(wf.getnframes())
    wf.close()

    if sampwidth == 2:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        samples = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    if channels > 1:
        samples = samples.reshape((-1, channels))
    sd.play(samples, samplerate=rate, blocking=True)


def play_mp3_bytes(mp3_data: bytes):
    """Decode MP3/OGG/other compressed audio bytes via PyAV and play through speakers."""
    try:
        import av
        container = av.open(io.BytesIO(mp3_data))
        stream = container.streams.audio[0]
        frames = []
        for frame in container.decode(stream):
            arr = frame.to_ndarray()  # shape: (channels, samples) float32 or similar
            frames.append(arr)
        container.close()
        if not frames:
            return
        audio = np.concatenate(frames, axis=-1)  # (channels, total_samples)
        # av returns (channels, samples) — transpose to (samples, channels) for sounddevice
        if audio.ndim == 2:
            if audio.shape[0] <= 8:  # channels-first
                audio = audio.T
        # Ensure float32 in [-1, 1] range
        if audio.dtype != np.float32:
            if np.issubdtype(audio.dtype, np.integer):
                info = np.iinfo(audio.dtype)
                audio = audio.astype(np.float32) / max(abs(info.min), abs(info.max))
            else:
                audio = audio.astype(np.float32)
        rate = stream.rate or stream.codec_context.sample_rate or 24000
        sd.play(audio, samplerate=rate, blocking=True)
    except Exception as e:
        print(f"[audio] Playback error: {e}")


def play_audio_auto(data: bytes, content_type: str = "audio/mp3"):
    """Auto-detect format and play."""
    if data[:4] == b"RIFF":
        play_wav_bytes(data)
    elif content_type and "pcm" in content_type:
        play_audio_bytes(data)
    else:
        play_mp3_bytes(data)


# ---------------------------------------------------------------------------
# Speech-to-text (openai-whisper)
# ---------------------------------------------------------------------------

_whisper_model = None


def _get_whisper():
    """Lazy-load the openai-whisper model."""
    global _whisper_model
    if _whisper_model is None:
        import whisper
        model_size = config.WHISPER_MODEL
        print(f"[stt] Loading whisper model '{model_size}'...")
        _whisper_model = whisper.load_model(model_size)
        print("[stt] Model loaded.")
    return _whisper_model


def transcribe_wav(wav_bytes: bytes) -> str:
    """Transcribe WAV audio bytes to text using openai-whisper."""
    import tempfile
    import os

    model = _get_whisper()

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(wav_bytes)
        tmp_path = f.name

    try:
        result = model.transcribe(tmp_path, fp16=False)
        return result["text"].strip()
    finally:
        os.unlink(tmp_path)
