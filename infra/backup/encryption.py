"""Streaming AES-256-GCM encryption for off-site PostgreSQL backup archives.

The file format is:
    magic (4) | version (1) | key id (8) | nonce (12) | ciphertext | GCM tag (16)

The key ID is a truncated SHA-256 digest, not secret material. Keys are supplied
as 64-character hexadecimal environment variables and are never written to disk.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Iterable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_MAGIC = b"VSBK"
_VERSION = b"\x01"
_NONCE_SIZE = 12
_KEY_ID_SIZE = 8
_TAG_SIZE = 16
_HEADER_SIZE = len(_MAGIC) + len(_VERSION) + _KEY_ID_SIZE + _NONCE_SIZE
_CHUNK_SIZE = 1024 * 1024


def parse_backup_key(value: str) -> bytes:
    """Parse one 256-bit hex key without accepting weak or malformed values."""
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError("Backup encryption key must be exactly 64 hexadecimal characters.")
    try:
        key = bytes.fromhex(value)
    except ValueError as exc:
        raise ValueError("Backup encryption key must be exactly 64 hexadecimal characters.") from exc
    if len(key) != 32:
        raise ValueError("Backup encryption key must decode to 32 bytes.")
    return key


def load_backup_keys(current: str, previous: str = "") -> list[bytes]:
    """Return current then previous keys, rejecting duplicates and weak entries."""
    values = [current]
    if previous.strip():
        values.extend(part.strip() for part in previous.split(",") if part.strip())
    keys: list[bytes] = []
    seen: set[bytes] = set()
    for value in values:
        key = parse_backup_key(value)
        if key not in seen:
            keys.append(key)
            seen.add(key)
    if not keys:
        raise ValueError("At least one backup encryption key is required.")
    return keys


def _key_id(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()[:_KEY_ID_SIZE]


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(_CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def encrypt_file(source_path: str | Path, destination_path: str | Path, key: bytes) -> dict[str, str | int]:
    """Encrypt a file in bounded memory using AES-256-GCM and authenticate its header."""
    if len(key) != 32:
        raise ValueError("AES-256-GCM requires a 32-byte key.")
    source = Path(source_path)
    destination = Path(destination_path)
    if not source.is_file() or source.stat().st_size <= 0:
        raise ValueError("Backup source must be a non-empty regular file.")
    if destination.exists():
        raise FileExistsError(destination)

    nonce = os.urandom(_NONCE_SIZE)
    header = _MAGIC + _VERSION + _key_id(key) + nonce
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(header)

    try:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as encrypted, source.open("rb") as raw:
            encrypted.write(header)
            while chunk := raw.read(_CHUNK_SIZE):
                encrypted.write(encryptor.update(chunk))
            encrypted.write(encryptor.finalize())
            encrypted.write(encryptor.tag)
            encrypted.flush()
            os.fsync(encrypted.fileno())
    except Exception:
        destination.unlink(missing_ok=True)
        raise

    plain_sha, plain_size = _sha256_file(source)
    cipher_sha, cipher_size = _sha256_file(destination)
    return {
        "plaintext_sha256": plain_sha,
        "plaintext_size_bytes": plain_size,
        "ciphertext_sha256": cipher_sha,
        "ciphertext_size_bytes": cipher_size,
        "key_id": _key_id(key).hex(),
    }


def decrypt_file(
    source_path: str | Path,
    destination_path: str | Path,
    keys: Iterable[bytes],
) -> dict[str, str | int]:
    """Decrypt and authenticate a backup using the matching current/previous key."""
    source = Path(source_path)
    destination = Path(destination_path)
    if destination.exists():
        raise FileExistsError(destination)
    total_size = source.stat().st_size
    if total_size <= _HEADER_SIZE + _TAG_SIZE:
        raise ValueError("Encrypted backup is truncated.")

    with source.open("rb") as encrypted:
        header = encrypted.read(_HEADER_SIZE)
        if len(header) != _HEADER_SIZE or header[:4] != _MAGIC or header[4:5] != _VERSION:
            raise ValueError("Unsupported or invalid backup encryption format.")
        key_id = header[5:5 + _KEY_ID_SIZE]
        nonce = header[5 + _KEY_ID_SIZE:]
        key = next((candidate for candidate in keys if _key_id(candidate) == key_id), None)
        if key is None:
            raise ValueError("No configured backup key matches this archive.")

        encrypted.seek(total_size - _TAG_SIZE)
        tag = encrypted.read(_TAG_SIZE)
        ciphertext_end = total_size - _TAG_SIZE
        encrypted.seek(_HEADER_SIZE)

        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        decryptor.authenticate_additional_data(header)
        remaining = ciphertext_end - _HEADER_SIZE
        try:
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as restored:
                while remaining:
                    chunk = encrypted.read(min(_CHUNK_SIZE, remaining))
                    if not chunk:
                        raise ValueError("Encrypted backup ended before its authenticated payload.")
                    remaining -= len(chunk)
                    restored.write(decryptor.update(chunk))
                restored.write(decryptor.finalize())
                restored.flush()
                os.fsync(restored.fileno())
        except (InvalidTag, Exception):
            destination.unlink(missing_ok=True)
            raise

    plain_sha, plain_size = _sha256_file(destination)
    cipher_sha, cipher_size = _sha256_file(source)
    return {
        "plaintext_sha256": plain_sha,
        "plaintext_size_bytes": plain_size,
        "ciphertext_sha256": cipher_sha,
        "ciphertext_size_bytes": cipher_size,
        "key_id": key_id.hex(),
    }
