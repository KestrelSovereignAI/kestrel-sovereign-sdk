"""Credentials for the GCS emulator suite.

fake-gcs-server takes unauthenticated requests, but ``presigned_url`` needs
credentials that can sign. These send no authorization header and sign V4
URLs with a throwaway RSA key; the emulator serves the URL without checking
the signature.
"""

from __future__ import annotations

from functools import cache

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth.credentials import AnonymousCredentials, Signing
from google.auth.crypt import RSASigner


class _EmulatorSigningCredentials(AnonymousCredentials, Signing):
    def __init__(self, signer: RSASigner) -> None:
        super().__init__()
        self._signer = signer

    def sign_bytes(self, message: bytes) -> bytes:
        return self._signer.sign(message)

    @property
    def signer_email(self) -> str:
        return "objectstore-emulator@kestrel-objectstore-test.iam.gserviceaccount.com"

    @property
    def signer(self) -> RSASigner:
        return self._signer


@cache
def emulator_signing_credentials() -> _EmulatorSigningCredentials:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return _EmulatorSigningCredentials(RSASigner.from_string(pem))
