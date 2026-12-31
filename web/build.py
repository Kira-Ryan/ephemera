#!/usr/bin/env python3
"""Build the public site from the spool's records (D08: all computation at build time, the output
is static files; D18: the ledger is one record per poller per cycle, gaps and disagreement
published, never suppressed).

  python web/build.py --spool Z:/ephemera/spool

Writes the six pages of D20 (the front page, finding/, scored/, archive/, check/, and the globe with
its pack), 404.html, ledger.json, the brand assets and every root.txt with its OpenTimestamps proof
(D22) into web/dist, and removes any HTML or proof under web/dist that this build did not write, so a
retired page cannot ship with a frozen build stamp.
Every figure carries the build's as-of time and the method note; a gapped cycle renders as a loud
row, not a missing one, and a cycle whose independent copy failed renders amber even though its own
pull succeeded. The committed dist/ is the publication of record, so every figure that was ever
public is in git history. The pages themselves are rendered by web/pages.py from the ledger this
module assembles.
"""
from __future__ import annotations

import argparse
import html
import bisect
import hashlib
import json
import math
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "score"))
import brand  # noqa: E402
import first_states  # noqa: E402
import pages  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
SCHEMA = 2
COVERAGE_WINDOW_H = 24
HEARTBEAT_FRESH_S = 600          # D18: a minute is covered while a heartbeat is under ten minutes old
CADENCE_HOLD_H = 9.0             # a manifest held longer than this counts as a cadence hold
LOST_KM = pages.LOST_KM
# Copies the witness recorded as never made, found in the Wayback index afterwards and hashed against
# the archive's records (probe P10). A dated statement of its own: the witness records stay as written.
LATE_COPIES = REPO / "archive" / "late_copies.json"
# The tag OpenTimestamps writes ahead of a Bitcoin attestation (BitcoinBlockHeaderAttestation.TAG).
BLOCK_TAG = bytes.fromhex("0588960d73d71901")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_utc(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- reading the spool


def _varuint(buf: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = buf[i]
        i += 1
        value |= (byte & 0x7f) << shift
        shift += 7
        if not byte & 0x80:
            return value, i


def proof_blocks(proof: bytes) -> list[int]:
    """Every Bitcoin block an OpenTimestamps proof is attested in, lowest first. Found by the eight
    byte tag, each followed by a length and the height, because the build has no OpenTimestamps
    client and a chance match of eight bytes is not a real risk. A proof can hold more than one block
    when its calendars landed in different ones."""
    heights, i = set(), 0
    while (i := proof.find(BLOCK_TAG, i)) >= 0:
        i += len(BLOCK_TAG)
        try:
            _, j = _varuint(proof, i)
            heights.add(_varuint(proof, j)[0])
        except IndexError:
            break
    return sorted(heights)


def proof_state(rec_dir: Path, root: str | None, recorded_block: int | None, site_dir: str) -> tuple[int | None, str | None]:
    """(the block to print, the proof's path under the site, or None when it cannot be published).

    `ots verify` sorts a proof's attestations by height and reports the first that verifies, so the
    lowest block in the proof is what a reader will see. The witness recorded whichever one `ots
    info` printed first, which was a later block on 44 of 210 cycles on 5 Nov 2026, so the file being
    published decides the number. The record only speaks for a cycle with no proof to publish."""
    proof, root_txt = rec_dir / "root.txt.ots", rec_dir / "root.txt"
    if not root or not proof.exists() or not root_txt.exists():
        return recorded_block, None
    root_bytes, proof_bytes = root_txt.read_bytes(), proof.read_bytes()
    if root_bytes != root.encode("ascii") + b"\n":
        print(f"build: {rec_dir.name}: root.txt is not the recorded root (D12); its proof is not published", file=sys.stderr)
        return recorded_block, None
    # A proof carries the SHA-256 of the file it stamps. Without it here, the page's own command fails.
    if hashlib.sha256(root_bytes).digest() not in proof_bytes:
        print(f"build: {rec_dir.name}: root.txt.ots does not commit to root.txt; it is not published", file=sys.stderr)
        return recorded_block, None
    blocks = proof_blocks(proof_bytes)
    if recorded_block and not blocks:
        print(f"build: {rec_dir.name}: the record names block {recorded_block} but its proof holds none; "
              "the page says pending", file=sys.stderr)
    return (blocks[0] if blocks else None), f"{site_dir}/root.txt.ots"


def waiting(entry: dict) -> bool:
    """A copy the Wayback Machine made and does not show yet. The witness fetches it again for a week
    (archive/witness.py, unserved), and until it gives up there is no verdict: nothing was compared."""
    return (bool(entry.get("timestamp")) and not entry.get("verified") and not entry.get("gave_up")
            and str(entry.get("error") or "").startswith("id_ fetch HTTP"))


def with_late_copies(wb: dict, late: dict) -> dict:
    """A cycle's Wayback state once its late-found copies are counted. A sample with no matching copy
    stays unverified and is a loss, so the row and the defect count still say so."""
    found = late["samples"]
    samples = [{**s, "copy_url": found[s["name"]]["id_url"], "sha256_of_copy": found[s["name"]]["sha256_of_copy"],
                "verified": True} if s["name"] in found else s for s in wb["samples"]]
    verified = sum(1 for s in samples if s["verified"])
    return {**wb, "manifest_verified": True, "manifest_captured": True, "manifest_error": None,
            "manifest_copy_url": late["manifest"]["id_url"], "manifest_copy_sha256": late["manifest"]["sha256_of_copy"],
            "samples": samples, "samples_verified": verified, "samples_waiting": 0, "losses": len(samples) - verified,
            "found_later": late["checked_utc"][:10]}


def first_state_rows(spool: Path, rec: dict, files_here: bool) -> int | None:
    """How many files of a cycle have their first state in its table, or None when it has no table. While
    the cycle's files are on the disk, a table made from other files than its record now names is no table
    either: that is score/first_states.py's own rule for making one again, asked of it here. Once the files
    have gone no table can be made, so the one there stands. tools/site_watch.py reads the result."""
    out, cycle12 = spool / "first_states", rec["cycle"].removeprefix("cycle_")
    path = out / f"first_{cycle12}.json"
    if not path.exists() or not path.with_suffix(".csv.gz").exists():       # a record with no table is no table
        return None
    if files_here and not first_states.current(out, cycle12, rec):
        return None
    return json.loads(path.read_text(encoding="utf-8"))["rows"]


def load_cycles(spool: Path) -> list[dict]:
    late = json.loads(LATE_COPIES.read_text(encoding="utf-8")) if LATE_COPIES.exists() else {"cycles": {}}
    cycles = []
    for cdir in sorted(spool.glob("cycle_*")):
        rec_path = cdir / "cycle.json"
        if not rec_path.exists():
            continue
        rec = json.loads(rec_path.read_text())
        w_path = cdir / "witness.json"
        w = json.loads(w_path.read_text()) if w_path.exists() else {}
        wb = w.get("wayback") or {}
        samples = wb.get("samples") or {}
        man = wb.get("manifest") or {}
        ship_path = cdir / "ship.json"
        ship = json.loads(ship_path.read_text()) if ship_path.exists() else {}
        shipped = ship.get("shipped") or {}
        files_dir = cdir / "files"
        block, proof = proof_state(cdir, rec.get("merkle_root"),
                                   ((w.get("ots") or {}).get("attested") or {}).get("block_height"),
                                   f"proofs/{rec['cycle'][6:]}")
        cycles.append({
            "cycle": rec["cycle"],
            "manifest_sha256": rec["manifest_sha256"],
            "first_seen_utc": rec.get("first_seen_utc"),
            "status": rec["status"],
            "files_listed": rec["files_listed"],
            "files_recorded": rec["files_recorded"],
            "files_failed": rec["files_failed"],
            "bytes_raw": rec.get("bytes_raw", 0),
            "wall_seconds": rec.get("wall_seconds"),
            "merkle_root": rec.get("merkle_root"),
            "ots": {"stamped": bool((w.get("ots") or {}).get("stamped_utc")), "attested_block": block, "proof": proof},
            "wayback": {
                "attempted": bool(w),
                # A capture that exists but hashes to another cycle's manifest is not "missing": it is
                # Wayback de-duplicating an unchanged URL. The two states are different failures and
                # the page must not spell them the same way.
                "manifest_verified": bool(man.get("verified")),
                "manifest_captured": bool(man.get("timestamp")),
                "manifest_waiting": waiting(man),
                "manifest_error": man.get("error"),
                "samples_verified": sum(1 for s in samples.values() if s.get("verified")),
                "samples_waiting": sum(1 for s in samples.values() if waiting(s)),
                "samples_total": len(samples),
                "losses": sum(1 for s in samples.values() if s.get("gave_up")),
                "skipped": wb.get("skipped"),
                # what a reader needs to re-run the check themselves
                "manifest_copy_url": man.get("id_url"),
                "manifest_copy_sha256": man.get("sha256_of_copy"),
                "samples": [{"name": v.get("name"), "copy_url": v.get("id_url"),
                             "sha256_of_copy": v.get("sha256_of_copy"), "verified": bool(v.get("verified"))}
                            for _, v in sorted(samples.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0)],
            },
            "storage": {"bytes_stored": shipped.get("bytes") or 0,
                        "storage_class": shipped.get("storage_class"),
                        "local_files": files_dir.is_dir() and any(files_dir.iterdir()),
                        "deleted_locally_utc": ship.get("local_files_deleted_utc")},
            "first_states": first_state_rows(spool, rec, files_dir.is_dir() and any(files_dir.iterdir())),
        })
        # Only ever a record that says no copy was made: a copy the witness verified stands as written.
        if rec["cycle"] in late["cycles"] and not man.get("verified") and not man.get("timestamp"):
            cycles[-1]["wayback"] = with_late_copies(cycles[-1]["wayback"], late["cycles"][rec["cycle"]])
    cycles.sort(key=lambda c: c["first_seen_utc"] or "", reverse=True)
    return cycles


def load_dailies(spool: Path, cycles: list[dict]) -> list[dict]:
    """Each daily root with its leaf count and, computed rather than asserted, the cycles first seen
    that day which are under no daily root at all."""
    dailies = []
    for ddir in sorted(spool.glob("daily/*")):
        d_path = ddir / "daily.json"
        if not d_path.exists():
            continue
        d = json.loads(d_path.read_text())
        leaves = [c["cycle"] if isinstance(c, dict) else c for c in d["cycles"]]
        built = d.get("built_utc")
        excluded = []
        for c in cycles:
            if (c["first_seen_utc"] or "")[:10] != d["date"] or c["cycle"] in leaves:
                continue
            if not c["merkle_root"]:
                why = "incomplete pull, no root"
            elif built and c["first_seen_utc"] and parse_utc(c["first_seen_utc"]) < parse_utc(built):
                why = "still pulling when the root was built"
            else:
                why = "not under this root"
            excluded.append((c["cycle"], why))
        block, proof = proof_state(ddir, d["merkle_root"], ((d.get("ots") or {}).get("attested") or {}).get("block_height"),
                                   f"proofs/daily/{d['date']}")
        dailies.append({"date": d["date"], "merkle_root": d["merkle_root"], "built_utc": built,
                        "leaves": len(leaves), "excluded": excluded, "attested_block": block, "proof": proof})
    dailies.sort(key=lambda d: d["date"], reverse=True)
    return dailies


def load_scores(spool: Path, pack_base_url: str | None = None) -> list[dict]:
    """One entry per scored cycle, newest first: inputs, counts and the summary cuts the page shows.

    "pack" is the pack file's name, never its path: this list is published verbatim in the public
    ledger.json, and the spool's absolute location is the poller machine's filesystem layout.
    main() rejoins the name to the spool's score directory to find the file itself.

    "pack_url" is where that pack is readable from, and it is present only when this build was told
    a base URL (infra/r2_packs.py publishes the objects; web/publish.py passes the base). Without
    one the field is None and the pack is copied into the site instead, which is what a build with
    no object storage configured, including every test, does."""
    out = []
    for rp in sorted((spool / "score").glob("visibility_*.json")):
        r = json.loads(rp.read_text(encoding="utf-8"))
        sha12 = rp.stem.removeprefix("visibility_")
        pack = spool / "score" / f"globe_{sha12}.json"
        pack_url = f"{pack_base_url.rstrip('/')}/{sha12}.json" if pack_base_url and pack.exists() else None
        s = r["summary"]
        out.append({"cycle": r["inputs"]["cycle"], "first_seen_utc": r["inputs"].get("first_seen_utc"),
                    "as_of": r["as_of"], "method": r["method"], "eval_step_min": r["eval_step_min"],
                    "snapshot": r["inputs"]["catalogue_snapshot"],
                    "snapshot_fetched_utc": r["inputs"]["catalogue_fetched_utc"],
                    "snapshot_relation": r["inputs"].get("snapshot_relation"),
                    "catalogue_sets": r["inputs"].get("catalogue_sets"),
                    "counts": r["counts"], "overall": s["overall"], "at_file_start": s.get("at_file_start"),
                    "catalogue_age": s.get("catalogue_age"), "by_age": s["by_age"], "by_shell": s.get("by_shell", []),
                    "pack": pack.name if pack.exists() else None, "pack_url": pack_url})
    out.sort(key=lambda x: x["first_seen_utc"] or "", reverse=True)
    return out


def load_catalogue(spool: Path) -> list[dict]:
    out = []
    for rp in sorted((spool / "gp").glob("*/record.json")):
        r = json.loads(rp.read_text(encoding="utf-8"))
        out.append({"fetched_utc": r["fetched_utc"], "records": r["records"], "sha12": r["sha256"][:12]})
    out.sort(key=lambda x: x["fetched_utc"], reverse=True)
    return out


def load_supgp(spool: Path) -> dict | None:
    """The state of archive/supgp_pull.py, for tools/site_watch.py: how many snapshots of CelesTrak's
    supplemental element sets are kept, the newest, when CelesTrak was last asked, how many updates it saw
    and never kept, and the answer that stopped the puller if one has. None before its first pass."""
    root = spool / "supgp"
    if not (root / "state.json").exists():
        return None
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    snaps = sorted(root.glob("*/record.json"))
    newest = json.loads(snaps[-1].read_text(encoding="utf-8")) if snaps else None
    stop_path = root / "STOPPED.json"
    stopped = json.loads(stop_path.read_text(encoding="utf-8")) if stop_path.exists() else None
    lost = state.get("lost") or []
    return {"snapshots": len(snaps), "asked_utc": state.get("asked_utc"),
            "lost": {"count": len(lost), "last_utc": lost[-1]["utc"] if lost else None},
            "newest": newest and {"fetched_utc": newest["fetched_utc"], "rows": newest["rows"],
                                  "sha12": newest["sha256"][:12]},
            "stopped": stopped and {"utc": stopped["utc"], "status": stopped["status"]}}


def load_second_copy(spool: Path) -> dict | None:
    """The shipper's last pass over the snapshots, first-state tables, scores and daily roots (archive/ship.py
    copy_derived): when, how many files are kept, and how many could not be copied. None before the first pass."""
    path = spool / "second_copy.json"
    if not path.exists():
        return None
    s = json.loads(path.read_text(encoding="utf-8"))
    return {"as_of": s["as_of"], "files": s["files"], "failed": len(s["failed"])}


def load_spool(spool: Path, pack_base_url: str | None = None) -> dict:
    cycles = load_cycles(spool)
    ticks = []
    hb_hist = spool / "heartbeats.jsonl"
    if hb_hist.exists():
        for line in hb_hist.read_text(encoding="utf-8").splitlines():
            try:
                ticks.append(parse_utc(json.loads(line)["utc"]))
            except (ValueError, KeyError):
                continue
    return {"cycles": cycles, "dailies": load_dailies(spool, cycles), "ticks": ticks,
            "scores": load_scores(spool, pack_base_url), "catalogue": load_catalogue(spool)}


def coverage_24h(ticks: list[datetime], now: datetime) -> float | None:
    """D18: the fraction of the window's minutes with at least one heartbeat under ten minutes
    old. None when the history is shorter than the window (published as 'not yet measured', not
    as a flattering partial figure)."""
    if not ticks or min(ticks) > now - timedelta(hours=COVERAGE_WINDOW_H):
        return None
    start = now - timedelta(hours=COVERAGE_WINDOW_H)
    recent = sorted(t for t in ticks if t >= start - timedelta(seconds=HEARTBEAT_FRESH_S))
    covered = 0
    minutes = int(COVERAGE_WINDOW_H * 60)
    j = 0
    for m in range(minutes):
        t = start + timedelta(minutes=m)
        while j < len(recent) and recent[j] <= t:
            j += 1
        last = recent[j - 1] if j > 0 else None
        if last is not None and (t - last).total_seconds() < HEARTBEAT_FRESH_S:
            covered += 1
    return covered / minutes


def watched_throughout(ticks: list[datetime], a: datetime, b: datetime) -> bool:
    """Whether the poller's heartbeat never went quiet for longer than HEARTBEAT_FRESH_S between
    a and b. The poller was alive at a and at b (it first saw a cycle at each), so those are the
    reference points and every tick in between must follow the previous one within the limit."""
    lo = bisect.bisect_left(ticks, a)
    hi = bisect.bisect_right(ticks, b)
    prev = a
    for t in ticks[lo:hi]:
        if (t - prev).total_seconds() > HEARTBEAT_FRESH_S:
            return False
        prev = t
    return (b - prev).total_seconds() <= HEARTBEAT_FRESH_S


def cadence_holds(cycles: list[dict], ticks: list[datetime]) -> tuple[int, int]:
    """Intervals between consecutive first-seen times longer than CADENCE_HOLD_H, split by who was
    watching: (holds the poller watched throughout, intervals it did not). An interval with a
    heartbeat hole in it is the poller's own outage; it says nothing about the feed and is reported
    apart. Two watcher outages in September 2026 were counted as feed holds before this."""
    seen = sorted(parse_utc(c["first_seen_utc"]) for c in cycles if c["first_seen_utc"])
    tk = sorted(ticks)
    holds = unobserved = 0
    for a, b in zip(seen, seen[1:]):
        if (b - a).total_seconds() <= CADENCE_HOLD_H * 3600:
            continue
        if watched_throughout(tk, a, b):
            holds += 1
        else:
            unobserved += 1
    return holds, unobserved


def witness_defect(c: dict) -> str | None:
    """What went wrong with the independent copy, or None. The pull itself can be perfect while
    this fails, so it is a separate state from a gap. Witnessing that has not run yet is not a
    defect: it follows the pull."""
    wb = c["wayback"]
    if not wb.get("attempted"):
        return None
    if wb["skipped"]:
        return "no independent copy was made"
    # verified implies captured, so ask that first: an older witness record may carry the verdict
    # without the capture timestamp, and that is not a missing capture. A copy that was made and is not
    # shown yet has no verdict, so it is no defect. Only a copy that was read can be the wrong file.
    if not wb["manifest_verified"] and not wb["manifest_waiting"]:
        return ("no copy of the manifest was found" if not wb["manifest_captured"]
                else "the archived manifest copy is another cycle's file" if wb["manifest_copy_sha256"]
                else "the copy made of the manifest was never shown")
    if wb["losses"]:
        return f"{wb['losses']} of {wb['samples_total']} sample captures were lost"
    if wb["samples_verified"] + wb["samples_waiting"] < wb["samples_total"]:
        return f"only {wb['samples_verified']} of {wb['samples_total']} samples verified"
    return None


def build_ledger(spool: Path, now: datetime, pack_base_url: str | None = None) -> dict:
    data = load_spool(spool, pack_base_url)
    cycles = data["cycles"]
    complete = [c for c in cycles if c["merkle_root"]]
    stored = sum(c["storage"]["bytes_stored"] for c in cycles)
    local = sum(c["storage"]["bytes_stored"] for c in cycles if c["storage"]["local_files"])
    return {
        "schema": SCHEMA,
        "generated_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "poller": "A (a datacentre host in the EU; the home poller was retired on 3 Oct 2026)",
        "method": "built from each cycle's cycle.json, witness.json and ship.json in the poller's "
                  "spool; coverage is the fraction of the last 24 h's minutes with a watcher "
                  "heartbeat under 10 minutes old; a cadence hold is a manifest first-seen "
                  "gap over 9 h; source bytes are the responses as served, stored bytes are the "
                  "gzipped archive objects the shipper recorded; a block is the lowest in the cycle's own "
                  "proof; a copy marked found later was located in the Wayback index afterwards and hashed "
                  "against the record (probe P10)",
        "totals": {
            "cycles": len(cycles),
            "complete": len(complete),
            "attested": sum(1 for c in complete if c["ots"]["attested_block"]),
            "witness_defects": sum(1 for c in cycles if witness_defect(c)),
            "bytes_raw": sum(c["bytes_raw"] for c in cycles),
            "bytes_stored": stored,
            "bytes_stored_local": local,
            "bytes_stored_cold_only": stored - local,
            "files": sum(c["files_recorded"] for c in cycles),
            "cadence_holds": cadence_holds(cycles, data["ticks"])[0],
            "cadence_unobserved": cadence_holds(cycles, data["ticks"])[1],
        },
        "coverage_24h": coverage_24h(data["ticks"], now),
        "last_heartbeat_utc": max(data["ticks"]).strftime("%Y-%m-%dT%H:%M:%SZ") if data["ticks"] else None,
        "second_copy": load_second_copy(spool),
        "supgp": load_supgp(spool),
        "visibility": {"reports": data["scores"], "latest": data["scores"][0]["cycle"] if data["scores"] else None},
        "catalogue_snapshots": len(data["catalogue"]),
        "catalogue": data["catalogue"][:12],
        "cycles": cycles,
        "daily_roots": data["dailies"],
    }


# ---------------------------------------------------------------- rendering

# The page renderers live in web/pages.py; these names are re-exported because the tests and the
# publisher reach them through this module.
esc = pages.esc
headline_report = pages.headline_report
render_site = pages.render_site


def render(ledger: dict) -> str:
    """The front page alone, for callers that only want one page."""
    return pages.home(ledger, None)


def inject_globe_chrome(source: str, ledger: dict, pack_bytes: int | None,
                        pack_url: str | None = None) -> str:
    """The globe page keeps its own full-screen layout and borrows the masthead and tab bar through
    a marker comment, so the tab list has one source. The source file keeps working standalone
    because the marker is a comment and the pack URL it ships with is a working relative default.

    When the pack is published to object storage, the whole PACK_URL line is replaced rather than
    the string inside it, so a build that did not know a URL cannot leave a half-edited line."""
    block, status = pages.globe_chrome(ledger, pack_bytes)
    out = source.replace("<!-- ephemera:chrome -->", block, 1)
    if pack_url:
        marker = '  const PACK_URL = "pack.json";  // ephemera:pack-url'
        assert marker in out, "the globe page has no pack-url marker to replace"
        out = out.replace(marker, f'  const PACK_URL = {json.dumps(pack_url)};  // ephemera:pack-url', 1)
    # The source file's own link home is for the standalone page; with the tab bar present it
    # would print "front page" twice in the same small panel.
    out = out.replace(' <a href="../">front page</a>', "", 1)
    return out.replace("Loading the latest globe pack.", status, 1)


def publish_proofs(ledger: dict, spool: Path, out: Path) -> int:
    """Copy each publishable root.txt and root.txt.ots into the site (D22), and remove any proof the
    build did not write. The bytes are the proof's whole point, so they are copied, never re-encoded.
    Returns how many proofs were written."""
    sources = [(spool / c["cycle"], c["ots"]["proof"]) for c in ledger["cycles"] if c["ots"]["proof"]]
    sources += [(spool / "daily" / d["date"], d["proof"]) for d in ledger["daily_roots"] if d["proof"]]
    written = set()
    for src, proof in sources:
        target = out / proof
        target.parent.mkdir(parents=True, exist_ok=True)
        for name in ("root.txt", "root.txt.ots"):
            shutil.copyfile(src / name, target.parent / name)
            written.add((target.parent / name).resolve())
    if (out / "proofs").is_dir():
        for stale in sorted(p for p in (out / "proofs").rglob("*") if p.is_file()):
            if stale.resolve() not in written:
                stale.unlink()
    return len(sources)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spool", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=REPO / "web" / "dist")
    ap.add_argument("--pack-base-url", default=None,
                    help="where the globe packs are published (infra/r2_packs.py). Given one, the "
                         "ledger records each pack's URL and the pack is NOT copied into the site; "
                         "without one the pack is copied, which is what a build with no object "
                         "storage does")
    args = ap.parse_args(argv)
    if not args.spool.is_dir():
        # A missing spool must not become an empty site. glob() over a path that is not there
        # returns nothing, and nothing renders as "the archive holds 0 cycles", which is a lie.
        print(f"build: spool {args.spool} is not a directory - refusing to build an empty site", file=sys.stderr)
        return 2
    ledger = build_ledger(args.spool, utc_now(), args.pack_base_url)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "ledger.json").write_text(json.dumps(ledger, indent=1), encoding="utf-8")
    brand.write_all(args.out, "An archive of the public Starlink\nephemerides, kept and witnessed.",
                    "Hashed per cycle, anchored in Bitcoin, measured daily.")

    # The globe shows the cycle the page describes, not whichever pack is newest, or the text and
    # the picture are about different cycles.
    globe_out = args.out / "globe"
    globe_out.mkdir(exist_ok=True)
    head = headline_report(ledger["visibility"]["reports"])
    # The ledger carries the pack's name only (load_scores), so the file itself is that name
    # rejoined to the spool this build read, never a path taken from the ledger.
    pack = args.spool / "score" / head["pack"] if head and head["pack"] else None
    published = globe_out / "pack.json"
    pack_url = head.get("pack_url") if head else None
    if pack_url:
        # Published to object storage, so the site links it rather than carrying it: a 5.2 MB blob
        # committed once per scored cycle grew the repository by about 3 GB a year. Any copy left
        # by an earlier build goes, or the globe would keep loading a stale local file.
        if published.exists():
            published.unlink()
        pack_bytes = pack.stat().st_size if pack and pack.exists() else None
    else:
        # No object storage configured: copy it in, which is the behaviour every test exercises.
        # When there is nothing to publish the previous pack is removed rather than left serving
        # figures the page no longer stands behind.
        if pack:
            shutil.copyfile(pack, published)
        elif published.exists():
            published.unlink()
        pack_bytes = published.stat().st_size if published.exists() else None

    written = set()
    for rel, html_text in render_site(ledger, pack_bytes).items():
        target = args.out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html_text, encoding="utf-8")
        written.add(target.resolve())
    globe_src = (REPO / "web" / "globe" / "index.html").read_text(encoding="utf-8")
    (globe_out / "index.html").write_text(
        inject_globe_chrome(globe_src, ledger, pack_bytes, pack_url), encoding="utf-8")
    written.add((globe_out / "index.html").resolve())
    shutil.copyfile(args.out / "icon.svg", globe_out / "icon.svg")
    proofs = publish_proofs(ledger, args.spool, args.out)

    # Prune: any page this build did not write would otherwise ship forever with a frozen stamp.
    for stale in sorted(args.out.rglob("*.html")):
        if stale.resolve() not in written and not stale.name.startswith("probe"):
            stale.unlink()

    t = ledger["totals"]
    print(f"built: {t['cycles']} cycles ({t['complete']} complete, {t['attested']} attested, "
          f"{t['witness_defects']} witness defects), coverage={ledger['coverage_24h']}, "
          f"holds={t['cadence_holds']} (+{t['cadence_unobserved']} unwatched), scored={len(ledger['visibility']['reports'])}, "
          f"pages={len(written)}, proofs={proofs} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
