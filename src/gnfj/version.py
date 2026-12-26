"""The version of gnfj running here: $GNFJ_VERSION (an image's, set when it's built), else the
release the checkout is at ("<release>-<n>-g<commit>" n commits after it, "-dirty" with
local changes), else its commit; "dev" when none of those can be had."""

import os
import subprocess
from pathlib import Path

RELEASE = "release-v"  # a release's tag: release-v<version>


def running() -> str:
    if v := os.environ.get("GNFJ_VERSION", "").strip():
        return v
    for args in (["describe", "--tags", "--match", f"{RELEASE}*", "--dirty"],
                 ["rev-parse", "--short", "HEAD"]):
        try:
            out = subprocess.run(["git", *args], cwd=Path(__file__).parent, capture_output=True,
                                 text=True, timeout=5, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if out:
            return out.removeprefix(RELEASE)
    return "dev"
