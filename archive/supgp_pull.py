#!/usr/bin/env python3
"""Ephemera SupGP puller: keep each update of CelesTrak's supplemental GP element sets for Starlink,
the public element sets CelesTrak fits to the operator's own ephemerides. It is a separate feed, like
the catalogue (archive/gp_pull.py): its own directory, record and hash.

  <spool>/supgp/<UTC stamp>_<sha12>/starlink.csv.gz   the file as published, gzipped; the recorded hash is
                                                       of the RAW bytes
  <spool>/supgp/<UTC stamp>_<sha12>/record.json        sha256, bytes, rows, epoch range, columns, the
                                                       directory entry it was downloaded for, fetched_utc
  <spool>/supgp/state.json                             when CelesTrak was last asked, what its directory
                                                       said, which update was last downloaded
  <spool>/supgp/STOPPED.json                           the answer that stopped the puller; while this file
                                                       exists a pass asks CelesTrak nothing
  <spool>/supgp.staging/                               where a snapshot is written before it is moved in whole

Rate policy: CelesTrak's usage policy (celestrak.org/usage-policy.php, updated 16 Nov 2026, read 31 Dec
2026, probe P12) asks for CSV and not JSON, compressed transfer, a file downloaded once per update, SupGP
no more often than every 2 hours, its directory query no more than once an hour, and a machine that
stops on any answer other than HTTP 200 and reports it to a person. So a pass asks the directory, a
few hundred bytes, and downloads the file only when its FILE_MTIME is not the one last downloaded. A
pass that comes less than --min-interval after the last request, the download included, asks nothing,
and against CelesTrak itself that interval cannot be set below two hours. Redirects are not followed.

Any answer other than 200 ends the pass at once. For a 500 to 599 the policy asks for 15 minutes of
quiet, which the next pass two hours later gives. For anything else (301, 403, 404 and the rest) the
answer is written to STOPPED.json and every later pass refuses to ask until a person has read it and
removed the file. The status is read before the body, so a refusal whose body breaks off still stops.
A body that is not a CSV with NORAD_CAT_ID and EPOCH columns and at least one row is refused loudly,
nothing is stored, and that update is not downloaded a second time. An update that was good and could
not be kept, because of the disk, is asked for again at the next pass, as is one whose download failed.
If CelesTrak has replaced it by then, it was never kept. Both kinds of gap are added to `lost` in
state.json for good, and the ledger publishes the count. Updates that came and went between two passes
were never seen and cannot be counted.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import logging
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import poll  # noqa: E402

BASE_DEFAULT = "https://celestrak.org/NORAD/elements/supplemental"
FILE = "starlink"        # the one data set kept; state.json and the ledger have room for one
MIN_INTERVAL_S = 7200.0
SCHEMA = 1

log = logging.getLogger("ephemera.supgp_pull")


class Stop(RuntimeError):
    """An answer CelesTrak asks a machine to stop on until a person has looked."""

    def __init__(self, status: int, url: str, body: str):
        super().__init__(f"HTTP {status} from {url}")
        self.status, self.url, self.body = status, url, body


def ask(session: requests.Session, url: str) -> bytes:
    """One request, not redirected; the body of a 200. A 5xx is an error for this pass, anything else is
    a Stop. The status is read before the body, because the status is the answer: what a refusal goes on
    to say is kept for the person who reads it, when it arrives."""
    with session.get(url, timeout=300, allow_redirects=False, stream=True) as r:
        if r.status_code == 200:
            return r.content
        if 500 <= r.status_code <= 599:
            raise RuntimeError(f"HTTP {r.status_code} from {url}: nothing more is asked in this pass")
        try:
            body = r.text[:500]
        except requests.RequestException as e:
            body = f"(the body could not be read: {e})"
        raise Stop(r.status_code, url, body)


def describe(raw: bytes) -> dict:
    """Validate the body as a non-empty SupGP table and summarise it; raises on anything else."""
    try:
        rows = [r for r in csv.reader(io.StringIO(raw.decode("utf-8"), newline="")) if r]   # a blank line is no row
    except (UnicodeDecodeError, csv.Error) as e:
        raise RuntimeError(f"CelesTrak body is not CSV text ({e}); head={raw[:60]!r}") from e
    columns = rows[0] if rows else []
    if "NORAD_CAT_ID" not in columns or "EPOCH" not in columns:
        raise RuntimeError(f"CelesTrak body has no NORAD_CAT_ID/EPOCH columns - not a SupGP table; head={raw[:60]!r}")
    body = rows[1:]
    if not body:
        raise RuntimeError("CelesTrak returned the column names and no rows - refusing to record an empty table")
    uneven = [i for i, r in enumerate(body, start=2) if len(r) != len(columns)]
    if uneven:
        raise RuntimeError(f"{len(uneven)} rows do not have {len(columns)} fields, the first on line {uneven[0]}")
    epochs = [r[columns.index("EPOCH")] for r in body]
    return {"rows": len(body), "epoch_min": min(epochs), "epoch_max": max(epochs), "columns": columns}


def latest_sha(root: Path) -> str | None:
    snaps = sorted(root.glob("*/record.json"))
    return json.loads(snaps[-1].read_text())["sha256"] if snaps else None


def newest_mtime(root: Path) -> str | None:
    """The directory time of the update in the newest snapshot."""
    snaps = sorted(root.glob("*/record.json"))
    return json.loads(snaps[-1].read_text())["directory"]["FILE_MTIME"] if snaps else None


def load_state(root: Path) -> dict:
    path = root / "state.json"
    return json.loads(path.read_text()) if path.exists() else {"schema": SCHEMA}


def seconds_since(stamp: str) -> float:
    asked = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - asked).total_seconds()


def snapshot(spool: Path, session: requests.Session, args) -> bool:
    root = spool / "supgp"
    root.mkdir(parents=True, exist_ok=True)
    stopped = root / "STOPPED.json"
    if stopped.exists():
        was = json.loads(stopped.read_text())
        log.error("stopped since %s by HTTP %s from %s - asking nothing until a person has read %s and removed it",
                  was["utc"], was["status"], was["url"], stopped)
        return False
    state = load_state(root)
    if state.get("asked_utc") and seconds_since(state["asked_utc"]) < args.min_interval:
        log.info("CelesTrak was asked at %s, less than %.0f minutes ago - not asked again in this pass",
                 state["asked_utc"], args.min_interval / 60)
        return True
    # Written before the request, so a pass that dies half way still counts against the interval.
    state.update(asked_utc=poll.utc_now(), last_error=None)
    poll.write_json_atomic(root / "state.json", state)
    try:
        return download(root, session, args, state)
    except Stop as s:
        poll.write_json_atomic(stopped, {"utc": poll.utc_now(), "status": s.status, "url": s.url, "body": s.body})
        state["last_error"] = f"{poll.utc_now()}: {s}"
        log.error("%s - STOPPED: no further request until a person has read %s and removed it; body %r",
                  s, stopped, s.body[:200])
        return False
    except Exception as e:
        state["last_error"] = f"{poll.utc_now()}: {type(e).__name__}: {e}"[:500]
        raise
    finally:
        poll.write_json_atomic(root / "state.json", state)


def lose(state: dict, file_mtime: str, why: str) -> None:
    """An update the directory showed and this archive will never hold: counted for good."""
    state.setdefault("lost", []).append({"utc": poll.utc_now(), "file_mtime": file_mtime, "why": why})
    state["pending_mtime"] = None
    log.error("the update of %s is lost: %s", file_mtime, why)


def keep(root: Path, name: str, raw: bytes, record: dict) -> Path:
    """Write a snapshot beside supgp/ and move it in whole. The shipper's second copy sends every file
    under supgp/<snapshot>/ as soon as it sees it, to a bucket that keeps every version."""
    final = root / f"{record['fetched_utc'].replace('-', '').replace(':', '')}_{record['sha256'][:12]}"
    staging = root.with_name(root.name + ".staging")
    if staging.exists():
        shutil.rmtree(staging)          # what a pass that died left; only one pass runs at a time
    (staging / final.name).mkdir(parents=True)
    with gzip.open(staging / final.name / f"{name}.gz", "wb", compresslevel=6) as gz:
        gz.write(raw)
    poll.write_json_atomic(staging / final.name / "record.json", record)
    os.replace(staging / final.name, final)
    return final


def download(root: Path, session: requests.Session, args, state: dict) -> bool:
    name = f"{FILE}.csv"
    try:
        listing = json.loads(ask(session, f"{args.base}/jsonDir.php"))
    except ValueError as e:
        raise RuntimeError(f"CelesTrak's directory is not JSON ({e})") from e
    entry = next((x for x in listing if isinstance(x, dict) and x.get("FILE_NAME") == name), None) \
        if isinstance(listing, list) else None
    if not entry or "FILE_MTIME" not in entry:
        raise RuntimeError(f"CelesTrak's directory does not list {name} with a FILE_MTIME")
    state["directory"] = entry
    pending = state.get("pending_mtime")        # an update an earlier pass saw and did not manage to keep
    if pending and pending == newest_mtime(root):
        # Kept by a pass that died before it could say so: neither lost nor to be asked for again.
        state.update(downloaded_mtime=pending, pending_mtime=None)
        pending = None
    if pending and pending != entry["FILE_MTIME"]:
        lose(state, pending, "replaced on CelesTrak before it was kept here")
    if entry["FILE_MTIME"] == state.get("downloaded_mtime"):
        log.info("%s unchanged since the last download (%s) - not downloaded twice", name, entry["FILE_MTIME"])
        return True
    state["pending_mtime"] = entry["FILE_MTIME"]
    url = f"{args.base}/sup-gp.php?FILE={FILE}&FORMAT=csv"
    # The two hours count from this request too: the directory can take minutes to answer.
    state["asked_utc"] = poll.utc_now()
    poll.write_json_atomic(root / "state.json", state)
    raw = ask(session, url)
    # Recorded before the body is judged: a refused body is still this update, downloaded once.
    before = state.get("downloaded_mtime")
    state.update(downloaded_mtime=entry["FILE_MTIME"], downloaded_utc=poll.utc_now())
    try:
        info = describe(raw)
    except RuntimeError as e:
        lose(state, entry["FILE_MTIME"], str(e)[:300])      # not asked for again, so it is a gap in what is kept
        raise
    try:
        digest = poll.sha256_bytes(raw)
        if digest == latest_sha(root):
            log.info("%s has a new FILE_MTIME and the same bytes (sha %s...) - not stored twice", name, digest[:12])
            state["pending_mtime"] = None
            return True
        if len(raw) != entry.get("FILE_SIZE"):
            log.warning("%s is %d bytes and the directory said %s: it may have been replaced between the two requests",
                        name, len(raw), entry.get("FILE_SIZE"))
        record = {
            "schema": SCHEMA, "source": args.base, "file": FILE, "url": url, "fetched_utc": poll.utc_now(),
            "sha256": digest, "bytes": len(raw), **info, "directory": entry,
            "note": "CelesTrak supplemental GP element sets, fitted by CelesTrak to operator data; hash is of the "
                    "body after transfer decoding; fetched under CelesTrak's usage policy as read on 31 Dec 2026, "
                    "whose pages state no licence"}
        d = keep(root, name, raw, record)
    except Exception:
        # A good body that this disk did not keep: asked for again, because the directory will not call it new.
        state["downloaded_mtime"] = before
        raise
    state["pending_mtime"] = None
    log.info("snapshot %s: %d rows, %.1f MB, epochs %s..%s, directory time %s", d.name, info["rows"],
             len(raw) / 1e6, info["epoch_min"][:16], info["epoch_max"][:16], entry["FILE_MTIME"])
    return True


def pause(seconds: float) -> None:
    time.sleep(seconds)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spool", type=Path, required=True)
    ap.add_argument("--base", default=BASE_DEFAULT)
    ap.add_argument("--contact", default=os.environ.get("EPHEMERA_CONTACT"), help="required; goes in the User-Agent")
    ap.add_argument("--min-interval", type=float, default=MIN_INTERVAL_S,
                    help="seconds; a pass sooner than this after the last request asks nothing")
    ap.add_argument("--interval", type=float, default=MIN_INTERVAL_S + 300)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--ticks", type=int, default=0)
    ap.add_argument("--log-file", type=Path, default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    import run_cycle
    run_cycle.configure_logging(args.log_file, args.verbose, args.spool)
    if not args.contact or "@" not in args.contact:
        log.error("refusing to run without a contact address (--contact or EPHEMERA_CONTACT)")
        return poll.EXIT_REFUSED
    real = (urlsplit(args.base).hostname or "").rstrip(".").removeprefix("www.") == "celestrak.org"
    if not args.min_interval >= 0 or (real and args.min_interval < MIN_INTERVAL_S):      # "not >= 0" refuses nan too
        log.error("refusing --min-interval %s%s: CelesTrak's policy asks for %.0f seconds",
                  args.min_interval, " against CelesTrak itself" if real else "", MIN_INTERVAL_S)
        return poll.EXIT_REFUSED
    session = requests.Session()
    session.headers["User-Agent"] = poll.user_agent(args.contact)
    n = 0
    while True:
        n += 1
        try:
            ok = snapshot(args.spool, session, args)
        except Exception as e:  # noqa: BLE001 - logged loudly, kept in state.json, asked again next pass
            log.error("supgp pass %d failed: %s", n, e)
            ok = False
        log.info("supgp pass %d: %s", n, "clean" if ok else "RECORDED ERRORS")
        if args.once or (args.ticks and n >= args.ticks):
            return 0 if ok else 1
        try:
            pause(args.interval)
        except KeyboardInterrupt:
            return poll.EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
