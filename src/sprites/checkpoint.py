"""Checkpoint operations for Sprites."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, Iterator, Optional, Union

import httpx

from sprites._signals import signal_headers
from sprites._utils import quote_path_segment, sprite_base_url
from sprites.exceptions import APIError, parse_api_error
from sprites.types import Checkpoint, StreamMessage

if TYPE_CHECKING:
    from sprites.sprite import Sprite


CHECKPOINT_TIMEOUT = 300.0
SPRITES_2_VERSION = "2026-12-01"


def fork_payload(
    checkpoint_id: str, name: Optional[str], ephemeral_disk: bool
) -> dict[str, Any]:
    if not checkpoint_id:
        raise ValueError("checkpoint_id is required")
    payload: dict[str, Any] = {"id": checkpoint_id}
    if name is not None:
        payload["new_sprite_name"] = name
    if ephemeral_disk:
        payload["ephemeral_disk"] = True
    return payload


def parse_fork(
    response: httpx.Response, source: str, name: Optional[str]
) -> dict[str, Any]:
    """Only a fork event confirms creation. Errors can follow HTTP 200."""
    if response.status_code != 200:
        raise parse_api_error(
            response.status_code, response.content, dict(response.headers)
        ) or APIError("Failed to fork sprite", status_code=response.status_code)

    for line in response.iter_lines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise APIError("Invalid fork event") from exc
        if not isinstance(event, dict):
            raise APIError("Invalid fork event")
        if event.get("type") == "error":
            error = event.get("error")
            if isinstance(error, dict):
                raise APIError(
                    error.get("message") or "Fork failed",
                    error_code=error.get("code"),
                    response=line,
                )
            raise APIError(
                error or "Fork failed", error_code=event.get("code"), response=line
            )
        if event.get("type") == "fork":
            info = event.get("sprite") or {}
            if not isinstance(info, dict):
                raise APIError("Invalid fork sprite")
            child = event.get("sprite_name") or info.get("name")
            if (
                not isinstance(child, str)
                or not child
                or child == source
                or (name is not None and child != name)
                or info.get("name", child) != child
            ):
                raise APIError("Missing or unexpected fork name")
            return {**info, "name": child}
    raise APIError("Fork response ended without a fork event")


class CheckpointStream:
    """A stream of checkpoint creation messages."""

    def __init__(self, response: httpx.Response):
        """Initialize the checkpoint stream.

        Args:
            response: The HTTP response with streaming body.
        """
        self._response = response
        self._lines = response.iter_lines()
        self._done = False

    def __iter__(self) -> Iterator[StreamMessage]:
        """Iterate over stream messages."""
        return self

    def __next__(self) -> StreamMessage:
        """Get the next message from the stream."""
        if self._done:
            raise StopIteration

        try:
            for line in self._lines:
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    return StreamMessage(
                        type=data.get("type", ""),
                        data=data.get("data"),
                        error=data.get("error"),
                    )
                except json.JSONDecodeError:
                    continue
        except StopIteration:
            pass

        self._done = True
        raise StopIteration

    def close(self) -> None:
        """Close the stream."""
        self._response.close()

    def __enter__(self) -> CheckpointStream:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


class RestoreStream:
    """A stream of checkpoint restore messages."""

    def __init__(self, response: httpx.Response):
        """Initialize the restore stream.

        Args:
            response: The HTTP response with streaming body.
        """
        self._response = response
        self._lines = response.iter_lines()
        self._done = False

    def __iter__(self) -> Iterator[StreamMessage]:
        """Iterate over stream messages."""
        return self

    def __next__(self) -> StreamMessage:
        """Get the next message from the stream."""
        if self._done:
            raise StopIteration

        try:
            for line in self._lines:
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    return StreamMessage(
                        type=data.get("type", ""),
                        data=data.get("data"),
                        error=data.get("error"),
                    )
                except json.JSONDecodeError:
                    continue
        except StopIteration:
            pass

        self._done = True
        raise StopIteration

    def close(self) -> None:
        """Close the stream."""
        self._response.close()

    def __enter__(self) -> RestoreStream:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def list_checkpoints(sprite: Sprite, history_filter: str = "") -> list[Checkpoint]:
    """List all checkpoints for a sprite.

    Args:
        sprite: The sprite to list checkpoints for.
        history_filter: Optional filter for checkpoint history.

    Returns:
        List of checkpoint objects.

    Raises:
        APIError: If the API call fails.
    """
    url = f"{sprite_base_url(sprite.client.base_url, sprite.name)}/checkpoints"
    if history_filter:
        url += f"?history={history_filter}"

    try:
        response = sprite.client.http_client.get(url)
    except httpx.RequestError as e:
        raise APIError(f"Failed to list checkpoints: {e}") from e

    if response.status_code != 200:
        raise APIError(
            f"Failed to list checkpoints (status {response.status_code})",
            status_code=response.status_code,
            response=response.text,
        )

    data = response.json()
    checkpoints = []
    for item in data:
        checkpoint = Checkpoint(
            id=item.get("id", ""),
            create_time=datetime.fromisoformat(
                item.get("create_time", "").replace("Z", "+00:00")
            ),
            comment=item.get("comment"),
            history=item.get("history"),
        )
        checkpoints.append(checkpoint)

    return checkpoints


def get_checkpoint(sprite: Sprite, checkpoint_id: str) -> Checkpoint:
    """Get a specific checkpoint.

    Args:
        sprite: The sprite.
        checkpoint_id: The ID of the checkpoint.

    Returns:
        The checkpoint object.

    Raises:
        APIError: If the API call fails.
    """
    url = (
        f"{sprite_base_url(sprite.client.base_url, sprite.name)}"
        f"/checkpoints/{quote_path_segment(checkpoint_id)}"
    )

    try:
        response = sprite.client.http_client.get(url)
    except httpx.RequestError as e:
        raise APIError(f"Failed to get checkpoint: {e}") from e

    if response.status_code != 200:
        raise APIError(
            f"Failed to get checkpoint (status {response.status_code})",
            status_code=response.status_code,
            response=response.text,
        )

    data = response.json()
    return Checkpoint(
        id=data.get("id", ""),
        create_time=datetime.fromisoformat(
            data.get("create_time", "").replace("Z", "+00:00")
        ),
        comment=data.get("comment"),
        history=data.get("history"),
    )


def create_checkpoint(
    sprite: Sprite,
    comment: str = "",
    *,
    id: Optional[str] = None,
    timeout: Union[float, httpx.Timeout] = CHECKPOINT_TIMEOUT,
) -> CheckpointStream:
    """Create a new checkpoint.

    Args:
        sprite: The sprite to checkpoint.
        comment: Optional comment for the checkpoint.
        id: Optional custom checkpoint ID (Sprites 2).
        timeout: HTTP timeout in seconds, or an httpx.Timeout configuration.
            Defaults to five minutes.

    Returns:
        A stream of checkpoint creation messages.

    Raises:
        APIError: If the API call fails.
    """
    url = f"{sprite_base_url(sprite.client.base_url, sprite.name)}/checkpoint"

    payload = {}
    if comment:
        payload["comment"] = comment
    headers = {"Content-Type": "application/json"}
    if id is not None:
        payload["id"] = id
        headers["Sprites-Api-Version"] = SPRITES_2_VERSION

    # Use a separate client because the response body contains checkpoint events.
    with httpx.Client(
        timeout=timeout,
        headers={**signal_headers(), "Authorization": f"Bearer {sprite.client.token}"},
    ) as client:
        try:
            response = client.post(url, json=payload, headers=headers)
        except httpx.RequestError as e:
            raise APIError(f"Failed to create checkpoint: {e}") from e

        if response.status_code != 200:
            raise APIError(
                f"Failed to create checkpoint (status {response.status_code})",
                status_code=response.status_code,
                response=response.text,
            )

        # For non-streaming response, parse as NDJSON
        messages = []
        for line in response.text.split("\n"):
            if line.strip():
                try:
                    data = json.loads(line)
                    messages.append(
                        StreamMessage(
                            type=data.get("type", ""),
                            data=data.get("data"),
                            error=data.get("error"),
                        )
                    )
                except json.JSONDecodeError:
                    pass

        # Return a simple iterator wrapper
        return _MessageIterator(messages)


def restore_checkpoint(
    sprite: Sprite,
    checkpoint_id: str,
    *,
    timeout: Union[float, httpx.Timeout] = CHECKPOINT_TIMEOUT,
) -> RestoreStream:
    """Restore a checkpoint.

    Args:
        sprite: The sprite to restore.
        checkpoint_id: The ID of the checkpoint to restore.
        timeout: HTTP timeout in seconds, or an httpx.Timeout configuration.
            Defaults to five minutes.

    Returns:
        A stream of restore messages.

    Raises:
        APIError: If the API call fails.
    """
    url = (
        f"{sprite_base_url(sprite.client.base_url, sprite.name)}"
        f"/checkpoints/{quote_path_segment(checkpoint_id)}/restore"
    )

    # Use a separate client because the response body contains restore events.
    with httpx.Client(
        timeout=timeout,
        headers={**signal_headers(), "Authorization": f"Bearer {sprite.client.token}"},
    ) as client:
        try:
            response = client.post(url)
        except httpx.RequestError as e:
            raise APIError(f"Failed to restore checkpoint: {e}") from e

        if response.status_code != 200:
            raise APIError(
                f"Failed to restore checkpoint (status {response.status_code})",
                status_code=response.status_code,
                response=response.text,
            )

        # For non-streaming response, parse as NDJSON
        messages = []
        for line in response.text.split("\n"):
            if line.strip():
                try:
                    data = json.loads(line)
                    messages.append(
                        StreamMessage(
                            type=data.get("type", ""),
                            data=data.get("data"),
                            error=data.get("error"),
                        )
                    )
                except json.JSONDecodeError:
                    pass

        # Return a simple iterator wrapper
        return _MessageIterator(messages)


class _MessageIterator(CheckpointStream, RestoreStream):
    """Simple iterator over pre-fetched messages."""

    def __init__(self, messages: list[StreamMessage]):
        self._messages = messages
        self._index = 0

    def __iter__(self) -> Iterator[StreamMessage]:
        return self

    def __next__(self) -> StreamMessage:
        if self._index >= len(self._messages):
            raise StopIteration
        msg = self._messages[self._index]
        self._index += 1
        return msg

    def close(self) -> None:
        pass

    def __enter__(self) -> _MessageIterator:
        return self

    def __exit__(self, *args: object) -> None:
        pass
