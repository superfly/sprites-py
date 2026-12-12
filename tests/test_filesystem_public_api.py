from __future__ import annotations

import json

import httpx
import pytest

from sprites.exceptions import FileNotFoundError_, FilesystemError


def test_sprite_filesystem_builds_pathlike_objects(make_mock_client) -> None:
    client = make_mock_client(lambda request: httpx.Response(500))
    fs = client.sprite("demo").filesystem("/app")

    path = fs.path("logs", "app.log")

    assert repr(fs) == "SpriteFilesystem(sprite='demo', working_dir='/app')"
    assert str(fs.cwd) == "/app"
    assert str(fs.root) == "/"
    assert str(path) == "/app/logs/app.log"
    assert path.name == "app.log"
    assert path.stem == "app"
    assert path.suffix == ".log"
    assert path.suffixes == [".log"]
    assert str(path.parent) == "/app/logs"
    assert path.parts == ("/", "app", "logs", "app.log")
    assert path.is_absolute() is True
    assert path.is_relative_to("/app") is True
    assert str(path.with_name("other.txt")) == "/app/logs/other.txt"
    assert str(path.with_stem("server")) == "/app/logs/server.log"
    assert str(path.with_suffix(".txt")) == "/app/logs/app.txt"


def test_filesystem_operations_use_current_api_shape(make_mock_client) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert str(request.url).startswith("https://api.test/v1/sprites/demo%20fs/fs/")

        if request.url.path.endswith("/list"):
            params = dict(request.url.params)
            assert params["workingDir"] == "/app"
            if params["path"] == "/app/notes.txt":
                return httpx.Response(
                    200,
                    json={
                        "entries": [
                            {
                                "name": "notes.txt",
                                "path": "/app/notes.txt",
                                "size": 5,
                                "mode": "0644",
                                "modTime": "2026-01-12T21:24:42Z",
                                "isDir": False,
                            }
                        ]
                    },
                )
            if params["path"] == "/app/data":
                return httpx.Response(
                    200,
                    json={
                        "path": "/app/data",
                        "entries": [
                            {"name": "a.txt", "path": "/app/data/a.txt"},
                            {"name": "b", "path": "/app/data/b"},
                        ],
                    },
                )
            return httpx.Response(404, json={"error": "missing"})

        if request.url.path.endswith("/read"):
            assert request.url.params["path"] == "/app/notes.txt"
            return httpx.Response(200, content=b"hello")

        if request.url.path.endswith("/write"):
            assert request.method == "PUT"
            assert dict(request.url.params) == {
                "path": "/app/notes.txt",
                "workingDir": "/app",
                "mode": "0600",
                "mkdirParents": "false",
            }
            assert request.content == b"updated"
            return httpx.Response(200)

        if request.url.path.endswith("/delete"):
            assert request.method == "DELETE"
            assert dict(request.url.params) == {
                "path": "/app/notes.txt",
                "workingDir": "/app",
                "recursive": "false",
            }
            return httpx.Response(204)

        body = json.loads(request.content)
        if request.url.path.endswith("/rename"):
            assert body == {
                "source": "/app/notes.txt",
                "dest": "/app/renamed.txt",
                "workingDir": "/app",
            }
            return httpx.Response(200)

        if request.url.path.endswith("/copy"):
            assert body == {
                "source": "/app/renamed.txt",
                "dest": "/tmp/copy.txt",
                "workingDir": "/app",
                "recursive": False,
            }
            return httpx.Response(200)

        if request.url.path.endswith("/chmod"):
            assert body == {
                "path": "/tmp/copy.txt",
                "workingDir": "/app",
                "mode": "0755",
                "recursive": True,
            }
            return httpx.Response(200)

        raise AssertionError(f"Unexpected filesystem path: {request.url.path}")

    client = make_mock_client(handler)
    fs = client.sprite("demo fs").filesystem("/app")
    notes = fs / "notes.txt"

    stat = notes.stat()
    assert stat.name == "notes.txt"
    assert stat.size == 5
    assert stat.is_file is True
    assert notes.read_text() == "hello"

    notes.write_text("updated", mode=0o600, mkdir_parents=False)
    assert (fs / "data").listdir() == ["a.txt", "b"]
    notes.unlink()
    renamed = notes.rename("renamed.txt")
    copied = renamed.copy_to("/tmp/copy.txt", recursive=False)
    copied.chmod(0o755, recursive=True)

    assert str(renamed) == "/app/renamed.txt"
    assert str(copied) == "/tmp/copy.txt"
    assert [request.method for request in requests] == [
        "GET",
        "GET",
        "PUT",
        "GET",
        "DELETE",
        "POST",
        "POST",
        "POST",
    ]


