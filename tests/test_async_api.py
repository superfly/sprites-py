from __future__ import annotations

import asyncio
import inspect
import json

import httpx
import pytest

import sprites.control as control_module
from sprites import (
    AsyncCmd,
    AsyncSprite,
    AsyncSpriteFilesystem,
    AsyncSpritePath,
    AsyncSpritesClient,
    ListOptions,
    NetworkPolicy,
    PolicyRule,
    Sprite,
    SpriteFilesystem,
    SpritePath,
    SpritesClient,
    URLSettings,
)
from sprites.exceptions import (
    APIError,
    AuthenticationError,
    ExitError,
    FileNotFoundError_,
    FilesystemError,
    NotFoundError,
    PermissionError_,
    TimeoutError,
)
from sprites.exec import Cmd


async def make_async_client(handler) -> AsyncSpritesClient:
    client = AsyncSpritesClient("test-token", base_url="https://api.test")
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


def public_callables(cls) -> set[str]:
    return {
        name
        for name, value in inspect.getmembers(cls)
        if not name.startswith("_") and (callable(value) or isinstance(value, property))
    }


@pytest.mark.parametrize(
    ("async_class", "sync_class", "async_only", "sync_only"),
    [
        (AsyncSpritesClient, SpritesClient, {"aclose"}, {"close"}),
        (AsyncSprite, Sprite, set(), set()),
        (AsyncSpritePath, SpritePath, set(), set()),
        (AsyncSpriteFilesystem, SpriteFilesystem, set(), set()),
        (AsyncCmd, Cmd, set(), set()),
    ],
)
def test_async_public_api_matches_sync_api(
    async_class, sync_class, async_only: set[str], sync_only: set[str]
) -> None:
    assert public_callables(async_class) - async_only == (
        public_callables(sync_class) - sync_only
    )


@pytest.mark.asyncio
async def test_async_context_manager_closes_underlying_client() -> None:
    async with AsyncSpritesClient("test-token") as client:
        underlying = client._client

    assert underlying.is_closed


@pytest.mark.asyncio
async def test_aclose_closes_only_clients_control_pools(monkeypatch) -> None:
    class FakePool:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    loop = asyncio.get_running_loop()
    client = AsyncSpritesClient("test-token")
    other_client = AsyncSpritesClient("other-token")
    own_pool = FakePool()
    other_pool = FakePool()
    pools = {
        (loop, id(client), client.base_url, "demo"): own_pool,
        (loop, id(other_client), other_client.base_url, "demo"): other_pool,
    }
    monkeypatch.setattr(control_module, "_control_pools", pools)

    try:
        await client.aclose()

        assert own_pool.closed is True
        assert other_pool.closed is False
        assert list(pools) == [(loop, id(other_client), other_client.base_url, "demo")]
    finally:
        await other_client.aclose()


