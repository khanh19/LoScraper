"""Move reviewed Discover evidence through private, digest-pinned Drive files."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections.abc import Iterator
from hashlib import file_digest
from pathlib import Path
from shutil import copyfileobj
from stat import S_IFMT, S_IFREG
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import requests

DRIVE_FILES = "https://www.googleapis.com/drive/v3/files/"
MAX_BUNDLE_BYTES = 2 * 1024**3
MAX_MEMBER_BYTES = 8 * 1024**2
MAX_MEMBER_COUNT = 3500
CHUNK_BYTES = 1024**2
DIGEST = re.compile(r"[0-9a-f]{64}")
DRIVE_ID = re.compile(r"[a-zA-Z0-9_-]{10,200}")
THEME_PATH = re.compile(r"themes/(hanoi|hcmc|danang)__[a-z0-9-]+\.json")
PHOTO_PATH = re.compile(r"photos/[0-9a-f]{64}")
MANIFESTS = frozenset(
    {"photo-holds.json", "plans.json", "previous-approved.json", "venue-decisions.json"}
)


def sha256(path: Path) -> str:
    """Read the exact archive bytes without loading the archive into memory."""
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def photo_digests(value: object) -> Iterator[str]:
    """Find exact cached assets named by the selected theme and Plan manifests."""
    if isinstance(value, dict):
        digest = value.get("photo_sha256")
        if isinstance(digest, str) and DIGEST.fullmatch(digest):
            yield digest
        for item in value.values():
            yield from photo_digests(item)
    elif isinstance(value, list):
        for item in value:
            yield from photo_digests(item)


def input_names(root: Path) -> list[str]:
    """Include reviewed manifests and referenced cached photos only."""
    themes = [entry.name for entry in (root / "themes").glob("*.json")]
    manifest_names = sorted(
        [name for name in MANIFESTS if (root / name).is_file()]
        + [f"themes/{name}" for name in themes]
    )
    if any(
        name not in MANIFESTS and not THEME_PATH.fullmatch(name)
        for name in manifest_names
    ):
        raise ValueError("A theme manifest has an unexpected name.")
    if "photo-holds.json" not in manifest_names or not (
        themes or "plans.json" in manifest_names
    ):
        raise ValueError(
            "Supply photo holds and at least one theme or the Plans manifest."
        )
    digests = {
        digest
        for name in manifest_names
        if name not in {"photo-holds.json", "venue-decisions.json"}
        for digest in photo_digests(json.loads((root / name).read_bytes()))
    }
    photo_names = sorted(
        f"photos/{digest}" for digest in digests if (root / "photos" / digest).is_file()
    )
    return [*manifest_names, *photo_names]


def pack_bundle(evidence: Path, output: Path) -> str:
    """Freeze a reproducible bundle and leave unrelated files on the local machine."""
    names = input_names(evidence)
    check_sizes([(evidence / name).stat().st_size for name in names])
    with TemporaryDirectory(dir=output.parent) as work:
        staged = Path(work) / "evidence.zip"
        with ZipFile(staged, "w", compression=ZIP_STORED) as archive:
            for name in names:
                item = evidence / name
                if PHOTO_PATH.fullmatch(name) and sha256(item) != item.name:
                    raise ValueError(
                        "A cached photo does not match its SHA-256 filename."
                    )
                entry = ZipInfo(name)
                entry.external_attr = (S_IFREG | 0o600) << 16
                with item.open("rb") as source, archive.open(entry, "w") as destination:
                    copyfileobj(source, destination, length=CHUNK_BYTES)
        staged.chmod(0o600)
        os.link(staged, output)
    return sha256(output)


def check_sizes(sizes: list[int]) -> None:
    """Keep the bundle within the weekly runner's storage limits."""
    if len(sizes) > MAX_MEMBER_COUNT or any(size > MAX_MEMBER_BYTES for size in sizes):
        raise ValueError("The evidence bundle exceeds its file limits.")
    if sum(sizes) > MAX_BUNDLE_BYTES:
        raise ValueError("The evidence bundle exceeds its total size limit.")


def reviewed_entries(archive: ZipFile) -> list[ZipInfo]:
    """Allow only data files at the paths the review compiler reads."""
    entries = archive.infolist()
    check_sizes([entry.file_size for entry in entries])
    names = {entry.filename for entry in entries}
    if len(names) != len(entries):
        raise ValueError("The evidence bundle has duplicate file names.")
    for entry in entries:
        name = entry.filename
        kind = S_IFMT(entry.external_attr >> 16)
        if kind not in (0, S_IFREG) or not (
            name in MANIFESTS
            or THEME_PATH.fullmatch(name)
            or PHOTO_PATH.fullmatch(name)
        ):
            raise ValueError("The evidence bundle contains an unexpected file.")
    if "photo-holds.json" not in names or not (
        "plans.json" in names or any(THEME_PATH.fullmatch(name) for name in names)
    ):
        raise ValueError("The evidence bundle is missing its review inputs.")
    return entries


