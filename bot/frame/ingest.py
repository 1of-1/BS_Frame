"""Bulk-import photos from folders or files through the same pipeline.

    scripts/ingest [--dry-run] [--from NAME] <folders or files>...

Run it as the frame's normal user (not with sudo), so the new files belong to
the same user as the bot. Safe to run while the bot is running.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .config import Settings
from .images import MAX_FILE_BYTES, SUFFIXES, ImageError, Library, sha256_hex


def iter_files(paths: list[Path]):
    for path in paths:
        if path.is_dir():
            for root, dirs, files in os.walk(path):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for name in sorted(files):
                    if not name.startswith("."):
                        yield Path(root, name)
        elif path.exists():
            yield path
        else:
            yield path  # reported as failed below


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ingest", description="Import photos into the frame.")
    p.add_argument("paths", nargs="+", type=Path, help="folders (searched recursively) or files")
    p.add_argument("--dry-run", action="store_true", help="check and count, but change nothing")
    p.add_argument("--from", dest="sender", default=None, help="name for captions, e.g. 'Grant'")
    p.add_argument("--all-files", action="store_true",
                   help="try every file, not only ones with image extensions")
    p.add_argument("-q", "--quiet", action="store_true", help="only print the summary")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    if hasattr(os, "geteuid") and os.geteuid() == 0 and not args.dry_run:
        print("warning: running as root; the bot may not be able to archive these files later. "
              "Run without sudo.", file=sys.stderr)

    settings = Settings.load()
    lib = Library(settings.www_dir, settings.max_photos, settings.tz, settings.max_edge)
    if not args.dry_run:
        lib.ensure_dirs()
    added = dupes = failed = 0
    seen: set[str] = set()  # catches duplicates within this batch in --dry-run
    for path in iter_files(args.paths):
        if not args.all_files and path.suffix.lower() not in SUFFIXES:
            continue
        label = str(path)
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                raise ImageError("over 20 MB")
            data = path.read_bytes()
            sha = sha256_hex(data)
            if sha in seen:
                status = "duplicate"
            else:
                status = lib.add(data, sender=args.sender, dry_run=args.dry_run).status
            seen.add(sha)
        except (ImageError, OSError) as exc:
            failed += 1
            print(f"FAILED  {label}: {exc}", file=sys.stderr)
            continue
        if status == "added":
            added += 1
        else:
            dupes += 1
        if not args.quiet:
            print(f"{'would add' if args.dry_run and status == 'added' else status:9} {label}")

    prefix = "Dry run: would have added" if args.dry_run else "Added"
    print(f"{prefix} {added}, skipped {dupes} duplicate(s), {failed} failed.")
    return 1 if failed and not added and not dupes else 0


if __name__ == "__main__":
    sys.exit(main())
