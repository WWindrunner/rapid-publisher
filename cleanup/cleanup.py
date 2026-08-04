"""Delete verified local scenes while always protecting archive directories."""

from __future__ import annotations

import argparse
import json
import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOG = logging.getLogger("rapid.cleanup")
RECEIPT = ".rapid-upload.json"


def _is_archive(path: Path, root: Path) -> bool:
    return any(part.lower() == "archive" for part in path.relative_to(root).parts)


def _verified(scene: Path) -> bool:
    try:
        data = json.loads((scene / RECEIPT).read_text(encoding="utf-8"))
        return data.get("verified") is True and bool(data.get("files"))
    except (OSError, json.JSONDecodeError):
        return False


def _scene_time(scene: Path) -> datetime:
    """Use acquisition time for retention, falling back to directory mtime."""
    try:
        metadata = json.loads((scene / "metadata.json").read_text(encoding="utf-8"))
        value = str(metadata["acquisition_time"]).replace("Z", "+00:00")
        acquired = datetime.fromisoformat(value)
        return acquired.replace(tzinfo=timezone.utc) if acquired.tzinfo is None else acquired.astimezone(timezone.utc)
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError):
        return datetime.fromtimestamp(scene.stat().st_mtime, timezone.utc)


def find_candidates(root: Path, older_than_days: int | None = None) -> list[Path]:
    root = root.resolve()
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days) if older_than_days is not None else None
    candidates: list[Path] = []
    for receipt in root.rglob(RECEIPT):
        scene = receipt.parent
        if _is_archive(scene, root) or not _verified(scene):
            continue
        if cutoff is not None:
            if _scene_time(scene) >= cutoff:
                continue
        candidates.append(scene)
    return sorted(candidates)


def cleanup(root: Path, *, older_than_days: int | None = None, dry_run: bool = True) -> list[Path]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"Cleanup root does not exist: {root}")
    candidates = find_candidates(root, older_than_days)
    for scene in candidates:
        LOG.info("%s %s", "WOULD DELETE" if dry_run else "DELETE", scene)
    if dry_run:
        return candidates
    for scene in candidates:
        resolved = scene.resolve()
        if root not in resolved.parents or _is_archive(resolved, root):
            raise RuntimeError(f"Refusing unsafe deletion: {resolved}")
        shutil.rmtree(resolved)
    return candidates


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely clean successfully uploaded RAPID scenes")
    parser.add_argument("root", type=Path)
    parser.add_argument("--older-than-days", type=int, help="only remove verified scenes older than N days")
    parser.add_argument("--execute", action="store_true", help="perform deletion (default is dry-run)")
    args = parser.parse_args()
    if args.older_than_days is not None and args.older_than_days < 0:
        parser.error("--older-than-days must be non-negative")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    deleted = cleanup(args.root, older_than_days=args.older_than_days, dry_run=not args.execute)
    LOG.info("%s %d scene(s)", "Matched" if not args.execute else "Deleted", len(deleted))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
