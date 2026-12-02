"""Capture a visible scrolling area while the application receives native input."""
import os
import re
import select
import socket
import subprocess
import time

from capture import grab_screen
from recording import stop_address, stop_active
from session import peer


def finish_active():
    return stop_active("scroll")


def finish_requested(listener, timeout):
    if not select.select([listener], [], [], timeout)[0]:
        return False
    with listener.accept()[0] as client:
        client.settimeout(1)
        if peer(client)[1] == os.getuid() and client.recv(4) == b"stop":
            client.sendall(b"ok")
            return True
    return False


def capture_scroll(directory, ui, session, cursor):
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(stop_address("scroll"))
        listener.listen(1)
        with subprocess.Popen(["slurp"], stdout=subprocess.PIPE) as picker:
            try:
                while picker.poll() is None:
                    session.check()
                    if finish_requested(listener, .05):
                        return None
                rect = picker.stdout.read(128).decode().strip()
                if picker.returncode:
                    return None
            finally:
                if picker.poll() is None:
                    picker.kill()
        if not re.fullmatch(r"-?\d+,-?\d+ \d+x\d+", rect):
            raise ValueError("invalid scrolling area")
        # Give the compositor a repaint after the selector surface is gone.
        session.closed.wait(.12)
        session.check()
        first = grab_screen(["-g", rect], cursor)
        if first.width < 64 or first.height < 96 or first.width * first.height > 32 << 20:
            raise ValueError("scrolling area must be at least 64 × 96 pixels and at most 32 megapixels")
        result = directory / "scroll.png"
        with result.open("xb") as file, subprocess.Popen(
                [ui, "--niri-stitch", str(first.width), str(first.height)],
                stdin=subprocess.PIPE, stdout=file) as process:
            try:
                image = first
                deadline = time.monotonic() + 300
                while True:
                    session.check()
                    if image.size != first.size:
                        raise RuntimeError("scrolling output changed size")
                    process.stdin.write(image.tobytes())
                    if time.monotonic() >= deadline:
                        break
                    if finish_requested(listener, .08):
                        break
                    image = grab_screen(["-g", rect], cursor)
                process.stdin.close()
                if process.wait(timeout=30):
                    raise RuntimeError("could not stitch scrolling frames")
                session.check()
                return result
            finally:
                if process.poll() is None:
                    process.kill()
