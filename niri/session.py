"""One lock generation for an overlay and its detached pins and thumbnails."""
import json
import os
import secrets
import selectors
import socket
import struct
import threading
import time

from gi.repository import Gio, GLib


def niri_request(request, timeout=5):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(timeout)
        sock.connect(os.environ["NIRI_SOCKET"])
        sock.sendall(json.dumps(request).encode() + b"\n")
        with sock.makefile("rb") as reader:
            reply = json.loads(reader.readline(8 << 20))
        if "Err" in reply:
            raise RuntimeError(reply["Err"])
        return reply["Ok"][request]


def peer(sock):
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[:2]


def bus_call(bus, destination, path, interface, method, args=None):
    return bus.call_sync(destination, path, interface, method, args, None,
                         Gio.DBusCallFlags.NONE, 3000, None).unpack()


class Session:
    def __init__(self, directory):
        self.socket_path = str(directory / "lock.sock")
        self.generation = secrets.token_hex(16)
        self.ready = threading.Event()
        self.closed = threading.Event()
        self.finished = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._watch, daemon=True)

    def start(self):
        self.thread.start()
        self.ready.wait()
        self.check()

    def check(self):
        if self.closed.is_set():
            raise RuntimeError(self.error or "capture session closed")

    def _watch(self):
        context = GLib.MainContext.new()
        context.push_thread_default()
        try:
            with socket.socket(socket.AF_UNIX) as ipc, socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
                ipc.connect(os.environ["NIRI_SOCKET"])
                self.compositor_pid, uid = peer(ipc)
                if uid != os.getuid():
                    raise RuntimeError("Niri socket owner differs from the session user")
                display = os.environ["WAYLAND_DISPLAY"]
                with socket.socket(socket.AF_UNIX) as wayland:
                    wayland.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], display))
                    if peer(wayland) != (self.compositor_pid, uid):
                        raise RuntimeError("NIRI_SOCKET and WAYLAND_DISPLAY belong to different compositors")
                login = "org.freedesktop.login1"
                props = "org.freedesktop.DBus.Properties"
                iface = login + ".Session"
                bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
                path, = bus_call(bus, login, "/org/freedesktop/login1", login + ".Manager",
                                 "GetSessionByPID", GLib.Variant("(u)", (self.compositor_pid,)))

                def changed(conn, sender, object_path, interface, name, args):
                    if name == "PropertiesChanged":
                        _, values, invalidated = args.unpack()
                        if not values.get("LockedHint") and "LockedHint" not in invalidated:
                            return
                    self.closed.set()

                for interface, signal, arg0, sender, obj in (
                        (props, "PropertiesChanged", iface, login, path),
                        (iface, "Lock", None, login, path),
                        ("org.freedesktop.DBus", "NameOwnerChanged", login, "org.freedesktop.DBus", "/org/freedesktop/DBus")):
                    bus.signal_subscribe(sender, interface, signal, obj, arg0,
                                         Gio.DBusSignalFlags.NONE, changed)
                locked, = bus_call(bus, login, path, props, "Get", GLib.Variant("(ss)", (iface, "LockedHint")))
                if locked:
                    raise RuntimeError("session is locked")
                listener.bind(self.socket_path)
                listener.listen(16)
                clients = set()
                with selectors.DefaultSelector() as selector:
                    selector.register(listener, selectors.EVENT_READ)
                    # Niri serves multiple requests on one IPC connection. EOF
                    # invalidates all descendants even across a compositor restart.
                    selector.register(ipc, selectors.EVENT_READ)
                    self.ready.set()
                    idle_since = None
                    try:
                        while not self.closed.is_set() and not bus.is_closed():
                            while context.pending():
                                context.iteration(False)
                            if self.closed.is_set():
                                break
                            for key, _ in selector.select(0.02):
                                if key.fileobj is ipc:
                                    return
                                if key.fileobj is listener:
                                    client, _ = listener.accept()
                                    if peer(client)[1] != os.getuid():
                                        client.close()
                                        continue
                                    try:
                                        client.sendall(b"unlocked:" + self.generation.encode())
                                    except OSError:
                                        client.close()
                                        continue
                                    clients.add(client)
                                    selector.register(client, selectors.EVENT_READ)
                                else:
                                    client = key.fileobj
                                    selector.unregister(client)
                                    clients.remove(client)
                                    client.close()
                            if self.finished.is_set() and not clients:
                                if idle_since is None:
                                    idle_since = time.monotonic()
                                if time.monotonic() - idle_since > 1:
                                    break
                            else:
                                idle_since = None
                    finally:
                        for client in clients:
                            client.close()
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.closed.set()
            self.ready.set()
            context.pop_thread_default()
