# Sprites Python SDK

Python SDK for [Sprites](https://sprites.dev), providing sprite management,
remote command execution, filesystem access, checkpoints, services, and network
policy controls.

## Installation

```bash
pip install sprites-py
```

## Quick Start

```python
import os

from sprites import SpritesClient

client = SpritesClient(token=os.environ["SPRITE_TOKEN"])
sprite = client.create_sprite(os.environ["SPRITE_NAME"])

# Run a command
result = sprite.run("echo", "hello", capture_output=True)
print(result.stdout.decode())  # "hello\n"

# Or use the Go-style API
cmd = sprite.command("ls", "-la")
output = cmd.output()
print(output.decode())

sprite.destroy()
```

## API Overview

### Async API

Async applications can use the matching native asyncio client. Its network
operations use `httpx.AsyncClient`, and command execution runs directly on the
caller's event loop.

```python
from sprites import AsyncSpritesClient

async with AsyncSpritesClient(token="your-token") as client:
    sprite = await client.create_sprite("my-sprite")

    output = await sprite.command("echo", "hello").output()
    result = await sprite.run("uname", "-a", capture_output=True)

    config = sprite.filesystem("/app") / "config.json"
    await config.write_text('{"debug": true}')
    print(await config.read_text())

    async for path in (sprite.filesystem("/app") / ".").iterdir():
        print(path.name)

    await sprite.destroy()
```

`AsyncSpritesClient` deliberately returns distinct `AsyncSprite`, `AsyncCmd`,
and `AsyncSpritePath` objects. This keeps every I/O method predictably
awaitable while preserving the existing synchronous API unchanged.

### SpritesClient

```python
from sprites import ListOptions, SpritesClient, URLSettings

client = SpritesClient(
    token="your-token",
    base_url="https://api.sprites.dev",  # optional
    timeout=30.0,  # optional
    control_mode=False,  # optional multiplexed exec transport
)

# Create a sprite
sprite = client.create_sprite(
    "my-sprite",
    url_settings=URLSettings(auth="sprite", private_access="admins"),
    labels=["dev"],
    wait_for_capacity=True,
    runtime="dev",
)

# Get a sprite handle (doesn't create it)
sprite = client.sprite("my-sprite")

# Get a sprite with populated metadata
sprite = client.get_sprite("my-sprite")

# List sprites
page = client.list_sprites(ListOptions(prefix="my-", bulk_load=True))
for item in page.sprites:
    print(item.name, item.status, item.labels)

# Update URL settings and labels
updated = client.update_sprite(
    "my-sprite",
    url_settings=URLSettings(auth="public"),
    labels=["dev", "public-demo"],
)

# Omitted mutable fields are left unchanged by the API.
client.update_sprite("my-sprite", labels=["dev"])

# Destroy a sprite
client.destroy_sprite("my-sprite")
```

`URLSettings.auth` is `"sprite"` or `"public"`. When `auth="sprite"`,
`private_access` may be `"admins"` or `"org_users"`. `update_url_settings(...)`
is kept as a compatibility convenience for updating only URL settings; prefer
`update_sprite(...)` when changing mutable sprite fields.

### Sprite

```python
# Run a command (subprocess.run style)
result = sprite.run("echo", "hello", capture_output=True, timeout=30)
print(result.returncode)
print(result.stdout)

# Create a command (Go exec.Cmd style)
cmd = sprite.command("bash", "-c", "echo hello")
output = cmd.output()  # Returns stdout
combined = cmd.combined_output()  # Returns stdout + stderr

# TTY mode
cmd = sprite.command("bash", tty=True, tty_rows=24, tty_cols=80)
cmd.run()

# Attach to an existing session
sessions = sprite.list_sessions()
cmd = sprite.attach_session(sessions[0].id, timeout=2)
cmd.run()
```

Commands use WebSockets. If `control_mode=True` is passed to `SpritesClient`,
new commands use the multiplexed control connection when the sprite supports it
and fall back to the standard exec WebSocket otherwise.
Use `sprite.command(...)` instead of `sprite.run(...)` when you need streaming
stdin/stdout/stderr handles.

### Running code

`run_code` runs a snippet with `python3` (the default), `node` or `bash` on the
Sprite and returns its output and the value of its last expression, the way a
REPL or notebook cell does. The code is sent over stdin, so it can be any size.

```python
run = sprite.run_code("import math\nprint('computing')\nmath.sqrt(2)")
run.stdout     # 'computing\n'
run.result     # '1.4142135623730951'
run.exit_code  # 0

js = sprite.run_code("const xs = [1, 2, 3]; xs.map(x => x * 2)", "javascript")
js.result      # '[ 2, 4, 6 ]'

failed = sprite.run_code("1 / 0")
failed.error   # RunCodeError(name='ZeroDivisionError', value='division by zero')
failed.stderr  # the traceback
```

`result` is the Python `repr()` or Node `util.inspect()` text of the last
expression. It is `None` when the code ends in a statement, the value is `None`
or `undefined`, or the language is bash. In JavaScript a returned promise is
awaited, so wrap `await` in an async function: `(async () => { ... })()`.

Code that raises returns normally, with `error` (a `RunCodeError` with `name`
and `value`), the traceback in `stderr` and the interpreter's `exit_code`. Code
that exits on purpose (`sys.exit(2)`, `process.exit(2)`) sets only `exit_code`,
so check it as well as `error`. In JavaScript, a throw from a timer or an
unhandled rejection also sets `error`, and `result` keeps the last value if it
was reached. Timeouts and connection failures still raise.
`run_code` also takes `cwd`, `env` and `timeout`, and `AsyncSprite.run_code` is
the awaitable version.

Each call starts a new interpreter, so variables don't carry over between calls.
Files written to the Sprite do. In Python, `__file__` is a temporary copy of the
code, so `multiprocessing` workers can import it. In bash, `$0` is `/dev/fd/3`,
which is already closed, so the script can't read itself.

### Filesystem

```python
fs = sprite.filesystem("/app")

(fs / "config.json").write_text('{"debug": true}')
print((fs / "config.json").read_text())

for path in (fs / ".").iterdir():
    print(path.name)
```

### Checkpoints

```python
# List checkpoints
checkpoints = sprite.list_checkpoints()

# Create a checkpoint (five-minute network inactivity timeout by default)
stream = sprite.create_checkpoint("my checkpoint")
for msg in stream:
    print(msg.type, msg.data)

# Restore a checkpoint with a caller-selected timeout
stream = sprite.restore_checkpoint("checkpoint-id", timeout=600)
for msg in stream:
    print(msg.type, msg.data)
```

### Fork a checkpoint (Sprites 2)

Create a named checkpoint once, then fork it for each independent job. Forks
copy the filesystem and service definitions, not running processes. Services
start fresh. Each fork is a separate, billable Sprite.

```python
for event in sprite.create_checkpoint("dependencies installed", id="prepared-v1"):
    if event.type == "error":
        raise RuntimeError(event.error or event.data)

checkpoint = sprite.get_checkpoint("prepared-v1")
child = sprite.fork(checkpoint.id, name="job-001")
try:
    print(child.run("pwd", capture_output=True).stdout)
finally:
    child.destroy()
```

Omit `name` for an API-generated name. With `ephemeral_disk=True`, the disk
resets to the checkpoint on every cold start. You still need to delete the
child. For an `AsyncSprite`, use `child = await sprite.fork("prepared-v1")`
and `await child.destroy()`.

[Forks](https://docs.fly.io/sprites/concepts/checkpoints) are limited to 30 per
minute per source Sprite and count toward your creation limit. `fork()` raises
`APIError` on HTTP or stream failures. Check `get_retry_after_seconds()` on a
rate limit. The SDK doesn't retry automatically. If the response was interrupted,
check whether the child exists before retrying.

### Services

```python
# Create or update a service and stream startup events
stream = sprite.create_service(
    "web",
    cmd="python",
    args=["-m", "http.server", "8000"],
    http_port=8000,
    env={"APP_ENV": "production"},
    dir="/app",
)
for event in stream:
    print(event.type, event.data)

# Inspect and control services
services = sprite.list_services()
web = sprite.get_service("web")
sprite.stop_service("web")
sprite.start_service("web")
```

### Network Policy

```python
from sprites import NetworkPolicy, PolicyRule

# Get current policy
policy = sprite.get_network_policy()

# Update policy
new_policy = NetworkPolicy(rules=[
    PolicyRule(domain="example.com", action="allow"),
])
sprite.update_network_policy(new_policy)
```

### Automations

Automations run on a cron schedule: they wake the Sprite or run a command in
it. They are available on Sprites 2 Sprites, up to 10 per Sprite.

```python
from sprites import AutomationAction, AutomationTrigger

# Create or update an automation; omitted fields keep their current values
sprite.put_automation(
    "nightly-backup",
    when=AutomationTrigger(expression="0 3 * * *", timezone="America/New_York"),
    action=AutomationAction(
        type="exec",
        argv=["/app/backup.sh"],
        after="sleep_if_woken",
        timeout=600,
    ),
)

# Inspect automations and their next runs
for automation in sprite.list_automations():
    print(automation.name, automation.enabled, automation.next_run_at)

# Pause, or run now; run_automation returns once the run is accepted
sprite.put_automation("nightly-backup", enabled=False)
sprite.run_automation("nightly-backup")

# Read the last outcome once last_finished_at moves past the run
latest = sprite.get_automation("nightly-backup")
print(latest.last_finished_at, latest.last_exit_code, latest.last_error)

sprite.delete_automation("nightly-backup")
```

Reading automations needs the same full-access token as managing them, because
an exec action's `argv` is returned whole. To change an automation's timezone,
delete it and create it again.

## Client signals

Requests carry coarse, privacy-safe [client signals](https://github.com/superfly/client-signals)
(`Fly-Client-*` headers + a User-Agent suffix) so Fly.io can estimate how much
API traffic is human- vs. agent-driven. They're advisory only — never used for
gating or rate-limiting.

To opt out, set `SPRITES_CLIENT_SIGNALS=0` (also accepts `off`/`false`/`no`).
When disabled, requests still send a plain `sprites-py/<version>` User-Agent and
no `Fly-Client-*` headers — the SDK is otherwise unaffected.

## Integrations

Framework-specific adapters are published separately so this SDK can remain
generic. The [OpenAI Agents integration](https://github.com/superfly/sprites-openai-agents)
provides a Sprites-backed implementation of the Agents SDK sandbox interface.

## Requirements

- Python 3.10+
- websockets
- httpx
- client-signals

## License

MIT
