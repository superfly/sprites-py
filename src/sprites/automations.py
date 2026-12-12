"""Automation operations for Sprites."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

import httpx

from sprites._utils import parse_datetime, quote_path_segment, sprite_base_url
from sprites.exceptions import APIError, parse_api_error
from sprites.types import Automation, AutomationAction, AutomationTrigger

if TYPE_CHECKING:
    from sprites.sprite import Sprite


def automations_url(base_url: str, sprite_name: str, name: Optional[str] = None) -> str:
    """Build the collection URL, or one automation's URL when name is given.

    Raises ValueError for "", "." and "..": HTTP clients resolve those path
    segments, so a request would reach the collection or the sprite itself.
    """
    url = f"{sprite_base_url(base_url, sprite_name)}/automations"
    if name is not None:
        if name in ("", ".", ".."):
            raise ValueError(f"invalid automation name: {name!r}")
        url += f"/{quote_path_segment(name)}"
    return url


def automation_payload(
    when: Optional[AutomationTrigger],
    action: Optional[AutomationAction],
    enabled: Optional[bool],
) -> dict[str, Any]:
    """Build a PUT body, leaving out fields the caller did not set."""
    payload: dict[str, Any] = {}
    if when is not None:
        payload["when"] = _drop_none(
            {
                "type": when.type,
                "expression": when.expression,
                "timezone": when.timezone,
            }
        )
    if action is not None:
        payload["action"] = _drop_none(
            {
                "type": action.type,
                "argv": action.argv,
                "after": action.after,
                "timeout": action.timeout,
            }
        )
    if enabled is not None:
        payload["enabled"] = enabled
    return payload


def parse_automation(data: dict[str, Any]) -> Automation:
    """Parse one automation object from an API response."""
    when = data.get("when") or {}
    action = data.get("action") or {}
    next_runs = [parse_datetime(value) for value in data.get("next_runs") or []]
    return Automation(
        id=data.get("id", ""),
        name=data.get("name", ""),
        when=AutomationTrigger(
            type=when.get("type", "cron"),
            expression=when.get("expression", ""),
            timezone=when.get("timezone"),
        ),
        action=AutomationAction(
            type=action.get("type", "wake"),
            argv=action.get("argv"),
            after=action.get("after"),
            timeout=action.get("timeout"),
        ),
        enabled=data.get("enabled", True),
        created_at=parse_datetime(data.get("created_at")),
        updated_at=parse_datetime(data.get("updated_at")),
        next_run_at=parse_datetime(data.get("next_run_at")),
        next_runs=[value for value in next_runs if value is not None],
        last_scheduled_at=parse_datetime(data.get("last_scheduled_at")),
        last_triggered_at=parse_datetime(data.get("last_triggered_at")),
        last_skipped_at=parse_datetime(data.get("last_skipped_at")),
        last_skip_reason=data.get("last_skip_reason"),
        last_finished_at=parse_datetime(data.get("last_finished_at")),
        last_exit_code=data.get("last_exit_code"),
        last_error=data.get("last_error"),
    )


def check_automation_response(response: httpx.Response, operation: str) -> None:
    """Raise an APIError carrying the API's error code and message on failure."""
    if response.is_success:
        return
    error = parse_api_error(
        response.status_code, response.content, dict(response.headers)
    )
    if error is None:
        error = APIError(
            f"Failed to {operation} (status {response.status_code})",
            status_code=response.status_code,
            response=response.text,
        )
    raise error


def _drop_none(values: dict[str, Any]) -> dict[str, Any]:
    """Return values without the keys whose value is None."""
    return {key: value for key, value in values.items() if value is not None}


def _request(
    sprite: Sprite, method: str, url: str, operation: str, **kwargs: Any
) -> httpx.Response:
    """Send an authenticated request and raise APIError unless it succeeds."""
    try:
        response = sprite.client._client.request(
            method, url, headers=sprite._headers(), **kwargs
        )
    except httpx.RequestError as e:
        raise APIError(f"Failed to {operation}: {e}") from e
    check_automation_response(response, operation)
    return response


def list_automations(sprite: Sprite) -> list[Automation]:
    """List a sprite's automations.

    Args:
        sprite: The sprite to list automations for.

    Returns:
        The sprite's automations.

    Raises:
        APIError: If the API call fails.
    """
    url = automations_url(sprite.client.base_url, sprite.name)
    response = _request(sprite, "GET", url, "list automations")
    return [parse_automation(item) for item in response.json().get("data", [])]


def get_automation(sprite: Sprite, name: str) -> Automation:
    """Get one automation, including its next run times and last outcome.

    Args:
        sprite: The sprite.
        name: The automation name.

    Returns:
        The automation.

    Raises:
        APIError: If the API call fails (status 404 when it does not exist).
    """
    url = automations_url(sprite.client.base_url, sprite.name, name)
    response = _request(sprite, "GET", url, "get automation")
    return parse_automation(response.json()["data"])


def put_automation(
    sprite: Sprite,
    name: str,
    *,
    when: Optional[AutomationTrigger] = None,
    action: Optional[AutomationAction] = None,
    enabled: Optional[bool] = None,
) -> Automation:
    """Create an automation, or update the one with this name.

    Args:
        sprite: The sprite.
        name: The automation name.
        when: Trigger; required when creating. Replaces the whole trigger.
        action: Action; replaces the whole action. New automations default to wake.
        enabled: False pauses scheduled runs. New automations default to enabled.

    Returns:
        The saved automation.

    Raises:
        APIError: If the API call fails.
    """
    url = automations_url(sprite.client.base_url, sprite.name, name)
    payload = automation_payload(when, action, enabled)
    response = _request(sprite, "PUT", url, "save automation", json=payload)
    return parse_automation(response.json()["data"])


def delete_automation(sprite: Sprite, name: str) -> None:
    """Delete an automation.

    Args:
        sprite: The sprite.
        name: The automation name.

    Raises:
        APIError: If the API call fails.
    """
    url = automations_url(sprite.client.base_url, sprite.name, name)
    _request(sprite, "DELETE", url, "delete automation")


def run_automation(sprite: Sprite, name: str) -> Automation:
    """Run an automation now, even while paused, without moving its schedule.

    The API accepts the run and returns before it finishes; read the
    automation later for the outcome.

    Args:
        sprite: The sprite.
        name: The automation name.

    Returns:
        The automation as of acceptance.

    Raises:
        APIError: If the API call fails.
    """
    url = f"{automations_url(sprite.client.base_url, sprite.name, name)}/run"
    response = _request(sprite, "POST", url, "run automation")
    return parse_automation(response.json()["data"])
