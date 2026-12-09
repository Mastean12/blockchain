"""Integrity checks for the DS1/DS2 serialized-ciphertext ledger."""

import pytest

from src.integration.ds1ds2_privacy import ciphertext_sha256, verify_ciphertext_set


class FakeCiphertext:
    def __init__(self, value: bytes):
        self.value = value

    def serialize(self) -> bytes:
        return self.value


def _ciphertexts():
    return {
        "client_01": [FakeCiphertext(b"cipher-one")],
        "client_02": [FakeCiphertext(b"cipher-two")],
    }


def _ledger(ciphertexts):
    return {client: ciphertext_sha256(chunks) for client, chunks in ciphertexts.items()}


def test_ciphertext_verifier_accepts_unmodified_payload():
    ciphertexts = _ciphertexts()
    accepted, rejected = verify_ciphertext_set(
        ciphertexts, _ledger(ciphertexts), ["client_01", "client_02"]
    )

    assert set(accepted) == {"client_01", "client_02"}
    assert rejected == {}


def test_ciphertext_verifier_rejects_altered_payload():
    ciphertexts = _ciphertexts()
    ledger = _ledger(ciphertexts)
    ciphertexts["client_01"] = [FakeCiphertext(b"altered")]

    accepted, rejected = verify_ciphertext_set(
        ciphertexts, ledger, ["client_01", "client_02"]
    )

    assert set(accepted) == {"client_02"}
    assert rejected["client_01"] == "ciphertext_hash_mismatch"


def test_ciphertext_verifier_rejects_swapped_payloads():
    ciphertexts = _ciphertexts()
    ledger = _ledger(ciphertexts)
    ciphertexts["client_01"], ciphertexts["client_02"] = (
        ciphertexts["client_02"],
        ciphertexts["client_01"],
    )

    accepted, rejected = verify_ciphertext_set(
        ciphertexts, ledger, ["client_01", "client_02"]
    )

    assert accepted == {}
    assert set(rejected.values()) == {"ciphertext_hash_mismatch"}


def test_ciphertext_verifier_rejects_missing_payload():
    ciphertexts = _ciphertexts()
    ledger = _ledger(ciphertexts)
    del ciphertexts["client_02"]

    accepted, rejected = verify_ciphertext_set(
        ciphertexts, ledger, ["client_01", "client_02"]
    )

    assert set(accepted) == {"client_01"}
    assert rejected["client_02"] == "missing_ciphertext"


def test_ciphertext_verifier_rejects_unexpected_client():
    with pytest.raises(ValueError, match="Unexpected ciphertext"):
        verify_ciphertext_set(
            {"other": [FakeCiphertext(b"data")]}, {}, ["client_01"]
        )
