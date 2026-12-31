"""tools/site_watch.py: silent while all seven jobs run, and one plain sentence for each that stops.

The ledger under test is always built by web/build.py from a synthetic spool, never written by hand, so
a field the site stops publishing breaks these tests rather than the alert. Each case breaks the spool
the way the real fault would."""
from __future__ import annotations

import json
import re
import shutil
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
for d in ("tools", "web", "web/tests"):
    sys.path.insert(0, str(REPO / d))
import build  # noqa: E402
import site_watch  # noqa: E402
from test_build import serve  # noqa: E402

BUILT = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
AGES_H = (2, 10, 18, 26, 50)        # how long before the build each set was first seen, newest first
# What archive/witness.py writes for a manifest copy: refused, made and not shown yet, and another set's list.
REFUSED = {"via": "spn2", "error": "SPN2 submit refused (HTTP 401): You need to be logged in to use Save Page Now."}
NOT_SHOWN = {"via": "spn2", "timestamp": "20261226020000", "error": "id_ fetch HTTP 404", "attempts": 1, "verify_attempts": 40}
WRONG_FILE = {"via": "spn2", "timestamp": "20261226020000", "sha256_of_copy": "ab" * 32, "verified": False,
              "error": "id_ copy hash mismatch: got abababababababab..., recorded 0000000000000000..."}


def utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def name(i: int) -> str:
    return f"cycle_{i:012d}"


def edit(path: Path, change) -> None:
    d = json.loads(path.read_text())
    change(d)
    path.write_text(json.dumps(d))


def running(root: Path, built: datetime = BUILT) -> Path:
    """A spool with every job up to date. The newest set is two hours old and not scored or copied yet,
    and the oldest never was scored, which is what a healthy spool looks like."""
    spool = root / "spool"
    for i, age in enumerate(AGES_H):
        d, seen = spool / name(i), built - timedelta(hours=age)
        (d / "files").mkdir(parents=True)
        if age < 24:
            (d / "files" / "one.gz").write_bytes(b"x")
        (d / "cycle.json").write_text(json.dumps({
            "cycle": name(i), "manifest_sha256": "00" * 32, "first_seen_utc": utc(seen), "status": "complete",
            "files_listed": 1, "files_recorded": 1, "files_failed": 0, "bytes_raw": 9, "merkle_root": f"{i:02d}" * 32,
            "files": []}))
        if i == 0:
            continue
        (spool / "first_states").mkdir(exist_ok=True)       # made on the set's first day, and kept when its files go
        (spool / "first_states" / f"first_{name(i)[6:]}.json").write_text(json.dumps({
            "schema": build.first_states.SCHEMA, "rows": 1, "files_fingerprint": build.first_states.fingerprint([])}))
        (spool / "first_states" / f"first_{name(i)[6:]}.csv.gz").write_bytes(b"the table")
        (d / "ship.json").write_text(json.dumps({"shipped": {"bytes": 9, "storage_class": "DEEP_ARCHIVE"}}))
        (d / "witness.json").write_text(json.dumps({
            "ots": {"stamped_utc": utc(seen)}, "wayback": {"manifest": {"verified": True, "timestamp": "1"}, "samples": {}}}))
        if age < 48:
            (spool / "score").mkdir(exist_ok=True)
            (spool / "score" / f"visibility_{name(i)[6:]}.json").write_text(json.dumps({
                "as_of": utc(seen), "method": "m", "eval_step_min": 360, "counts": {}, "summary": {"overall": None, "by_age": []},
                "inputs": {"cycle": name(i), "first_seen_utc": utc(seen), "catalogue_snapshot": "s", "catalogue_fetched_utc": utc(seen)}}))
    (spool / "gp" / "s").mkdir(parents=True)
    (spool / "gp" / "s" / "record.json").write_text(json.dumps({
        "fetched_utc": utc(built - timedelta(hours=3)), "records": 1, "sha256": "ab" * 32}))
    (spool / "supgp" / "s").mkdir(parents=True)
    (spool / "supgp" / "s" / "record.json").write_text(json.dumps({
        "fetched_utc": utc(built - timedelta(hours=3)), "rows": 1, "sha256": "cd" * 32}))
    (spool / "supgp" / "state.json").write_text(json.dumps({"asked_utc": utc(built - timedelta(hours=1))}))
    (spool / "second_copy.json").write_text(json.dumps({
        "as_of": utc(built - timedelta(minutes=20)), "files": 7, "copied": 0, "failed": []}))
    (spool / "heartbeats.jsonl").write_text("".join(
        json.dumps({"utc": utc(built - timedelta(minutes=m))}) + "\n" for m in range(2000, 0, -2)))
    return spool


