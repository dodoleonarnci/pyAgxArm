"""Low-latency CAN transport for adapters hosted by the GX-10.

The wire format is exactly one classic Linux ``can_frame`` per 16-byte TCP
record, encoded in network byte order.  One TCP connection owns one physical
CAN interface.  Keeping the channels separate preserves the same isolation as
two locally attached gs_usb adapters while TCP gives command/feedback frames
ordered, lossless delivery over the direct GX link.
"""
from __future__ import annotations

import select
import socket
import struct
import threading
import time

import can


_CAN_FRAME = struct.Struct("!IB3x8s")

# Bound for send(timeout=None). A GX power loss leaves a half-open socket that
# never RSTs, so an unbounded send parks the caller in select() forever, wedging
# the arm lock it holds and the daemon's reconnect loop for EVERY arm.
DEFAULT_SEND_TIMEOUT_S = 5.0
_CAN_EFF_FLAG = 0x80000000
_CAN_RTR_FLAG = 0x40000000
_CAN_ERR_FLAG = 0x20000000
_CAN_EFF_MASK = 0x1FFFFFFF
_CAN_SFF_MASK = 0x000007FF


def pack_can_message(message: can.Message) -> bytes:
    """Encode one python-can classic frame for the GX gateway."""
    if message.is_fd or len(message.data) > 8:
        raise can.CanOperationError("Nero TCP transport supports classic CAN only")
    can_id = int(message.arbitration_id)
    can_id &= _CAN_EFF_MASK if message.is_extended_id else _CAN_SFF_MASK
    if message.is_extended_id:
        can_id |= _CAN_EFF_FLAG
    if message.is_remote_frame:
        can_id |= _CAN_RTR_FLAG
    if message.is_error_frame:
        can_id |= _CAN_ERR_FLAG
    data = bytes(message.data).ljust(8, b"\0")
    return _CAN_FRAME.pack(can_id, int(message.dlc), data)


def unpack_can_message(frame: bytes, channel: str) -> can.Message:
    """Decode one GX gateway record into a python-can message."""
    if len(frame) != _CAN_FRAME.size:
        raise ValueError(f"invalid CAN record length {len(frame)}")
    can_id, dlc, data = _CAN_FRAME.unpack(frame)
    if dlc > 8:
        raise ValueError(f"invalid classic CAN DLC {dlc}")
    extended = bool(can_id & _CAN_EFF_FLAG)
    arbitration_id = can_id & (_CAN_EFF_MASK if extended else _CAN_SFF_MASK)
    return can.Message(
        timestamp=time.time(), arbitration_id=arbitration_id,
        is_extended_id=extended,
        is_remote_frame=bool(can_id & _CAN_RTR_FLAG),
        is_error_frame=bool(can_id & _CAN_ERR_FLAG),
        channel=channel, dlc=dlc, data=data[:dlc], is_rx=True,
    )


class NeroTcpBus(can.BusABC):
    """A single-owner classic-CAN bus carried over one TCP connection."""

    def __init__(self, channel, *, host, port, connect_timeout=2.0, **kwargs):
        super().__init__(channel=channel, can_filters=kwargs.get("can_filters"))
        self._socket = None
        self.channel_info = f"Nero GX CAN {channel} via {host}:{port}"
        self._channel = str(channel)
        try:
            self._socket = socket.create_connection(
                (str(host), int(port)), timeout=float(connect_timeout))
        except Exception:
            # BusABC warns from __del__ when construction fails after its
            # initializer. Mark this partial object shut down cleanly; the
            # reconnect loop will create a fresh transport.
            super().shutdown()
            raise
        self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        self._socket.setblocking(False)
        self._rx = bytearray()
        self._send_lock = threading.Lock()

    def send(self, msg, timeout=None):
        payload = pack_can_message(msg)
        if timeout is None:
            timeout = DEFAULT_SEND_TIMEOUT_S
        deadline = time.monotonic() + timeout
        try:
            with self._send_lock:
                view = memoryview(payload)
                while view:
                    remaining = max(0.0, deadline - time.monotonic())
                    if remaining == 0.0:
                        raise TimeoutError("send deadline expired")
                    _, writable, _ = select.select(
                        [], [self._socket], [], remaining)
                    if not writable:
                        raise TimeoutError("send deadline expired")
                    sent = self._socket.send(view)
                    if sent == 0:
                        raise ConnectionError("gateway closed")
                    view = view[sent:]
        except OSError as exc:
            raise can.CanOperationError(
                f"GX CAN send failed on {self._channel}: {exc}") from exc

    def _recv_internal(self, timeout):
        deadline = None if timeout is None else time.monotonic() + timeout
        while len(self._rx) < _CAN_FRAME.size:
            remaining = (None if deadline is None
                         else max(0.0, deadline - time.monotonic()))
            if remaining == 0.0:
                return None, False
            try:
                readable, _, _ = select.select(
                    [self._socket], [], [], remaining)
                if not readable:
                    return None, False
                chunk = self._socket.recv(4096)
            except BlockingIOError:
                return None, False
            except OSError as exc:
                raise can.CanOperationError(
                    f"GX CAN receive failed on {self._channel}: {exc}") from exc
            if not chunk:
                raise can.CanOperationError(
                    f"GX CAN gateway closed {self._channel}")
            self._rx.extend(chunk)
        record = bytes(self._rx[:_CAN_FRAME.size])
        del self._rx[:_CAN_FRAME.size]
        return unpack_can_message(record, self._channel), False

    def shutdown(self):
        if not self._is_shutdown:
            if self._socket is not None:
                try:
                    self._socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self._socket.close()
                self._socket = None
        super().shutdown()
