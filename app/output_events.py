"""Read-only Wayland output-configuration notifications.

The kiosk already uses wlr-output-management via wlr-randr. Subscribe to
version 1 of the same protocol on a separate local Wayland connection, using
only its atomic 'done' notifications. We never send configuration requests or
interpret head/mode properties here; wlr-randr remains the configuration tool.
No additional Python packages, compositor plugins, or privileges are needed.
"""
import os
import select
import socket
import struct
import time
from pathlib import Path

INTERFACE = b"zwlr_output_manager_v1"
# Client-created object IDs on our own connection.
DISPLAY, REGISTRY, SYNC, MANAGER = 1, 2, 3, 4
HEADER = struct.Struct("=II")
UINT = struct.Struct("=I")


class UnsupportedOutputEvents(OSError):
    """The compositor did not advertise output management."""


def uint(value):
    return UINT.pack(value)


def string(value):
    data = value + b"\0"
    return uint(len(data)) + data + b"\0" * (-len(data) % 4)


def message(obj, opcode, payload=b""):
    return HEADER.pack(obj, ((HEADER.size + len(payload)) << 16) | opcode) + payload


def socket_path():
    name = os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
    if os.path.isabs(name):
        return name
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        raise OSError("XDG_RUNTIME_DIR is unavailable")
    return str(Path(runtime) / name)


class OutputEvents:
    """Event source; idle reads block on the Wayland socket and a stop socket.

    The Wayland wire format is native-endian, four-byte aligned. Only registry,
    sync and manager messages are interpreted. Server-created head and mode
    IDs can be ignored because v1 has no client release requests for them.
    """
    def __init__(self, wake, connection=None):
        self.wake = wake
        self.sock = connection if connection is not None else socket.socket(socket.AF_UNIX)
        self.buffer = bytearray()
        self.bound_name = None
        self.initialized = False
        self.handshake_deadline = time.monotonic() + 6
        try:
            self.sock.settimeout(3)
            if connection is None:
                self.sock.connect(socket_path())
            # Enumerate globals and obtain a sync barrier after enumeration.
            self.sock.sendall(message(DISPLAY, 1, uint(REGISTRY)) +
                              message(DISPLAY, 0, uint(SYNC)))
        except BaseException:
            self.sock.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.sock.close()

    def _handle(self, obj, opcode, payload):
        if obj == DISPLAY and opcode == 0:
            raise OSError("Wayland compositor reported a protocol error")
        if obj == SYNC and opcode == 0 and self.bound_name is None:
            raise UnsupportedOutputEvents("Wayland output management is unavailable")
        if obj == REGISTRY and opcode == 0:
            if len(payload) < 12:
                raise OSError("Malformed Wayland registry event")
            name, length = struct.unpack_from("=II", payload)
            end = 8 + length
            padded = (end + 3) & ~3
            if length == 0 or padded + 4 != len(payload) or payload[end - 1] != 0:
                raise OSError("Malformed Wayland registry interface")
            interface = payload[8:end - 1]
            version = UINT.unpack_from(payload, padded)[0]
            if interface == INTERFACE and version >= 1 and self.bound_name is None:
                self.bound_name = name
                # wl_registry.bind: name, interface, version, new object ID.
                self.sock.sendall(message(REGISTRY, 0, uint(name) + string(INTERFACE)
                                          + uint(1) + uint(MANAGER)))
        elif obj == REGISTRY and opcode == 1:
            if len(payload) == 4 and UINT.unpack(payload)[0] == self.bound_name:
                raise OSError("Wayland output manager was removed")
        elif obj == MANAGER:
            if opcode == 1:  # done(serial): initial snapshot or changed outputs
                if len(payload) != 4:
                    raise OSError("Malformed Wayland output manager event")
                self.initialized = True
                return True
            if opcode == 2:  # finished
                raise OSError("Wayland output manager finished")
        return False

    def _messages(self, data):
        self.buffer.extend(data)
        changed = False
        while len(self.buffer) >= HEADER.size:
            obj, word = HEADER.unpack_from(self.buffer)
            size, opcode = word >> 16, word & 0xffff
            if size < HEADER.size or size % 4:
                raise OSError("Malformed Wayland message size")
            if len(self.buffer) < size:
                break
            payload = bytes(self.buffer[HEADER.size:size])
            del self.buffer[:size]
            changed = self._handle(obj, opcode, payload) or changed
        return changed

    def wait(self, timeout=None):
        """Return 'change', 'timeout', or 'stop'; no display polling.

        A finite timeout is used only while debouncing a pending event or
        establishing the initial subscription. A silent compositor otherwise
        blocks indefinitely until it sends a message or the launcher stops us.
        """
        deadline = None if timeout is None else time.monotonic() + max(0, timeout)
        while True:
            now = time.monotonic()
            if not self.initialized and now >= self.handshake_deadline:
                raise OSError("Timed out waiting for initial Wayland output events")
            limit = deadline
            if not self.initialized:
                limit = self.handshake_deadline if limit is None else min(limit, self.handshake_deadline)
            ready, _, _ = select.select([self.sock, self.wake], [], [],
                                        None if limit is None else max(0, limit - now))
            if self.wake in ready:
                return "stop"
            if self.sock in ready:
                data = self.sock.recv(65536)
                if not data:
                    raise OSError("Wayland compositor disconnected")
                if self._messages(data):
                    return "change"
            if deadline is not None and time.monotonic() >= deadline:
                return "timeout"
