from __future__ import annotations

import json
import os

import httpx
import pytest

from sprites.exceptions import FileNotFoundError_, FilesystemError, PermissionError_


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


def test_relative_to_preserves_the_destination(make_mock_client) -> None:
    client = make_mock_client(lambda request: httpx.Response(500))
    fs = client.sprite("demo").filesystem("/app")
    logs = fs / "/var/log"
    relative = (logs / "server/app.log").relative_to(logs)

    assert str(relative) == os.fspath(relative) == "server/app.log"
    assert repr(relative) == "SpritePath('server/app.log')"
    assert not relative.is_absolute()
    assert (fs / "/backup") / relative == fs / "/backup/server/app.log"
    assert str(relative.parent / "other.log") == "server/other.log"
    assert str(relative.with_name("other.log")) == "server/other.log"
    assert str("/backup" / relative.with_suffix(".txt")) == "/backup/server/app.txt"
    assert relative.parts == ("server", "app.log")
    assert relative != fs / "server/app.log"
    assert hash(relative) == hash("server/app.log")
    assert relative == (fs / "server/app.log").relative_to(fs.cwd)
    same = logs.relative_to("/var/log/")
    assert str(same) == "."
    assert same.name == ""
    assert same.parts == ()
    assert same.parents == []
    assert [str(p) for p in relative.parents] == ["server", "."]
    backup = client.sprite("demo").filesystem("/backup")
    assert str(backup / relative) == "/backup/server/app.log"
    with pytest.raises(ValueError):
        logs.relative_to("/var/lo")


def test_relative_to_distinguishes_posix_roots(make_mock_client) -> None:
    client = make_mock_client(lambda request: httpx.Response(500))
    fs = client.sprite("demo").filesystem()
    path = fs / "//server/file"

    assert path.is_relative_to("//server/./")
    assert str(path.relative_to("//server/./")) == "file"
    assert str((fs / "//backup") / path.relative_to("//server")) == "//backup/file"
    assert not path.is_relative_to("/")
    with pytest.raises(ValueError):
        path.relative_to("/")


def test_relative_to_rebases_once_with_relative_working_dir(make_mock_client) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["path"] == "work/dst/file"
        return httpx.Response(200, content=b"data")

    fs = make_mock_client(handler).sprite("demo").filesystem("work")
    relative = (fs / "data/file").relative_to(fs / "data")
    destination = (fs / "dst") / relative
    assert destination.read_bytes() == b"data"
    assert fs / destination == destination

    outside = (fs / "../../report").relative_to(".")
    assert str((fs / "/backup") / outside) == "/backup/../report"


def test_relative_to_joins_with_relative_working_dir(make_mock_client) -> None:
    client = make_mock_client(lambda request: httpx.Response(500))
    fs = client.sprite("demo").filesystem("work")
    relative = (fs / "/src/file").relative_to("/src")
    resolved = fs / relative
    assert str(resolved) == "work/file"
    assert resolved == fs / "file"

    destination = (fs / "dst") / relative
    assert str(destination.parent) == "work/dst"
    assert str(destination / "child") == "work/dst/file/child"
    assert str(destination.with_name("other")) == "work/dst/other"


def test_string_target_with_relative_working_dir(make_mock_client) -> None:
    client = make_mock_client(lambda request: httpx.Response(200))
    fs = client.sprite("demo").filesystem("work")
    source = fs / "src"
    assert str(source.copy_to("other")) == "work/work/other"
    assert str(source.rename("other")) == "work/work/other"
    assert str(source.replace("other")) == "work/work/other"


def test_relative_to_with_string_on_left(make_mock_client) -> None:
    client = make_mock_client(lambda request: httpx.Response(500))
    fs = client.sprite("demo").filesystem(".")
    relative = (fs / "/src/file").relative_to("/src")
    assert str("/backup" / relative) == "/backup/file"

    for path in ("../report", "../../report"):
        outside = (fs / path).relative_to(".")
        rebased = (fs / "/backup") / outside
        assert str("/archive" / rebased) == f"/backup/{path}"


def test_relative_to_source_with_string_target(make_mock_client) -> None:
    client = make_mock_client(lambda request: httpx.Response(200))
    sprite = client.sprite("demo")
    fs = sprite.filesystem("work")
    relative = (fs / "/src/file").relative_to("/src")
    assert str(relative.copy_to("other")) == "work/other"
    assert str(relative.rename("other")) == "work/other"
    assert str(relative.replace("other")) == "work/other"


