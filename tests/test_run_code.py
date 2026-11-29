"""Tests for Sprite.run_code and its interpreter drivers."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from typing import Any

import pytest

from sprites import AsyncSpritesClient, RunCodeError, RunCodeResult, SpritesClient
from sprites.async_exec import AsyncCmd
from sprites.code import (
    BASH_DRIVER,
    JAVASCRIPT_DRIVER,
    NONCE_ENV,
    PYTHON_DRIVER,
    parse_run_code_output,
)
from sprites.exceptions import NetworkError
from sprites.exec import Cmd


def marker(nonce: str, payload: Any) -> str:
    return f"\x1f{nonce}\x1f{json.dumps(payload)}\x1e{nonce}\x1e"


# ---------- parse_run_code_output ----------


def test_parse_strips_marker_and_keeps_output_around_it() -> None:
    out = "before\n" + marker("n1", {"result": "2", "error": None}) + "late\n"
    assert parse_run_code_output(out, "n1") == ("before\nlate\n", "2", None)


def test_parse_returns_error_and_ignores_other_nonce() -> None:
    forged = marker("other", {"result": "forged", "error": None})
    error = {"name": "ValueError", "value": "bad"}
    out = forged + marker("n1", {"result": None, "error": error})
    assert parse_run_code_output(out, "n1") == (
        forged,
        None,
        RunCodeError("ValueError", "bad"),
    )


def test_parse_leaves_stdout_alone_without_a_valid_marker() -> None:
    assert parse_run_code_output("plain", "n1") == ("plain", None, None)
    broken = "\x1fn1\x1f{not json\x1en1\x1e"
    assert parse_run_code_output(broken, "n1") == (broken, None, None)


# ---------- Sprite.run_code plumbing ----------


def fake_run(stdout: str, stderr: str = "", code: int = 0, seen: dict | None = None):
    """Return a Cmd._run_sync stand-in that echoes the nonce into a marker."""

    def run_sync(cmd: Cmd) -> int:
        if seen is not None:
            seen.update(
                args=cmd.args, env=dict(cmd.env), dir=cmd.dir, stdin=cmd.stdin.read()
            )
        nonce = cmd.env.get(NONCE_ENV, "")
        cmd._stdout_data = stdout.replace("{marker}", "\x1f" + nonce + "\x1f").encode()
        cmd._stdout_data = cmd._stdout_data.replace(
            b"{end}", ("\x1e" + nonce + "\x1e").encode()
        )
        cmd._stderr_data = stderr.encode()
        return code

    return run_sync


def test_run_code_sends_code_over_stdin_and_returns_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}
    payload = json.dumps({"result": "2", "error": None})
    monkeypatch.setattr(
        Cmd,
        "_run_sync",
        fake_run("hi\n{marker}" + payload + "{end}", "warn\n", 0, seen),
    )
    sprite = SpritesClient("token", base_url="https://api.test").sprite("demo")

    result = sprite.run_code('print("hi")\n1 + 1', cwd="/app", env={"A": "b"})

    assert result == RunCodeResult(
        stdout="hi\n", stderr="warn\n", exit_code=0, result="2"
    )
    assert seen["args"][:2] == ["python3", "-c"]
    assert seen["args"][2] == PYTHON_DRIVER
    assert seen["env"]["A"] == "b"
    assert seen["env"][NONCE_ENV]
    assert seen["dir"] == "/app"
    assert seen["stdin"] == b'print("hi")\n1 + 1'


def test_run_code_returns_rather_than_raises_when_code_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = {"name": "TypeError", "value": "Cannot read properties of null"}
    payload = json.dumps({"result": None, "error": error})
    monkeypatch.setattr(
        Cmd, "_run_sync", fake_run("{marker}" + payload + "{end}", "TypeError\n", 1)
    )
    sprite = SpritesClient("token", base_url="https://api.test").sprite("demo")

    result = sprite.run_code("null.x", "javascript")

    assert result.exit_code == 1
    assert result.error == RunCodeError("TypeError", "Cannot read properties of null")
    assert result.result is None


def test_run_code_bash_has_no_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    monkeypatch.setattr(Cmd, "_run_sync", fake_run("hi\n", "", 4, seen))
    sprite = SpritesClient("token", base_url="https://api.test").sprite("demo")

    result = sprite.run_code("echo hi; exit 4", "bash")

    assert result == RunCodeResult(stdout="hi\n", stderr="", exit_code=4)
    assert seen["args"] == ["bash", "-c", BASH_DRIVER]
    assert NONCE_ENV not in seen["env"]


def test_run_code_rejects_an_unsupported_language() -> None:
    sprite = SpritesClient("token", base_url="https://api.test").sprite("demo")
    with pytest.raises(ValueError, match="unsupported"):
        sprite.run_code("puts 1", "ruby")  # type: ignore[arg-type]


def test_run_code_lets_connection_errors_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    def run_sync(cmd: Cmd) -> int:
        raise NetworkError("WebSocket closed before receiving command exit status")

    monkeypatch.setattr(Cmd, "_run_sync", run_sync)
    sprite = SpritesClient("token", base_url="https://api.test").sprite("demo")
    with pytest.raises(NetworkError):
        sprite.run_code("1")


def test_async_run_code(monkeypatch: pytest.MonkeyPatch) -> None:
    async def execute(cmd: AsyncCmd) -> int:
        nonce = cmd.env[NONCE_ENV]
        assert cmd.stdin.read() == b"6 * 7"
        cmd._stdout_data = marker(nonce, {"result": "42", "error": None}).encode()
        return 0

    monkeypatch.setattr(AsyncCmd, "_execute", execute)

    async def main() -> RunCodeResult:
        async with AsyncSpritesClient("token", base_url="https://api.test") as client:
            return await client.sprite("demo").run_code("6 * 7")

    result = asyncio.run(main())
    assert result == RunCodeResult(stdout="", stderr="", exit_code=0, result="42")


# ---------- drivers, run against local interpreters ----------


def run_driver(args: list[str], code: str) -> dict:
    child = subprocess.run(
        args,
        input=code.encode(),
        env={**_base_env(), NONCE_ENV: "test-nonce"},
        capture_output=True,
        timeout=30,
    )
    stdout, result, error = parse_run_code_output(child.stdout.decode(), "test-nonce")
    return {
        "exit_code": child.returncode,
        "stdout": stdout.replace("\r\n", "\n"),
        "stderr": child.stderr.decode(),
        "result": result,
        "error": error,
    }


def _base_env() -> dict:
    return dict(os.environ)


def py(code: str) -> dict:
    return run_driver([sys.executable, "-c", PYTHON_DRIVER], code)


NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")
needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash"
)


def js(code: str) -> dict:
    assert NODE is not None
    return run_driver([NODE, "-e", JAVASCRIPT_DRIVER], code)


def test_python_driver_returns_last_expression_and_prints() -> None:
    run = py('import math\nprint("hi", end="")\nmath.sqrt(4)')
    assert (run["exit_code"], run["stdout"], run["result"], run["error"]) == (
        0,
        "hi",
        "2.0",
        None,
    )


def test_python_driver_reports_exception_without_driver_frames() -> None:
    run = py("x = 1\n1/0")
    assert run["exit_code"] == 1
    assert run["error"] == RunCodeError("ZeroDivisionError", "division by zero")
    assert 'File "<code>", line 2' in run["stderr"]
    assert "<string>" not in run["stderr"]


def test_python_driver_statement_sys_exit_and_keyboard_interrupt() -> None:
    assert py("x = 1")["result"] is None
    assert py("import sys\nsys.exit(3)")["exit_code"] == 3
    interrupted = py("raise KeyboardInterrupt")
    assert interrupted["exit_code"] == 1
    assert interrupted["error"].name == "KeyboardInterrupt"


def test_python_driver_runs_as_main_for_unittest_and_pickle() -> None:
    tests = py(
        "import unittest\nclass T(unittest.TestCase):\n"
        "    def test_a(self): pass\nunittest.main(exit=False)"
    )
    assert "Ran 1 test" in tests["stderr"]
    pickled = py(
        "import pickle\nclass P: pass\ntype(pickle.loads(pickle.dumps(P()))).__name__"
    )
    assert pickled["result"] == "'P'"


def test_python_driver_survives_replaced_stdout_and_unprintable_exceptions() -> None:
    assert py("import sys, io\nsys.stdout = io.StringIO()\n1 + 1")["result"] == "2"
    unprintable = py(
        "class E(Exception):\n  def __str__(self): raise ValueError()\nraise E()"
    )
    assert unprintable["error"] == RunCodeError("E", "<exception str() failed>")


def test_python_driver_supports_spawned_multiprocessing_workers() -> None:
    run = py(
        "import multiprocessing as mp\ndef f(x): return x * 2\n"
        "if __name__ == '__main__':\n"
        "    with mp.get_context('spawn').Pool(1) as pool:\n"
        "        print(pool.map(f, [1, 2]))\n"
        "import os\nos.path.exists(__file__)"
    )
    assert (run["stdout"], run["result"], run["error"]) == ("[2, 4]\n", "True", None)
    assert not os.path.exists(py("__file__")["result"].strip("'"))


def test_python_driver_reports_after_closing_fd_1_and_on_sys_exit() -> None:
    closed = py("import os\nos.close(1)\n1")
    assert (closed["exit_code"], closed["result"], closed["error"]) == (0, "1", None)
    exited = py("import sys\nsys.exit('fatal')")
    assert (exited["exit_code"], exited["error"]) == (1, None)
    assert "fatal" in exited["stderr"]


@needs_node
def test_javascript_driver_result_promise_and_require() -> None:
    run = js('console.log("hi"); 1 + 1')
    assert (run["exit_code"], run["stdout"], run["result"]) == (0, "hi\n", "2")
    assert js("Promise.resolve({ a: 1 })")["result"] == "{ a: 1 }"
    assert js("{a: 1}")["result"] == "{ a: 1 }"
    assert js("{}\n[1, 2].length")["result"] == "2"
    assert js("const util = require('node:util'); util.format('%d', 1)")["result"] == (
        "'1'"
    )


@needs_node
def test_javascript_driver_reports_errors() -> None:
    thrown = js("null.x")
    assert thrown["exit_code"] == 1
    assert thrown["error"].name == "TypeError"
    assert "node:events" not in thrown["stderr"]
    rejected = js('let p = Promise.reject(new Error("x")); 1')
    assert rejected["error"] == RunCodeError("Error", "x")
    pending = js("new Promise(() => {})")
    assert pending["error"] == RunCodeError(
        "Error", "The returned promise never settled"
    )


@needs_node
def test_javascript_driver_reports_late_throws_and_ended_stdout() -> None:
    late = js("setTimeout(() => { throw new Error('late') }, 10); 5")
    assert (late["exit_code"], late["result"]) == (1, "5")
    assert late["error"] == RunCodeError("Error", "late")
    ended = js("process.stdout.end(); 1")
    assert (ended["exit_code"], ended["result"], ended["error"]) == (0, "1", None)


@needs_bash
def test_bash_driver_stdin_eof_exit_code_and_line_numbers() -> None:
    child = subprocess.run(
        ["bash", "-c", BASH_DRIVER],
        input=b"read x || echo eof\ncat <&3\nbad_cmd_xyz\nexit 4",
        capture_output=True,
        timeout=30,
    )
    assert child.stdout == b"eof\n"
    assert child.returncode == 4
    assert b"line 2: 3: Bad file descriptor" in child.stderr
    assert b"line 3: bad_cmd_xyz" in child.stderr


# ---------- against a real Sprite (needs SPRITES_TEST_TOKEN) ----------


def test_run_code_on_a_real_sprite(sprites_token: str, base_url: str) -> None:
    """Creates and destroys a billed Sprite unless SPRITE_TEST_NAME names one."""
    import time

    client = SpritesClient(sprites_token, base_url=base_url)
    name = os.environ.get("SPRITE_TEST_NAME") or f"test-run-code-{int(time.time())}"
    created = "SPRITE_TEST_NAME" not in os.environ
    if created:
        client.create_sprite(name)
    try:
        sprite = client.sprite(name)

        py_run = sprite.run_code('print("hi")\n6 * 7')
        assert (py_run.stdout, py_run.result, py_run.exit_code) == ("hi\n", "42", 0)
        assert sprite.run_code("1/0").error.name == "ZeroDivisionError"  # type: ignore[union-attr]

        js_run = sprite.run_code(
            'console.log("hi"); [1, 2].map(x => x * 2)', "javascript"
        )
        assert (js_run.stdout, js_run.result) == ("hi\n", "[ 2, 4 ]")
        assert sprite.run_code("null.x", "javascript").error.name == "TypeError"  # type: ignore[union-attr]

        sh = sprite.run_code("echo hi; exit 3", "bash")
        assert (sh.stdout, sh.exit_code) == ("hi\n", 3)
    finally:
        if created:
            client.destroy_sprite(name)
        client.close()
