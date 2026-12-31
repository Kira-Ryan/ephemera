"""Caller-level tests for score/first_states.py: one row per recorded file with the first record's own
text, from the head of each stored file alone; a file that does not fit is named and the rest are kept;
a cycle that is not final waits, one that gained files is made again, and nothing is made twice. The
last test takes it through score/run.py, which is what runs it on the server."""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import first_states  # noqa: E402
import run  # noqa: E402
from test_run import set_first_seen, utc  # noqa: E402
from test_visibility import T0, gp_row, make_cycle, make_snapshot, tle, write_meme  # noqa: E402

CYCLE = "cycle_abcdef123456"
# Trailing zeros and exponents that a number parsed and printed again would lose.
STATE = "-2805.1234567800 4739.0000000010 -4084.5000000000 -0.7000000001 -5.1900000000 -5.5300000000"
COV = [" ".join(f"{(i + 1) * 1.5e-7:.10e}" for i in range(k, k + 7)) for k in (0, 7, 14)]


def write_file(files: Path, norad: int, sat: str, state: str = STATE, cov: list[str] = COV, line2: str | None = None,
               records: int = 400, epoch: str = "2026365020442.000") -> str:
    """An operator-format file whose first record is known text. The later records are different numbers
    that do not compress away, so the stored file is longer than the head the extractor reads."""
    out = ["created:2026-12-31 02:08:47 UTC",
           line2 or "ephemeris_start:2026-12-31 02:04:42 UTC ephemeris_stop:2027-01-03 02:04:42 UTC step_size:60",
           "ephemeris_source:blend", "UVW", f"{epoch} {state}", *cov]
    for i in range(1, records):
        digits = [int(hashlib.sha256(f"{norad} {i} {k}".encode()).hexdigest(), 16) % 10**14 for k in range(27)]
        out.append(f"20263650{2 + (4 + i) // 60:02d}{(4 + i) % 60:02d}42.000 " + " ".join(f"{d / 1e10:.10f}" for d in digits[:6]))
        out += [" ".join(f"{d / 1e20:.10e}" for d in digits[6 + k:13 + k]) for k in (0, 7, 14)]
    name = f"MEME_{norad}_{sat}_3650204_Operational_1482977100_UNCLASSIFIED.txt"
    files.mkdir(parents=True, exist_ok=True)
    with gzip.open(files / (name + ".gz"), "wb") as gz:
        gz.write(("\n".join(out) + "\n").encode("latin-1"))        # a test may put in a byte that is not ASCII
    return name


def table(spool: Path, cycle: str = CYCLE, out: Path | None = None) -> tuple[dict, list[dict], bytes]:
    out = out or spool / "first_states"
    record = json.loads((out / f"first_{cycle[6:]}.json").read_text(encoding="utf-8"))
    raw = gzip.decompress((out / f"first_{cycle[6:]}.csv.gz").read_bytes())
    return record, list(csv.DictReader(io.StringIO(raw.decode("ascii")))), raw


def test_a_pass_keeps_the_first_record_of_every_file_as_published(tmp_path):
    """Mutation: write float(x) where first_row writes the token and the trailing zeros and exponents
    go; read the whole file rather than its head and nothing here changes, which is the point."""
    spool = tmp_path / "spool"
    other = "-1.0000000000 2.5000000000 3.0000000000 0.1000000000 0.2000000000 0.3000000000"
    names = [write_file(spool / CYCLE / "files", 100001, "STARLINK-38128"),
             write_file(spool / CYCLE / "files", 44713, "STARLINK-1007", state=other)]
    make_cycle(spool, names)
    assert all((spool / CYCLE / "files" / (n + ".gz")).stat().st_size > first_states.HEAD_BYTES for n in names)
    rec = json.loads((spool / CYCLE / "cycle.json").read_text())

    res = first_states.one_pass(spool)
    assert (res["written"], res["errors"], res["not_final"]) == ([CYCLE], [], [])
    record, rows, raw = table(spool)
    assert raw.splitlines()[0].decode().split(",") == list(first_states.COLUMNS) == record["columns"]
    assert [r["file"] for r in rows] == names                                   # the cycle record's order
    first = rows[0]
    assert (first["cycle"], first["norad_id"], first["object_name"]) == ("abcdef123456", "100001", "STARLINK-38128")
    assert first["sha256"] == rec["files"][0]["sha256"]                         # the Merkle leaf, as recorded
    assert (first["created_utc"], first["start_utc"], first["stop_utc"], first["step_s"]) == (
        "2026-12-31T02:08:47Z", "2026-12-31T02:04:42Z", "2027-01-03T02:04:42Z", "60")
    assert (first["source"], first["cov_frame"], first["epoch_utc"]) == ("blend", "UVW", "2026-12-31T02:04:42.000Z")
    assert [first[c] for c in first_states.COLUMNS[12:18]] == STATE.split()     # the file's own text
    assert [first[f"c{i}"] for i in range(1, 22)] == " ".join(COV).split()
    assert [rows[1][c] for c in first_states.COLUMNS[12:18]] == other.split()
    assert (record["files"], record["rows"], record["unreadable"]) == (2, 2, [])
    assert record["table_sha256"] == hashlib.sha256(raw).hexdigest() and record["table_bytes"] == len(raw)
    assert (record["cycle"], record["merkle_root"], record["status"]) == (CYCLE, rec["merkle_root"], "complete")
    assert json.loads((spool / "first_states" / "run.json").read_text())["written"] == [CYCLE]
    assert not list((spool / "first_states").glob(".tmp_*"))