@pytest.mark.asyncio
async def test_async_client_lifecycle_and_pagination() -> None:
    pages = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pages
        if request.method == "POST":
            assert json.loads(request.content) == {
                "name": "demo",
                "labels": ["async"],
                "url_settings": {"auth": "public"},
            }
            return httpx.Response(201, json={"name": "demo", "status": "cold"})
        if request.method == "DELETE":
            assert request.headers["Sprites-Delete-Policy"] == "require-existing"
            return httpx.Response(204)

        pages += 1
        assert request.url.params["prefix"] == "demo"
        if pages == 1:
            return httpx.Response(
                200,
                json={
                    "sprites": [{"name": "demo-1"}],
                    "has_more": True,
                    "next_continuation_token": "next",
                },
            )
        assert request.url.params["continuation_token"] == "next"
        return httpx.Response(
            200, json={"sprites": [{"name": "demo-2"}], "has_more": False}
        )

    client = await make_async_client(handler)
    try:
        sprite = await client.create_sprite(
            "demo", labels=["async"], url_settings=URLSettings(auth="public")
        )
        assert isinstance(sprite, AsyncSprite)
        assert sprite.status == "cold"

        sprites = await client.list_all_sprites(prefix="demo")
        assert [item.name for item in sprites] == ["demo-1", "demo-2"]
        assert all(isinstance(item, AsyncSprite) for item in sprites)

        await client.destroy_sprite("demo")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_list_sprites_preserves_page_metadata() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["bulk_load"] == "true"
        return httpx.Response(
            200,
            json={
                "sprites": [{"name": "demo", "labels": ["async"]}],
                "has_more": False,
                "running": 1,
            },
        )

    client = await make_async_client(handler)
    try:
        page = await client.list_sprites(ListOptions(bulk_load=True))
        assert page.running == 1
        assert page.sprites[0].labels == ["async"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "expected_exception"),
    [(401, AuthenticationError), (404, NotFoundError)],
)
async def test_async_client_maps_api_errors(
    status_code: int, expected_exception: type[Exception]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="boom")

    client = await make_async_client(handler)
    try:
        with pytest.raises(expected_exception):
            await client.get_sprite("demo")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_command_runs_on_callers_loop_without_sync_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running_loop = asyncio.get_running_loop()

    async def run_command(cmd: AsyncCmd) -> int:
        assert asyncio.get_running_loop() is running_loop
        cmd._stdout_data = b"hello\n"
        cmd._exit_code = 0
        return 0

    def fail_sync_bridge(*args, **kwargs):
        raise AssertionError("the sync event-loop bridge must not be used")

    monkeypatch.setattr("sprites.websocket.run_ws_command", run_command)
    monkeypatch.setattr("sprites.loop.run_sync", fail_sync_bridge)

    client = AsyncSpritesClient("test-token")
    try:
        cmd = client.sprite("demo").command("echo", "hello")
        assert isinstance(cmd, AsyncCmd)
        assert await cmd.output() == b"hello\n"
        assert cmd.exit_code == 0
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_command_raises_exit_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_command(cmd: AsyncCmd) -> int:
        cmd._stdout_data = b"partial"
        cmd._stderr_data = b"failed"
        return 7

    monkeypatch.setattr("sprites.websocket.run_ws_command", fail_command)
    client = AsyncSpritesClient("test-token")
    try:
        with pytest.raises(ExitError) as exc_info:
            await client.sprite("demo").command("false").output()

        assert exc_info.value.exit_code() == 7
        assert exc_info.value.stdout == b"partial"
        assert exc_info.value.stderr == b"failed"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_command_timeout_raises_sdk_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_command(cmd: AsyncCmd) -> int:
        await asyncio.sleep(1)
        return 0

    monkeypatch.setattr("sprites.websocket.run_ws_command", slow_command)
    client = AsyncSpritesClient("test-token")
    try:
        with pytest.raises(TimeoutError):
            await client.sprite("demo").command("sleep", timeout=0.01).run()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_filesystem_uses_async_transport_and_path_types() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/fs/write"):
            assert request.content == b"hello"
            return httpx.Response(200)
        if request.url.path.endswith("/fs/read"):
            return httpx.Response(200, content=b"hello")
        if request.url.path.endswith("/fs/list"):
            return httpx.Response(
                200,
                json={
                    "entries": [
                        {
                            "name": "note.txt",
                            "path": "/app/note.txt",
                            "isDir": False,
                        }
                    ]
                },
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = await make_async_client(handler)
    try:
        fs = client.sprite("demo").filesystem("/app")
        path = fs / "note.txt"
        assert isinstance(path, AsyncSpritePath)
        assert isinstance(path.parent / path.name, AsyncSpritePath)

        relative = path.relative_to("/app")
        assert isinstance(relative, AsyncSpritePath)
        assert str(relative) == "note.txt"
        assert (fs / "/backup") / relative == fs / "/backup/note.txt"

        await path.write_text("hello")
        assert await path.read_text() == "hello"
        assert await path.is_file()
        entries = [entry async for entry in fs.cwd.iterdir()]
        assert [entry.name for entry in entries] == ["note.txt"]
        assert all(isinstance(entry, AsyncSpritePath) for entry in entries)
    finally:
        await client.aclose()

    assert ("PUT", "/v1/sprites/demo/fs/write") in seen
    assert ("GET", "/v1/sprites/demo/fs/read") in seen


@pytest.mark.asyncio
async def test_async_relative_to_joins_with_relative_working_dir() -> None:
    client = await make_async_client(lambda request: httpx.Response(500))
    try:
        fs = client.sprite("demo").filesystem("work")
        relative = (fs / "/src/file").relative_to("/src")
        resolved = fs / relative
        assert str(resolved) == "work/file"
        assert resolved == fs / "file"

        destination = (fs / "dst") / relative
        assert str(destination.parent) == "work/dst"
        assert str(destination / "child") == "work/dst/file/child"
        assert str(destination.with_name("other")) == "work/dst/other"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_string_target_with_relative_working_dir() -> None:
    client = await make_async_client(lambda request: httpx.Response(200))
    try:
        fs = client.sprite("demo").filesystem("work")
        source = fs / "src"
        assert str(await source.copy_to("other")) == "work/work/other"
        assert str(await source.rename("other")) == "work/work/other"
        assert str(await source.replace("other")) == "work/work/other"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_relative_to_with_string_on_left() -> None:
    client = await make_async_client(lambda request: httpx.Response(500))
    try:
        fs = client.sprite("demo").filesystem(".")
        relative = (fs / "/src/file").relative_to("/src")
        assert str("/backup" / relative) == "/backup/file"

        for path in ("../report", "../../report"):
            outside = (fs / path).relative_to(".")
            rebased = (fs / "/backup") / outside
            assert str("/archive" / rebased) == f"/backup/{path}"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_relative_to_source_with_string_target() -> None:
    client = await make_async_client(lambda request: httpx.Response(200))
    try:
        sprite = client.sprite("demo")
        fs = sprite.filesystem("work")
        relative = (fs / "/src/file").relative_to("/src")
        assert str(await relative.copy_to("other")) == "work/other"
        assert str(await relative.rename("other")) == "work/other"
        assert str(await relative.replace("other")) == "work/other"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_relative_to_rebased_on_another_filesystem() -> None:
    client = await make_async_client(lambda request: httpx.Response(500))
    try:
        sprite = client.sprite("demo")
        fs = sprite.filesystem("work")
        relative = (fs / "/src/file").relative_to("/src")
        rebased = (fs / "dst") / relative
        receiving = sprite.filesystem("/backup")
        assert str(receiving / rebased) == "/backup/work/dst/file"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_relative_to_copy_and_rename_destinations() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["dest"] == "work/dst/file"
        return httpx.Response(200)

    client = await make_async_client(handler)
    try:
        fs = client.sprite("demo").filesystem("work")
        source = fs / "/src/file"
        destination = (fs / "dst") / source.relative_to("/src")
        assert fs / destination == destination
        assert str(await source.copy_to(destination)) == "work/dst/file"
        assert str(await source.rename(destination)) == "work/dst/file"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_filesystem_stat_describes_directories_themselves(
    fs_list_handler, fs_tree
) -> None:
    client = await make_async_client(fs_list_handler(fs_tree))
    try:
        fs = client.sprite("demo").filesystem("/app")
        data = fs / "data"
        empty = fs / "empty"

        assert (await data.stat()).name == "data"
        assert await data.is_dir() is True
        assert await data.is_file() is False
        await data.mkdir(exist_ok=True)
        assert await empty.exists() is True
        assert await empty.is_dir() is True
        assert await empty.listdir() == []
        assert await data.listdir() == ["a.txt"]
        (child,) = [p async for p in data.relative_to(fs.cwd).iterdir()]
        assert str(child) == "data/a.txt"
        assert (await child.stat()).size == 3
        assert (await (data / "a.txt").stat()).size == 3
        assert await (data / "a.txt").is_file() is True
        assert await fs.root.is_dir() is True
        assert (await fs.root.stat()).is_dir is True
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_filesystem_checks_do_not_read_the_parent(
    fs_list_handler, fs_tree
) -> None:
    # /app can be entered but not listed, like a mode 711 directory.
    seen: list[str] = []
    client = await make_async_client(
        fs_list_handler(fs_tree, denied={"/app"}, seen=seen)
    )
    try:
        data = client.sprite("demo").filesystem("/app") / "data"

        assert await data.exists() is True
        assert await data.is_dir() is True
        assert await data.is_file() is False
        await data.mkdir(exist_ok=True)
        assert seen == ["/app/data"] * 4

        # Only stat() needs the parent, for the directory's own mode and times.
        with pytest.raises(PermissionError_) as denied:
            await data.stat()
        assert denied.value.path == "/app/data"
        assert seen[-2:] == ["/app/data", "/app"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_filesystem_stat_of_directory_gone_from_parent_listing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # /app/gone listed as an empty directory, then was removed before its
        # parent was read.
        path = request.url.params["path"]
        return httpx.Response(200, json={"path": path, "entries": None, "count": 0})

    client = await make_async_client(handler)
    try:
        gone = client.sprite("demo").filesystem("/app") / "gone"

        with pytest.raises(FileNotFoundError_) as missing:
            await gone.stat()
        assert missing.value.path == "/app/gone"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_filesystem_follows_links(fs_list_handler, fs_tree) -> None:
    links = {
        "/app/current": "/app/data",
        "/app/latest.txt": "/app/data/a.txt",
        "/app/broken": "/app/nowhere",
    }
    client = await make_async_client(fs_list_handler(fs_tree, links=links))
    try:
        fs = client.sprite("demo").filesystem("/app")
        current = fs / "current"
        latest = fs / "latest.txt"

        assert await current.is_dir() is True
        assert await current.is_file() is False
        await current.mkdir(exist_ok=True)
        assert await current.listdir() == ["a.txt"]
        # The parent's listing has the link, not what it points at.
        stat = await current.stat()
        assert (stat.is_dir, stat.mode, stat.size) == (True, "777", len("/app/data"))

        assert await latest.is_file() is True
        assert await latest.is_dir() is False
        assert (await latest.stat()).size == 3
        assert await (fs / "broken").exists() is False
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_mkdir_goes_on_when_sprites_2_cannot_stat_or_delete() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/fs/write"):
            return httpx.Response(200)
        operation = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(
            409,
            json={
                "error": f"{request.method} /fs/{operation} is not supported on Sprites 2",
                "code": "unsupported_on_sprites_2",
            },
        )

    client = await make_async_client(handler)
    try:
        data = client.sprite("demo").filesystem("/app") / "data"
        await data.mkdir(parents=True, exist_ok=True)
    finally:
        await client.aclose()

    assert seen == [
        ("GET", "/v1/sprites/demo/fs/list"),
        ("PUT", "/v1/sprites/demo/fs/write"),
        ("DELETE", "/v1/sprites/demo/fs/delete"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failing", "operation"), [("/fs/list", "stat"), ("/fs/delete", "unlink")]
)
@pytest.mark.parametrize(
    ("body", "code"),
    [
        pytest.param(
            {"json": {"error": "conflict", "code": "other"}}, "other", id="code"
        ),
        pytest.param(
            {
                "json": {
                    "error": "GET /fs/list is not supported on Sprites 2",
                    "code": "unsupported_on_sprites_2_v2",
                }
            },
            "unsupported_on_sprites_2_v2",
            id="near-miss",
        ),
        pytest.param({"json": {"error": "conflict"}}, "", id="empty-code"),
        pytest.param({"text": "conflict"}, None, id="not-json"),
    ],
)
async def test_async_mkdir_raises_other_conflicts(
    failing: str, operation: str, body: dict, code
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/fs/write"):
            return httpx.Response(200)
        if request.url.path.endswith(failing):
            return httpx.Response(409, **body)
        return httpx.Response(404, json={"error": "missing"})

    client = await make_async_client(handler)
    try:
        data = client.sprite("demo").filesystem("/app") / "data"
        with pytest.raises(FilesystemError) as excinfo:
            await data.mkdir(exist_ok=True)
    finally:
        await client.aclose()

    assert excinfo.value.code == code
    assert excinfo.value.operation == operation


@pytest.mark.asyncio
async def test_async_mkdir_treats_404s_as_missing() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/fs/write"):
            return httpx.Response(200)
        return httpx.Response(404, json={"error": "missing"})

    client = await make_async_client(handler)
    try:
        data = client.sprite("demo").filesystem("/app") / "data"
        await data.mkdir(parents=True, exist_ok=True)
    finally:
        await client.aclose()

    assert seen == [
        ("GET", "/v1/sprites/demo/fs/list"),
        ("PUT", "/v1/sprites/demo/fs/write"),
        ("DELETE", "/v1/sprites/demo/fs/delete"),
    ]


@pytest.mark.asyncio
async def test_async_mkdir_exist_ok_still_raises_when_path_is_a_file() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/fs/list"):
            entry = {"path": "/app/data", "isDir": False}
            return httpx.Response(200, json={"entries": [entry]})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = await make_async_client(handler)
    try:
        data = client.sprite("demo").filesystem("/app") / "data"
        with pytest.raises(FilesystemError, match="exists but is not a directory"):
            await data.mkdir(exist_ok=True)
    finally:
        await client.aclose()

    assert seen == ["/v1/sprites/demo/fs/list"]


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", '{"type":"complete"}\n'])
async def test_async_named_checkpoint_and_generated_fork(suffix: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "Sprites-Api-Version" not in request.headers
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.url.path.endswith("/checkpoint"):
            assert json.loads(request.content) == {"comment": "ready", "id": "v2"}
            return httpx.Response(
                200, text='{"type":"info","data":"  ID: v2"}\n' + suffix
            )
        assert request.url.path == "/v1/sprites/demo/fork"
        assert json.loads(request.content) == {"id": "v2"}
        return httpx.Response(200, json={"type": "fork", "sprite_name": "generated"})

    async with await make_async_client(handler) as client:
        source = client.sprite("demo")
        events = list(await source.create_checkpoint("ready", id="v2"))
        assert events[0].data == "  ID: v2"
        assert [event.type for event in events] == (
            ["info", "complete"] if suffix else ["info"]
        )
        child = await source.fork("v2")
        assert isinstance(child, AsyncSprite)
        assert child.name == "generated" and child.client is client


@pytest.mark.asyncio
async def test_async_fork_surfaces_error_after_http_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='{"type":"info"}\n{"type":"error","error":{"code":"fork_source_busy","message":"source busy"}}',
        )

    async with await make_async_client(handler) as client:
        with pytest.raises(APIError, match="source busy") as caught:
            await client.sprite("demo").fork("v2")
        assert caught.value.error_code == "fork_source_busy"


@pytest.mark.asyncio
async def test_async_sprite_checkpoint_service_and_policy_operations() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/checkpoints") and request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "cp-1",
                        "create_time": "2026-01-12T21:24:42Z",
                        "comment": "before",
                    }
                ],
            )
        if path.endswith("/checkpoint"):
            return httpx.Response(200, text='{"type":"complete","data":"cp-2"}\n')
        if path.endswith("/restore"):
            return httpx.Response(200, text='{"type":"complete"}\n')
        if path.endswith("/services") and request.method == "GET":
            return httpx.Response(200, json=[{"name": "web", "cmd": "serve"}])
        if path.endswith("/services/web") and request.method == "GET":
            return httpx.Response(200, json={"name": "web", "cmd": "serve"})
        if path.endswith("/services/web") and request.method == "PUT":
            assert json.loads(request.content) == {
                "cmd": "serve",
                "env": {"MODE": "test"},
            }
            return httpx.Response(200, text='{"type":"started"}\n')
        if path.endswith("/policy/network") and request.method == "GET":
            return httpx.Response(
                200, json={"rules": [{"domain": "example.com", "action": "allow"}]}
            )
        if path.endswith("/policy/network") and request.method == "POST":
            assert json.loads(request.content) == {
                "rules": [{"domain": "example.com", "action": "allow"}]
            }
            return httpx.Response(204)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = await make_async_client(handler)
    sprite = client.sprite("demo")
    try:
        checkpoints = await sprite.list_checkpoints()
        assert checkpoints[0].id == "cp-1"

        checkpoint_events = list(await sprite.create_checkpoint("before"))
        restore_events = list(await sprite.restore_checkpoint("cp-1"))
        assert checkpoint_events[0].data == "cp-2"
        assert restore_events[0].type == "complete"

        services = await sprite.list_services()
        service = await sprite.get_service("web")
        service_events = list(
            await sprite.create_service("web", "serve", env={"MODE": "test"})
        )
        assert services[0].name == service.name == "web"
        assert service_events[0].type == "started"

        policy = await sprite.get_network_policy()
        assert policy.rules[0].domain == "example.com"
        await sprite.update_network_policy(
            NetworkPolicy(rules=[PolicyRule(domain="example.com", action="allow")])
        )
    finally:
        await client.aclose()
