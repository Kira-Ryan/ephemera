#!/usr/bin/env python3
"""Fail when the live site shows that part of the archive has stopped.

A server cannot report that it is down, so .github/workflows/watch-site.yml runs this somewhere else,
five hours after every build the server pushes. A failed run is the alert: GitHub emails it to the account
the push belongs to. It reads the live ledger.json and nothing else, so it needs no secret and no way into
the server.

The server runs seven jobs and any one can stop while the others go on publishing the site, so each job
has a check of its own. All but the first are measured against the moment the site was built: a server
that is down is then one problem, not a list of them.

  python tools/site_watch.py
  python tools/site_watch.py --max-site-age-h 0     fails on purpose, to prove the email arrives
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

URL = "https://ephemera.space/ledger.json"
# Hours. In brackets, the longest each one really went between 3 Oct 2026, when the server took over, and
# 26 Dec 2026.
SITE_H = 5.0            # the site is rebuilt every 4 h (8.0, twice, when a build was missed)
HEARTBEAT_H = 1.0       # the watcher reports every 2 minutes (under 0.2)
NEW_SET_H = 24.0        # SpaceX replaces a set about every 8 h and sometimes holds one (16.3)
CATALOGUE_H = 24.0      # asked every 2 h, stored only when it changed (12.3)
SETTLED_H = 12.0        # by now a set is stamped, scored and in cold storage (2.4)
ON_DISK_H = 36.0        # its files are freed a day after it was first seen (24.5)
SECOND_COPY_H = 6.0     # copied every 30 minutes
COPY_SHOWN_H = 72.0     # the Wayback Machine can make a copy and show it only days later (31.8 with none shown)
COPIES_IN_A_ROW = 3     # sets with no copy made; two in a row is ordinary, four was a refused login (14 Nov 2026)
# These two have no history to sit above: the CelesTrak recorder first ran on 31 Dec 2026.
SUPGP_ASKED_H = 6.0     # CelesTrak is asked every 2 h 5 min
SUPGP_KEPT_H = 24.0     # its Starlink file was 1.5 h old when first asked


def parse_utc(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def names(cycles: list[dict]) -> str:
    shown = ", ".join(c["cycle"][6:] for c in cycles[:3])
    return f"{len(cycles)} set{'' if len(cycles) == 1 else 's'} ({shown}{', ...' if len(cycles) > 3 else ''})"


def problems(ledger: dict, now: datetime, max_site_age_h: float = SITE_H) -> list[str]:
    """What has stopped, one sentence each. Empty when everything is running."""
    built = parse_utc(ledger["generated_utc"])

    def before_build(stamp: str | None) -> float:
        return (built - parse_utc(stamp)).total_seconds() / 3600 if stamp else float("inf")

    found = []
    age = (now - built).total_seconds() / 3600
    if age > max_site_age_h:
        found.append(f"The site was last built {age:.1f} hours ago ({ledger['generated_utc']}) and should be rebuilt every 4. "
                     "The server is down, or its ledger job or the deploy is failing.")

    quiet = before_build(ledger["last_heartbeat_utc"])
    if quiet > HEARTBEAT_H:
        found.append(f"Watcher: no heartbeat for {quiet:.1f} hours. New sets are not being caught.")
    cycles = sorted(ledger["cycles"], key=lambda c: c["first_seen_utc"] or "", reverse=True)
    held = before_build(cycles[0]["first_seen_utc"] if cycles else None)
    if held > NEW_SET_H:
        found.append(f"Watcher: no new set for {held:.1f} hours. SpaceX is holding one far longer than usual, or the feed has moved.")

    stored = before_build(ledger["catalogue"][0]["fetched_utc"] if ledger["catalogue"] else None)
    if stored > CATALOGUE_H:
        found.append(f"Catalogue: no new Space-Track snapshot for {stored:.1f} hours. A missed one cannot be fetched later.")

    sup = ledger["supgp"]
    if not sup:
        found.append("CelesTrak: the recorder has never run on this server.")
    elif sup["stopped"]:
        found.append(f"CelesTrak: the recorder stopped itself on HTTP {sup['stopped']['status']} at {sup['stopped']['utc']}, "
                     "as CelesTrak asks, and asks nothing more until someone has read supgp/STOPPED.json on the server "
                     "and removed it.")
    elif before_build(sup["asked_utc"]) > SUPGP_ASKED_H:
        found.append(f"CelesTrak: the recorder last asked {before_build(sup['asked_utc']):.1f} hours before the build. "
                     "An update that is missed cannot be fetched later.")
    elif not sup["newest"] or before_build(sup["newest"]["fetched_utc"]) > SUPGP_KEPT_H:
        since = f"for {before_build(sup['newest']['fetched_utc']):.1f} hours" if sup["newest"] else "yet"
        found.append(f"CelesTrak: no new Starlink file kept {since}, though the recorder is asking.")

    settled = [c for c in cycles if c["status"] != "in-progress" and before_build(c["first_seen_utc"]) > SETTLED_H]
    whole = [c for c in settled if c["merkle_root"]]
    unshipped = [c for c in settled if not c["storage"]["bytes_stored"]]
    if unshipped:
        found.append(f"Shipper: {names(unshipped)} not in cold storage after {SETTLED_H:.0f} hours. The disk fills up if this goes on.")
    # Whatever its status: the shipper frees a set's files only when the cold copy holds every one of them.
    kept = [c for c in cycles if c["storage"]["local_files"] and c not in unshipped and before_build(c["first_seen_utc"]) > ON_DISK_H]
    if kept:
        found.append(f"Shipper: {names(kept)} still on the disk after {ON_DISK_H:.0f} hours. The cold copy is not the current one, "
                     "or the pull never finished.")
    second = ledger["second_copy"]
    lag = before_build(second["as_of"] if second else None)
    if lag > SECOND_COPY_H:
        found.append(f"Shipper: the second copy of the snapshots and scores was last checked {lag:.1f} hours before the build.")
    elif second["failed"]:
        found.append(f"Shipper: {second['failed']} of {second['files']} snapshot, first-state, score or daily files "
                     "could not be copied.")

    # Only while the files are still on the disk: once they have gone, scoring needs a restore, and an
    # alert that nothing can clear is one nobody reads.
    reported = {r["cycle"] for r in ledger["visibility"]["reports"]}
    unscored = [c for c in whole if c["cycle"] not in reported and c["storage"]["local_files"]]
    if unscored:
        found.append(f"Scorer: {names(unscored)} not scored after {SETTLED_H:.0f} hours. The files leave the disk after a day.")
    # The scorer's loop also takes each file's first state, from a set whether or not it has a root.
    untaken = [c for c in settled if c["status"] in ("complete", "gaps") and c["storage"]["local_files"]
               and c["first_states"] is None]
    if untaken:
        found.append(f"Scorer: first states of {names(untaken)} not taken after {SETTLED_H:.0f} hours. "
                     "The files leave the disk after a day.")
    # No file had failed to fit the format in the 371 sets scored by 31 Dec 2026, so one that does is worth a look.
    short = [c for c in settled if c["storage"]["local_files"] and c["first_states"] is not None
             and c["first_states"] < c["files_recorded"]]
    if short:
        found.append(f"Scorer: first states of {names(short)} are short after {SETTLED_H:.0f} hours: "
                     f"{short[0]['first_states']} of {short[0]['files_recorded']} files in the first. The files that did "
                     "not fit the format are named on the server, and all of them leave the disk after a day.")

    unstamped = [c for c in whole if not c["ots"]["stamped"]]
    if unstamped:
        found.append(f"Witness: {names(unstamped)} not stamped after {SETTLED_H:.0f} hours.")
    # A copy the Wayback Machine made and does not show yet is not a failure: the witness fetches it again for
    # a week, and nothing else can be done about it. None shown for days is worth knowing.
    tried = [c for c in cycles if c["wayback"]["attempted"]]
    newest = tried[:COPIES_IN_A_ROW]
    unseen = before_build(next((c["first_seen_utc"] for c in tried if c["wayback"]["manifest_verified"]), None))
    if len(newest) == COPIES_IN_A_ROW and not any(c["wayback"]["manifest_verified"] or c["wayback"]["manifest_waiting"] for c in newest):
        found.append(f"Witness: the Wayback Machine has no matching copy of the newest {names(newest)}. A set can only be copied "
                     "while SpaceX is serving it.")
    elif newest and not newest[0]["wayback"]["manifest_verified"] and unseen > COPY_SHOWN_H:
        found.append(f"Witness: the Wayback Machine shows no copy of any set from the last {unseen:.1f} hours. One it has made "
                     "is asked for again for a week and then counts as lost.")
    return found


def fetch(url: str, tries: int = 3, wait_s: float = 20.0) -> dict:
    """The live ledger. A site that cannot be read is a failure too, after three tries."""
    for left in range(tries - 1, -1, -1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ephemera-site-watch", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            print(f"{url}: {type(e).__name__}: {e}; {left} tries left", file=sys.stderr)
            if not left:
                raise
            time.sleep(wait_s)
    raise AssertionError("unreachable: the last try returns or raises")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default=URL)
    ap.add_argument("--max-site-age-h", type=float, default=SITE_H)
    ap.add_argument("--after-build", default="", help="when the build that started this check was committed, ISO 8601")
    args = ap.parse_args(argv)
    ledger = fetch(args.url)
    now = datetime.now(timezone.utc)
    found = problems(ledger, now, args.max_site_age_h)
    if args.after_build:
        waited = (now - datetime.fromisoformat(args.after_build)).total_seconds() / 3600
        if waited < SITE_H:
            found.append(f"Alert: this check should wait {SITE_H:.0f} hours after a build and waited {waited:.1f}. The wait timer on "
                         "the repository's after-build environment is gone, and without it a stopped server is not noticed.")
    for p in found:
        print(("::error::" if os.environ.get("GITHUB_ACTIONS") else "PROBLEM: ") + p)
    if not found:
        print(f"All seven jobs are running. Site built {ledger['generated_utc']}, {len(ledger['cycles'])} sets.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
