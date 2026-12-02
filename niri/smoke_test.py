"""Run an installed NiriCapture against a private headless Cage + Niri desktop."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from PIL import Image


def background(stack, command, env):
    process = subprocess.Popen(command, env=env, start_new_session=True)

    def stop():
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()

    stack.callback(stop)
    return process


def smoke(launcher):
    with tempfile.TemporaryDirectory(prefix="niricapture-test-") as tmp, ExitStack() as stack:
        root = Path(tmp)
        runtime = root / "runtime"
        runtime.mkdir(mode=0o700)
        env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime), XDG_CONFIG_HOME=str(root / "config"),
                   XDG_STATE_HOME=str(root / "state"), XDG_CACHE_HOME=str(root / "cache"),
                   XDG_DATA_HOME=str(root / "data"), PIPEWIRE_RUNTIME_DIR=str(runtime),
                   WLR_BACKENDS="headless", QT_QPA_PLATFORM="wayland")
        for key in ("NIRI_SOCKET", "DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "PIPEWIRE_REMOTE"):
            env.pop(key, None)
        config = root / "config.kdl"
        config.write_text('hotkey-overlay { skip-at-startup; }\n'
                          'layout { background-color "#2468ac"; }\n'
                          'debug { dbus-interfaces-in-non-session-instances; }\n')
        background(stack, ["pipewire"], env)
        cage = background(stack, ["cage", "--", "niri", "-c", str(config)], env)
        deadline = time.monotonic() + 15
        while not (sockets := list(runtime.glob("niri.wayland-*.sock"))):
            if cage.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("private Niri compositor failed to start")
            time.sleep(.1)
        ipc, = sockets
        env.update(NIRI_SOCKET=str(ipc), WAYLAND_DISPLAY=ipc.name.split(".")[1])
        common = [str(launcher), "--quick", "--mode", "fullscreen", "--thumbnail", "0",
                  "--screenshot-notification", "0", "--clipboard", "0"]
        subprocess.run([*common, "--save-dir", tmp], env=env, check=True, timeout=15)
        png, = root.glob("*.png")
        with Image.open(png) as im:
            size = im.size
            assert im.convert("RGB").getextrema() == ((36, 36), (104, 104), (172, 172)), "unexpected desktop"
        subprocess.run([*common, "--record", "--record-save-dir", tmp, "--record-max-seconds", "2"],
                       env=env, check=True, timeout=25)
        video, = root.glob("*.mp4")
        probe = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                         "stream=codec_name,width,height,duration", "-of", "json", str(video)], env=env)
        stream, = json.loads(probe)["streams"]
        assert stream["codec_name"] == "h264" and (stream["width"], stream["height"]) == size, stream
        assert 1.8 <= float(stream["duration"]) <= 2.5, stream


if __name__ == "__main__":
    if len(sys.argv) == 2:
        # Keep the nested compositor's D-Bus names off the desktop bus.
        subprocess.run(["dbus-run-session", "--", sys.executable, __file__, "--private-bus", sys.argv[1]], check=True)
    elif len(sys.argv) == 3 and sys.argv[1] == "--private-bus":
        smoke(Path(sys.argv[2]).resolve(strict=True))
    else:
        sys.exit("usage: python3 niri/smoke_test.py /path/to/bin/niricapture")
