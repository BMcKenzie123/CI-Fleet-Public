"""End-to-end tests for POST /registration-token with mocked GitHub.

Covers:
  - happy path: returns token + expires_at
  - default body: empty body still mints a token (runner_group is
    accepted but ignored — registration tokens are org-scoped)
  - body with arbitrary runner_group: same behaviour, no GitHub
    runner-group lookup is performed
  - GitHub installation-token error: surfaces as 502
  - GitHub registration-token endpoint error: surfaces as 502 (not as
    a 404 about runner groups, which was the bug behind the "runner
    group not found: default" regression)
  - installation token cache: only one /access_tokens hit across calls
"""

from __future__ import annotations

import respx
from httpx import Response


@respx.mock
def test_registration_token_happy_path(
    client,
    installation_token_payload,
    registration_token_payload,
) -> None:
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    reg_route = respx.post(
        "https://api.github.com/orgs/acme/actions/runners/registration-token"
    ).mock(return_value=Response(201, json=registration_token_payload))

    resp = client.post("/registration-token", json={"runner_group": "ci-fleet"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["token"] == "ghr_register_yyy"
    assert "expires_at" in body and body["expires_at"]
    assert "runner_group_id" not in body
    assert reg_route.call_count == 1


@respx.mock
def test_registration_token_no_body_still_mints(
    client,
    installation_token_payload,
    registration_token_payload,
) -> None:
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    respx.post(
        "https://api.github.com/orgs/acme/actions/runners/registration-token"
    ).mock(return_value=Response(201, json=registration_token_payload))

    resp = client.post("/registration-token")

    assert resp.status_code == 200
    assert resp.json()["token"] == "ghr_register_yyy"


@respx.mock
def test_registration_token_arbitrary_group_is_passthrough(
    client,
    installation_token_payload,
    registration_token_payload,
) -> None:
    """The runner_group field is accepted but ignored — no GitHub
    runner-group lookup happens. A name that doesn't exist in the org
    must still mint a token."""
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    respx.post(
        "https://api.github.com/orgs/acme/actions/runners/registration-token"
    ).mock(return_value=Response(201, json=registration_token_payload))

    resp = client.post(
        "/registration-token", json={"runner_group": "this-group-does-not-exist"}
    )

    assert resp.status_code == 200
    assert resp.json()["token"] == "ghr_register_yyy"


@respx.mock
def test_installation_token_failure_is_502(client) -> None:
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(401, json={"message": "Bad credentials"}))

    resp = client.post("/registration-token", json={"runner_group": "default"})

    assert resp.status_code == 502


@respx.mock
def test_registration_token_endpoint_error_is_502(
    client, installation_token_payload
) -> None:
    """Regression test: a non-200 from
    POST /orgs/{org}/actions/runners/registration-token must surface as
    a 502 from the helper, not be misrepresented as a 404 about runner
    groups (the previous behaviour, which was caused by an unnecessary
    runner-group lookup in front of the registration-token call).
    """
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    respx.post(
        "https://api.github.com/orgs/acme/actions/runners/registration-token"
    ).mock(return_value=Response(403, json={"message": "Resource not accessible"}))

    resp = client.post("/registration-token", json={"runner_group": "default"})

    assert resp.status_code == 502
    assert "runner group" not in resp.text.lower()


@respx.mock
def test_installation_token_is_cached(
    client,
    installation_token_payload,
    registration_token_payload,
) -> None:
    install_route = respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    respx.post(
        "https://api.github.com/orgs/acme/actions/runners/registration-token"
    ).mock(return_value=Response(201, json=registration_token_payload))

    for _ in range(3):
        r = client.post("/registration-token", json={"runner_group": "default"})
        assert r.status_code == 200

    # Three /registration-token calls, but only one /access_tokens hit
    # because the installation token is fresh for ~1 hour.
    assert install_route.call_count == 1


@respx.mock
def test_healthz_reflects_installation_validity_after_first_call(
    client,
    installation_token_payload,
    registration_token_payload,
) -> None:
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    respx.post(
        "https://api.github.com/orgs/acme/actions/runners/registration-token"
    ).mock(return_value=Response(201, json=registration_token_payload))

    assert client.get("/healthz").json()["installation_valid"] is False

    client.post("/registration-token", json={"runner_group": "default"})

    assert client.get("/healthz").json()["installation_valid"] is True