def test_a_file_that_does_not_fit_is_named_and_the_rest_are_kept(tmp_path, caplog):
    """Mutation: let the ValueError out of extract() and one odd file costs the whole cycle its table."""
    spool = tmp_path / "spool"
    files = spool / CYCLE / "files"
    good = write_file(files, 100001, "STARLINK-38128")
    odd = {write_file(files, 2, "B", line2="nonsense"): "line 2",
           write_file(files, 3, "C", cov=[COV[0], COV[1], " ".join(COV[2].split()[:6])]): "expected 21 covariance",
           write_file(files, 4, "D", state=STATE.replace("4739.0000000010", "x")): "could not convert",
           write_file(files, 5, "E", records=1, cov=COV[:2]): "7 whole lines",
           write_file(files, 6, "F", state=STATE.replace(" ", "\u00a0", 1)): "gzipped text",
           write_file(files, 8, "H", epoch="2026365020442.0005"): "not a time of the form",
           write_file(files, 9, "I", epoch="2026365020442.0000001"): "not a time of the form",
           write_file(files, 10, "J", epoch="2026366020442.000"): "not a time of the form",       # 2026 has 365 days
           write_file(files, 11, "K", epoch="2026365020442000"): "not a time of the form",
           write_file(files, 12, "L", epoch="2026365026042.000"): "not a time of the form"}
    make_cycle(spool, [good, *odd])
    not_gzip = "MEME_7_G_3650204_Operational_1482977100_UNCLASSIFIED.txt"       # stored as plain text: put on the record by hand
    (files / (not_gzip + ".gz")).write_bytes(b"created:2026-12-31 02:08:47 UTC\n" * 9)
    odd[not_gzip] = "gzipped text"
    path = spool / CYCLE / "cycle.json"
    rec = json.loads(path.read_text())
    path.write_text(json.dumps({**rec, "files": [*rec["files"], {"name": not_gzip, "sha256": "ab" * 32, "bytes": 288}]}))

    res = first_states.one_pass(spool)
    assert (res["written"], res["errors"]) == ([CYCLE], [])
    record, rows, _ = table(spool)
    assert [r["file"] for r in rows] == [good] and (record["files"], record["rows"]) == (12, 1)
    assert [u["name"] for u in record["unreadable"]] == list(odd)
    for u in record["unreadable"]:
        assert odd[u["name"]] in u["error"] and u["name"] in u["error"], u
    assert sum(1 for r in caplog.records if r.levelname == "ERROR") == 11


def test_a_recorded_file_missing_from_the_disk_fails_the_cycle_and_it_is_tried_again(tmp_path):
    """The shipper frees a cycle's files a day after it was first seen. A table made while they are going
    would look whole and hold half of them.

    Mutation: skip a missing file instead of raising and a short table is written and never made again."""
    spool = tmp_path / "spool"
    names = [write_file(spool / CYCLE / "files", n, f"S-{n}") for n in (1, 2, 3)]
    make_cycle(spool, names)
    gone = spool / CYCLE / "files" / (names[1] + ".gz")
    kept = gone.read_bytes()
    gone.unlink()
    res = first_states.one_pass(spool)
    assert res["written"] == [] and res["errors"] == [{
        "cycle": CYCLE, "error": f"RuntimeError: 1 of 3 recorded files are not on the disk, the first {names[1]}"}]
    assert sorted(p.name for p in (spool / "first_states").iterdir()) == ["run.json"]
    gone.write_bytes(kept)
    assert first_states.one_pass(spool)["written"] == [CYCLE] and table(spool)[0]["rows"] == 3


