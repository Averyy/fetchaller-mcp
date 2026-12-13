"""The image's browser must be the Chrome major version wafer's plain client presents. Only the major is
compared: the patch differs (wafer 0.8.1 reports 159.0.8154.58, the image pins 159.0.8154.59).

The image preflights its solver, so every session claims the installed
browser's version: a browser behind wafer's presents an outdated Chrome. 3.9.0
moved to wafer 0.8.0 (Chrome 159) and kept the image on Chrome 158; eBay
searches then failed on a Linux deploy while macOS, on 159, read them.
"""

import re
from pathlib import Path

import wafer

DOCKERFILE = Path(__file__).resolve().parent.parent / "Dockerfile"


def test_image_chrome_major_matches_wafers_presented_chrome():
    pinned = re.search(r"^ARG CHROME_VERSION=(\d+)\.", DOCKERFILE.read_text(), re.M)
    assert pinned, "Dockerfile has no CHROME_VERSION pin"

    with wafer.SyncSession() as session:
        presented = wafer.chrome_full_version(session.emulation)

    assert presented, "wafer's default identity is not Chrome"
    assert pinned.group(1) == presented.split(".")[0], (
        f"image pins Chrome {pinned.group(1)}, wafer presents {presented}: move "
        "CHROME_VERSION and CHROME_SHA256 in the Dockerfile"
    )
