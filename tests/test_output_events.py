"""Exercise actual local socket framing against a simulated v1 compositor."""
import socket
import struct
import threading
import unittest
from unittest.mock import patch

from output_events import OutputEvents, UnsupportedOutputEvents, socket_path


def ints(*values):
    return struct.pack("=" + "I" * len(values), *values)


def frame(object_id, opcode, body=b""):
    return ints(object_id, ((8 + len(body)) << 16) | opcode) + body


def wire_string(text):
    data = text.encode() + b"\0"
    return ints(len(data)) + data.ljust((len(data) + 3) // 4 * 4, b"\0")


def receive_exact(sock, size):
    parts = bytearray()
    while len(parts) < size:
        data = sock.recv(size - len(parts))
        if not data:
            raise EOFError("socket closed")
        parts.extend(data)
    return bytes(parts)


class WaylandSocketTests(unittest.TestCase):
    def setUp(self):
        self.client, self.server = socket.socketpair()
        self.wake, self.stop = socket.socketpair()
        for sock in (self.client, self.server, self.wake, self.stop):
            self.addCleanup(sock.close)
        self.server.settimeout(1)
        self.source = OutputEvents(self.wake, self.client)
        self.assertEqual(receive_exact(self.server, 24),
                         frame(1, 1, ints(2)) + frame(1, 0, ints(3)))

    def subscribe(self):
        # Registry may contain unrelated globals and a newer output-manager
        # version. The client binds only the v1 notifications it understands.
        self.server.sendall(frame(2, 0, ints(8) + wire_string("wl_compositor") + ints(6)) +
                            frame(2, 0, ints(19) + wire_string("zwlr_output_manager_v1") + ints(4)) +
                            frame(3, 0, ints(55)) + frame(1, 1, ints(3)))
        self.server.sendall(frame(4, 0, ints(0xff000000)) +
                            frame(0xff000000, 0, wire_string("HDMI-A-1")) +
                            frame(4, 1, ints(1)))
        self.assertEqual(self.source.wait(0.5), "change")
        expected = frame(2, 0, ints(19) + wire_string("zwlr_output_manager_v1") + ints(1, 4))
        self.assertEqual(receive_exact(self.server, len(expected)), expected)

    def test_initial_snapshot_and_reconnect_and_transform_events(self):
        self.subscribe()
        self.assertEqual(self.source.wait(0.001), "timeout")
        # Head finishes, followed by a new head after reconnect and a new
        # atomic configuration. Other head/mode event payloads are ignored.
        self.server.sendall(frame(0xff000000, 9) + frame(4, 1, ints(2)))
        self.assertEqual(self.source.wait(0.5), "change")
        self.server.sendall(frame(4, 0, ints(0xff000001)) +
                            frame(0xff000001, 0, wire_string("HDMI-A-1")) +
                            frame(4, 1, ints(3)))
        self.assertEqual(self.source.wait(0.5), "change")
        self.server.sendall(frame(0xff000001, 7, ints(3)) + frame(4, 1, ints(4)))
        self.assertEqual(self.source.wait(0.5), "change")

    def test_fragmented_wire_message(self):
        self.subscribe()
        data = frame(4, 1, ints(2))
        self.server.sendall(data[:5])
        self.assertEqual(self.source.wait(0.001), "timeout")
        self.server.sendall(data[5:])
        self.assertEqual(self.source.wait(0.5), "change")

    def test_stop_wakes_an_idle_listener(self):
        self.subscribe()
        results = []
        thread = threading.Thread(target=lambda: results.append(self.source.wait()),
                                  daemon=True)
        thread.start()
        self.stop.send(b"x")
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, ["stop"])

    def test_unsupported_compositor(self):
        self.server.sendall(frame(3, 0, ints(12)))
        with self.assertRaises(UnsupportedOutputEvents):
            self.source.wait(0.5)

    def test_connection_lost(self):
        self.subscribe()
        self.server.close()
        with self.assertRaises(OSError):
            self.source.wait(0.5)

    def test_manager_removed(self):
        self.subscribe()
        self.server.sendall(frame(2, 1, ints(19)))
        with self.assertRaises(OSError):
            self.source.wait(0.5)

    def test_malformed_frame_fails_safely(self):
        self.server.sendall(ints(4, (7 << 16) | 1))
        with self.assertRaises(OSError):
            self.source.wait(0.5)

    def test_wayland_socket_location(self):
        with patch.dict("os.environ", {"XDG_RUNTIME_DIR": "/run/user/1000",
                                       "WAYLAND_DISPLAY": "wayland-1"}):
            self.assertEqual(socket_path(), "/run/user/1000/wayland-1")
        with patch.dict("os.environ", {"WAYLAND_DISPLAY": "/tmp/custom-wayland"}):
            self.assertEqual(socket_path(), "/tmp/custom-wayland")


if __name__ == "__main__":
    unittest.main()
