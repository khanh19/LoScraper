"""Require an explicit image license before a candidate may display an image."""

import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from trending.model import Candidate, canonical, parse_time

PERMISSION_MANIFEST = "image_permissions.json"


def permissions(now: datetime) -> list[dict[str, object]]:
    """Load explicit grants and withdrawals without inferring policy from omissions."""
    manifest = Path(__file__).with_name(PERMISSION_MANIFEST)
    decoded: object = json.loads(manifest.read_text())
    if not isinstance(decoded, list):
        raise TypeError("invalid_image_permission")

    records: list[dict[str, object]] = []
    seen: set[str] = set()
    for row in decoded:
        if not isinstance(row, dict):
            raise TypeError("invalid_image_permission")
        record: dict[str, object] = row
        permission_id = record.get("id")
        if not isinstance(permission_id, str) or not permission_id.strip():
            raise ValueError("invalid_image_permission_id")
        if permission_id in seen:
            raise ValueError("duplicate_image_permission_id")
        if not isinstance(record.get("revoked", False), bool):
            raise TypeError("invalid_image_permission_revocation")
        seen.add(permission_id)
        _validate_record(record, now)
        records.append(record)
    return records


def _validate_record(record: Mapping[str, object], now: datetime) -> None:
    scope = record["scope"]
    if scope not in ("asset", "publisher") or not all(
        (record["id"], record["creator"], record.get("license_name"))
    ):
        raise ValueError("invalid_image_permission")

    for field in ("license_url", "evidence_url"):
        value = record[field]
        if not isinstance(value, str):
            raise TypeError("invalid_image_permission_url")
        canonical(value)
    reviewed_at = parse_time(record["reviewed_at"])
    if not reviewed_at or reviewed_at > now:
        raise ValueError("invalid_permission_review_date")
    if scope == "asset":
        image_url = record["image_url"]
        if not isinstance(image_url, str):
            raise TypeError("invalid_image_permission_url")
        canonical(image_url)
    elif not record.get("asset_host"):
        raise ValueError("missing_asset_host")


def authorize(
    candidate: Candidate,
    now: datetime,
    records: Iterable[Mapping[str, object]] | None = None,
) -> None:
    """Grant reuse only after the source and image match reviewed evidence."""
    candidate.image_permission = None
    candidate.image_permitted = False
    image_url = candidate.image_url
    if not image_url or not candidate.image_association_verified:
        return

    policies = permissions(now) if records is None else records
    for record in policies:
        if record.get("revoked") or record.get("source_slug") != candidate.source_slug:
            continue
        reviewed_at = parse_time(record.get("reviewed_at"))
        if not reviewed_at or reviewed_at > now:
            continue

        if "expires_at" in record:
            expires_at = parse_time(record["expires_at"])
            if expires_at is None or expires_at <= now:
                continue

        scope = record.get("scope")
        matches_asset = scope == "asset" and record.get("image_url") == image_url
        matches_host = (
            scope == "publisher"
            and record.get("asset_host") == urlsplit(image_url).hostname
        )
        if matches_asset or matches_host:
            candidate.image_permission = dict(record)
            candidate.image_permitted = True
            return
