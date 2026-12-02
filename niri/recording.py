"""Record a compositor target and pass the result to the shared Qt helper."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import select
import shutil
import sys
import threading
import json
import socket
import subprocess
import tempfile
import time

from PIL import Image
from gi.repository import GLib

from capture import grab_screen, outputs, screencast
from session import peer


def stop_address(operation="record"):
    info = os.stat(os.environ["NIRI_SOCKET"])
    return f"\0niricapture-{operation}-{os.getuid()}-{info.st_dev}-{info.st_ino}"


def stop_active(operation="record"):
    with socket.socket(socket.AF_UNIX) as control:
        control.settimeout(3)
        try:
            control.connect(stop_address(operation))
        except ConnectionRefusedError:
            return False
        if peer(control)[1] != os.getuid():
            raise RuntimeError("unexpected recording owner")
        control.sendall(b"stop")
        return control.recv(2) == b"ok"


@contextmanager
def frames(request):
    settings = request["defaults"]
    cursor = settings["includeCursor"]
    if request["mode"] == "window":
        with screencast(request["windowAddress"], True, cursor) as frame:
            yield frame
        return
    rect = request["targetGeometry"]
    x, y, w, h = [int(rect[k]) for k in ("x", "y", "width", "height")]
    for name, out in outputs().items():
        ox, oy = out["x"], out["y"]
        if x >= ox and y >= oy and x+w <= ox+out["width"] and y+h <= oy+out["height"]:
            with ExitStack() as stack:
                try:
                    frame = stack.enter_context(screencast(name, False, cursor))
                    initial = frame(3)
                    if initial is None:
                        raise RuntimeError("no initial frame from the Niri output stream")
                except (GLib.Error, RuntimeError) as exc:
                    print(f"niricapture: {exc}; using output screencopy", file=sys.stderr)
                    break

                def crop(timeout):
                    nonlocal initial
                    if initial is None:
                        image = frame(timeout)
                    else:
                        image, initial = initial, None
                    if image is None:
                        return None
                    sx, sy = image.width / out["width"], image.height / out["height"]
                    return image.crop((round((x-ox)*sx), round((y-oy)*sy),
                                       round((x+w-ox)*sx), round((y+h-oy)*sy)))
                yield crop
            return
    # A rectangle spanning multiple outputs has no single PipeWire node.
    yield lambda timeout: grab_screen(["-g", f"{x},{y} {w}x{h}"], cursor)


def encoder_args(settings):
    fmt, codec = settings["recordFormat"], settings["recordCodec"]
    if fmt in ("gif", "webp", "apng"):
        return {"gif": ["-c:v", "gif"], "apng": ["-c:v", "apng", "-plays", "0", "-f", "apng"],
                "webp": ["-c:v", "libwebp_anim", "-loop", "0"]}[fmt]
    if codec == "auto":
        codec = "vp9" if fmt == "webm" else "ffv1" if fmt == "mkv" and settings["windowBackground"] == "transparent" else "h264"
    name = {"vp9": "libvpx-vp9", "av1": "libaom-av1", "ffv1": "ffv1", "h264": "libx264", "h265": "libx265"}[codec]
    args = ["-c:v", name]
    if codec in ("h264", "h265"):
        args += ["-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p", "-preset", settings["recordPreset"]]
    elif codec == "vp9":
        args += ["-pix_fmt", "yuva420p" if settings["windowBackground"] == "transparent" else "yuv420p", "-deadline", "realtime", "-cpu-used", "6"]
    return args


def stop_process(process):
    if process.poll() is None:
        process.kill()
    process.wait()


def record(command, ui, env, helper_args, session, ready, stop):
    req, output = command["request"], Path(command["output"])
    d = req["defaults"]
    fps = d["recordFps"]
    output.parent.mkdir(parents=True, exist_ok=True)
    directory = output.parent.stat()
    if directory.st_uid != os.getuid() or directory.st_mode & 0o022:
        raise RuntimeError("recording directory must be owned by this user and writable only by its owner")
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket(socket.AF_UNIX))
        listener.bind(stop_address())  # Binding atomically reserves this compositor.
        listener.listen()
        listener.setblocking(False)
        source = stack.enter_context(frames(req))
        first = source(5)
        if first is None:
            raise RuntimeError("no recording frame received")
        # Let FFmpeg finalize a private intermediate before publishing any result.
        staging = Path(tempfile.mkdtemp(dir=output.parent, prefix=".niricapture-"))
        def cleanup(exc_type, exc, tb):
            if exc and any(p.is_file() and p.stat().st_size for p in staging.rglob("*")):
                print(f"niricapture: recovery files in {staging}", file=sys.stderr)
            else:
                shutil.rmtree(staging)
        stack.push(cleanup)
        video = staging / output.name
        audio = None
        if d["recordAudio"] != "off":
            audio_dir = staging / "audio"
            audio_dir.mkdir(mode=0o700)
            args = [d[k] for k in ("recordAudio", "recordAudioOutput", "recordAudioInput")]
            if args[1] == "auto":
                args[1] = "window:" + req["windowAddress"] if req["mode"] == "window" else "default"
            args += [str(audio_dir)] + [str(d[k]) for k in ("recordAudioMix", "recordAudioSystemGain", "recordAudioMicGain",
                                                           "recordAudioEchoCancellation", "recordAudioEchoBackend")]
            audio = subprocess.Popen([ui, "--sound-capture", *args], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            stack.callback(stop_process, audio)
            mic_ready = threading.Event()
            def read_events():
                for line in audio.stdout:
                    event = json.loads(line)
                    if event.get("audioReady"):
                        mic_ready.set()
                    if "error" in event:
                        print("niricapture:", event["error"], file=sys.stderr)
            events = threading.Thread(target=read_events, daemon=True)
            events.start()
            if d["recordAudio"] in ("microphone", "mix"):
                mic_ready.wait(2)
            if audio.poll() is not None:
                raise RuntimeError("audio capture exited during startup")
        ffmpeg = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-f", "rawvideo", "-pixel_format", "rgba",
                                   "-video_size", f"{first.width}x{first.height}", "-framerate", str(fps),
                                   "-use_wallclock_as_timestamps", "1", "-i", "pipe:0", "-r", str(fps),
                                   *encoder_args(d), "-threads", "4", str(video)], stdin=subprocess.PIPE)
        stack.callback(stop_process, ffmpeg)
        start = time.monotonic()
        limit = d["recordMaxSeconds"]
        next_frame = start
        image = first
        while not stop.is_set() and not session.closed.is_set():
            if image.size != first.size:
                image = image.resize(first.size)
            pixels = image
            if req["mode"] == "window" and d["windowBackground"] != "transparent":
                bg = Image.new("RGBA", image.size, command["background"])
                bg.alpha_composite(image)
                pixels = bg
            if stop.is_set() or session.closed.is_set():
                break
            ffmpeg.stdin.write(pixels.tobytes())
            ffmpeg.stdin.flush()
            ready.set()
            if limit and time.monotonic() - start >= limit:
                break
            next_frame = max(next_frame + 1/fps, time.monotonic())
            if select.select([listener], [], [], max(0, next_frame - time.monotonic()))[0]:
                with listener.accept()[0] as client:
                    client.settimeout(1)
                    if peer(client)[1] == os.getuid() and client.recv(4) == b"stop":
                        client.sendall(b"ok")
                        break
            updated = source(0)
            if updated is not None:
                image = updated
        if audio:
            audio.stdin.close()
        ffmpeg.stdin.close()
        if ffmpeg.wait(timeout=60) or not video.is_file():
            raise RuntimeError("FFmpeg could not finalize the recording")
        if audio:
            if audio.wait(timeout=8):
                raise RuntimeError("audio capture failed")
            subprocess.run([ui, "--sound-finalize", str(audio_dir), str(video), str(int(start*1e6)), d["recordFormat"]],
                           env=env, check=True, timeout=120)
        actual = output
        for index in range(10000):
            try:
                os.link(video, actual)
                break
            except FileExistsError:
                actual = output.with_name(f"{output.stem}-{index+1}{output.suffix}")
        else:
            raise RuntimeError("could not reserve an unused recording filename")
        if not session.closed.is_set():
            subprocess.Popen([ui, *helper_args, "--recording-result", str(actual)],
                             env=env, start_new_session=True)
