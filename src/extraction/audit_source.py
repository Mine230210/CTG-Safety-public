from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from src.common import clean_text, load_config


SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_files (
  source_file TEXT PRIMARY KEY,
  file_name TEXT NOT NULL,
  file_size INTEGER NOT NULL,
  modified_ns INTEGER NOT NULL,
  content_sha256 TEXT,
  nct_id TEXT,
  status TEXT NOT NULL,
  path_group_valid INTEGER NOT NULL,
  filename_nct_match INTEGER,
  error_type TEXT,
  error_message TEXT,
  audited_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_audit_nct ON audit_files(nct_id);
"""


class HashingReader:
    def __init__(self, path: Path):
        self.handle = path.open("rb")
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self.handle.read(size)
        self.digest.update(data)
        return data

    def close(self) -> None:
        self.handle.close()


def xml_nct_id(root: ET.Element) -> str | None:
    node = root.find("./id_info/nct_id")
    return clean_text(node.text) if node is not None else None


def inspect_xml(root: Path, path: Path) -> tuple:
    relative = path.relative_to(root).as_posix()
    stat = path.stat()
    basename = path.stem
    expected_group = f"{basename[:7]}xxxx" if re.fullmatch(r"NCT\d{8}", basename) else None
    path_group_valid = int(expected_group is not None and path.parent.name == expected_group)
    reader = HashingReader(path)
    try:
        tree = ET.parse(reader)
        nct_id = xml_nct_id(tree.getroot())
        digest = reader.digest.hexdigest()
        filename_nct_match = int(nct_id == basename) if nct_id else 0
        return (
            relative, path.name, stat.st_size, stat.st_mtime_ns, digest, nct_id,
            "parsed", path_group_valid, filename_nct_match, None, None,
        )
    except Exception as exc:
        digest = reader.digest.hexdigest()
        return (
            relative, path.name, stat.st_size, stat.st_mtime_ns, digest, None,
            "error", path_group_valid, None, type(exc).__name__, clean_text(str(exc))[:1000],
        )
    finally:
        reader.close()


def resolve_project_path(config: dict, key: str) -> Path:
    path = Path(config[key])
    return path if path.is_absolute() else Path(config["_project_root"]) / path


def discover(root: Path) -> tuple[list[Path], list[dict], list[dict]]:
    xml_paths: list[Path] = []
    other_files: list[dict] = []
    archives: list[dict] = []
    archive_suffixes = {".zip", ".gz", ".tgz", ".tar", ".7z"}
    with os.scandir(root) as entries:
        top = sorted(entries, key=lambda item: item.name)
    for entry in top:
        path = Path(entry.path)
        if entry.is_dir(follow_symlinks=False):
            with os.scandir(path) as children:
                for child in children:
                    child_path = Path(child.path)
                    if not child.is_file(follow_symlinks=False):
                        other_files.append({"path": child_path.relative_to(root).as_posix(), "type": "non_file"})
                    elif child_path.suffix.casefold() == ".xml":
                        xml_paths.append(child_path)
                    else:
                        item = {
                            "path": child_path.relative_to(root).as_posix(),
                            "bytes": child.stat(follow_symlinks=False).st_size,
                            "type": "other_file",
                        }
                        other_files.append(item)
                        if child_path.suffix.casefold() in archive_suffixes:
                            archives.append(item)
        elif entry.is_file(follow_symlinks=False):
            item = {
                "path": path.relative_to(root).as_posix(),
                "bytes": entry.stat(follow_symlinks=False).st_size,
                "type": "top_file",
            }
            other_files.append(item)
            if path.suffix.casefold() in archive_suffixes:
                archives.append(item)
        else:
            other_files.append({"path": path.relative_to(root).as_posix(), "type": "special"})
    xml_paths.sort(key=lambda item: item.as_posix())
    return xml_paths, other_files, archives


def main() -> None:
    parser = argparse.ArgumentParser(description="Streamed, resumable audit of a CTG XML snapshot.")
    parser.add_argument("--config", default="config/build_config.json")
    parser.add_argument("--workers", type=int)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    config = load_config(args.config)
    root = Path(config["source_root"])
    audit_db = resolve_project_path(config, "source_audit_database")
    summary_path = resolve_project_path(config, "source_audit_summary")
    audit_db.parent.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(audit_db, timeout=120)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)

    paths, other_files, archives = discover(root)
    expected = int(config.get("expected_xml_files", 0)) or None
    processed = {row[0] for row in conn.execute("SELECT source_file FROM audit_files")}
    pending = [path for path in paths if path.relative_to(root).as_posix() not in processed]
    if args.limit is not None:
        pending = pending[: args.limit]
    workers = args.workers or int(config.get("audit_workers", 8))
    started = time.time()
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for offset in range(0, len(pending), 5_000):
            futures = {
                pool.submit(inspect_xml, root, path): path
                for path in pending[offset : offset + 5_000]
            }
            for future in as_completed(futures):
                conn.execute(
                    """INSERT OR REPLACE INTO audit_files
                    (source_file,file_name,file_size,modified_ns,content_sha256,nct_id,status,
                     path_group_valid,filename_nct_match,error_type,error_message)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    future.result(),
                )
                completed += 1
                if completed % 250 == 0:
                    conn.commit()
                if completed % 10_000 == 0:
                    elapsed = time.time() - started
                    print(
                        f"audited={completed:,}/{len(pending):,} "
                        f"rate={completed / elapsed:.1f}/s",
                        flush=True,
                    )
    conn.commit()

    inventory = hashlib.sha256()
    for relative, size, content_hash in conn.execute(
        "SELECT source_file,file_size,content_sha256 FROM audit_files ORDER BY source_file"
    ):
        inventory.update(relative.encode("utf-8"))
        inventory.update(b"\0")
        inventory.update(str(size).encode("ascii"))
        inventory.update(b"\0")
        inventory.update((content_hash or "").encode("ascii"))
        inventory.update(b"\n")
    contents_path = Path(config["source_contents_file"])
    contents_text = contents_path.read_text(encoding="utf-8", errors="replace")
    db_rows = conn.execute("SELECT COUNT(*) FROM audit_files").fetchone()[0]
    summary = {
        "source_root": str(root),
        "source_root_created_at": time.strftime(
            "%Y-%m-%dT%H:%M:%S%z", time.localtime(root.stat().st_ctime)
        ),
        "source_root_modified_at": time.strftime(
            "%Y-%m-%dT%H:%M:%S%z", time.localtime(root.stat().st_mtime)
        ),
        "contents_file": str(contents_path),
        "contents_text": contents_text.strip(),
        "contents_sha256": hashlib.sha256(contents_path.read_bytes()).hexdigest(),
        "expected_xml_files": expected,
        "discovered_xml_files": len(paths),
        "audited_xml_files": db_rows,
        "audit_complete": db_rows == len(paths),
        "expected_count_match": expected is None or len(paths) == expected,
        "parsed_xml_files": conn.execute(
            "SELECT COUNT(*) FROM audit_files WHERE status='parsed'"
        ).fetchone()[0],
        "parse_errors": conn.execute(
            "SELECT COUNT(*) FROM audit_files WHERE status='error'"
        ).fetchone()[0],
        "path_group_mismatches": conn.execute(
            "SELECT COUNT(*) FROM audit_files WHERE path_group_valid=0"
        ).fetchone()[0],
        "filename_nct_mismatches": conn.execute(
            "SELECT COUNT(*) FROM audit_files WHERE COALESCE(filename_nct_match,0)=0"
        ).fetchone()[0],
        "duplicate_nct_ids": conn.execute(
            """SELECT COUNT(*) FROM (
            SELECT nct_id FROM audit_files WHERE nct_id IS NOT NULL
            GROUP BY nct_id HAVING COUNT(*)>1)"""
        ).fetchone()[0],
        "duplicate_content_groups": conn.execute(
            """SELECT COUNT(*) FROM (
            SELECT content_sha256 FROM audit_files WHERE content_sha256 IS NOT NULL
            GROUP BY content_sha256 HAVING COUNT(*)>1)"""
        ).fetchone()[0],
        "xml_bytes": conn.execute("SELECT COALESCE(SUM(file_size),0) FROM audit_files").fetchone()[0],
        "xml_modified_min_ns": conn.execute("SELECT MIN(modified_ns) FROM audit_files").fetchone()[0],
        "xml_modified_max_ns": conn.execute("SELECT MAX(modified_ns) FROM audit_files").fetchone()[0],
        "other_files": other_files,
        "archives_inside_snapshot": archives,
        "archive_present_inside_snapshot": bool(archives),
        "inventory_hash_method": "sha256(relative_path NUL size NUL per_file_sha256 LF), sorted by relative_path",
        "inventory_sha256": inventory.hexdigest(),
        "audit_database": str(audit_db),
        "audit_workers": workers,
        "new_files_audited": completed,
        "elapsed_seconds": round(time.time() - started, 2),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    conn.close()
    if not summary["audit_complete"] or not summary["expected_count_match"] or summary["parse_errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
