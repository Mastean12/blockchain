"""Ciphertext commitment checks for the DS1/DS2 HE experiment path."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any


def serialize_ciphertexts(ciphertexts: list[Any]) -> bytes:
    if not ciphertexts:
        raise ValueError("A client ciphertext must contain at least one chunk")
    serialized = []
    for ciphertext in ciphertexts:
        payload = ciphertext.serialize()
        if not isinstance(payload, bytes):
            payload = bytes(payload)
        serialized.append(payload)
    return b"".join(len(chunk).to_bytes(8, "big") + chunk for chunk in serialized)


def ciphertext_sha256(ciphertexts: list[Any]) -> str:
    return hashlib.sha256(serialize_ciphertexts(ciphertexts)).hexdigest()


def verify_ciphertext_set(
    ciphertexts: Mapping[str, list[Any]],
    ledger_hashes: Mapping[str, str],
    expected_clients: list[str],
) -> tuple[dict[str, list[Any]], dict[str, str]]:
    """Keep only ciphertexts whose serialized bytes match the client's ledger hash."""
    expected = set(expected_clients)
    if len(expected) != len(expected_clients):
        raise ValueError("Expected client identifiers must be unique")
    unexpected = set(ciphertexts) - expected
    if unexpected:
        raise ValueError(f"Unexpected ciphertext clients: {sorted(unexpected)}")

    accepted: dict[str, list[Any]] = {}
    rejected: dict[str, str] = {}
    for client_id in expected_clients:
        if client_id not in ciphertexts:
            rejected[client_id] = "missing_ciphertext"
            continue
        expected_hash = ledger_hashes.get(client_id)
        if expected_hash is None:
            rejected[client_id] = "missing_ledger_commitment"
            continue
        actual_hash = ciphertext_sha256(ciphertexts[client_id])
        if actual_hash != expected_hash:
            rejected[client_id] = "ciphertext_hash_mismatch"
            continue
        accepted[client_id] = ciphertexts[client_id]
    return accepted, rejected
