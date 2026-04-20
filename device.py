"""Device identity and cryptographic signing for the OpenClaw gateway protocol."""

import hashlib
import json
import os
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)
from cryptography.hazmat.primitives import serialization
import base64

import config


def _key_path():
    return os.path.join(os.path.dirname(__file__), config.DEVICE_KEY_PATH)


def _token_path():
    return os.path.join(os.path.dirname(__file__), config.DEVICE_TOKEN_PATH)


def _load_or_create_keypair():
    path = _key_path()
    if os.path.exists(path):
        with open(path, "rb") as f:
            private_key = serialization.load_pem_private_key(f.read(), password=None)
    else:
        private_key = Ed25519PrivateKey.generate()
        pem = private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        with open(path, "wb") as f:
            f.write(pem)
    return private_key


def _base64url_encode(data: bytes) -> str:
    """Base64url encode without padding (RFC 4648 §5)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _public_key_b64url(private_key):
    pub_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return _base64url_encode(pub_bytes)


def _device_id_from_pubkey(pub_b64url: str) -> str:
    """Derive device ID: SHA-256 hex of the raw public key bytes (full 64-char hex)."""
    # Decode base64url back to raw bytes
    padded = pub_b64url + "=" * ((4 - len(pub_b64url) % 4) % 4)
    raw = base64.urlsafe_b64decode(padded)
    return hashlib.sha256(raw).hexdigest()


def load_device_token():
    path = _token_path()
    if os.path.exists(path):
        with open(path, "r") as f:
            return json.load(f).get("deviceToken")
    return None


def save_device_token(token: str):
    path = _token_path()
    with open(path, "w") as f:
        json.dump({"deviceToken": token}, f)


def build_connect_params(nonce: str, auth_token: str, include_device: bool = True):
    """Build the connect request params.
    
    If include_device is False, connects with just the auth token (no scopes).
    If include_device is True, includes device identity + signature for full scopes.
    """
    private_key = _load_or_create_keypair()
    pub_b64url = _public_key_b64url(private_key)
    device_id = _device_id_from_pubkey(pub_b64url)

    device_token = load_device_token()

    auth_section = {}
    if device_token:
        auth_section["deviceToken"] = device_token
    if auth_token:
        auth_section["token"] = auth_token

    params = {
        "minProtocol": 3,
        "maxProtocol": 3,
        "client": {
            "id": config.CLIENT_ID,
            "version": config.CLIENT_VERSION,
            "platform": config.CLIENT_PLATFORM,
            "mode": "cli",
            "deviceFamily": "desktop",
        },
        "caps": [],
        "commands": [],
        "auth": auth_section,
        "locale": "en-US",
        "userAgent": f"openclaw-cli/{config.CLIENT_VERSION}",
    }

    if include_device:
        signed_at = int(time.time() * 1000)

        # Resolve the signature token (same logic as server's resolveSignatureToken)
        sig_token = auth_section.get("token") or auth_section.get("deviceToken") or auth_section.get("bootstrapToken") or ""

        # v3 signature payload: pipe-delimited string
        # Format: v3|deviceId|clientId|clientMode|role|scopes|signedAtMs|token|nonce|platform|deviceFamily
        platform = (config.CLIENT_PLATFORM or "").strip().lower()
        device_family = "desktop"
        scopes_str = "operator.read,operator.write,operator.talk.secrets"
        payload_str = "|".join([
            "v3",
            device_id,
            config.CLIENT_ID,
            "cli",  # clientMode
            "operator",  # role
            scopes_str,
            str(signed_at),
            sig_token,
            nonce,
            platform,
            device_family,
        ])
        payload_bytes = payload_str.encode("utf-8")
        signature = _base64url_encode(private_key.sign(payload_bytes))

        params["role"] = "operator"
        params["scopes"] = ["operator.read", "operator.write", "operator.talk.secrets"]
        params["device"] = {
            "id": device_id,
            "publicKey": pub_b64url,
            "signature": signature,
            "signedAt": signed_at,
            "nonce": nonce,
        }

    return params


def get_device_id():
    """Get the device ID for the current keypair."""
    private_key = _load_or_create_keypair()
    pub_b64url = _public_key_b64url(private_key)
    return _device_id_from_pubkey(pub_b64url)