def unpack_bundle(bundle: Path, output: Path, *, expected_digest: str) -> None:
    """Verify the pinned archive before exposing a complete evidence directory."""
    if (
        not DIGEST.fullmatch(expected_digest)
        or bundle.stat().st_size > MAX_BUNDLE_BYTES
    ):
        raise ValueError(
            "Provide a valid bundle SHA-256 and a bundle within the size limit."
        )
    if sha256(bundle) != expected_digest:
        raise ValueError("The private bundle does not match the reviewed SHA-256.")
    if output.exists():
        raise ValueError("Use a new output directory for evidence intake.")
    with TemporaryDirectory(dir=output.parent) as work, ZipFile(bundle) as archive:
        staged = Path(work) / "evidence"
        staged.mkdir(mode=0o700)
        (staged / "photos").mkdir()
        for entry in reviewed_entries(archive):
            path = staged / entry.filename
            path.parent.mkdir(exist_ok=True)
            with archive.open(entry) as source, path.open("xb") as destination:
                copyfileobj(source, destination, length=CHUNK_BYTES)
            if PHOTO_PATH.fullmatch(entry.filename) and sha256(path) != path.name:
                raise ValueError("A cached photo does not match its SHA-256 filename.")
        staged.rename(output)


def download_drive(file_id: str, output: Path, *, token: str) -> None:
    """Read one private ZIP from Drive without logging the token or response."""
    if not DRIVE_ID.fullmatch(file_id) or not token:
        raise ValueError("A private Drive file ID and read token are required.")
    with requests.get(
        DRIVE_FILES + file_id,
        params={"alt": "media", "supportsAllDrives": "true"},
        headers={"Authorization": "Bearer " + token},
        allow_redirects=False,
        stream=True,
        timeout=(10, 45),
    ) as response:
        if response.status_code != 200:
            raise ValueError(
                f"Drive did not return the private bundle (HTTP {response.status_code})."
            )
        size = 0
        with output.open("xb") as stream:
            for chunk in response.iter_content(chunk_size=CHUNK_BYTES):
                size += len(chunk)
                if size > MAX_BUNDLE_BYTES:
                    raise ValueError(
                        "The downloaded evidence bundle exceeds its size limit."
                    )
                stream.write(chunk)


def public_receipt(review: Path, *, bundle_digest: str) -> dict[str, object]:
    """Expose aggregate verification evidence without copying the private packet."""
    report = review / "batch" / "review.json"
    summary: dict[str, object] = {
        "expected_bundle_sha256": bundle_digest,
        "status": "review_incomplete",
    }
    if not report.is_file():
        return summary
    fields = json.loads(report.read_bytes())
    candidate = review / "batch" / "candidate.json"
    rows = fields.get("candidate_live_review", [])
    summary.update(
        status=fields["status"],
        candidate_sha256=sha256(candidate) if candidate.is_file() else None,
        verified_themes=sum(
            row["kind"] == "theme" and row["status"] == "live_verified" for row in rows
        ),
        verified_plans=sum(
            row["kind"] == "plan" and row["status"] == "live_verified" for row in rows
        ),
        editions_needing_recheck=sum(row["status"] != "live_verified" for row in rows),
    )
    return summary


def main() -> None:
    """Pack locally, verify a saved ZIP, or fetch a pinned private Drive file."""
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("pack", "unpack", "drive", "receipt"):
        command = modes.add_parser(mode)
        command.add_argument("source", type=Path if mode != "drive" else str)
        command.add_argument("output", type=Path)
        if mode != "pack":
            command.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        if args.mode == "pack":
            print(pack_bundle(args.source, args.output))
        elif args.mode == "unpack":
            unpack_bundle(args.source, args.output, expected_digest=args.sha256)
        elif args.mode == "drive":
            with TemporaryDirectory() as work:
                bundle = Path(work) / "evidence.zip"
                download_drive(
                    args.source,
                    bundle,
                    token=os.environ.get("DISCOVER_DRIVE_TOKEN", ""),
                )
                unpack_bundle(bundle, args.output, expected_digest=args.sha256)
        else:
            receipt = public_receipt(args.source, bundle_digest=args.sha256)
            args.output.write_text(
                json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
            )
    except requests.RequestException:
        parser.error("Could not download the private evidence bundle from Drive.")
    except (BadZipFile, OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
