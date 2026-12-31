#!/usr/bin/env python3
"""The first state of every operator file in a cycle, as one small table per cycle (run by score/run.py
at the start of every pass, and by hand).

A cycle's files leave the disk about a day after it was first seen, and reading one from cold storage
afterwards needs a restore. This keeps one row per file while they are here: who and when, from the
file name and its four header lines, then the first record as published: its epoch, position, velocity
and the 21 covariance values. Every number is the file's own text, copied and never re-formatted; only
the times are rewritten, as ISO 8601.

  <spool>/first_states/first_<sha12>.csv.gz   one row per recorded file, in the cycle record's order
  <spool>/first_states/first_<sha12>.json     what it was made from, the files that could not be read,
                                               the table's sha256; written last, so it marks the table done
  <spool>/first_states/run.json               the last pass: written, errors, not final, counts

Only the first HEAD_BYTES of each stored gzip are read and inflated (16 s for the 11,169 files of one
cycle on the server, 31 Dec 2026), so the `sha256` column is the digest the poller recorded for the
whole file, a leaf of the cycle's Merkle root, and is not recomputed here.

A file whose head does not fit the published format is named in the record with the parser's message,
and the other rows are still written. A recorded file that is not on the disk, or a record that
changed while the files were read, fails the whole cycle, which is tried again on the next pass. A cycle whose record is neither `complete` nor `gaps` is still
being pulled and waits. A table is made again when the names or digests on its cycle's record have
changed since.
Input is the spool only; nothing here talks to a live feed.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import logging
import os
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ephem  # noqa: E402

SCHEMA = 1
HEAD_BYTES = 8192        # of the stored gzip; the eight lines wanted are under 1 kB of text
HEAD_TEXT = 4096         # of inflated text, at most
HEAD_LINES = ephem.HEADER_LINES + ephem.LINES_PER_RECORD
FINAL = ("complete", "gaps")
COLUMNS = ("cycle", "file", "norad_id", "object_name", "sha256", "created_utc", "start_utc", "stop_utc", "step_s",
           "source", "cov_frame", "epoch_utc", "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s",
           *(f"c{i}" for i in range(1, ephem.COV_ELEMENTS + 1)))
NOTE = ("One row per recorded file. epoch_utc is the first record's epoch; x_km to vz_km_s are its position and "
        "velocity as the file gives them, which score/ephem.py reads as km and km/s in EME2000; c1 to c21 are its "
        "21 covariance values in file order, in the frame named in cov_frame. Numbers are the file's own text. "
        "sha256 is the recorded digest of the whole file and is not recomputed when the table is made.")

log = logging.getLogger("ephemera.score.first_states")


def head_lines(gz_head: bytes, filename: str) -> list[str]:
    """The header and first record of a file, from the first bytes of its gzip. zlib is used directly:
    the gzip module raises on a stream that stops early, and a head always does."""
    try:
        inflater = zlib.decompressobj(wbits=31)
        text = inflater.decompress(gz_head, HEAD_TEXT).decode("ascii")
    except (zlib.error, UnicodeDecodeError) as e:
        raise ValueError(f"{filename}: head cannot be read as gzipped text ({e})") from e
    lines = text.splitlines()
    whole = len(lines) if inflater.eof or text.endswith("\n") else len(lines) - 1
    if whole < HEAD_LINES:
        raise ValueError(f"{filename}: {whole} whole lines in the head, not the {HEAD_LINES} of a header and one record")
    return lines[:HEAD_LINES]


def stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def first_row(cycle12: str, f: dict, lines: list[str]) -> list[str]:
    """One table row from a file's first eight lines. ephem checks the shape; the numbers written are the
    tokens themselves."""
    name = f["name"]
    norad, object_name = ephem.parse_name(name)
    head = ephem.header(lines, name)
    record = ephem.parse_record(lines, 0, Path(name))
    token = lines[ephem.HEADER_LINES].split()[0]
    whole, _, fraction = token.partition(".")
    # ephem.parse_epoch rounds, and carries a 366th day or a 60th minute over. A time it had to change to
    # read is not one to copy, so the parsed time has to write back as the token itself.
    if f"{whole}.{fraction.rstrip('0').ljust(3, '0')}" != f"{record.epoch:%Y%j%H%M%S}.{record.epoch.microsecond // 1000:03d}":
        raise ValueError(f"{name}: first epoch {token} is not a time of the form YYYYDDDHHMMSS.sss")
    epoch = f"{record.epoch:%Y-%m-%dT%H:%M:%S}.{record.epoch.microsecond // 1000:03d}Z"
    state = lines[ephem.HEADER_LINES].split()[1:]
    cov = [x for ln in lines[ephem.HEADER_LINES + 1:HEAD_LINES] for x in ln.split()]
    return [cycle12, name, str(norad), object_name, f["sha256"], stamp(head["created"]), stamp(head["start"]),
            stamp(head["stop"]), str(head["step_s"]), head["source"], head["cov_frame"], epoch, *state, *cov]


def recorded(rec: dict) -> list[dict]:
    return [f for f in rec["files"] if f.get("sha256")]


def fingerprint(files: list[dict]) -> str:
    """Which files a table was made from: their names and recorded digests, in order."""
    return hashlib.sha256("".join(f"{f['name']} {f['sha256']}\n" for f in files).encode("ascii")).hexdigest()


def write_atomic(path: Path, data: bytes) -> None:
    """Through a name the shipper's second copy does not match, so a half-written table is never sent."""
    tmp = path.with_name(".tmp_" + path.name)
    tmp.write_bytes(data)
    os.replace(tmp, path)


