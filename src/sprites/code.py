"""Run a snippet of code on a Sprite and return its output and last value.

The drivers below are shared with the JavaScript SDK (``@fly/sprites``) and must
stay byte-for-byte identical to it, so both SDKs behave the same on a Sprite.
"""

from __future__ import annotations

import io
import json
import uuid
from dataclasses import dataclass
from typing import Literal, Optional

#: Languages supported by ``Sprite.run_code()``.
RunCodeLanguage = Literal["python", "javascript", "bash"]

#: Environment variable that carries the per-run marker nonce to the driver.
NONCE_ENV = "SPRITES_RUN_CODE_NONCE"

# Reads the code from stdin, runs it as a fresh ``__main__`` module (so unittest,
# pickle and multiprocessing find what it defines), and evaluates a trailing
# expression separately so its value can be returned, as a REPL would.
PYTHON_DRIVER = r"""
import ast, json, linecache, os, sys, tempfile, traceback, types
_nonce = os.environ.pop("SPRITES_RUN_CODE_NONCE", "")
_pid = os.getpid()
# The marker goes to a copy of fd 1, so it still arrives if the code closes stdout.
try:
    _marker_fd = os.dup(1)
except OSError:
    _marker_fd = 1
_src = sys.stdin.read()
linecache.cache["<code>"] = (len(_src), None, _src.splitlines(True), "<code>")
_main = types.ModuleType("__main__")
_main.__builtins__ = __builtins__
# A copy of the code on disk gives __main__ a __file__, which multiprocessing's
# spawn and forkserver workers import to find the functions the code defines.
_path = None
try:
    _tmp, _path = tempfile.mkstemp(prefix="run-code-", suffix=".py")
    with os.fdopen(_tmp, "w", encoding="utf-8") as _file:
        _file.write(_src)
    _main.__file__ = _path
    sys.argv = [_path]
except Exception:
    pass
sys.modules["__main__"] = _main
_globals = _main.__dict__
_out = {"result": None, "error": None}
_exit = None
try:
    _tree = ast.parse(_src, "<code>", "exec")
    _last = None
    if _tree.body and isinstance(_tree.body[-1], ast.Expr):
        _last = ast.Expression(_tree.body.pop().value)
    exec(compile(_tree, "<code>", "exec"), _globals)
    if _last is not None:
        _value = eval(compile(_last, "<code>", "eval"), _globals)
        if _value is not None:
            _out["result"] = repr(_value)
except SystemExit as _e:
    _exit = _e
except BaseException as _e:
    _tb = _e.__traceback__
    while _tb is not None and _tb.tb_frame.f_code.co_filename != "<code>":
        _tb = _tb.tb_next
    try:
        traceback.print_exception(type(_e), _e, _tb)
    except BaseException:
        sys.stderr.write(type(_e).__name__ + ": <exception could not be printed>\n")
    try:
        _message = str(_e)
    except BaseException:
        _message = "<exception str() failed>"
    _out["error"] = {"name": type(_e).__name__, "value": _message}
for _stream in (sys.stdout, sys.stderr, sys.__stdout__):
    try:
        _stream.flush()
    except Exception:
        pass
# A process the code forked only reports through its parent.
if os.getpid() != _pid:
    if _exit is not None:
        raise _exit
    os._exit(1 if _out["error"] else 0)
if _path is not None:
    try:
        os.unlink(_path)
    except OSError:
        pass
if _exit is not None:
    raise _exit
_data = ("\x1f" + _nonce + "\x1f" + json.dumps(_out) + "\x1e" + _nonce + "\x1e").encode()
try:
    while _data:
        _data = _data[os.write(_marker_fd, _data):]
except OSError:
    pass
sys.exit(1 if _out["error"] else 0)
"""

