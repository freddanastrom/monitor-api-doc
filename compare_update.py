#!/usr/bin/env python3
"""
compare_update.py — Monitor API documentation change detector and converter.

Compares freshly downloaded HTML (in a temp dir) with existing TXT files using
lynx-rendered text as ground truth — immune to wget --convert-links differences.

Usage:
    python3 compare_update.py --old <site_dir> --new <temp_site_dir> --out <changes.json> [--dry-run]
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


# Directories to skip when scanning for HTML files
IGNORE_DIRS = {"fonts", "images", "styles", "txt"}
# HTML files to skip (navigation/index pages, not API definitions)
IGNORE_FILENAMES = {"toc.html"}


def md5_str(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def lynx_to_txt(html_path: Path) -> str:
    result = subprocess.run(
        ["lynx", "-dump", "-nolist", str(html_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0 and not result.stdout.strip():
        print(f"  WARNING: lynx failed on {html_path}: {result.stderr.strip()}", file=sys.stderr)
    return result.stdout


def scan_html_files(base: Path, subdir: str) -> dict[str, Path]:
    """Return {relative_path: absolute_path} for HTML files under base/subdir."""
    scan_root = base / subdir
    if not scan_root.exists():
        return {}
    result = {}
    for path in scan_root.rglob("*.html"):
        parts = path.relative_to(scan_root).parts
        if any(p in IGNORE_DIRS for p in parts):
            continue
        if path.name in IGNORE_FILENAMES:
            continue
        rel = str(path.relative_to(scan_root))
        result[rel] = path
    return result


def scan_txt_files(base: Path, subdir: str) -> dict[str, Path]:
    """Return {relative_path: absolute_path} for TXT files under base/subdir."""
    scan_root = base / subdir
    if not scan_root.exists():
        return {}
    result = {}
    for path in scan_root.rglob("*.txt"):
        if path.name == "toc.txt":
            continue
        rel = str(path.relative_to(scan_root))
        result[rel] = path
    return result


def html_rel_to_txt_rel(html_rel: str) -> str:
    """'Monitor.API.Foo.Bar.html' → 'Monitor.API.Foo.Bar.txt'"""
    return html_rel.replace(".html", ".txt")


def compare_api(old_base: Path, new_base: Path) -> tuple[list, list, list]:
    """
    Compare API schema files.
    Ground truth: lynx(new_html) vs content of old api/txt/<name>.txt
    Returns (changed_html_rels, added_html_rels, deleted_txt_names).
    """
    new_html = scan_html_files(new_base, "api")
    old_txt = scan_txt_files(old_base, "api/txt")

    changed, added, deleted = [], [], []
    total = len(new_html)

    for i, (rel, new_path) in enumerate(sorted(new_html.items()), 1):
        txt_name = html_rel_to_txt_rel(rel)
        old_txt_path = old_base / "api" / "txt" / txt_name

        print(f"\r  Comparing {i}/{total}...", end="", flush=True)

        if not old_txt_path.exists():
            added.append(rel)
        else:
            new_content = lynx_to_txt(new_path)
            old_content = old_txt_path.read_text(encoding="utf-8", errors="replace")
            if md5_str(new_content) != md5_str(old_content):
                changed.append(rel)

    print()  # newline after progress

    # Deleted: txt files with no corresponding new HTML
    for txt_rel, _ in old_txt.items():
        html_rel = txt_rel.replace(".txt", ".html")
        if html_rel not in new_html:
            deleted.append(txt_rel)

    return sorted(changed), sorted(added), sorted(deleted)


def compare_articles(old_base: Path, new_base: Path) -> tuple[list, list, list]:
    """
    Compare article files.
    Ground truth: lynx(new_html) vs content of old articles/txt/<rel>.txt
    Returns (changed_html_rels, added_html_rels, deleted_txt_rels).
    """
    new_html = scan_html_files(new_base, "articles")
    old_txt = scan_txt_files(old_base, "articles/txt")

    changed, added, deleted = [], [], []
    total = len(new_html)

    for i, (rel, new_path) in enumerate(sorted(new_html.items()), 1):
        txt_rel = html_rel_to_txt_rel(rel)
        old_txt_path = old_base / "articles" / "txt" / txt_rel

        print(f"\r  Comparing {i}/{total}...", end="", flush=True)

        if not old_txt_path.exists():
            added.append(rel)
        else:
            new_content = lynx_to_txt(new_path)
            old_content = old_txt_path.read_text(encoding="utf-8", errors="replace")
            if md5_str(new_content) != md5_str(old_content):
                changed.append(rel)

    print()

    # Deleted: txt files with no corresponding new HTML
    for txt_rel, _ in old_txt.items():
        html_rel = txt_rel.replace(".txt", ".html")
        if html_rel not in new_html:
            deleted.append(txt_rel)

    return sorted(changed), sorted(added), sorted(deleted)


def update_api_file(html_rel: str, new_base: Path, old_base: Path, dry_run: bool, label: str = "Updated") -> str:
    """Copy new HTML, write lynx txt. Returns txt filename."""
    src_html = new_base / "api" / html_rel
    dst_html = old_base / "api" / html_rel
    txt_name = html_rel_to_txt_rel(html_rel)
    dst_txt = old_base / "api" / "txt" / txt_name

    if dry_run:
        print(f"  [dry-run] Would {label.lower()}: api/txt/{txt_name}")
        return txt_name

    dst_html.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_html, dst_html)
    dst_txt.parent.mkdir(parents=True, exist_ok=True)
    txt_content = lynx_to_txt(src_html)
    dst_txt.write_text(txt_content, encoding="utf-8")
    print(f"  {label}: api/txt/{txt_name}")
    return txt_name


def update_article_file(html_rel: str, new_base: Path, old_base: Path, dry_run: bool, label: str = "Updated") -> str:
    """Copy new article HTML, write lynx txt to articles/txt/. Returns txt rel path."""
    src_html = new_base / "articles" / html_rel
    dst_html = old_base / "articles" / html_rel
    txt_rel = html_rel_to_txt_rel(html_rel)
    dst_txt = old_base / "articles" / "txt" / txt_rel

    if dry_run:
        print(f"  [dry-run] Would {label.lower()}: articles/txt/{txt_rel}")
        return txt_rel

    dst_html.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_html, dst_html)
    dst_txt.parent.mkdir(parents=True, exist_ok=True)
    txt_content = lynx_to_txt(src_html)
    dst_txt.write_text(txt_content, encoding="utf-8")
    print(f"  {label}: articles/txt/{txt_rel}")
    return txt_rel


def migrate_articles_txt(old_base: Path, dry_run: bool) -> int:
    """
    One-time migration: move .txt files from articles/ subdirs to articles/txt/.
    Safe to call repeatedly — skips files already under articles/txt/.
    """
    articles_dir = old_base / "articles"
    txt_dir = articles_dir / "txt"
    moved = 0

    for txt_path in articles_dir.rglob("*.txt"):
        if txt_path.is_relative_to(txt_dir):
            continue
        if txt_path.name == "toc.txt":
            continue
        rel = txt_path.relative_to(articles_dir)
        dst = txt_dir / rel
        if dry_run:
            print(f"  [dry-run] Would migrate: articles/{rel} → articles/txt/{rel}")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(txt_path), str(dst))
            print(f"  Migrated: articles/{rel} → articles/txt/{rel}")
        moved += 1

    return moved


def load_existing_changes(changes_path: Path) -> dict:
    if changes_path.exists():
        with open(changes_path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def main():
    parser = argparse.ArgumentParser(description="Compare and update Monitor API documentation.")
    parser.add_argument("--old", required=True, help="Path to existing api.monitor.se directory")
    parser.add_argument("--new", required=True, help="Path to freshly downloaded api.monitor.se directory")
    parser.add_argument("--out", required=True, help="Path to write changes.json")
    parser.add_argument("--dry-run", action="store_true", help="Report changes without modifying files")
    args = parser.parse_args()

    old_base = Path(args.old).resolve()
    new_base = Path(args.new).resolve()
    changes_path = Path(args.out).resolve()

    if not old_base.exists():
        print(f"ERROR: --old does not exist: {old_base}", file=sys.stderr)
        sys.exit(1)
    if not new_base.exists():
        print(f"ERROR: --new does not exist: {new_base}", file=sys.stderr)
        sys.exit(1)

    # One-time migration
    print("=== Checking articles/txt/ migration ===")
    migrated = migrate_articles_txt(old_base, args.dry_run)
    if migrated:
        print(f"  Migrated {migrated} article txt file(s) to articles/txt/")
    else:
        print("  No migration needed")

    # API schemas
    print("\n=== Comparing API schemas (lynx text vs existing txt) ===")
    api_changed_html, api_added_html, api_deleted_txt = compare_api(old_base, new_base)

    api_changed_txt, api_added_txt = [], []

    for rel in api_changed_html:
        txt_name = update_api_file(rel, new_base, old_base, args.dry_run, label="Updated")
        api_changed_txt.append(txt_name)

    for rel in api_added_html:
        txt_name = update_api_file(rel, new_base, old_base, args.dry_run, label="Added")
        api_added_txt.append(txt_name)

    for txt_name in api_deleted_txt:
        if args.dry_run:
            print(f"  [dry-run] Would flag deleted: api/txt/{txt_name}")
        else:
            print(f"  Flagged deleted (manual review): api/txt/{txt_name}")

    # Articles
    print("\n=== Comparing articles (lynx text vs existing txt) ===")
    art_changed_html, art_added_html, art_deleted_txt = compare_articles(old_base, new_base)

    art_changed_txt, art_added_txt = [], []

    for rel in art_changed_html:
        txt_rel = update_article_file(rel, new_base, old_base, args.dry_run, label="Updated")
        art_changed_txt.append(txt_rel)

    for rel in art_added_html:
        txt_rel = update_article_file(rel, new_base, old_base, args.dry_run, label="Added")
        art_added_txt.append(txt_rel)

    for txt_rel in art_deleted_txt:
        if args.dry_run:
            print(f"  [dry-run] Would flag deleted: articles/txt/{txt_rel}")
        else:
            print(f"  Flagged deleted: articles/txt/{txt_rel}")

    # Summary
    has_api_changes = bool(api_changed_txt or api_added_txt or api_deleted_txt)
    has_article_changes = bool(art_changed_txt or art_added_txt or art_deleted_txt)

    print("\n=== Summary ===")
    print(f"  API schemas:  {len(api_changed_txt)} changed, {len(api_added_txt)} added, {len(api_deleted_txt)} deleted")
    print(f"  Articles:     {len(art_changed_txt)} changed, {len(art_added_txt)} added, {len(art_deleted_txt)} deleted")

    # Write changes.json
    # Accumulate with any previously unsynced changes so re-running update.sh before
    # Claude has synced doesn't lose the pending list.
    existing = load_existing_changes(changes_path)

    def merge(existing_list: list, new_list: list) -> list:
        """Append new items to existing list, preserving order and deduplicating."""
        seen = set(existing_list)
        return existing_list + [x for x in new_list if x not in seen]

    if has_api_changes or not existing.get("openapi_synced", True):
        # Merge new api changes into any existing unsynced lists
        merged_api_changed = merge(existing.get("api", {}).get("changed", []), api_changed_txt)
        merged_api_added   = merge(existing.get("api", {}).get("added",   []), api_added_txt)
        merged_api_deleted = merge(existing.get("api", {}).get("deleted", []), api_deleted_txt)
        openapi_synced = False
    else:
        merged_api_changed, merged_api_added, merged_api_deleted = [], [], []
        openapi_synced = True

    has_pending_articles = bool(art_changed_txt or art_added_txt)
    if has_pending_articles or not existing.get("skill_synced", True):
        merged_art_changed = merge(existing.get("articles", {}).get("changed", []), art_changed_txt)
        merged_art_added   = merge(existing.get("articles", {}).get("added",   []), art_added_txt)
        merged_art_deleted = merge(existing.get("articles", {}).get("deleted", []), art_deleted_txt)
        skill_synced = False if has_pending_articles else existing.get("skill_synced", True)
    else:
        merged_art_changed, merged_art_added, merged_art_deleted = [], [], []
        skill_synced = True

    changes = {
        "updated_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "openapi_synced": openapi_synced,
        "skill_synced": skill_synced,
        "api": {
            "changed": merged_api_changed,
            "added":   merged_api_added,
            "deleted": merged_api_deleted,
        },
        "articles": {
            "changed": merged_art_changed,
            "added":   merged_art_added,
            "deleted": merged_art_deleted,
        },
    }

    if args.dry_run:
        print("\n[dry-run] changes.json would contain:")
        print(json.dumps(changes, indent=2, ensure_ascii=False))
    else:
        with open(changes_path, "w", encoding="utf-8") as f:
            json.dump(changes, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"\nWrote: {changes_path}")

    if not has_api_changes and not has_article_changes:
        print("\nNo changes detected. Everything is up to date.")
    else:
        if has_api_changes and not openapi_synced:
            print("\nNEXT STEP: Open Claude Code session → update openapi.yaml")
            print("           See UPDATE-WORKFLOW.md → Step 3a")
        if (art_changed_txt or art_added_txt) and not skill_synced:
            print("\nNEXT STEP: Open Claude Code session → update /monitor-api skill")
            print("           See UPDATE-WORKFLOW.md → Step 3b")


if __name__ == "__main__":
    main()
