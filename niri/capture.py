"""Frame sources for niri. All coordinates in IPC replies are logical."""
from contextlib import contextmanager, suppress
import io
import os
import socket
import subprocess
import time

import gi
from gi.repository import Gio, GLib
from PIL import Image

from session import bus_call, niri_request, peer

MAX_BYTES = 512 << 20


def outputs():
    return {name: out["logical"] for name, out in niri_request("Outputs").items() if out["logical"]}


def geometry(x, y, w, h):
    return dict(x=x, y=y, width=w, height=h)


def grab_screen(args, cursor=False):
    data = subprocess.run(["grim", "-t", "ppm", *(["-c"] if cursor else []), *args, "-"],
                          stdout=subprocess.PIPE, check=True, timeout=8).stdout
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height * 4 > MAX_BYTES:
            raise ValueError("screen exceeds capture budget")
        return image.convert("RGBA")


@contextmanager
def screencast(target, window, cursor):
    """Use niri's Mutter-compatible service for an isolated window or output."""
    gi.require_version("Gst", "1.0")
    gi.require_version("GstVideo", "1.0")
    from gi.repository import Gst, GstVideo
    Gst.init(None)
    ctx = GLib.MainContext.new()
    ctx.push_thread_default()
    session = pipeline = None
    subscriptions = []
    iface = "org.gnome.Mutter.ScreenCast"
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        dest, = bus_call(bus, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                         "GetNameOwner", GLib.Variant("(s)", (iface,)))
        pid, = bus_call(bus, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                        "GetConnectionUnixProcessID", GLib.Variant("(s)", (dest,)))
        with socket.socket(socket.AF_UNIX) as ipc:
            ipc.connect(os.environ["NIRI_SOCKET"])
            if peer(ipc) != (pid, os.getuid()):
                raise RuntimeError("screencast service belongs to another compositor")
        session, = bus_call(bus, dest, "/org/gnome/Mutter/ScreenCast", iface, "CreateSession",
                            GLib.Variant("(a{sv})", ({},)))
        options = {"cursor-mode": GLib.Variant("u", int(cursor))}
        if window:
            options["window-id"] = GLib.Variant("t", int(target))
            args = GLib.Variant("(a{sv})", (options,))
            method = "RecordWindow"
        else:
            args = GLib.Variant("(sa{sv})", (target, options))
            method = "RecordMonitor"
        stream, = bus_call(bus, dest, session, iface + ".Session", method, args)
        nodes = []
        closed = []
        subscriptions.append(bus.signal_subscribe(dest, iface + ".Session", "Closed", session, None,
                Gio.DBusSignalFlags.NONE, lambda *event: closed.append(True)))
        subscriptions.append(bus.signal_subscribe(dest, iface + ".Stream", "PipeWireStreamAdded", stream, None,
                Gio.DBusSignalFlags.NONE, lambda *event: nodes.extend(event[5].unpack())))
        bus_call(bus, dest, session, iface + ".Session", "Start")
        deadline = time.monotonic() + 5
        while not nodes:
            ctx.iteration(False)
            if closed:
                raise RuntimeError("Niri closed the screencast (window closed or compositor has no PipeWire capture device)")
            if time.monotonic() >= deadline:
                raise RuntimeError("Niri did not publish the requested PipeWire stream")
            time.sleep(.005)
        pipeline = Gst.parse_launch(f"pipewiresrc path={nodes[0]} ! glupload ! glcolorconvert ! video/x-raw(memory:GLMemory),format=RGBA ! gldownload ! video/x-raw,format=RGBA ! "
                                    "appsink name=sink max-buffers=1 drop=true sync=false")
        sink = pipeline.get_by_name("sink")
        pipeline.set_state(Gst.State.PLAYING)

        def frame(timeout):
            sample = sink.emit("try-pull-sample", int(timeout * Gst.SECOND))
            if sample is None:
                error = pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)
                if error or sink.get_property("eos"):
                    raise RuntimeError("PipeWire stream ended")
                return None
            info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
            width, height = info.width, info.height
            buffer = sample.get_buffer()
            if not 0 < width * height * 4 <= MAX_BYTES or buffer.get_size() > MAX_BYTES:
                raise ValueError("window exceeds capture budget")
            meta = GstVideo.buffer_get_video_meta(buffer)
            layout = meta or info
            stride, offset = layout.stride[0], layout.offset[0]
            if stride < width * 4 or offset + (height - 1) * stride + width * 4 > buffer.get_size():
                raise ValueError("invalid PipeWire video plane")
            data = buffer.extract_dup(offset, buffer.get_size() - offset)
            return Image.frombytes("RGBA", (width, height), data, "raw", "RGBA", stride)

        yield frame
    finally:
        if pipeline is not None:
            pipeline.set_state(Gst.State.NULL)
        for subscription in subscriptions:
            bus.signal_unsubscribe(subscription)
        if session:
            with suppress(GLib.Error):  # The compositor may already have removed this session.
                bus_call(bus, dest, session, iface + ".Session", "Stop")
        ctx.pop_thread_default()


