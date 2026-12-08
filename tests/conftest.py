"""Pytest configuration for Sprites SDK tests."""

import os
import posixpath
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@pytest.fixture
def make_mock_client():
    """Create SpritesClient instances backed by an httpx MockTransport."""
    import httpx

    from sprites import SpritesClient

    clients = []

    def factory(handler):
        client = SpritesClient("test-token", base_url="https://api.test")
        client._client = httpx.Client(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    yield factory

    for client in clients:
        client.close()


@pytest.fixture
def fs_tree():
    """A small tree for fs_list_handler: /app with data/a.txt and empty/."""
    return {
        "/app": {"name": "app", "path": "/app", "isDir": True},
        "/app/empty": {"name": "empty", "path": "/app/empty", "isDir": True},
        "/app/data": {"name": "data", "path": "/app/data", "isDir": True},
        "/app/data/a.txt": {"name": "a.txt", "path": "/app/data/a.txt", "size": 3},
    }


@pytest.fixture
def fs_list_handler():
    """Build httpx handlers that answer /fs/list for a made-up tree.

    They answer the way a Sprite does: a file lists itself, a directory lists
    its children, and an empty directory has "entries": null. A link is shown
    by its parent as a plain file with mode 777, and listing the link itself
    follows it.
    """
    import httpx

    def factory(tree, links=None, denied=(), seen=None):
        links = links or {}
        listed = dict(tree)
        for link, target in links.items():
            listed[link] = {
                "name": posixpath.basename(link),
                "path": link,
                "type": "file",
                "size": len(target),
                "mode": "777",
                "isDir": False,
            }

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/fs/list")
            path = request.url.params["path"]
            if seen is not None:
                seen.append(path)
            if path in denied:
                return httpx.Response(403, json={"error": "permission denied"})
            target = links.get(path, path)
            if target != "/" and target not in tree:
                return httpx.Response(
                    404, json={"error": f"open {path}: no such file or directory"}
                )
            if target in tree and not tree[target].get("isDir"):
                entries = [
                    {**tree[target], "name": posixpath.basename(path), "path": path}
                ]
            else:
                entries = [
                    {**entry, "path": posixpath.join(path, entry["name"])}
                    for child, entry in listed.items()
                    if child != target and posixpath.dirname(child) == target
                ]
            return httpx.Response(
                200,
                json={"path": path, "entries": entries or None, "count": len(entries)},
            )

        return handler

    return factory


@pytest.fixture
def sprites_token() -> str:
    """Get the Sprites test token from environment."""
    token = os.environ.get("SPRITES_TEST_TOKEN")
    if not token:
        pytest.skip("SPRITES_TEST_TOKEN not set")
    return token


@pytest.fixture
def base_url() -> str:
    """Get the Sprites API base URL."""
    return os.environ.get("SPRITES_BASE_URL", "https://api.sprites.dev")