def test_relative_to_rebased_on_another_filesystem(make_mock_client) -> None:
    client = make_mock_client(lambda request: httpx.Response(500))
    sprite = client.sprite("demo")
    fs = sprite.filesystem("work")
    relative = (fs / "/src/file").relative_to("/src")
    rebased = (fs / "dst") / relative
    receiving = sprite.filesystem("/backup")
    assert str(receiving / rebased) == "/backup/work/dst/file"


def test_relative_to_copy_and_rename_destinations(make_mock_client) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["dest"] == "work/dst/file"
        return httpx.Response(200)

    fs = make_mock_client(handler).sprite("demo").filesystem("work")
    source = fs / "/src/file"
    destination = (fs / "dst") / source.relative_to("/src")
    assert str(source.copy_to(destination)) == "work/dst/file"
    assert str(source.rename(destination)) == "work/dst/file"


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


def test_filesystem_stat_describes_directories_themselves(
    make_mock_client, fs_list_handler, fs_tree
) -> None:
    client = make_mock_client(fs_list_handler(fs_tree))
    fs = client.sprite("demo").filesystem("/app")
    data = fs / "data"
    empty = fs / "empty"

    assert data.stat().name == "data"
    assert data.is_dir() is True
    assert data.is_file() is False
    data.mkdir(exist_ok=True)
    assert empty.exists() is True
    assert empty.is_dir() is True
    assert empty.listdir() == []
    assert data.listdir() == ["a.txt"]
    (child,) = data.relative_to(fs.cwd).iterdir()
    assert str(child) == "data/a.txt"
    assert child.stat().size == 3
    assert (data / "a.txt").stat().size == 3
    assert (data / "a.txt").is_file() is True
    assert fs.root.is_dir() is True
    assert fs.root.stat().is_dir is True


def test_filesystem_checks_do_not_read_the_parent(
    make_mock_client, fs_list_handler, fs_tree
) -> None:
    # /app can be entered but not listed, like a mode 711 directory.
    seen: list[str] = []
    client = make_mock_client(fs_list_handler(fs_tree, denied={"/app"}, seen=seen))
    data = client.sprite("demo").filesystem("/app") / "data"

    assert data.exists() is True
    assert data.is_dir() is True
    assert data.is_file() is False
    data.mkdir(exist_ok=True)
    assert seen == ["/app/data"] * 4

    # Only stat() needs the parent, for the directory's own mode and times.
    with pytest.raises(PermissionError_) as denied:
        data.stat()
    assert denied.value.path == "/app/data"
    assert seen[-2:] == ["/app/data", "/app"]


def test_filesystem_stat_of_directory_gone_from_parent_listing(
    make_mock_client,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # /app/gone listed as an empty directory, then was removed before its
        # parent was read.
        path = request.url.params["path"]
        return httpx.Response(200, json={"path": path, "entries": None, "count": 0})

    client = make_mock_client(handler)
    gone = client.sprite("demo").filesystem("/app") / "gone"

    with pytest.raises(FileNotFoundError_) as missing:
        gone.stat()
    assert missing.value.path == "/app/gone"


def test_filesystem_follows_links(make_mock_client, fs_list_handler, fs_tree) -> None:
    links = {
        "/app/current": "/app/data",
        "/app/latest.txt": "/app/data/a.txt",
        "/app/broken": "/app/nowhere",
    }
    client = make_mock_client(fs_list_handler(fs_tree, links=links))
    fs = client.sprite("demo").filesystem("/app")
    current = fs / "current"
    latest = fs / "latest.txt"

    assert current.is_dir() is True
    assert current.is_file() is False
    current.mkdir(exist_ok=True)
    assert current.listdir() == ["a.txt"]
    # The parent's listing has the link, not what it points at.
    stat = current.stat()
    assert (stat.is_dir, stat.mode, stat.size) == (True, "777", len("/app/data"))

    assert latest.is_file() is True
    assert latest.is_dir() is False
    assert latest.stat().size == 3
    assert (fs / "broken").exists() is False


def test_filesystem_file_listing_path_is_compared_normalized(
    make_mock_client,
) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["path"])
        entry = {"name": "a.txt", "path": "/app/data//a.txt", "size": 3}
        return httpx.Response(
            200, json={"path": "/app/data/a.txt", "entries": [entry], "count": 1}
        )

    client = make_mock_client(handler)
    file = client.sprite("demo").filesystem("/app") / "data/a.txt"

    assert file.is_file() is True
    assert file.stat().size == 3
    assert seen == ["/app/data/a.txt"] * 2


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
            entry = {"path": "/app/data", "isDir": False}
            return httpx.Response(200, json={"entries": [entry]})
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