def snapshot(directory, session, cursor, chosen):
    displays = outputs()
    if not displays or len(displays) > 64:
        raise RuntimeError("invalid number of Niri outputs")
    focused = niri_request("FocusedOutput")
    active = {w["id"]: w["output"] for w in niri_request("Workspaces") if w["is_active"]}
    windows = niri_request("Windows")
    monitors, artifacts = [], []
    budget = 768 << 20

    def save(image):
        nonlocal budget
        budget -= image.width * image.height * 4
        if budget < 0:
            raise RuntimeError("snapshot exceeds session budget")
        path = directory / f"{len(artifacts)}.rgba"
        session.check()
        with path.open("xb") as file:
            file.write(image.tobytes())
        artifacts.append(path)
        return dict(artifactPath=str(path), artifactWidth=image.width, artifactHeight=image.height)

    for name, out in displays.items():
        session.check()
        image = grab_screen(["-o", name, "-s", str(out["scale"])], cursor)
        on_output = [w for w in windows if active.get(w["workspace_id"]) == name]
        mon = dict(name=name, geometry={k: out[k] for k in ("x", "y", "width", "height")},
                   scale=out["scale"], transform=0, focused=bool(focused and focused["name"] == name),
                   workspaceWindowCount=min(512, len(on_output)), **save(image))
        if len(on_output) == 1:
            mon.update(singleWorkspaceWindowClass=on_output[0]["app_id"] or "",
                       singleWorkspaceWindowTitle=on_output[0]["title"] or "")
        monitors.append(mon)

    entries = []
    if chosen:
        output = active.get(chosen["workspace_id"])
        if output not in displays:
            raise RuntimeError("selected workspace is no longer visible")
        out = displays[output]
        with screencast(chosen["id"], True, cursor) as frame:
            image = frame(5)
            if image is None:
                raise RuntimeError("no frame from selected window")
        # A tiled window's global origin is optional in niri IPC. In this case
        # centre the independent window image in the editor on its own output.
        w, h = image.width / out["scale"], image.height / out["scale"]
        layout = chosen["layout"]
        pos = layout.get("tile_pos_in_workspace_view")
        offset = layout["window_offset_in_tile"]
        x, y = ((pos[0] + offset[0], pos[1] + offset[1]) if pos else
                ((out["width"] - w) / 2, (out["height"] - h) / 2))
        rect = geometry(out["x"] + x, out["y"] + y, w, h)
        entries.append(dict(address=str(chosen["id"]), title=chosen["title"] or "", **{"class": chosen["app_id"] or ""},
                            focused=True, visibleGeometry=rect, fullGeometry=rect, zIndex=0, **save(image)))
    return dict(id=session.generation, defaults={}, monitors=monitors, windows=entries)
