"""
Basic data-protection layer for Edge <-> Cloud communication.

* Pseudonymisation  - patient identifiers are replaced by a keyed hash
  (HMAC-SHA256). The key exists only on the Edge, so the Cloud cannot
  reverse or brute-force the pseudonyms.
* Encryption        - every task/result is sealed with AES-256-GCM
  (authenticated encryption: confidentiality + integrity + authenticity).
  The message header (sender, purpose, message id, timestamp, ...) is bound
  to the ciphertext as additional authenticated data, so it cannot be altered.
* Replay protection - messages carry a random id and a timestamp; stale or
  repeated messages are rejected. Results are bound to the request they answer.
* Key handling      - keys are read from Docker secrets (/run/secrets), never
  from source code or images. Missing keys -> the service refuses to start.
* PHI-safe logging  - audit() refuses to write identifier / signal fields.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
import zlib
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROTOCOL_VERSION = 1
MAX_CLOCK_SKEW_S = 120
REPLAY_WINDOW_S = 300
MAX_PLAINTEXT_BYTES = 128 * 1024 * 1024     # decompression-bomb guard
PSEUDONYM_RE = re.compile(r"^P-[0-9a-f]{16}$")
_HEADER_FIELDS = ("v", "alg", "kid", "sender", "purpose", "msg_id", "ts", "zip", "reply_to")


class SecurityError(Exception):
    """Raised when a message fails authentication / validation."""


# ------------------------------------------------------------------ secrets
def _secret_path(name: str) -> str:
    return os.path.join(os.environ.get("SECRETS_DIR", "/run/secrets"), name)


def load_text_secret(name: str) -> str:
    path = _secret_path(name)
    try:
        with open(path, encoding="utf-8") as fh:
            value = fh.read().strip()
    except OSError as exc:
        raise RuntimeError(f"secret '{name}' not found at {path} - run scripts/generate_secrets.py") from exc
    if len(value) < 32:
        raise RuntimeError(f"secret '{name}' is too short")
    return value


def load_key(name: str) -> bytes:
    """Load a 256-bit key stored as 64 hex characters."""
    try:
        key = bytes.fromhex(load_text_secret(name))
    except ValueError as exc:
        raise RuntimeError(f"secret '{name}' is not valid hex") from exc
    if len(key) != 32:
        raise RuntimeError(f"secret '{name}' must be a 256-bit key")
    return key


def tokens_equal(a: str, b: str) -> bool:
    """Constant-time comparison (prevents timing attacks on the API token)."""
    return hmac.compare_digest(a.encode(), b.encode())


# ---------------------------------------------------------- pseudonymisation
class Pseudonymizer:
    def __init__(self, key: bytes):
        self._key = key

    def pseudonym(self, identifier: str) -> str:
        digest = hmac.new(self._key, identifier.encode("utf-8"), hashlib.sha256).hexdigest()
        return "P-" + digest[:16]


# ---------------------------------------------------------- secure channel
def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _b64d(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"), validate=True)


def _aad(header: dict) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode()


class SecureChannel:
    """AES-256-GCM envelope with header authentication and replay protection."""

    def __init__(self, key: bytes, sender: str):
        if len(key) != 32:
            raise ValueError("AES-256 requires a 32-byte key")
        self._aead = AESGCM(key)
        self.sender = sender
        self.kid = hashlib.sha256(b"kid:" + key).hexdigest()[:8]   # public key fingerprint
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def seal(self, payload: dict, purpose: str, reply_to: str | None = None):
        plaintext = json.dumps(payload, separators=(",", ":")).encode()
        compressed = zlib.compress(plaintext, 6)
        header = {"v": PROTOCOL_VERSION, "alg": "AES-256-GCM", "kid": self.kid,
                  "sender": self.sender, "purpose": purpose,
                  "msg_id": secrets.token_hex(16), "ts": int(time.time()), "zip": "zlib"}
        if reply_to:
            header["reply_to"] = reply_to
        nonce = os.urandom(12)                       # unique 96-bit nonce per message
        ciphertext = self._aead.encrypt(nonce, compressed, _aad(header))
        envelope = dict(header, nonce=_b64e(nonce), ct=_b64e(ciphertext))
        sizes = {"plain_bytes": len(plaintext), "compressed_bytes": len(compressed),
                 "cipher_bytes": len(ciphertext)}
        return envelope, sizes

    def open(self, envelope: dict, expected_purpose: str, reply_to: str | None = None) -> dict:
        if not isinstance(envelope, dict):
            raise SecurityError("malformed envelope")
        unknown = set(envelope) - set(_HEADER_FIELDS) - {"nonce", "ct"}
        if unknown:
            raise SecurityError("unexpected envelope fields")
        header = {k: envelope[k] for k in _HEADER_FIELDS if k in envelope}
        if header.get("v") != PROTOCOL_VERSION or header.get("alg") != "AES-256-GCM":
            raise SecurityError("unsupported protocol")
        if header.get("kid") != self.kid:
            raise SecurityError("unknown key id")
        if header.get("sender") == self.sender:
            raise SecurityError("reflected message")
        if header.get("purpose") != expected_purpose:
            raise SecurityError("unexpected message purpose")
        if reply_to is not None and header.get("reply_to") != reply_to:
            raise SecurityError("response does not match request")
        ts, msg_id = header.get("ts"), header.get("msg_id")
        if not isinstance(ts, int) or abs(time.time() - ts) > MAX_CLOCK_SKEW_S:
            raise SecurityError("stale or future-dated message")
        if not isinstance(msg_id, str) or not re.fullmatch(r"[0-9a-f]{32}", msg_id):
            raise SecurityError("invalid message id")
        try:
            compressed = self._aead.decrypt(_b64d(envelope["nonce"]), _b64d(envelope["ct"]), _aad(header))
        except (InvalidTag, KeyError, ValueError, TypeError) as exc:
            raise SecurityError("authentication failed") from exc

        now = time.time()                 # replay check only after successful authentication
        with self._lock:
            for mid, exp in list(self._seen.items()):
                if exp < now:
                    del self._seen[mid]
            if msg_id in self._seen:
                raise SecurityError("replayed message")
            self._seen[msg_id] = now + REPLAY_WINDOW_S

        dec = zlib.decompressobj()
        plaintext = dec.decompress(compressed, MAX_PLAINTEXT_BYTES)
        if dec.unconsumed_tail:
            raise SecurityError("payload too large")
        return json.loads(plaintext)


# ---------------------------------------------------------- audit logging
_FORBIDDEN_LOG_FIELDS = {"mrn", "name", "bed", "dob", "vitals", "ecg", "uv", "patients"}


def audit(logger: logging.Logger, event: str, **fields) -> None:
    """Structured audit log line. Refuses PHI fields (defence in depth)."""
    leaked = _FORBIDDEN_LOG_FIELDS & set(fields)
    if leaked:
        raise ValueError(f"refusing to log protected fields: {sorted(leaked)}")
    record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "event": event}
    record.update(fields)
    logger.info(json.dumps(record, default=str))
