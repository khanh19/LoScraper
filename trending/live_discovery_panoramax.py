"""Bind licensed Panoramax display photos to their public item records."""

from __future__ import annotations

import json
import re
from urllib.parse import SplitResult, urlsplit

PANORAMAX_SOURCE_HOST = "api.panoramax.xyz"
PANORAMAX_IMAGE_HOSTS = frozenset(
    {"images.panoramax.basi.re", "panoramax.mapcomplete.org"}
)
PANORAMAX_LICENSE = "https://creativecommons.org/licenses/by-sa/4.0/"
ITEM_METADATA_LIMIT = 256_000
UUID_TAIL = r"[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
UUID = rf"[0-9a-f]{{8}}-{UUID_TAIL}"
ITEM_PATH = re.compile(rf"/api/collections/({UUID})/items/({UUID})")
IMAGE_PATH = re.compile(
    rf"/deriv(?:atives|ates)/((?:[0-9a-f]{{2}}/){{4}})({UUID_TAIL})/(sd|thumb)\.jpg"
)


def matches_panoramax_item(source: SplitResult, image: SplitResult) -> bool:
    """Match the item UUID split across the provider's image path segments."""
    if (
        source.scheme != "https"
        or source.netloc != PANORAMAX_SOURCE_HOST
        or source.query
        or source.fragment
    ):
        return False
    if (
        image.scheme != "https"
        or image.hostname not in PANORAMAX_IMAGE_HOSTS
        or image.netloc != image.hostname
        or image.query
        or image.fragment
    ):
        return False
    item = ITEM_PATH.fullmatch(source.path)
    display = IMAGE_PATH.fullmatch(image.path)
    if item is None or display is None:
        return False
    return item[2] == f"{display[1].replace('/', '')}-{display[2]}"


def panoramax_grant_matches(payload: bytes, *, source_url: str, image_url: str) -> bool:
    """Verify the live item still grants reuse for this exact ready public asset."""
    if len(payload) > ITEM_METADATA_LIMIT:
        return False
    try:
        item = json.loads(payload)
    except ValueError:
        return False
    source = urlsplit(source_url)
    image = urlsplit(image_url)
    identity = ITEM_PATH.fullmatch(source.path)
    if (
        not isinstance(item, dict)
        or identity is None
        or not matches_panoramax_item(source, image)
    ):
        return False
    if item.get("id") != identity[2] or item.get("collection") != identity[1]:
        return False
    properties = item.get("properties")
    if not isinstance(properties, dict) or properties.get("license") != "CC-BY-SA-4.0":
        return False
    if (
        properties.get("geovisio:visibility") != "anyone"
        or properties.get("geovisio:status") != "ready"
    ):
        return False
    creator = properties.get("geovisio:producer")
    if not isinstance(creator, str) or not creator.strip():
        return False
    assets = item.get("assets")
    asset_name = image.path.rsplit("/", 1)[-1].removesuffix(".jpg")
    asset = assets.get(asset_name) if isinstance(assets, dict) else None
    return (
        isinstance(asset, dict)
        and asset.get("type") == "image/jpeg"
        and asset.get("href") == image_url
    )
