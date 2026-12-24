"""The MCP registry refuses a listing whose image tag does not exist or whose
image label names another server, and a published version cannot be changed."""

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_registry_listing_names_this_release_and_the_images_label():
    listing = json.loads((ROOT / "server.json").read_text())
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    label = re.search(
        r'^LABEL io\.modelcontextprotocol\.server\.name="([^"]+)"$',
        (ROOT / "Dockerfile").read_text(),
        re.M,
    )

    assert listing["version"] == version
    assert [package["identifier"] for package in listing["packages"]] == [
        f"ghcr.io/averyy/fetchaller-mcp:{version}"
    ]
    assert label and label.group(1) == listing["name"]
