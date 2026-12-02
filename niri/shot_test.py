"""Exercise the installed-style blocking CLI boundary with a private launcher."""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

PNG = b"\x89PNG\r\n\x1a\n" + b"fixture"
def main():
    if "--shot-channel" in sys.argv:
        assert sys.argv[sys.argv.index("--mode") + 1] == "window"
        assert sys.argv[sys.argv.index("--in-place-edit-toolbar") + 1] == "1"
        status = int(os.environ["SHOT_STATUS"])
        data = PNG if status == 0 else b""
        os.write(0, struct.pack(">BQ", status, len(data)) + data)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp, "niricapture-shot")
            shutil.copy(sys.argv[1], cli)
            launcher = Path(tmp, "niricapture")
            launcher.write_text(f"#!{sys.executable}\n" + Path(__file__).read_text())
            launcher.chmod(0o700)
            for status in (0, 1, 2):
                result = subprocess.run([cli, "window", "--editor", "--timeout", "3"],
                                        env=dict(os.environ, SHOT_STATUS=str(status)), capture_output=True)
                assert result.returncode == status, result.stderr
                assert result.stdout == (PNG if status == 0 else b"")


if __name__ == "__main__":
    main()
