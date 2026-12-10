"""Read and update the Excel (.xlsx) or CSV prompt & render queue safely on Windows."""

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
from time import sleep
import uuid

from filelock import FileLock

COLUMNS = (
    "row_id",
    "status",
    "niche",
    "title",
    "aspect",
    "duration_sec",
    "script_text",
    "word_count",
    "source_notes",
    "visual_direction",
    "run_id",
    "preview_path",
    "draft_path",
    "created_at",
    "last_error",
)


def _use_xlsx(path):
    return Path(path).suffix.casefold() == ".xlsx"


def _sidecar_path(path):
    target = Path(path)
    return target.with_suffix(target.suffix + ".pending.json")


def _lock_path(path):
    target = Path(path)
    return target.with_suffix(target.suffix + ".lock")


def _normalize_row(raw):
    row = {}
    for col in COLUMNS:
        val = raw.get(col, "")
        if val is None:
            val = ""
        row[col] = val
    if row["duration_sec"] != "":
        row["duration_sec"] = int(float(row["duration_sec"]))
    if row["word_count"] != "":
        row["word_count"] = int(float(row["word_count"]))
    return row


def _read_xlsx(path):
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True)
    try:
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    if not rows:
        return []
    header = [str(cell).strip() if cell is not None else "" for cell in rows[0]]
    result = []
    for values in rows[1:]:
        if not any(v is not None and str(v).strip() for v in values):
            continue
        mapped = {col: values[idx] if idx < len(values) else "" for idx, col in enumerate(header) if col}
        result.append(_normalize_row(mapped))
    return result


def _write_xlsx(path, rows):
    import openpyxl

    wb = openpyxl.Workbook()
    try:
        ws = wb.active
        ws.title = "topics_queue"
        ws.append(list(COLUMNS))
        for row in rows:
            ws.append([row.get(col, "") for col in COLUMNS])
        temp = path.with_name(f".{path.stem}.{uuid.uuid4().hex[:6]}.tmp{path.suffix}")
        wb.save(temp)
    finally:
        wb.close()
    for attempt in range(3):
        try:
            temp.replace(path)
            return True
        except PermissionError:
            if attempt == 2:
                temp.unlink(missing_ok=True)
                return False
            sleep(0.3)
    return False


def _read_csv(path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [_normalize_row(row) for row in csv.DictReader(handle) if any(str(v).strip() for v in row.values())]


def _write_csv(path, rows):
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in COLUMNS})
    for attempt in range(3):
        try:
            temp.replace(path)
            return True
        except PermissionError:
            if attempt == 2:
                temp.unlink(missing_ok=True)
                return False
            sleep(0.3)
    return False


def _flush_sidecar(path, rows):
    sidecar = _sidecar_path(path)
    if not sidecar.is_file():
        return rows
    try:
        pending = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return rows
    by_id = {row["row_id"]: row for row in rows if row.get("row_id")}
    for item in pending:
        rid = item.get("row_id")
        if rid and rid in by_id:
            by_id[rid].update(item)
        else:
            normalized = _normalize_row(item)
            rows.append(normalized)
            if normalized["row_id"]:
                by_id[normalized["row_id"]] = normalized
    return rows


def load_rows(path):
    """Load queue rows from .xlsx or .csv, merging any pending Excel-lock sidecar."""
    target = Path(path)
    if not target.is_file():
        rows = []
    elif _use_xlsx(target):
        try:
            rows = _read_xlsx(target)
        except ImportError:
            raise ValueError("openpyxl is required for .xlsx queues. Install openpyxl or use a .csv path.")
    else:
        rows = _read_csv(target)
    return _flush_sidecar(target, rows)


def _save_rows(path, rows):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    wrote = _write_xlsx(target, rows) if _use_xlsx(target) else _write_csv(target, rows)
    sidecar = _sidecar_path(target)
    if wrote:
        sidecar.unlink(missing_ok=True)
        return True
    sidecar.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    return False


def append_row(path, entry):
    """Append a topic/script row to the queue and return the stored row dict."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(_lock_path(target), timeout=15):
        rows = load_rows(target)
        row = _normalize_row({
            "row_id": entry.get("row_id") or uuid.uuid4().hex[:12],
            "status": entry.get("status") or "pending",
            "aspect": entry.get("aspect") or "9:16",
            "created_at": entry.get("created_at") or datetime.now(timezone.utc).isoformat(),
            **entry,
        })
        if not row["word_count"] and row["script_text"]:
            row["word_count"] = len(str(row["script_text"]).split())
        rows.append(row)
        _save_rows(target, rows)
        return row


def update_row(path, row_id, **fields):
    """Update fields on an existing queue row safely even if Excel holds a file lock."""
    target = Path(path)
    with FileLock(_lock_path(target), timeout=15):
        rows = load_rows(target)
        updated = None
        for row in rows:
            if row["row_id"] == row_id:
                row.update({k: v for k, v in fields.items() if k in COLUMNS})
                updated = row
                break
        if updated is None:
            raise KeyError(f"Queue row not found: {row_id}")
        _save_rows(target, rows)
        return updated


def next_pending(path):
    """Return the first pending queue row, or None."""
    return next((row for row in load_rows(path) if str(row.get("status", "")).casefold() == "pending"), None)


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Manage topics_queue.xlsx/.csv.")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("append")
    add.add_argument("--queue-file", type=Path, default=Path("data/topics_queue.xlsx"))
    add.add_argument("--niche", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--aspect", choices=("9:16", "16:9"), default="9:16")
    add.add_argument("--duration", type=int, required=True)
    add.add_argument("--script-file", type=Path, required=True)
    add.add_argument("--source-notes", default="")
    add.add_argument("--visual-direction", default="")
    args = parser.parse_args()
    if args.command == "append":
        row = append_row(args.queue_file, {
            "status": "pending",
            "niche": args.niche,
            "title": args.title,
            "aspect": args.aspect,
            "duration_sec": args.duration,
            "script_text": args.script_file.read_text(encoding="utf-8").strip(),
            "source_notes": args.source_notes,
            "visual_direction": args.visual_direction,
        })
        print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
