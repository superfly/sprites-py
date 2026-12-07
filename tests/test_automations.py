from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from sprites import AsyncSpritesClient, Automation, AutomationAction, AutomationTrigger
from sprites.exceptions import APIError

AUTOMATION = {
    "id": "auto-1",
    "name": "nightly",
    "when": {"type": "cron", "expression": "0 3 * * *", "timezone": "America/New_York"},
    "action": {
        "type": "exec",
        "argv": ["/bin/sh", "-c", "make backup"],
        "after": "sleep_if_woken",
        "timeout": 600,
    },
    "enabled": True,
    "created_at": "2026-12-04T15:00:00Z",
    "updated_at": "2026-12-04T15:01:00Z",
    "next_run_at": "2026-12-05T08:00:00Z",
    "next_runs": ["2026-12-05T08:00:00Z", "2026-12-06T08:00:00Z"],
    "last_scheduled_at": None,
    "last_triggered_at": "2026-12-04T15:02:00Z",
    "last_skipped_at": None,
    "last_skip_reason": None,
    "last_finished_at": "2026-12-04T15:02:05Z",
    "last_exit_code": 0,
    "last_error": None,
}


def assert_parsed(automation: Automation) -> None:
    assert automation.id == "auto-1"
    assert automation.name == "nightly"
    assert automation.when == AutomationTrigger(
        expression="0 3 * * *", timezone="America/New_York"
    )
    assert automation.action == AutomationAction(
        type="exec",
        argv=["/bin/sh", "-c", "make backup"],
        after="sleep_if_woken",
        timeout=600,
    )
    assert automation.enabled is True
    assert automation.next_run_at == datetime(2026, 12, 5, 8, tzinfo=timezone.utc)
    assert len(automation.next_runs) == 2
    assert automation.last_scheduled_at is None
    assert automation.last_exit_code == 0


def test_automation_crud_and_run_requests(make_mock_client) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        encoded_path = str(request.url).removeprefix("https://api.test")
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, encoded_path, body))
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.method == "GET" and encoded_path.endswith("/automations"):
            return httpx.Response(200, json={"data": [AUTOMATION]})
        if request.method in ("GET", "PUT"):
            return httpx.Response(200, json={"data": AUTOMATION})
        if request.method == "POST":
            return httpx.Response(202, json={"data": AUTOMATION})
        assert request.method == "DELETE"
        return httpx.Response(204)

    client = make_mock_client(handler)
    sprite = client.sprite("demo")

    listed = sprite.list_automations()
    got = sprite.get_automation("night/ly")
    saved = sprite.put_automation(
        "nightly",
        when=AutomationTrigger(expression="0 3 * * *", timezone="America/New_York"),
        action=AutomationAction(
            type="exec",
            argv=["/bin/sh", "-c", "make backup"],
            after="sleep_if_woken",
            timeout=600,
        ),
    )
    paused = sprite.put_automation("nightly", enabled=False)
    ran = sprite.run_automation("nightly")
    sprite.delete_automation("nightly")

    for automation in (listed[0], got, saved, paused, ran):
        assert_parsed(automation)
    assert calls == [
        ("GET", "/v1/sprites/demo/automations", None),
        ("GET", "/v1/sprites/demo/automations/night%2Fly", None),
        (
            "PUT",
            "/v1/sprites/demo/automations/nightly",
            {
                "when": {
                    "type": "cron",
                    "expression": "0 3 * * *",
                    "timezone": "America/New_York",
                },
                "action": {
                    "type": "exec",
                    "argv": ["/bin/sh", "-c", "make backup"],
                    "after": "sleep_if_woken",
                    "timeout": 600,
                },
            },
        ),
        ("PUT", "/v1/sprites/demo/automations/nightly", {"enabled": False}),
        ("POST", "/v1/sprites/demo/automations/nightly/run", None),
        ("DELETE", "/v1/sprites/demo/automations/nightly", None),
    ]


def test_put_automation_omits_unset_nested_fields(make_mock_client) -> None:
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"data": AUTOMATION})

    client = make_mock_client(handler)
    client.sprite("demo").put_automation(
        "wake",
        when=AutomationTrigger(expression="0 9 * * MON-FRI"),
        action=AutomationAction(),
    )

    assert bodies == [
        {
            "when": {"type": "cron", "expression": "0 9 * * MON-FRI"},
            "action": {"type": "wake"},
        }
    ]


def test_automation_errors_carry_api_code_and_message(make_mock_client) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "invalid_automation",
                    "message": "when must be a cron trigger",
                    "details": {},
                }
            },
        )

    client = make_mock_client(handler)

    with pytest.raises(APIError) as excinfo:
        client.sprite("demo").put_automation("nightly", enabled=True)

    assert excinfo.value.status_code == 400
    assert excinfo.value.error_code == "invalid_automation"
    assert str(excinfo.value) == "when must be a cron trigger"


def test_automation_network_errors_raise_api_error(make_mock_client) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client = make_mock_client(handler)

    with pytest.raises(APIError, match="Failed to list automations"):
        client.sprite("demo").list_automations()


@pytest.mark.asyncio
async def test_async_automation_operations() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path.endswith("/automations"):
            return httpx.Response(200, json={"data": [AUTOMATION]})
        if request.method in ("GET", "PUT"):
            return httpx.Response(200, json={"data": AUTOMATION})
        if request.method == "POST":
            return httpx.Response(202, json={"data": AUTOMATION})
        if request.method == "DELETE":
            return httpx.Response(204)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = AsyncSpritesClient("test-token", base_url="https://api.test")
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    sprite = client.sprite("demo")
    try:
        assert_parsed((await sprite.list_automations())[0])
        assert_parsed(await sprite.get_automation("nightly"))
        assert_parsed(
            await sprite.put_automation(
                "nightly", when=AutomationTrigger(expression="0 3 * * *")
            )
        )
        assert_parsed(await sprite.run_automation("nightly"))
        await sprite.delete_automation("nightly")

        await client._client.aclose()
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    503, json={"error": "automation_run_unavailable"}
                )
            )
        )
        with pytest.raises(APIError) as excinfo:
            await sprite.run_automation("nightly")
        assert excinfo.value.status_code == 503
        assert excinfo.value.error_code == "automation_run_unavailable"
    finally:
        await client.aclose()

    assert calls == [
        ("GET", "/v1/sprites/demo/automations", None),
        ("GET", "/v1/sprites/demo/automations/nightly", None),
        (
            "PUT",
            "/v1/sprites/demo/automations/nightly",
            {"when": {"type": "cron", "expression": "0 3 * * *"}},
        ),
        ("POST", "/v1/sprites/demo/automations/nightly/run", None),
        ("DELETE", "/v1/sprites/demo/automations/nightly", None),
    ]


@pytest.mark.parametrize("name", ["", ".", ".."])
def test_automation_names_that_resolve_away_are_rejected(
    make_mock_client, name
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    sprite = make_mock_client(handler).sprite("demo")

    with pytest.raises(ValueError, match="invalid automation name"):
        sprite.delete_automation(name)
    with pytest.raises(ValueError, match="invalid automation name"):
        sprite.put_automation(name, enabled=False)