def test_filesystem_exists_and_missing_ok_handle_not_found(make_mock_client) -> None:
    delete_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/list"):
            return httpx.Response(404, json={"error": "missing"})
        if request.url.path.endswith("/delete"):
            delete_requests.append(request)
            return httpx.Response(404, json={"error": "missing"})
        raise AssertionError(f"Unexpected filesystem path: {request.url.path}")

    client = make_mock_client(handler)
    missing = client.sprite("demo").filesystem("/app") / "missing.txt"

    assert missing.exists() is False
    assert missing.is_file() is False
    assert missing.is_dir() is False
    missing.unlink(missing_ok=True)

    with pytest.raises(FileNotFoundError_):
        missing.unlink()

    assert len(delete_requests) == 2


def test_mkdir_goes_on_when_sprites_2_cannot_stat_or_delete(make_mock_client) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            (request.method, request.url.path, request.url.params.get("path"))
        )
        if request.url.path.endswith("/write"):
            return httpx.Response(200)
        operation = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(
            409,
            json={
                "error": f"{request.method} /fs/{operation} is not supported on Sprites 2",
                "code": "unsupported_on_sprites_2",
            },
        )

    client = make_mock_client(handler)
    data = client.sprite("demo").filesystem("/app") / "data"

    data.mkdir(parents=True, exist_ok=True)
    data.mkdir()

    assert requests == [
        ("GET", "/v1/sprites/demo/fs/list", "/app/data"),
        ("PUT", "/v1/sprites/demo/fs/write", "/app/data/.keep"),
        ("DELETE", "/v1/sprites/demo/fs/delete", "/app/data/.keep"),
        ("PUT", "/v1/sprites/demo/fs/write", "/app/data/.keep"),
        ("DELETE", "/v1/sprites/demo/fs/delete", "/app/data/.keep"),
    ]


OTHER_CONFLICTS = [
    pytest.param({"json": {"error": "conflict", "code": "other"}}, "other", id="code"),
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
]


@pytest.mark.parametrize(
    ("failing", "operation"), [("/list", "stat"), ("/delete", "unlink")]
)
@pytest.mark.parametrize(("body", "code"), OTHER_CONFLICTS)
def test_mkdir_raises_other_conflicts(
    make_mock_client, failing: str, operation: str, body: dict, code
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/write"):
            return httpx.Response(200)
        if request.url.path.endswith(failing):
            return httpx.Response(409, **body)
        return httpx.Response(404, json={"error": "missing"})

    client = make_mock_client(handler)
    data = client.sprite("demo").filesystem("/app") / "data"

    with pytest.raises(FilesystemError) as excinfo:
        data.mkdir(exist_ok=True)

    assert excinfo.value.code == code
    assert excinfo.value.operation == operation


def test_mkdir_exist_ok_still_raises_when_path_is_a_file(make_mock_client) -> None:
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/list"):
            return httpx.Response(200, json={"entries": [{"isDir": False}]})
        raise AssertionError(f"Unexpected filesystem path: {request.url.path}")

    client = make_mock_client(handler)
    data = client.sprite("demo").filesystem("/app") / "data"

    with pytest.raises(FilesystemError, match="exists but is not a directory"):
        data.mkdir(exist_ok=True)

    assert paths == ["/v1/sprites/demo/fs/list"]


def test_mkdir_treats_404s_as_missing(make_mock_client) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/write"):
            return httpx.Response(200)
        return httpx.Response(404, json={"error": "missing"})

    client = make_mock_client(handler)
    data = client.sprite("demo").filesystem("/app") / "data"

    data.mkdir(parents=True, exist_ok=True)

    assert requests == [
        ("GET", "/v1/sprites/demo/fs/list"),
        ("PUT", "/v1/sprites/demo/fs/write"),
        ("DELETE", "/v1/sprites/demo/fs/delete"),
    ]
