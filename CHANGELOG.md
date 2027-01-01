# Changelog

## 0.10.0

- Added `Sprite.fork()` and `AsyncSprite.fork()` to create a new Sprite from
  a checkpoint on Sprites 2.
- Both clients now ask the API to report a missing Sprite when calling
  `destroy_sprite()` or `delete_sprite()`.
- Fixed `stat()`, `exists()`, `is_dir()`, `is_file()` and `mkdir(exist_ok=True)`
  on directories, which described a directory's first child instead of the
  directory, and reported an empty directory as missing. A link to a directory
  counts as a directory. `iterdir()` and `listdir()` no longer raise `TypeError`
  on an empty directory.
- Fixed timestamps with a fraction of other than 3 or 6 digits on Python 3.10,
  which came back as the current time or `None`, or raised `ValueError`.

## 0.9.0

- Added automations: `Sprite.list_automations`, `get_automation`,
  `put_automation`, `delete_automation` and `run_automation` (and the
  `AsyncSprite` equivalents), with the `Automation`, `AutomationTrigger` and
  `AutomationAction` types. Automations are available on Sprites 2 Sprites.
- `APIError` now reads the error code and message from nested
  `{"error": {"code": ..., "message": ...}}` response bodies.
- Exec stdin is now sent in 512 KiB WebSocket messages, so writes over 1 MiB
  work on Sprites 2 Sprites.
- `mkdir` keeps working on Sprites 2 Sprites when the server answers its stat
  or `.keep` delete with `unsupported_on_sprites_2`.

## 0.8.0

- Added `Sprite.run_code` (and `AsyncSprite.run_code`) to run Python,
  JavaScript or bash on a Sprite and return stdout, stderr, the value of the
  last expression and any exception.
- Dropped support for Python 3.9, which reached end-of-life in October 2025.
  The SDK now requires Python 3.10 or newer.

## 0.7.2

- Fixed synchronous caller deadlines to raise a descriptive
  `sprites.exceptions.TimeoutError` consistently across Python versions and
  cancel pending local work, while preserving exceptions raised by the coroutine.
- Made the SDK timeout exception catchable as both `SpriteError` and Python's
  built-in `TimeoutError`.

## 0.7.1

- Added `project.urls` metadata so PyPI links to the Sprites homepage and docs at
  fly.io/sprites, plus the repository and issue tracker.

## 0.7.0

- Added native asyncio support through `AsyncSpritesClient` and matching async
  sprite, command, and filesystem handles.
- Fixed synchronous `Cmd.exit_code` to report the completed command's exit
  status instead of remaining `-1`.

## 0.6.0

- Added configurable five-minute timeouts for checkpoint creation and restore
  operations.
- Fixed shutdown cleanup so it does not create a new event loop or thread.
- Migrated command WebSocket handling off deprecated `websockets` APIs and
  raised the minimum supported `websockets` version to 14.
- Moved the separately published OpenAI Agents sandbox integration to
  [superfly/sprites-openai-agents](https://github.com/superfly/sprites-openai-agents).

## 0.5.1

- Report command WebSocket closures without an exit status as `NetworkError`
  instead of treating transport failures as successful exits or `ExecError: 1`.

## 0.5.0

- Reduced command completion latency by closing exec WebSockets immediately after the command finishes.
- Updated `client-signals` to 0.4.4, including Grok agent detection.

## 0.4.0

- Added `env` and `dir` support when creating services and parsing service responses.

## 0.2.0

- Updated the SDK for the current Sprites API response and request shapes.
- Added `destroy`/`destroy_sprite` as the preferred sprite removal terminology while keeping `delete`/`delete_sprite` aliases.
- Added public methods for mutable sprite updates, services, filesystem operations, and subprocess-style `Sprite.run()`.
- `ServiceWithState` now exposes service fields directly, such as `service.name`; the older nested `service.service.name` shape is no longer used.
- `ServiceState.started_at` and `ServiceState.next_restart_at` are parsed as `datetime` values instead of raw strings.
- Added mocked API contract and public-method tests for the client, sprite, filesystem, services, checkpoints, and streams.