# Reads the code from stdin and runs it as a script in the main context, so the
# completion value of the last statement is the result. A promise result is awaited.
JAVASCRIPT_DRIVER = r"""
(() => {
// Everything here is inside a function, so the code can't see or redeclare these names.
const vm = require('node:vm');
const util = require('node:util');
const fs = require('node:fs');
// The default loader for import() is flagged experimental; that warning isn't the code's output.
const emitWarning = process.emitWarning;
process.emitWarning = function (warning, ...rest) {
  if (String((warning && warning.message) || warning).includes('USE_MAIN_CONTEXT_DEFAULT_LOADER')) return;
  return emitWarning.call(this, warning, ...rest);
};
const nonce = process.env.SPRITES_RUN_CODE_NONCE || '';
delete process.env.SPRITES_RUN_CODE_NONCE;
const describe = (e) => {
  let name = 'Error';
  let value;
  try { if (e && e.name) name = String(e.name); } catch {}
  try { value = e && e.message !== undefined ? String(e.message) : String(e); } catch { value = '<message could not be read>'; }
  return { name, value };
};
const report = (e) => {
  let stack;
  try { stack = e && e.stack ? String(e.stack) : String(e); } catch { stack = describe(e).name + ': <error could not be printed>'; }
  const lines = stack.split('\n').filter((line) => !/^\s+at (?:.*\[eval\]|.*\(node:|node:)/.test(line));
  process.stderr.write(lines.join('\n') + '\n');
};
const out = { result: null, error: null };
let settled = false;
// The marker is written as the process exits, so a later throw from a timer is still
// reported. It goes straight to fd 1, in case the code ended or replaced process.stdout.
process.on('exit', () => {
  const data = Buffer.from('\x1f' + nonce + '\x1f' + JSON.stringify(out) + '\x1e' + nonce + '\x1e');
  let offset = 0;
  while (offset < data.length) {
    try {
      offset += fs.writeSync(1, data, offset);
    } catch (e) {
      if (!e || e.code !== 'EAGAIN') break;
    }
  }
});
// The event loop emptied while a returned promise was still pending.
process.on('beforeExit', () => {
  if (settled) return;
  settled = true;
  process.exitCode = 1;
  if (!out.error) out.error = { name: 'Error', value: 'The returned promise never settled' };
});
// A throw from a timer or an unhandled rejection ends the run, as it would in node.
const onUncaught = (e) => {
  report(e);
  if (!out.error) out.error = describe(e);
  process.exit(1);
};
process.on('uncaughtException', onUncaught);
process.on('unhandledRejection', onUncaught);
const chunks = [];
process.stdin.on('data', (chunk) => chunks.push(chunk));
process.stdin.on('end', async () => {
  try {
    globalThis.require = require;
    let source = Buffer.concat(chunks).toString('utf8');
    // Like the REPL, read input that is one {...} as an object literal, when that parses.
    if (/^\s*\{/.test(source) && /\}\s*$/.test(source)) {
      try { new vm.Script('(' + source + '\n)'); source = '(' + source + '\n)'; } catch {}
    }
    let value = vm.runInThisContext(source, {
      filename: '<code>',
      importModuleDynamically: (vm.constants && vm.constants.USE_MAIN_CONTEXT_DEFAULT_LOADER) ||
        ((specifier) => import(specifier)),
    });
    if (value !== null && typeof value === 'object' && typeof value.then === 'function') value = await value;
    if (value !== undefined) out.result = util.inspect(value);
  } catch (e) {
    report(e);
    if (!out.error) out.error = describe(e);
    process.exitCode = 1;
  }
  settled = true;
});
})();
"""

# Stages the script from stdin in a temp file, so its size isn't limited by argv and
# commands in it that read stdin see EOF. The script runs only if it was written in
# full. The file is opened on fd 3 and removed before bash replaces this shell, so
# signals go straight to the script and no file is left behind, even after KILL.
# Inside the script, $0 is /dev/fd/3, which the script's first command closes.
BASH_DRIVER = "\n".join(
    [
        'f=$(mktemp) || { echo "runCode: could not create a temp file for the script" >&2; exit 125; }',
        "trap 'rm -f \"$f\"' EXIT",
        '{ printf "exec 3<&- ;"; cat; } > "$f" || { echo "runCode: could not write the script to $f" >&2; exit 125; }',
        'exec 3< "$f"',
        'rm -f "$f"',
        "trap - EXIT",
        "exec bash /dev/fd/3",
    ]
)


@dataclass
class RunCodeError:
    """An exception raised by the code passed to ``run_code()``.

    This describes the code's exception. It is a result field, not something
    ``run_code()`` raises.
    """

    #: Exception class name, for example ``ZeroDivisionError`` or ``TypeError``.
    name: str
    #: Exception message.
    value: str


@dataclass
class RunCodeResult:
    """Result of ``Sprite.run_code()``."""

    #: Standard output written by the code.
    stdout: str
    #: Standard error written by the code, including any traceback.
    stderr: str
    #: Exit code of the interpreter.
    exit_code: int
    #: The value of the last expression, as Python ``repr()`` or Node
    #: ``util.inspect()`` text. ``None`` when the code ends in a statement, the
    #: value is ``None``/``undefined``, the code raised before the last
    #: expression, or the language is bash. In JavaScript it can be set together
    #: with ``error`` when a timer throws or a rejection goes unhandled after the
    #: last expression ran.
    result: Optional[str] = None
    #: The exception the code raised, if any (python and javascript).
    error: Optional[RunCodeError] = None