def test_a_cycle_waits_until_it_is_final_and_is_made_again_when_it_gains_files(tmp_path, monkeypatch):
    """The watcher pulls a gapped cycle again while its manifest is current, so a table made from the
    gapped record can fall behind it.

    Mutation: drop the status check from one_pass, or the fingerprint from current(), and this fails."""
    spool = tmp_path / "spool"
    files = spool / CYCLE / "files"
    names = [write_file(files, n, f"S-{n}") for n in (1, 2, 3)]
    late = files / (names[2] + ".gz")
    late.rename(tmp_path / "late.gz")
    path = spool / CYCLE / "cycle.json"

    def record(**changes) -> None:
        make_cycle(spool, names)                     # records the files that are on the disk
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    for status in ("in-progress", "interrupted", "error"):
        record(status=status, merkle_root=None)
        res = first_states.one_pass(spool)
        assert (res["written"], res["not_final"], res["errors"]) == ([], [CYCLE], []), status
    record(status="gaps", merkle_root=None)
    assert first_states.one_pass(spool)["written"] == [CYCLE]
    assert (table(spool)[0]["rows"], table(spool)[0]["status"]) == (2, "gaps")
    (tmp_path / "late.gz").rename(late)
    record()
    assert first_states.one_pass(spool)["written"] == [CYCLE]
    assert (table(spool)[0]["rows"], table(spool)[0]["status"]) == (3, "complete")

    (spool / "first_states" / f"first_{CYCLE[6:]}.csv.gz").unlink()           # a record with no table is not a table
    assert first_states.one_pass(spool)["written"] == [CYCLE]
    monkeypatch.setattr(first_states, "extract", lambda *a: pytest.fail("made twice"))
    res = first_states.one_pass(spool)
    assert (res["written"], res["kept"], res["no_files"]) == ([], 1, 0)
    shutil.rmtree(files)                             # shipped and freed: the table stands
    res = first_states.one_pass(spool)
    assert (res["kept"], res["no_files"], res["errors"]) == (1, 0, [])
    make_cycle(spool, [], "cycle_000000000009")      # freed before any table was made: counted, not hidden
    (spool / "cycle_000000000009" / "files").mkdir()
    assert first_states.one_pass(spool)["no_files"] == 1
    (spool / "first_states" / f"first_{CYCLE[6:]}.csv.gz").unlink()           # a record whose table has gone needs a restore too
    res = first_states.one_pass(spool)
    assert (res["kept"], res["no_files"]) == (0, 2)


def test_a_record_that_changes_while_its_files_are_read_gets_no_table_this_pass(tmp_path, monkeypatch):
    """The watcher pulls a gapped cycle again and puts new files over the old, so rows read meanwhile can
    carry the digest of the file that was there before.

    Mutation: drop the second look at cycle.json from extract() and the table is written."""
    spool = tmp_path / "spool"
    names = [write_file(spool / CYCLE / "files", n, f"S-{n}") for n in (1, 2)]
    make_cycle(spool, names)
    path = spool / CYCLE / "cycle.json"
    settled = path.read_text()
    real = first_states.first_row

    def pulled_again(cycle12, f, lines):
        path.write_text(json.dumps({**json.loads(settled), "status": "in-progress"}))
        return real(cycle12, f, lines)

    monkeypatch.setattr(first_states, "first_row", pulled_again)
    res = first_states.one_pass(spool)
    assert res["written"] == [] and "changed while" in res["errors"][0]["error"]
    assert sorted(p.name for p in (spool / "first_states").iterdir()) == ["run.json"]
    monkeypatch.setattr(first_states, "first_row", real)
    path.write_text(settled)
    assert first_states.one_pass(spool)["written"] == [CYCLE]


def test_an_old_record_never_vouches_for_the_table_that_replaces_its_own(tmp_path, monkeypatch):
    """A table is written, then its record. Between the two the record on the disk is the old one, with the
    old table's digest and row count, and the shipper copies whatever pair it finds.

    Mutation: leave the old record in place while the new table is written and this fails."""
    spool = tmp_path / "spool"
    files = spool / CYCLE / "files"
    names = [write_file(files, 1, "S-1"), write_file(files, 2, "S-2")]
    make_cycle(spool, names)
    assert first_states.one_pass(spool)["written"] == [CYCLE]
    write_file(files, 2, "S-2", state="-9.0000000000 8.0000000000 7.0000000000 0.6000000000 0.5000000000 0.4000000000")
    make_cycle(spool, names)                          # the record now names new bytes for the second file
    real = first_states.write_atomic

    def disk_full_at_the_record(path, data):
        if path.name == f"first_{CYCLE[6:]}.json":
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(first_states, "write_atomic", disk_full_at_the_record)
    assert [e["cycle"] for e in first_states.one_pass(spool)["errors"]] == [CYCLE]
    assert not (spool / "first_states" / f"first_{CYCLE[6:]}.json").exists()
    monkeypatch.setattr(first_states, "write_atomic", real)
    assert first_states.one_pass(spool)["written"] == [CYCLE] and table(spool)[0]["rows"] == 2


