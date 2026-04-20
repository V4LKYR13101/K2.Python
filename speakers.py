"""Speaker enrollment and identification using voice embeddings."""

import io
import json
import os
import wave

import numpy as np

import config

# Lazy-loaded encoder
_encoder = None


def _get_encoder():
    """Lazy-load the resemblyzer voice encoder."""
    global _encoder
    if _encoder is None:
        from resemblyzer import VoiceEncoder
        _encoder = VoiceEncoder()
    return _encoder


def _speakers_dir() -> str:
    path = os.path.join(os.path.dirname(__file__), config.SPEAKERS_DIR)
    os.makedirs(path, exist_ok=True)
    return path


def _wav_to_float(wav_bytes: bytes) -> np.ndarray:
    """Convert WAV bytes to float32 numpy array (mono, normalized)."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return samples, sr


def enroll_speaker(name: str, wav_bytes: bytes) -> str:
    """Create a voice profile from a WAV recording.
    
    Returns the path to the saved profile.
    """
    from resemblyzer import preprocess_wav

    encoder = _get_encoder()
    samples, sr = _wav_to_float(wav_bytes)

    # Preprocess: trim silence, normalize
    processed = preprocess_wav(samples, source_sr=sr)
    if len(processed) < 1600:  # too short
        raise ValueError("Recording too short — speak for at least 3 seconds")

    # Generate embedding (256-dim vector)
    embedding = encoder.embed_utterance(processed)

    # Save profile
    profile_path = os.path.join(_speakers_dir(), f"{name}.json")
    profile = {
        "name": name,
        "embedding": embedding.tolist(),
    }
    with open(profile_path, "w") as f:
        json.dump(profile, f)

    return profile_path


def list_speakers() -> list[str]:
    """Return list of enrolled speaker names."""
    speakers_dir = _speakers_dir()
    names = []
    for fname in os.listdir(speakers_dir):
        if fname.endswith(".json"):
            names.append(fname[:-5])
    return sorted(names)


def delete_speaker(name: str) -> bool:
    """Delete a speaker profile. Returns True if deleted."""
    path = os.path.join(_speakers_dir(), f"{name}.json")
    if os.path.exists(path):
        os.remove(path)
        return True
    return False


def _load_profiles() -> list[tuple[str, np.ndarray]]:
    """Load all speaker profiles as (name, embedding) pairs."""
    speakers_dir = _speakers_dir()
    profiles = []
    for fname in os.listdir(speakers_dir):
        if not fname.endswith(".json"):
            continue
        with open(os.path.join(speakers_dir, fname), "r") as f:
            data = json.load(f)
        emb = np.array(data["embedding"], dtype=np.float32)
        profiles.append((data["name"], emb))
    return profiles


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Cosine similarity between two vectors."""
    dot = np.dot(a, b)
    norm = np.linalg.norm(a) * np.linalg.norm(b)
    if norm == 0:
        return 0.0
    return float(dot / norm)


def identify_speaker(wav_bytes: bytes) -> tuple[str | None, float]:
    """Identify the speaker in a WAV recording.
    
    Returns (speaker_name, confidence) or (None, 0.0) if no match.
    """
    profiles = _load_profiles()
    if not profiles:
        return None, 0.0

    from resemblyzer import preprocess_wav

    encoder = _get_encoder()
    samples, sr = _wav_to_float(wav_bytes)
    processed = preprocess_wav(samples, source_sr=sr)

    if len(processed) < 1600:
        return None, 0.0

    utterance_emb = encoder.embed_utterance(processed)

    best_name = None
    best_score = 0.0
    for name, profile_emb in profiles:
        score = _cosine_similarity(utterance_emb, profile_emb)
        if score > best_score:
            best_score = score
            best_name = name

    threshold = config.SPEAKER_SIMILARITY_THRESHOLD
    if best_score >= threshold:
        return best_name, best_score
    return None, best_score
