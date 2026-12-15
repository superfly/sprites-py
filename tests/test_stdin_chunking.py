"""Stdin over the exec WebSocket goes out in messages of at most STDIN_CHUNK_SIZE
bytes, because the API closes the socket with 1009 when one is too large."""

from __future__ import annotations

import asyncio
import io
import os

import pytest

from sprites import SpritesClient
from sprites._utils import STDIN_CHUNK_SIZE
from sprites.control import OpConn
from sprites.websocket import StreamID, WSCommand

MiB = 1024 * 1024
EOF = bytes([StreamID.STDIN_EOF])


def reassemble_framed(sent: list[bytes]) -> bytes:
    """Check non-TTY stdin framing on every message and return the payload."""
    for i, message in enumerate(sent):
        assert message[0] == StreamID.STDIN, f"message {i} has the STDIN StreamID"
        assert len(message) <= STDIN_CHUNK_SIZE + 1, f"message {i} is {len(message)}"
    return b"".join(message[1:] for message in sent)


class RecordingWebSocket:
    """Records sent messages; yields EXIT once stdin EOF has been sent."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self._eof = asyncio.Event()
        self._exited = False

    def __aiter__(self) -> RecordingWebSocket:
        return self

    async def __anext__(self) -> bytes:
        if self._exited:
            raise StopAsyncIteration
        await self._eof.wait()
        self._exited = True
        return bytes([StreamID.EXIT, 0])

    async def send(self, data: bytes) -> None:
        self.sent.append(bytes(data))
        if data == EOF:
            self._eof.set()

    async def close(self) -> None:
        pass


class WholeReader(io.RawIOBase):
    """A stdin source that ignores read(n) and returns everything at once."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self, n: int = -1) -> bytes:
        data, self._data = self._data, b""
        return data


def test_chunk_size_is_well_under_the_sprites_2_frame_limit() -> None:
    assert STDIN_CHUNK_SIZE == 512 * 1024


def test_command_splits_large_stdin_and_sends_eof_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = RecordingWebSocket()

    async def connect(*args, **kwargs):
        return ws

    monkeypatch.setattr("sprites.websocket.connect", connect)
    data = os.urandom(17 * MiB)
    client = SpritesClient("test-token", base_url="https://api.test")
    # The reader hands over all 17 MiB in one read, as a single write would.
    cmd = client.sprite("demo").command("cat", stdin=WholeReader(data))
    cmd.run()

    assert ws.sent[-1] == EOF
    assert ws.sent.count(EOF) == 1
    assert len(ws.sent) == 35
    assert reassemble_framed(ws.sent[:-1]) == data


@pytest.mark.asyncio
async def test_write_stdin_splits_a_17_mib_write() -> None:
    client = SpritesClient("test-token", base_url="https://api.test")
    cmd = client.sprite("demo").command("cat")
    ws_cmd = WSCommand(cmd)
    ws = RecordingWebSocket()
    ws_cmd.ws = ws  # type: ignore[assignment]

    data = os.urandom(17 * MiB)
    await ws_cmd._write_stdin(data)
    await ws_cmd._send_stdin_eof()

    assert ws.sent[-1] == EOF
    assert len(ws.sent) == 35
    assert reassemble_framed(ws.sent[:-1]) == data


@pytest.mark.asyncio
async def test_write_stdin_splits_tty_writes_unframed() -> None:
    client = SpritesClient("test-token", base_url="https://api.test")
    cmd = client.sprite("demo").command("bash", tty=True)
    ws_cmd = WSCommand(cmd)
    ws = RecordingWebSocket()
    ws_cmd.ws = ws  # type: ignore[assignment]

    data = os.urandom(17 * MiB + 5)
    await ws_cmd._write_stdin(data)
    await ws_cmd._send_stdin_eof()  # no EOF frame in TTY mode

    assert len(ws.sent) == 35
    assert all(len(m) <= STDIN_CHUNK_SIZE for m in ws.sent)
    assert b"".join(ws.sent) == data


@pytest.mark.asyncio
async def test_write_stdin_keeps_several_writes_in_order() -> None:
    client = SpritesClient("test-token", base_url="https://api.test")
    cmd = client.sprite("demo").command("cat")
    ws_cmd = WSCommand(cmd)
    ws = RecordingWebSocket()
    ws_cmd.ws = ws  # type: ignore[assignment]

    writes = [os.urandom(3 * MiB + 7), b"small", os.urandom(2 * MiB + MiB // 2)]
    for w in writes:
        await ws_cmd._write_stdin(w)
    await ws_cmd._send_stdin_eof()

    assert ws.sent[-1] == EOF
    assert reassemble_framed(ws.sent[:-1]) == b"".join(writes)


class RecordingControlConnection:
    """Stands in for ControlConnection; records data frames."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.on_send = None

    async def _send_data(self, data: bytes) -> None:
        self.sent.append(bytes(data))
        if self.on_send is not None:
            self.on_send()


@pytest.mark.asyncio
async def test_op_conn_splits_a_17_mib_write() -> None:
    cc = RecordingControlConnection()
    op = OpConn(cc)  # type: ignore[arg-type]

    data = os.urandom(17 * MiB)
    await op.write(data)
    await op.send_eof()

    assert cc.sent[-1] == EOF
    assert len(cc.sent) == 35
    assert reassemble_framed(cc.sent[:-1]) == data


@pytest.mark.asyncio
async def test_op_conn_splits_tty_writes_unframed() -> None:
    cc = RecordingControlConnection()
    op = OpConn(cc, tty=True)  # type: ignore[arg-type]

    data = os.urandom(3 * MiB + 1)
    await op.write(data)

    assert len(cc.sent) == 7
    assert b"".join(cc.sent) == data


@pytest.mark.asyncio
async def test_op_conn_stops_when_the_operation_ends_mid_write() -> None:
    cc = RecordingControlConnection()
    op = OpConn(cc)  # type: ignore[arg-type]
    cc.on_send = lambda: op.complete(0) if len(cc.sent) == 2 else None

    with pytest.raises(RuntimeError, match="Operation closed"):
        await op.write(os.urandom(4 * MiB))

    assert len(cc.sent) == 2


@pytest.mark.asyncio
async def test_op_conn_keeps_concurrent_writes_whole() -> None:
    class YieldingControlConnection(RecordingControlConnection):
        async def _send_data(self, data: bytes) -> None:
            await asyncio.sleep(0)  # let the other writer run, as a drain wait would
            await super()._send_data(data)

    cc = YieldingControlConnection()
    op = OpConn(cc)  # type: ignore[arg-type]
    a, b = os.urandom(MiB + 3), os.urandom(MiB + 5)

    await asyncio.gather(op.write(a), op.write(b))

    assert reassemble_framed(cc.sent) in (a + b, b + a)


@pytest.mark.asyncio
async def test_op_conn_sends_eof_after_a_write_in_progress() -> None:
    class YieldingControlConnection(RecordingControlConnection):
        async def _send_data(self, data: bytes) -> None:
            await asyncio.sleep(0)
            await super()._send_data(data)

    cc = YieldingControlConnection()
    op = OpConn(cc)  # type: ignore[arg-type]
    data = os.urandom(2 * MiB)

    await asyncio.gather(op.write(data), op.send_eof())

    assert cc.sent[-1] == EOF
    assert reassemble_framed(cc.sent[:-1]) == data
