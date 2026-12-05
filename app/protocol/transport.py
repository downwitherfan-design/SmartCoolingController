"""Transport abstraction for the ESP32 link (spec §43, §207).

Reliable communication is available over two interchangeable transports:

* **WebSocket** (preferred) — framed, ordered, with a well understood
  handshake; a natural fit for an ESP32 running an AsyncWebSocket server.
* **TCP** — a length-prefixed frame stream for firmware that prefers raw
  sockets.

Both speak the same :mod:`app.protocol.messages` envelopes, so the connection
manager is transport-agnostic and the transport can be swapped later without
touching the protocol or the UI.

The transports are ``asyncio`` based; the connection manager runs them inside a
dedicated event-loop thread so the Qt UI thread is never blocked.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
import sys
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from app.core.errors import NetworkError

if TYPE_CHECKING:  # websockets ships these types but we keep the runtime import optional
    from websockets.asyncio.client import ClientConnection

try:  # websockets >= 13 exposes the asyncio client here
    from websockets.asyncio.client import connect as _ws_connect
except ImportError:  # pragma: no cover - legacy websockets layout
    from websockets import connect as _ws_connect  # type: ignore[assignment]

#: TCP frames are prefixed with a 4-byte big-endian length.
_FRAME_HEADER = struct.Struct(">I")
_MAX_FRAME = 1 << 20



def _tune_socket(sock: socket.socket | None) -> None:
    """Apply low-latency, dead-peer-detecting TCP options for ESP32 Wi-Fi links.

    * ``TCP_NODELAY`` disables Nagle's algorithm so small JSON control/heartbeat
      frames are never delayed by 200 ms.
    * ``SO_KEEPALIVE`` with short idle/interval timers surfaces half-open
      sockets quickly when an ESP32 browns out or drops off Wi-Fi.
    """
    if sock is None:
        return
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError, AttributeError):
            if hasattr(socket, "TCP_KEEPIDLE"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 10)
            if hasattr(socket, "TCP_KEEPINTVL"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 3)
            if hasattr(socket, "TCP_KEEPCNT"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
    elif sys.platform == "win32" and hasattr(socket, "SIO_KEEPALIVE_VALS"):
        with contextlib.suppress(OSError, AttributeError):
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 10_000, 3_000))


class Transport(ABC):
    """A bidirectional, message oriented link to a peer."""

    @abstractmethod
    async def connect(self, host: str, port: int, *, timeout: float = 5.0) -> None:
        """Open the link, raising :class:`NetworkError` on failure."""

    @abstractmethod
    async def send(self, payload: bytes) -> None:
        """Send one message."""

    @abstractmethod
    async def receive(self, *, timeout: float | None = None) -> bytes | None:
        """Receive one message, or ``None`` on timeout/closure."""

    @abstractmethod
    async def close(self) -> None:
        """Close the link."""

    @property
    @abstractmethod
    def connected(self) -> bool:
        """Whether the link is currently usable."""


class WebSocketTransport(Transport):
    """WebSocket client transport.

    ``websockets`` forbids concurrent ``send`` calls, and the connection manager
    drives two independent loops (heartbeat + telemetry) that both write.  A
    per-transport lock serialises writes so a command can never interleave with
    a heartbeat frame on the wire.
    """

    def __init__(self) -> None:
        self._connection: ClientConnection | None = None
        self._send_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._connection is not None

    async def connect(self, host: str, port: int, *, timeout: float = 5.0) -> None:
        url = f"ws://{host}:{port}/"
        try:
            self._connection = await asyncio.wait_for(
                _ws_connect(
                    url,
                    open_timeout=timeout,
                    close_timeout=2.0,
                    ping_interval=15.0,
                    ping_timeout=10.0,
                    max_size=_MAX_FRAME,
                ),
                timeout=timeout,
            )
            transport = getattr(self._connection, "transport", None)
            if transport is not None and hasattr(transport, "get_extra_info"):
                _tune_socket(transport.get_extra_info("socket"))
        except Exception as exc:
            self._connection = None
            raise NetworkError(f"websocket connect to {url} failed: {exc}") from exc

    async def send(self, payload: bytes) -> None:
        if self._connection is None:
            raise NetworkError("websocket is not connected")
        async with self._send_lock:
            connection = self._connection
            if connection is None:
                raise NetworkError("websocket closed during send")
            try:
                await connection.send(payload)
            except Exception as exc:
                raise NetworkError(f"websocket send failed: {exc}") from exc

    async def receive(self, *, timeout: float | None = None) -> bytes | None:
        if self._connection is None:
            return None
        try:
            message = await asyncio.wait_for(self._connection.recv(), timeout)
        except TimeoutError:
            return None
        except Exception as exc:
            raise NetworkError(f"websocket receive failed: {exc}") from exc
        if isinstance(message, str):
            return message.encode("utf-8")
        return message

    async def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            async with self._send_lock:
                with contextlib.suppress(Exception):
                    await connection.close()


class TcpTransport(Transport):
    """Length-prefixed TCP client transport."""

    def __init__(self) -> None:
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._send_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def connect(self, host: str, port: int, *, timeout: float = 5.0) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=timeout
            )
            if self._writer is not None:
                _tune_socket(self._writer.get_extra_info("socket"))
        except Exception as exc:
            self._reader = self._writer = None
            raise NetworkError(f"tcp connect to {host}:{port} failed: {exc}") from exc

    async def send(self, payload: bytes) -> None:
        if len(payload) > _MAX_FRAME:
            raise NetworkError("frame too large")
        async with self._send_lock:
            writer = self._writer
            if writer is None:
                raise NetworkError("tcp is not connected")
            try:
                writer.write(_FRAME_HEADER.pack(len(payload)) + payload)
                await writer.drain()
            except Exception as exc:
                raise NetworkError(f"tcp send failed: {exc}") from exc

    async def receive(self, *, timeout: float | None = None) -> bytes | None:
        if self._reader is None:
            return None
        try:
            header = await asyncio.wait_for(self._reader.readexactly(4), timeout)
            (length,) = _FRAME_HEADER.unpack(header)
            if length > _MAX_FRAME:
                raise NetworkError("declared frame exceeds maximum")
            return await asyncio.wait_for(self._reader.readexactly(length), timeout)
        except TimeoutError:
            return None
        except asyncio.IncompleteReadError:
            return None
        except NetworkError:
            raise
        except Exception as exc:
            raise NetworkError(f"tcp receive failed: {exc}") from exc

    async def close(self) -> None:
        writer, self._writer = self._writer, None
        self._reader = None
        if writer is not None:
            async with self._send_lock:
                with contextlib.suppress(Exception):
                    writer.close()
                    await writer.wait_closed()


def create_transport(use_websocket: bool) -> Transport:
    return WebSocketTransport() if use_websocket else TcpTransport()


__all__ = ["Transport", "WebSocketTransport", "TcpTransport", "create_transport"]