def found(spool: Path, now: datetime = BUILT + timedelta(hours=1), **kw) -> list[str]:
    return site_watch.problems(build.build_ledger(spool, BUILT), now, **kw)


def test_nothing_is_said_while_everything_runs(tmp_path):
    spool = running(tmp_path)
    assert found(spool) == []
    # nor for the ordinary waits: a held feed, a missed snapshot, a set still being pulled, two lost copies,
    # and a set a day old whose files go in the next pass
    for i, age in enumerate(AGES_H):
        edit(spool / name(i) / "cycle.json", lambda r: r.update(first_seen_utc=utc(BUILT - timedelta(hours=age + 14.5))))
        if age + 14.5 > 24.5:
            shutil.rmtree(spool / name(i) / "files")
    edit(spool / "gp" / "s" / "record.json", lambda r: r.update(fetched_utc=utc(BUILT - timedelta(hours=12.3))))
    edit(spool / "supgp" / "s" / "record.json", lambda r: r.update(fetched_utc=utc(BUILT - timedelta(hours=23.9))))
    edit(spool / "supgp" / "state.json", lambda r: r.update(asked_utc=utc(BUILT - timedelta(hours=5.9))))
    (spool / "first_states" / f"first_{name(4)[6:]}.json").unlink()     # no table, and no files left to make one from
    edit(spool / "first_states" / f"first_{name(3)[6:]}.json", lambda r: r.update(rows=0))     # nor to mend a short one
    edit(spool / name(0) / "cycle.json", lambda r: r.update(status="in-progress", merkle_root=None))
    copies(spool, WRONG_FILE, 1, 2)
    assert found(spool) == []
    # nor for copies the Wayback Machine made and is late to show: the newest it shows is 64.5 hours old here
    copies(spool, NOT_SHOWN, 2, 3)
    assert found(spool) == []
    copies(spool, NOT_SHOWN, 1)
    assert found(spool) == []


def copies(s: Path, manifest: dict, *sets: int) -> None:
    for i in sets:
        edit(s / name(i) / "witness.json", lambda w: w["wayback"].update(manifest=manifest))


def show_nothing_for_days(s: Path) -> None:
    edit(s / name(4) / "cycle.json", lambda r: r.update(first_seen_utc=utc(BUILT - timedelta(hours=80))))
    copies(s, NOT_SHOWN, 1, 2, 3)


def drop_scores(s: Path) -> None:
    (s / "score" / f"visibility_{name(2)[6:]}.json").unlink()


def stop_shipper(s: Path) -> None:
    """Dead for two days, so one of the sets waiting is also older than its files should ever get."""
    edit(s / name(3) / "cycle.json", lambda r: r.update(first_seen_utc=utc(BUILT - timedelta(hours=40))))
    (s / name(3) / "files" / "one.gz").write_bytes(b"x")
    for i in (2, 3):
        (s / name(i) / "ship.json").unlink()


def outdate_cold_copy(s: Path) -> None:
    """A set shipped with gaps and healed since, whose new tar never lands: ship.json goes on naming the
    first tar, and the shipper keeps the files because that tar does not hold them all."""
    edit(s / name(3) / "cycle.json", lambda r: r.update(first_seen_utc=utc(BUILT - timedelta(hours=40))))
    edit(s / name(3) / "ship.json", lambda r: r.update(error="2026-12-26T11:53:09Z: RuntimeError: size mismatch"))
    (s / name(3) / "files" / "one.gz").write_bytes(b"x")


def leave_pull_unfinished(s: Path) -> None:
    """The server stopped in the middle of a pull and SpaceX had moved on when it came back."""
    edit(s / name(4) / "cycle.json", lambda r: r.update(status="in-progress", merkle_root=None))
    (s / name(4) / "ship.json").unlink()
    (s / name(4) / "files" / "one.gz").write_bytes(b"x")


def interrupt_for_good(s: Path) -> None:
    """A pull that was stopped and never taken up again, its files kept. No table is made from a set that is
    not final, so the alert has one thing to say about it, not two."""
    edit(s / name(4) / "cycle.json", lambda r: r.update(status="interrupted", merkle_root=None))
    (s / name(4) / "files" / "one.gz").write_bytes(b"x")
    (s / "first_states" / f"first_{name(4)[6:]}.json").unlink()


