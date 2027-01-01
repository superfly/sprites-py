from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from sprites import NetworkPolicy, PolicyRule, SpritesClient, URLSettings
from sprites.checkpoint import get_checkpoint, list_checkpoints
from sprites.exceptions import APIError, ExitError, NotFoundError
from sprites.exec import Cmd


def test_destroy_and_delete_delegate_to_client_destroy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = SpritesClient("test-token", base_url="https://api.test")
    sprite = client.sprite("demo")
    calls = []

    def destroy_sprite(name: str) -> None:
        calls.append(name)

    monkeypatch.setattr(client, "destroy_sprite", destroy_sprite)

    sprite.destroy()
    sprite.delete()

    assert calls == ["demo", "demo"]


def test_update_helpers_delegate_to_client(monkeypatch: pytest.MonkeyPatch) -> None:
    client = SpritesClient("test-token", base_url="https://api.test")
    sprite = client.sprite("demo")
    settings = URLSettings(auth="public", private_access="admins")
    calls = []

    def update_url_settings(name: str, passed_settings: URLSettings) -> None:
        calls.append(("url", name, passed_settings))

    def update_sprite(name: str, **kwargs):
        calls.append(("sprite", name, kwargs))
        return "updated"

    monkeypatch.setattr(client, "update_url_settings", update_url_settings)
    monkeypatch.setattr(client, "update_sprite", update_sprite)

    sprite.update_url_settings(settings)
    result = sprite.update(url_settings=settings, labels=["sdk"])

    assert result == "updated"
    assert calls == [
        ("url", "demo", settings),
        (
            "sprite",
            "demo",
            {"url_settings": settings, "labels": ["sdk"]},
        ),
    ]


def test_upgrade_delegates_to_client(monkeypatch: pytest.MonkeyPatch) -> None:
    client = SpritesClient("test-token", base_url="https://api.test")
    sprite = client.sprite("demo")
    calls = []

    monkeypatch.setattr(client, "upgrade_sprite", lambda name: calls.append(name))

    sprite.upgrade()

    assert calls == ["demo"]


def test_list_sessions_parses_session_metadata(make_mock_client) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/sprites/demo/exec"
        return httpx.Response(
            200,
            json={
                "sessions": [
                    {
                        "id": "sess-1",
                        "command": "bash",
                        "workdir": "/app",
                        "created": "2026-01-12T21:24:42Z",
                        "bytes_per_second": 42,
                        "is_active": True,
                        "tty": True,
                        "last_activity": "2026-01-12T21:25:42Z",
                    }
                ]
            },
        )

    client = make_mock_client(handler)

    sessions = client.sprite("demo").list_sessions()

    assert len(sessions) == 1
    assert sessions[0].id == "sess-1"
    assert sessions[0].tty is True
    assert sessions[0].last_activity is not None


def test_fork_returns_independent_sprite_from_final_event(make_mock_client) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.raw_path == b"/v1/sprites/demo%2Fname/fork"
        assert request.headers["Authorization"] == "Bearer test-token"
        assert "Sprites-Api-Version" not in request.headers
        assert request.extensions["timeout"]["read"] == 45
        assert json.loads(request.content) == {
            "id": "prepared-v1",
            "new_sprite_name": "work",
            "ephemeral_disk": True,
        }
        return httpx.Response(
            200,
            text='{"type":"info"}\n\n{"type":"fork","sprite":{"name":"work","id":"child-id","url":"https://work.test"}}\n',
        )

    client = make_mock_client(handler)
    source = client.sprite("demo/name")
    child = source.fork("prepared-v1", name="work", ephemeral_disk=True, timeout=45)
    assert (child.name, child.id, child.url) == (
        "work",
        "child-id",
        "https://work.test",
    )
    assert child.client is client
    assert source.name == "demo/name" and source.id is None


@pytest.mark.parametrize(
    "body",
    [
        '{"type":"info"}\n',
        '{"type":"fork",',
        '{"type":"fork","sprite_name":"source"}',
        '{"type":"fork","sprite_name":"work","sprite":{"name":"other"}}',
    ],
)
def test_fork_requires_confirmed_child(make_mock_client, body) -> None:
    client = make_mock_client(lambda request: httpx.Response(200, text=body))
    with pytest.raises(APIError):
        client.sprite("source").fork("v1", name="work")


def test_fork_reports_rate_limit_without_retry(make_mock_client) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            429,
            headers={"Retry-After": "12"},
            json={"error": {"code": "rate_limited", "message": "wait"}},
        )

    with pytest.raises(APIError) as caught:
        make_mock_client(handler).sprite("source").fork("v1")
    assert len(requests) == 1
    assert caught.value.is_rate_limit_error()
    assert caught.value.get_retry_after_seconds() == 12
    assert caught.value.error_code == "rate_limited"


def test_list_and_get_checkpoints_parse_and_encode_paths(make_mock_client) -> None:
    seen_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        encoded_path = (
            str(request.url).split("?", 1)[0].removeprefix("https://api.test")
        )
        seen_paths.append(encoded_path)
        if request.url.path == "/v1/sprites/demo/checkpoints":
            assert request.url.params["history"] == "ancestors"
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "checkpoint one",
                        "create_time": "2026-01-12T21:24:42Z",
                        "comment": "before change",
                        "history": "ancestors",
                    }
                ],
            )

        assert encoded_path == "/v1/sprites/demo/checkpoints/checkpoint%20one"
        return httpx.Response(
            200,
            json={
                "id": "checkpoint one",
                "create_time": "2026-01-12T21:24:42Z",
                "comment": "before change",
                "history": "ancestors",
            },
        )

    client = make_mock_client(handler)
    sprite = client.sprite("demo")

    checkpoints = sprite.list_checkpoints(history_filter="ancestors")
    checkpoint = sprite.get_checkpoint("checkpoint one")

    assert checkpoints[0].id == "checkpoint one"
    assert checkpoint.comment == "before change"
    assert seen_paths == [
        "/v1/sprites/demo/checkpoints",
        "/v1/sprites/demo/checkpoints/checkpoint%20one",
    ]