def current(out_dir: Path, cycle12: str, rec: dict) -> bool:
    path = out_dir / f"first_{cycle12}.json"
    if not path.exists() or not (out_dir / f"first_{cycle12}.csv.gz").exists():
        return False
    done = json.loads(path.read_text(encoding="utf-8"))
    return done.get("schema") == SCHEMA and done.get("files_fingerprint") == fingerprint(recorded(rec))


def extract(cycle_dir: Path, rec: dict, out_dir: Path) -> dict:
    cycle12 = cycle_dir.name.removeprefix("cycle_")
    files = recorded(rec)
    rows, unreadable, missing = [], [], []
    for f in files:
        try:
            with open(cycle_dir / "files" / (f["name"] + ".gz"), "rb") as fh:
                head = fh.read(HEAD_BYTES)
        except FileNotFoundError:
            missing.append(f["name"])
            continue
        try:
            rows.append(first_row(cycle12, f, head_lines(head, f["name"])))
        except ValueError as e:
            log.error("%s: %s", cycle_dir.name, e)
            unreadable.append({"name": f["name"], "error": str(e)})
    if missing:
        raise RuntimeError(f"{len(missing)} of {len(files)} recorded files are not on the disk, the first {missing[0]}")
    # The watcher pulls a gapped cycle again and puts new files over the old; rows read meanwhile could carry
    # the digest of the file that was there before.
    again = json.loads((cycle_dir / "cycle.json").read_text())
    if again.get("status") not in FINAL or fingerprint(recorded(again)) != fingerprint(files):
        raise RuntimeError("the cycle record changed while its files were being read")
    buf = io.StringIO(newline="")
    out = csv.writer(buf, lineterminator="\n")
    out.writerow(COLUMNS)
    out.writerows(rows)
    table = buf.getvalue().encode("ascii")
    # An older record goes first: until the new one is written, nothing vouches for the table replacing its own.
    (out_dir / f"first_{cycle12}.json").unlink(missing_ok=True)
    # mtime=0: the same rows give the same bytes, so making a table again does not send a new second copy.
    write_atomic(out_dir / f"first_{cycle12}.csv.gz", gzip.compress(table, compresslevel=6, mtime=0))
    record = {"schema": SCHEMA, "cycle": cycle_dir.name, "manifest_sha256": rec.get("manifest_sha256"),
              "merkle_root": rec.get("merkle_root"), "first_seen_utc": rec.get("first_seen_utc"), "status": rec["status"],
              "files": len(files), "files_fingerprint": fingerprint(files), "rows": len(rows), "unreadable": unreadable,
              "table_sha256": hashlib.sha256(table).hexdigest(), "table_bytes": len(table),
              "made_utc": stamp(datetime.now(timezone.utc)), "columns": list(COLUMNS), "note": NOTE}
    write_atomic(out_dir / f"first_{cycle12}.json", json.dumps(record, indent=1).encode("utf-8"))
    return record


def one_pass(spool: Path, out_dir: Path | None = None) -> dict:
    """Make the table of every final cycle whose files are on the disk and that has none, or an older one."""
    out_dir = out_dir or spool / "first_states"
    out_dir.mkdir(parents=True, exist_ok=True)
    result = {"as_of": stamp(datetime.now(timezone.utc)), "written": [], "errors": [], "not_final": [],
              "kept": 0, "no_files": 0}
    for cdir in sorted(spool.glob("cycle_*")):
        rec_path = cdir / "cycle.json"
        if not rec_path.exists():
            continue
        cycle12 = cdir.name.removeprefix("cycle_")
        files = cdir / "files"
        if not files.is_dir() or not any(files.iterdir()):
            # Shipped and freed. With a table it is done; without one its first states now need a restore.
            table = (out_dir / f"first_{cycle12}.json").exists() and (out_dir / f"first_{cycle12}.csv.gz").exists()
            result["kept" if table else "no_files"] += 1
            continue
        try:
            rec = json.loads(rec_path.read_text())
            if rec.get("status") not in FINAL:
                result["not_final"].append(cdir.name)
            elif current(out_dir, cycle12, rec):
                result["kept"] += 1
            else:
                done = extract(cdir, rec, out_dir)
                log.info("%s: first states of %d files, %d unreadable, %.1f MB of text", cdir.name, done["rows"],
                         len(done["unreadable"]), done["table_bytes"] / 1e6)
                result["written"].append(cdir.name)
        except Exception as e:  # noqa: BLE001 - recorded loudly in run.json and the log, the next cycle continues
            log.exception("first states of %s failed", cdir.name)
            result["errors"].append({"cycle": cdir.name, "error": f"{type(e).__name__}: {e}"})
    write_atomic(out_dir / "run.json", json.dumps(result, indent=1).encode("utf-8"))
    log.info("first-state pass: %d written, %d errors, %d not final, %d kept, %d with no files and no table",
             len(result["written"]), len(result["errors"]), len(result["not_final"]), result["kept"], result["no_files"])
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spool", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None, help="where the tables go (default <spool>/first_states)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return 1 if one_pass(args.spool, args.out)["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