STOPPED = {
    "watcher dead": ("Watcher: no heartbeat for 3.0 hours", lambda s: (s / "heartbeats.jsonl").write_text(
        json.dumps({"utc": utc(BUILT - timedelta(hours=3))}) + "\n")),
    "feed moved": ("Watcher: no new set for 26.0 hours", lambda s: [shutil.rmtree(s / name(i)) for i in range(3)]),
    "catalogue dead": ("Catalogue: no new Space-Track snapshot for 25.0 hours", lambda s: edit(
        s / "gp" / "s" / "record.json", lambda r: r.update(fetched_utc=utc(BUILT - timedelta(hours=25))))),
    "shipper dead": ("Shipper: 2 sets (000000000002, 000000000003) not in cold storage", stop_shipper),
    "cold copy out of date": ("Shipper: 1 set (000000000003) still on the disk after 36 hours", outdate_cold_copy),
    "pull never finished": ("Shipper: 1 set (000000000004) still on the disk after 36 hours", leave_pull_unfinished),
    "pull interrupted for good": ("Shipper: 1 set (000000000004) still on the disk after 36 hours", interrupt_for_good),
    "second copy stale": ("Shipper: the second copy of the snapshots and scores was last checked 7.0 hours", lambda s: edit(
        s / "second_copy.json", lambda r: r.update(as_of=utc(BUILT - timedelta(hours=7))))),
    "second copy never made": ("Shipper: the second copy", lambda s: (s / "second_copy.json").unlink()),
    "second copy failing": ("Shipper: 1 of 7 snapshot, first-state, score or daily files could not be copied", lambda s: edit(
        s / "second_copy.json", lambda r: r.update(failed=["gp/s/gp.json.gz"]))),
    "scorer dead": ("Scorer: 1 set (000000000002) not scored", drop_scores),
    "first states not taken": ("Scorer: first states of 1 set (000000000002) not taken after 12 hours", lambda s: (
        s / "first_states" / f"first_{name(2)[6:]}.json").unlink()),
    "first states of other files": ("Scorer: first states of 1 set (000000000002) not taken after 12 hours", lambda s: edit(
        s / "first_states" / f"first_{name(2)[6:]}.json", lambda r: r.update(files_fingerprint="of the files before a second pull"))),
    "first states short": ("Scorer: first states of 1 set (000000000002) are short after 12 hours: 0 of 1 files", lambda s: edit(
        s / "first_states" / f"first_{name(2)[6:]}.json", lambda r: r.update(rows=0))),
    "celestrak recorder never ran": ("CelesTrak: the recorder has never run", lambda s: shutil.rmtree(s / "supgp")),
    "celestrak recorder stopped": ("CelesTrak: the recorder stopped itself on HTTP 403 at 2026-12-26T09:00:00Z", lambda s: (
        s / "supgp" / "STOPPED.json").write_text(json.dumps({"utc": "2026-12-26T09:00:00Z", "status": 403, "url": "u", "body": "b"}))),
    "celestrak recorder dead": ("CelesTrak: the recorder last asked 7.0 hours before the build", lambda s: edit(
        s / "supgp" / "state.json", lambda r: r.update(asked_utc=utc(BUILT - timedelta(hours=7))))),
    "celestrak nothing new": ("CelesTrak: no new Starlink file kept for 25.0 hours", lambda s: edit(
        s / "supgp" / "s" / "record.json", lambda r: r.update(fetched_utc=utc(BUILT - timedelta(hours=25))))),
    "celestrak nothing kept": ("CelesTrak: no new Starlink file kept yet", lambda s: shutil.rmtree(s / "supgp" / "s")),
    "witness dead": ("Witness: 1 set (000000000002) not stamped", lambda s: (s / name(2) / "witness.json").unlink()),
    "stamping broken": ("Witness: 1 set (000000000002) not stamped", lambda s: edit(
        s / name(2) / "witness.json", lambda w: w.update(ots={}))),
    "copies refused": ("Witness: the Wayback Machine has no matching copy of the newest 3 sets", lambda s: copies(s, REFUSED, 1, 2, 3)),
    "copies of the wrong file": ("Witness: the Wayback Machine has no matching copy of the newest 3 sets", lambda s: copies(s, WRONG_FILE, 1, 2, 3)),
    "copies never shown": ("Witness: the Wayback Machine shows no copy of any set from the last 80.0 hours", show_nothing_for_days),
}