def _interpreter(language: str) -> list[str]:
    if language == "python":
        return ["python3", "-c", PYTHON_DRIVER]
    if language == "javascript":
        return ["node", "-e", JAVASCRIPT_DRIVER]
    if language == "bash":
        return ["bash", "-c", BASH_DRIVER]
    raise ValueError(
        f"unsupported run_code language: {language!r} (use python, javascript or bash)"
    )


def parse_run_code_output(
    stdout: str, nonce: str
) -> tuple[str, Optional[str], Optional[RunCodeError]]:
    """Split the driver's marker out of stdout.

    The marker is ``\\x1f<nonce>\\x1f<json>\\x1e<nonce>\\x1e``. The nonce is random per
    run, so output from the code won't be mistaken for it. Output written after
    the marker (for example by a timer that fires late) is kept.

    Returns:
        ``(stdout without the marker, result, error)``.
    """
    start = f"\x1f{nonce}\x1f"
    end = f"\x1e{nonce}\x1e"
    begin = stdout.rfind(start)
    if begin == -1:
        return stdout, None, None
    finish = stdout.find(end, begin + len(start))
    if finish == -1:
        return stdout, None, None
    try:
        payload = json.loads(stdout[begin + len(start) : finish])
    except ValueError:
        return stdout, None, None
    if not isinstance(payload, dict):
        return stdout, None, None

    rest = stdout[:begin] + stdout[finish + len(end) :]
    result = payload.get("result")
    raw_error = payload.get("error")
    error = None
    if (
        isinstance(raw_error, dict)
        and isinstance(raw_error.get("name"), str)
        and isinstance(raw_error.get("value"), str)
    ):
        error = RunCodeError(name=raw_error["name"], value=raw_error["value"])
    return rest, result if isinstance(result, str) else None, error


def _prepare(
    code: str, language: str, env: Optional[dict[str, str]]
) -> tuple[list[str], dict[str, str], str]:
    if not isinstance(code, str):
        raise TypeError("code must be a str")
    args = _interpreter(language)
    nonce = str(uuid.uuid4())
    run_env = dict(env or {})
    if language != "bash":
        run_env[NONCE_ENV] = nonce
    return args, run_env, nonce


def _finish(
    language: str, nonce: str, exit_code: int, stdout: bytes, stderr: bytes
) -> RunCodeResult:
    out = stdout.decode("utf-8", errors="replace")
    err = stderr.decode("utf-8", errors="replace")
    if language == "bash":
        return RunCodeResult(stdout=out, stderr=err, exit_code=exit_code)
    rest, result, error = parse_run_code_output(out, nonce)
    return RunCodeResult(
        stdout=rest, stderr=err, exit_code=exit_code, result=result, error=error
    )


def run_code(
    sprite: object,
    code: str,
    language: RunCodeLanguage = "python",
    *,
    cwd: Optional[str] = None,
    env: Optional[dict[str, str]] = None,
    timeout: Optional[float] = None,
) -> RunCodeResult:
    """Run code on a Sprite. See :meth:`sprites.Sprite.run_code`."""
    from .exec import Cmd

    args, run_env, nonce = _prepare(code, language, env)
    cmd = Cmd(
        sprite,  # type: ignore[arg-type]
        args,
        env=run_env,
        cwd=cwd,
        stdin=io.BytesIO(code.encode("utf-8")),
        timeout=timeout,
    )
    cmd._capture_stdout = True
    cmd._capture_stderr = True
    exit_code = cmd._run_sync()
    return _finish(language, nonce, exit_code, cmd._stdout_data, cmd._stderr_data)


async def async_run_code(
    sprite: object,
    code: str,
    language: RunCodeLanguage = "python",
    *,
    cwd: Optional[str] = None,
    env: Optional[dict[str, str]] = None,
    timeout: Optional[float] = None,
) -> RunCodeResult:
    """Run code on a Sprite. See :meth:`sprites.AsyncSprite.run_code`."""
    from .async_exec import AsyncCmd

    args, run_env, nonce = _prepare(code, language, env)
    cmd = AsyncCmd(
        sprite,  # type: ignore[arg-type]
        args,
        env=run_env,
        cwd=cwd,
        stdin=io.BytesIO(code.encode("utf-8")),
        timeout=timeout,
    )
    cmd._capture_stdout = True
    cmd._capture_stderr = True
    exit_code = await cmd._execute()
    return _finish(language, nonce, exit_code, cmd._stdout_data, cmd._stderr_data)
