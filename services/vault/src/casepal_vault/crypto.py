"""Envelope encryption and blind indexes.

* Each case has its own 256-bit data key (DEK). Values are encrypted with AES-256-GCM under the
  DEK, with the case ID and token as associated data, so ciphertexts cannot be moved between rows.
* The DEK is stored only wrapped by a key-encryption key (KEK): a local key in development, an
  RSA key in Azure Key Vault (customer-managed, HSM-backed) when deployed.
* Blind indexes are HMAC-SHA256 over normalised forms with a per-case key derived (HKDF) from a
  master blind-index key. Matching never needs decryption.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from typing import Protocol

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from casepal_core.pii import Variant

_NONCE = 12


class KeyProvider(Protocol):
    kek_id: str

    def wrap(self, dek: bytes, case_id: str) -> bytes: ...

    def unwrap(self, wrapped: bytes, case_id: str) -> bytes: ...


class LocalKeyProvider:
    """Development / CI only. The KEK comes from the environment, never from the repository."""

    def __init__(self, kek: bytes, kek_id: str = "local-v1") -> None:
        if len(kek) != 32:
            raise ValueError("local KEK must be 32 bytes")
        self._aead = AESGCM(kek)
        self.kek_id = kek_id

    def __repr__(self) -> str:
        return f"LocalKeyProvider({self.kek_id})"

    def wrap(self, dek: bytes, case_id: str) -> bytes:
        nonce = os.urandom(_NONCE)
        return nonce + self._aead.encrypt(nonce, dek, b"dek|" + case_id.encode())

    def unwrap(self, wrapped: bytes, case_id: str) -> bytes:
        return self._aead.decrypt(wrapped[:_NONCE], wrapped[_NONCE:], b"dek|" + case_id.encode())


class AzureKeyVaultKeyProvider:
    """Wraps DEKs with an RSA key in Azure Key Vault via managed identity (RSA-OAEP-256)."""

    def __init__(self, key_id: str) -> None:
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.keys.crypto import CryptographyClient

        self._client = CryptographyClient(key_id, DefaultAzureCredential())
        self.kek_id = key_id

    def wrap(self, dek: bytes, case_id: str) -> bytes:
        from azure.keyvault.keys.crypto import KeyWrapAlgorithm

        return bytes(self._client.wrap_key(KeyWrapAlgorithm.rsa_oaep_256, dek).encrypted_key)

    def unwrap(self, wrapped: bytes, case_id: str) -> bytes:
        from azure.keyvault.keys.crypto import KeyWrapAlgorithm

        return bytes(self._client.unwrap_key(KeyWrapAlgorithm.rsa_oaep_256, wrapped).key)


def new_dek() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def encrypt(dek: bytes, plaintext: str, aad: str) -> bytes:
    nonce = os.urandom(_NONCE)
    return nonce + AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), aad.encode())


def decrypt(dek: bytes, blob: bytes, aad: str) -> str:
    return AESGCM(dek).decrypt(blob[:_NONCE], blob[_NONCE:], aad.encode()).decode("utf-8")


def wrap_with(dek: bytes, key: bytes, aad: str) -> bytes:
    nonce = os.urandom(_NONCE)
    return nonce + AESGCM(dek).encrypt(nonce, key, aad.encode())


def unwrap_with(dek: bytes, wrapped: bytes, aad: str) -> bytes:
    return AESGCM(dek).decrypt(wrapped[:_NONCE], wrapped[_NONCE:], aad.encode())


def case_blind_key(master: bytes, case_id: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"casepal-blind-v1|" + case_id.encode(),
    ).derive(master)


def blind_index(case_key: bytes, variant: Variant) -> str:
    prefix = b"c|" if variant.compact else b"s|"
    return hmac.new(case_key, prefix + variant.form.encode("utf-8"), hashlib.sha256).hexdigest()