@pytest.mark.parametrize(
    ("fraction", "microsecond"),
    [("", 0), (".5", 500000), (".123", 123000), (".123456789", 123456)],
)
def test_checkpoint_time_keeps_any_fraction_length(
    make_mock_client, fraction: str, microsecond: int
) -> None:
    create_time = f"2026-01-12T21:24:42{fraction}Z"
    client = make_mock_client(
        lambda request: httpx.Response(200, json={"create_time": create_time})
    )

    sprite = client.sprite("demo")
    expected = datetime(2026, 1, 12, 21, 24, 42, microsecond, tzinfo=timezone.utc)

    assert sprite.get_checkpoint("v1").create_time == expected
    assert get_checkpoint(sprite, "v1").create_time == expected


@pytest.mark.parametrize("item", [{}, {"create_time": "not-a-time"}])
def test_checkpoint_functions_raise_on_invalid_time(make_mock_client, item) -> None:
    client = make_mock_client(
        lambda request: httpx.Response(
            200, json=[item] if request.url.path.endswith("/checkpoints") else item
        )
    )
    sprite = client.sprite("demo")

    with pytest.raises(ValueError):
        list_checkpoints(sprite)
    with pytest.raises(ValueError):
        get_checkpoint(sprite, "v1")


def test_get_checkpoint_raises_not_found(make_mock_client) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="missing")

    client = make_mock_client(handler)

    with pytest.raises(NotFoundError):
        client.sprite("demo").get_checkpoint("missing")


def test_network_policy_round_trip(make_mock_client) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "rules": [
                        {"domain": "example.com", "action": "allow"},
                        {"include": "defaults"},
                    ]
                },
            )

        assert request.method == "POST"
        assert json.loads(request.content) == {
            "rules": [
                {"domain": "example.org", "action": "deny"},
                {"include": "defaults"},
            ]
        }
        return httpx.Response(204)

    client = make_mock_client(handler)
    sprite = client.sprite("demo")

    policy = sprite.get_network_policy()
    sprite.update_network_policy(
        NetworkPolicy(
            rules=[
                PolicyRule(domain="example.org", action="deny"),
                PolicyRule(include="defaults"),
            ]
        )
    )

    assert policy.rules[0].domain == "example.com"
    assert policy.rules[1].include == "defaults"
    assert calls == [
        ("GET", "/v1/sprites/demo/policy/network"),
        ("POST", "/v1/sprites/demo/policy/network"),
    ]


def test_get_delete_and_signal_service_requests(make_mock_client) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        encoded_path = str(request.url).removeprefix("https://api.test")
        calls.append((request.method, encoded_path, request.content))
        if request.method == "GET":
            assert encoded_path == "/v1/sprites/demo/services/web%2Fapi"
            return httpx.Response(
                200,
                json={
                    "name": "web/api",
                    "cmd": "python",
                    "args": ["-m", "http.server"],
                    "needs": [],
                    "http_port": 8000,
                    "state": {"name": "web/api", "status": "running"},
                },
            )
        if request.method == "DELETE":
            assert encoded_path == "/v1/sprites/demo/services/web%2Fapi"
            return httpx.Response(204)

        assert request.method == "POST"
        assert request.url.path == "/v1/sprites/demo/services/signal"
        assert json.loads(request.content) == {"name": "web/api", "signal": "SIGTERM"}
        return httpx.Response(204)

    client = make_mock_client(handler)
    sprite = client.sprite("demo")

    service = sprite.get_service("web/api")
    sprite.delete_service("web/api")
    sprite.signal_service("web/api", "SIGTERM")

    assert service.name == "web/api"
    assert [method for method, _, _ in calls] == ["GET", "DELETE", "POST"]


def test_run_returns_completed_process_with_captured_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run_sync(cmd: Cmd) -> int:
        cmd._stdout_data = b"out"
        cmd._stderr_data = b"err"
        return 0

    monkeypatch.setattr(Cmd, "_run_sync", run_sync)
    sprite = SpritesClient("test-token", base_url="https://api.test").sprite("demo")

    result = sprite.run("echo", "hi", capture_output=True, tty=True, tty_rows=40)

    assert result.args == ["echo", "hi"]
    assert result.returncode == 0
    assert result.stdout == b"out"
    assert result.stderr == b"err"


def test_run_check_raises_exit_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Cmd, "_run_sync", lambda cmd: 2)
    sprite = SpritesClient("test-token", base_url="https://api.test").sprite("demo")

    with pytest.raises(ExitError) as exc_info:
        sprite.run("false", check=True)

    assert exc_info.value.exit_code() == 2


def test_sync_command_records_completed_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def completed_command(cmd: Cmd) -> int:
        return 7

    monkeypatch.setattr(Cmd, "_run_async", completed_command)
    client = SpritesClient("test-token", base_url="https://api.test")
    cmd = client.sprite("demo").command("false")

    try:
        with pytest.raises(ExitError):
            cmd.run()

        assert cmd.exit_code == 7
    finally:
        client.close()