def test_the_tables_can_be_written_outside_the_spool(tmp_path):
    spool, out = tmp_path / "spool", tmp_path / "elsewhere"
    make_cycle(spool, [write_file(spool / CYCLE / "files", 1, "S-1")])
    assert first_states.main(["--spool", str(spool), "--out", str(out)]) == 0
    assert table(spool, out=out)[0]["rows"] == 1 and not (spool / "first_states").exists()


def test_the_scorer_takes_first_states_on_every_pass_and_fails_when_they_fail(tmp_path):
    """score/run.py is what the server runs, so the extractor is only real if that calls it.

    Mutation: delete the first_states.one_pass call from run.main, or drop its errors from the exit code,
    and this fails."""
    spool = tmp_path / "spool"
    l1, l2 = tle("25544")
    make_cycle(spool, [write_meme(spool / CYCLE / "files", 25544, "STARLINK-1", l1, l2)])
    set_first_seen(spool, CYCLE, T0)
    make_snapshot(spool, [gp_row(25544, "STARLINK-1", l1, l2)], stamp=utc(T0 - timedelta(hours=1)).replace("-", "").replace(":", ""))
    once = ["--spool", str(spool), "--once", "--workers", "1", "--eval-step-min", "60"]
    assert run.main(once) == 0
    assert (spool / "score" / f"visibility_{CYCLE[6:]}.json").exists()
    record, rows, _ = table(spool)
    assert record["rows"] == 1 and rows[0]["object_name"] == "STARLINK-1" and rows[0]["epoch_utc"] == "2026-09-02T09:10:42.000Z"

    broken = "cycle_000000000002"                    # nothing to score, and a recorded file is not on the disk
    name = write_file(spool / broken / "files", 1, "S-1")
    make_cycle(spool, [name], broken)
    (spool / broken / "files" / (name + ".gz")).rename(spool / broken / "files" / "another.gz")
    rec = spool / broken / "cycle.json"
    rec.write_text(json.dumps({**json.loads(rec.read_text()), "status": "gaps", "merkle_root": None}))
    assert run.main(once) == 1
    assert json.loads((spool / "score" / "run.json").read_text())["errors"] == []
    assert [e["cycle"] for e in json.loads((spool / "first_states" / "run.json").read_text())["errors"]] == [broken]
def test_a_table_is_made_again_when_the_recorded_files_change_and_their_number_does_not(tmp_path):
    """A gapped cycle pulled again can gain one file and lose another, or get a file with new bytes.

    Mutation: compare the number of files in current() instead of their names and digests, and the old
    row stays."""
    spool = tmp_path / "spool"
    files = spool / CYCLE / "files"
    a, b = write_file(files, 1, "S-1"), write_file(files, 2, "S-2")
    path = spool / CYCLE / "cycle.json"

    def record(*names: str) -> None:
        make_cycle(spool, [a, b])
        rec = json.loads(path.read_text())
        path.write_text(json.dumps({**rec, "status": "gaps", "merkle_root": None,
                                    "files": [f for f in rec["files"] if f["name"] in names]}))

    record(a)
    assert first_states.one_pass(spool)["written"] == [CYCLE] and [r["file"] for r in table(spool)[1]] == [a]
    record(b)                                          # still one file on the record, and a different one
    assert first_states.one_pass(spool)["written"] == [CYCLE] and [r["file"] for r in table(spool)[1]] == [b]
    other = "-9.0000000000 8.0000000000 7.0000000000 0.6000000000 0.5000000000 0.4000000000"
    write_file(files, 2, "S-2", state=other)           # the same name with new bytes, so a new digest
    record(b)
    assert first_states.one_pass(spool)["written"] == [CYCLE]
    assert [table(spool)[1][0][c] for c in first_states.COLUMNS[12:18]] == other.split()
    assert first_states.one_pass(spool)["written"] == []
