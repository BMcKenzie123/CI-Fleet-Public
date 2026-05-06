"""JWT minting unit tests.

Verifies the JWT shape (iat, exp, iss) and that it is signed with the
configured private key. No network involved.
"""

from __future__ import annotations

import time

import httpx
import jwt
from cryptography.hazmat.primitives import serialization

from auth_helper.main import GitHubAppClient


def test_mint_jwt_round_trips(settings, rsa_private_key_pem) -> None:
    client = GitHubAppClient(settings, httpx.AsyncClient())
    now = time.time()
    token = client.mint_jwt(now=now)

    private = serialization.load_pem_private_key(rsa_private_key_pem, password=None)
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    decoded = jwt.decode(token, public_pem, algorithms=["RS256"])

    assert decoded["iss"] == "111"
    assert decoded["iat"] <= int(now)
    assert decoded["exp"] > int(now) + 60
    # GitHub caps JWT exp at 10 minutes; we pad below it.
    assert decoded["exp"] - int(now) <= 10 * 60