@pytest.mark.parametrize("fault", STOPPED)
def test_each_job_that_stops_is_one_problem_with_its_name_on_it(tmp_path, fault):
    """Mutation: drop any one check from site_watch.problems and its case fails."""
    said, stop = STOPPED[fault]
    spool = running(tmp_path)
    stop(spool)
    got = found(spool)
    assert len(got) == 1 and got[0].startswith(said), got


def test_a_server_that_is_down_is_one_problem_not_a_list_of_them(tmp_path):
    """Days after the last build every job looks late by the clock, and only one thing is wrong.

    Mutation: measure the jobs against now instead of the build time and this fails."""
    got = found(running(tmp_path), now=BUILT + timedelta(days=3))
    assert len(got) == 1 and got[0].startswith("The site was last built 72.0 hours ago"), got


def test_the_run_fails_only_when_something_is_wrong(tmp_path, monkeypatch, capsys):
    """The exit code is the alert, so it is taken through main() and a real HTTP fetch.

    Mutation: return 0 whatever was found, or ignore --max-site-age-h, and this fails."""
    now = datetime.now(timezone.utc)
    out = tmp_path / "site"
    out.mkdir()
    (out / "ledger.json").write_text(json.dumps(build.build_ledger(running(tmp_path, now), now)))
    srv = serve(out)
    url = f"http://127.0.0.1:{srv.server_address[1]}/ledger.json"
    try:
        assert site_watch.main(["--url", url]) == 0
        assert "All seven jobs are running" in capsys.readouterr().out
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        assert site_watch.main(["--url", url, "--max-site-age-h", "0"]) == 1      # how the email is tested
        assert "::error::The site was last built" in capsys.readouterr().out
    finally:
        srv.shutdown()


def test_a_check_that_did_not_wait_for_the_next_build_says_so(tmp_path, capsys):
    """A build starts the check, and a setting on GitHub holds it for five hours. Without that setting it
    would run at once, find a fresh site every time and never notice a server that stopped.

    Mutation: ignore --after-build, or compare it with anything shorter than five hours, and this fails."""
    now = datetime.now(timezone.utc)
    out = tmp_path / "site"
    out.mkdir()
    (out / "ledger.json").write_text(json.dumps(build.build_ledger(running(tmp_path, now), now)))
    srv = serve(out)
    run = ["--url", f"http://127.0.0.1:{srv.server_address[1]}/ledger.json", "--after-build"]
    try:
        for early in (timedelta(seconds=40), timedelta(hours=4.9)):
            assert site_watch.main([*run, utc(now - early)]) == 1
            assert "PROBLEM: Alert: this check should wait 5 hours" in capsys.readouterr().out
        assert site_watch.main([*run, utc(now - timedelta(minutes=310))]) == 0
        assert site_watch.main([*run, (now - timedelta(minutes=310)).astimezone(timezone(timedelta(hours=2))).isoformat()]) == 0
        assert site_watch.main([*run, ""]) == 0        # started by hand or by the schedule: nothing to wait for
    finally:
        srv.shutdown()


def test_the_workflow_starts_from_a_build_waits_and_tells_the_script_when_it_was():
    """The file that calls the script. Each line here is one the alert does not work without."""
    wf = (REPO / ".github" / "workflows" / "watch-site.yml").read_text(encoding="utf-8")
    deploy = (REPO / ".github" / "workflows" / "deploy-site.yml").read_text(encoding="utf-8")
    assert '  push:\n    branches: [main]\n    paths: ["web/dist/**"' in wf and '    paths: ["web/dist/**"' in deploy
    assert "name: ${{ github.event_name == 'push' && 'after-build' || '' }}" in wf
    assert "BUILD_COMMITTED: ${{ github.event.head_commit.timestamp }}" in wf
    assert '--after-build "$BUILD_COMMITTED"' in wf
    minutes = int(re.search(r"environments/after-build -F wait_timer=(\d+)", wf).group(1))
    assert site_watch.SITE_H * 60 < minutes < 8 * 60, "too short to find a stopped server, or longer than two builds"


def test_a_site_that_cannot_be_read_is_a_failure_after_three_tries(tmp_path, monkeypatch, capsys):
    waits = []
    monkeypatch.setattr(site_watch.time, "sleep", waits.append)
    srv = serve(tmp_path)                              # serves a folder with no ledger in it
    try:
        with pytest.raises(urllib.error.HTTPError):
            site_watch.main(["--url", f"http://127.0.0.1:{srv.server_address[1]}/ledger.json"])
    finally:
        srv.shutdown()
    assert len(waits) == 2 and capsys.readouterr().err.count("HTTP Error 404") == 3
