"""djcore.move_in gives a downloaded file the destination folder's permissions (2026-12-01: upgrade_lowq2 ran
elevated, shutil.move kept its temp folder's admin-only ACL, and 18 songs became unreadable to every non-elevated
process: ffmpeg 'No such file', NaN test renders). Here: a file with inheritance switched off (private ACL, like
an elevated temp) is moved in; the result must carry inherited (I) entries, and the source must be gone."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
from djcore import move_in  # noqa: E402


def acl(p: Path) -> str:
    return subprocess.run(["icacls", str(p)], capture_output=True, text=True).stdout


with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
    src = Path(a) / "song.opus"
    src.write_bytes(b"OggS" + os.urandom(1000))
    data = src.read_bytes()
    user = os.environ.get("USERNAME", "")
    # private ACL: no inherited entries, only the owner
    subprocess.run(["icacls", str(src), "/inheritance:r", "/grant:r", f"{user}:F"], capture_output=True, check=True)
    assert "(I)" not in acl(src), "setup: the source should have no inherited entries"
    dest = move_in(src, Path(b) / "song.opus")
    assert not src.exists(), "source left behind"
    assert dest.read_bytes() == data, "content changed"
    assert "(I)" in acl(dest), f"destination kept the private ACL:\n{acl(dest)}"
print("ok - move_in")
