"""Behavioural tests for archive/supgp_pull.py against a fake CelesTrak: the directory is asked first and
the file downloaded once per update, compressed and never redirected; the raw bytes hash to the record;
a pass that comes too soon asks nothing; and an answer that is not HTTP 200 stops the puller the way
CelesTrak's usage policy asks a machine to stop."""
from __future__ import annotations

import gzip
import hashlib
import http.server
import json
import socketserver
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import supgp_pull  # noqa: E402
from test_poll import CONTACT  # noqa: E402

HEAD = "OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,NORAD_CAT_ID,RMS,DATA_SOURCE"


def table(*ids: int) -> bytes:
    """CRLF line ends and a last line that ends, as CelesTrak serves it (probe P12)."""
    rows = [f"STARLINK-{n},2026-160A,2026-12-31T0{i}:24:42.000019,15.30393308,{n},0.223,SpaceX-E" for i, n in enumerate(ids)]
    return ("\r\n".join([HEAD, *rows]) + "\r\n").encode()


class FakeCelesTrak:
    """The two queries the puller makes. `status` maps a path prefix to the code it answers with."""

    def __init__(self, body: bytes | None = None, mtime: str = "2026 Dec 31 11:42:12 UTC"):
        self.body = table(100001, 100002, 44713) if body is None else body
        self.mtime, self.status, self.listed, self.cut_short = mtime, {}, True, False
        self.asked: list[str] = []
        self.headers: list[dict] = []
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", **headers):
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                fake.asked.append(self.path)
                fake.headers.append(dict(self.headers))
                code = next((c for p, c in fake.status.items() if self.path.startswith(p)), 200)
                if code in (301, 302):
                    self._send(code, b"moved", Location="/elsewhere.php")
                elif code != 200 and fake.cut_short:         # says 60 bytes are coming, sends 9 and hangs up
                    self.send_response(code)
                    self.send_header("Content-Length", "60")
                    self.end_headers()
                    self.wfile.write(b"You have ")
                    self.close_connection = True
                elif code != 200:
                    self._send(code, b"You have exceeded the limit for this file. Wait two hours.")
                elif self.path == "/jsonDir.php":
                    names = ["oneweb.csv"] + (["starlink.csv"] if fake.listed else [])
                    self._send(200, json.dumps([{"FILE_NAME": n, "FILE_SIZE": len(fake.body), "FILE_MTIME": fake.mtime}
                                                for n in names]).encode(), Content_Type="application/json")
                elif self.path == "/sup-gp.php?FILE=starlink&FORMAT=csv":
                    if "gzip" in self.headers.get("Accept-Encoding", ""):
                        self._send(200, gzip.compress(fake.body), Content_Encoding="gzip")
                    else:
                        self._send(200, fake.body)
                else:
                    self._send(404)

        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def downloads(self) -> int:
        return sum(1 for p in self.asked if p.startswith("/sup-gp.php"))

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def ct():
    fake = FakeCelesTrak()
    yield fake
    fake.close()


def smain(spool: Path, base: str, *extra) -> int:
    """One pass with no minimum interval, so a test can make several in a row."""
    return supgp_pull.main(["--spool", str(spool), "--base", base, "--contact", CONTACT, "--once",
                            "--min-interval", "0", *extra])


def snaps(spool: Path) -> list[Path]:
    return sorted(p for p in (spool / "supgp").glob("*") if p.is_dir())


def test_an_update_is_recorded_hashed_and_downloaded_once(tmp_path, ct):
    """Mutation: drop the FILE_MTIME comparison from download() and the second pass downloads again; hash the
    transfer instead of the body and the digest is not the table's."""
    spool = tmp_path / "spool"
    assert smain(spool, ct.base) == 0
    (snap,) = snaps(spool)
    rec = json.loads((snap / "record.json").read_text())
    raw = gzip.open(snap / "starlink.csv.gz", "rb").read()
    assert raw == ct.body and hashlib.sha256(raw).hexdigest() == rec["sha256"] and len(raw) == rec["bytes"]
    assert snap.name.endswith(rec["sha256"][:12])
    assert (rec["rows"], rec["file"], rec["columns"]) == (3, "starlink", HEAD.split(","))
    assert rec["epoch_min"].startswith("2026-12-31T00") and rec["epoch_max"].startswith("2026-12-31T02")
    assert rec["directory"] == {"FILE_NAME": "starlink.csv", "FILE_SIZE": len(ct.body), "FILE_MTIME": ct.mtime}
    assert ct.asked == ["/jsonDir.php", "/sup-gp.php?FILE=starlink&FORMAT=csv"]       # the directory first, CSV asked for
    assert all("gzip" in h["Accept-Encoding"] and CONTACT in h["User-Agent"] for h in ct.headers)

    assert smain(spool, ct.base) == 0                 # the same update: the directory is asked, the file is not
    assert ct.asked.count("/jsonDir.php") == 2 and ct.downloads() == 1 and len(snaps(spool)) == 1

    ct.mtime, ct.body = "2026 Dec 31 13:44:02 UTC", table(100001, 100002, 44713, 100300)
    assert smain(spool, ct.base) == 0                 # a new update is downloaded and kept beside the first
    assert ct.downloads() == 2 and len(snaps(spool)) == 2

    ct.mtime = "2026 Dec 31 15:40:51 UTC"
    assert smain(spool, ct.base) == 0                 # a new time on the same bytes: downloaded, not stored twice
    assert ct.downloads() == 3 and len(snaps(spool)) == 2


def test_a_pass_that_comes_too_soon_asks_nothing(tmp_path, ct):
    """The timer and a start by hand can both come early; CelesTrak asks for two hours between requests.

    Mutation: drop the interval check from snapshot() and the second pass asks the directory again."""
    spool = tmp_path / "spool"
    run = ["--spool", str(spool), "--base", ct.base, "--contact", CONTACT, "--once"]
    assert supgp_pull.main(run) == 0
    assert supgp_pull.main(run) == 0
    assert ct.asked == ["/jsonDir.php", "/sup-gp.php?FILE=starlink&FORMAT=csv"]
    state = spool / "supgp" / "state.json"
    old = json.loads(state.read_text())
    state.write_text(json.dumps({**old, "asked_utc": "2026-12-31T00:00:00Z"}))
    assert supgp_pull.main(run) == 0
    assert ct.asked.count("/jsonDir.php") == 2          # two hours on, it asks again


@pytest.mark.parametrize("path, code", [("/sup-gp.php", 403), ("/jsonDir.php", 404), ("/jsonDir.php", 301),
                                        ("/sup-gp.php", 302), ("/jsonDir.php", 429)])
def test_an_answer_that_is_not_200_stops_the_puller_until_someone_has_looked(tmp_path, ct, path, code):
    """CelesTrak's policy: a machine stops on any answer that is not HTTP 200 and reports it to a person.

    Mutation: follow redirects, or drop the STOPPED.json check from snapshot(), and this fails."""
    spool = tmp_path / "spool"
    ct.status[path] = code
    assert smain(spool, ct.base) == 1
    asked = list(ct.asked)
    assert asked[-1].startswith(path) and "/elsewhere.php" not in asked and not snaps(spool)
    stop = json.loads((spool / "supgp" / "STOPPED.json").read_text())
    assert stop["status"] == code and stop["url"].startswith(ct.base + path)
    assert code in (301, 302) or "exceeded the limit" in stop["body"]         # what the answer said is kept for the person
    assert str(code) in json.loads((spool / "supgp" / "state.json").read_text())["last_error"]

    ct.status.clear()
    assert smain(spool, ct.base) == 1 and ct.asked == asked                   # healthy again, and still nothing is asked
    (spool / "supgp" / "STOPPED.json").unlink()
    assert smain(spool, ct.base) == 0 and len(snaps(spool)) == 1


@pytest.mark.parametrize("path", ["/jsonDir.php", "/sup-gp.php"])
def test_a_server_in_trouble_ends_the_pass_and_is_asked_again_later(tmp_path, ct, path):
    """A 500 or 503 asks for 15 minutes of quiet, not for a person: the pass ends and the next one asks.

    Mutation: go on to the download after a 503 on the directory and this fails."""
    spool = tmp_path / "spool"
    ct.status[path] = 503
    assert smain(spool, ct.base) == 1
    assert ct.asked[-1].startswith(path) and len(ct.asked) == (1 if path == "/jsonDir.php" else 2)
    assert not (spool / "supgp" / "STOPPED.json").exists() and not snaps(spool)
    assert "503" in json.loads((spool / "supgp" / "state.json").read_text())["last_error"]
    ct.status.clear()
    assert smain(spool, ct.base) == 0 and len(snaps(spool)) == 1
    assert json.loads((spool / "supgp" / "state.json").read_text())["last_error"] is None


@pytest.mark.parametrize("body", [b"<html>maintenance</html>", (HEAD + "\r\n").encode(), b"A,B\r\n1,2\r\n",
                                  (HEAD + "\r\nSTARLINK-1,2026-160A\r\n").encode(), b"\xff\xfe\x00",
                                  table(100001)[:-2] + b",one field too many\r\n"])
def test_a_body_that_is_not_the_table_is_refused_and_not_downloaded_twice(tmp_path, body):
    """Mutation: record the update as downloaded only after the body is accepted, and the second pass asks
    for the same update again; drop the field count from describe() and the last body is stored."""
    ct = FakeCelesTrak(body=body)
    try:
        spool = tmp_path / "spool"
        assert smain(spool, ct.base) == 1
        assert not snaps(spool) and not (spool / "supgp" / "STOPPED.json").exists()
        assert smain(spool, ct.base) == 0 and ct.downloads() == 1
    finally:
        ct.close()


def test_a_file_the_directory_does_not_list_is_not_asked_for(tmp_path, ct):
    spool = tmp_path / "spool"
    ct.listed = False
    assert smain(spool, ct.base) == 1
    assert ct.asked == ["/jsonDir.php"] and not snaps(spool)


def test_missing_contact_is_refused(tmp_path, ct, monkeypatch):
    monkeypatch.delenv("EPHEMERA_CONTACT", raising=False)
    assert supgp_pull.main(["--spool", str(tmp_path / "spool"), "--base", ct.base, "--once"]) == 5
    assert ct.asked == []
def test_a_refusal_whose_body_breaks_off_still_stops_the_puller(tmp_path, ct):
    """The status line is the refusal; what follows it is only for the person who reads it.

    Mutation: let requests read the whole body before the status is looked at, and a 403 that breaks off is
    an error for one pass and is asked again."""
    spool = tmp_path / "spool"
    ct.status["/sup-gp.php"] = 403
    ct.cut_short = True
    assert smain(spool, ct.base) == 1
    stop = json.loads((spool / "supgp" / "STOPPED.json").read_text())
    assert stop["status"] == 403 and "could not be read" in stop["body"]


def test_a_snapshot_is_not_in_the_spool_until_it_is_whole(tmp_path, ct, monkeypatch):
    """The shipper copies everything under supgp/<snapshot>/ every 30 minutes, into a bucket that keeps
    every version, so a snapshot that can be seen there half written would be kept half written.

    Mutation: write the gzip and the record straight into the snapshot directory and this fails."""
    spool = tmp_path / "spool"
    seen = []
    real = supgp_pull.poll.write_json_atomic

    def watching(path, obj):
        if path.name == "record.json":                  # the last thing written into a snapshot
            seen.append(sorted(p.relative_to(spool).as_posix() for p in spool.glob("supgp/*/*")))
        real(path, obj)

    monkeypatch.setattr(supgp_pull.poll, "write_json_atomic", watching)
    assert smain(spool, ct.base) == 0
    assert seen == [[]], seen                           # nothing there for the shipper's pattern to match
    (snap,) = snaps(spool)
    assert sorted(p.name for p in snap.iterdir()) == ["record.json", "starlink.csv.gz"]
    assert sorted(p.name for p in (spool / "supgp").iterdir()) == [snap.name, "state.json"]
    assert not list(spool.glob("supgp.staging/*"))


def test_an_update_that_could_not_be_kept_is_asked_for_again(tmp_path, ct, monkeypatch):
    """A full disk loses the update, and the next directory answer would say nothing has changed.

    Mutation: leave the update marked as downloaded when keeping it failed, and the second pass is clean
    with no snapshot."""
    spool = tmp_path / "spool"
    real = supgp_pull.gzip.open
    monkeypatch.setattr(supgp_pull.gzip, "open", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    assert smain(spool, ct.base) == 1 and not snaps(spool)
    assert "No space left" in json.loads((spool / "supgp" / "state.json").read_text())["last_error"]
    monkeypatch.setattr(supgp_pull.gzip, "open", real)
    assert smain(spool, ct.base) == 0 and len(snaps(spool)) == 1 and ct.downloads() == 2


def test_an_update_lost_to_a_failed_read_of_the_last_snapshot_is_asked_for_again(tmp_path, ct, monkeypatch):
    """Mutation: roll the mark back only when writing the snapshot fails, and the third pass is clean with
    the second update never kept."""
    spool = tmp_path / "spool"
    assert smain(spool, ct.base) == 0
    ct.mtime, ct.body = "2026 Dec 31 13:44:02 UTC", table(100001, 100300)
    real = supgp_pull.latest_sha
    monkeypatch.setattr(supgp_pull, "latest_sha", lambda root: (_ for _ in ()).throw(OSError(5, "Input/output error")))
    assert smain(spool, ct.base) == 1 and len(snaps(spool)) == 1
    monkeypatch.setattr(supgp_pull, "latest_sha", real)
    assert smain(spool, ct.base) == 0 and len(snaps(spool)) == 2 and ct.downloads() == 3


def test_a_refused_update_is_counted_for_good(tmp_path, monkeypatch):
    """An update whose body was not the table is never asked for again, so it is a gap in what is kept, and
    the count of such gaps has to outlast the next good pass.

    Mutation: drop the entry added to state["lost"] in lose() and this fails."""
    ct = FakeCelesTrak(body=b"<html>maintenance</html>")
    try:
        spool = tmp_path / "spool"
        assert smain(spool, ct.base) == 1
        ct.mtime, ct.body = "2026 Dec 31 13:44:02 UTC", table(100001)
        assert smain(spool, ct.base) == 0 and len(snaps(spool)) == 1
        state = json.loads((spool / "supgp" / "state.json").read_text())
        (gap,) = state["lost"]
        assert gap["file_mtime"] == "2026 Dec 31 11:42:12 UTC" and "not a SupGP table" in gap["why"] and gap["utc"]
        assert state["last_error"] is None
    finally:
        ct.close()


def test_an_update_replaced_before_it_could_be_kept_is_counted_and_one_still_there_is_not(tmp_path, ct):
    """The directory showed an update, the download failed, and two hours on CelesTrak has a newer one.

    Mutation: drop the pending check from download() and the update that was never kept leaves no trace."""
    spool = tmp_path / "spool"
    state = spool / "supgp" / "state.json"
    ct.status["/sup-gp.php"] = 503
    assert smain(spool, ct.base) == 1
    ct.status.clear()
    assert smain(spool, ct.base) == 0 and len(snaps(spool)) == 1          # still the current one: kept, nothing lost
    assert "lost" not in json.loads(state.read_text())
    ct.status["/sup-gp.php"], ct.mtime, ct.body = 503, "2026 Dec 31 13:44:02 UTC", table(100001, 100300)
    assert smain(spool, ct.base) == 1
    ct.status.clear()
    ct.mtime, ct.body = "2026 Dec 31 15:40:51 UTC", table(100001, 100300, 100400)
    assert smain(spool, ct.base) == 0 and len(snaps(spool)) == 2
    (gap,) = json.loads(state.read_text())["lost"]
    assert gap["file_mtime"] == "2026 Dec 31 13:44:02 UTC" and "replaced" in gap["why"]


def test_a_snapshot_kept_just_before_the_state_could_be_written_is_not_called_lost_or_asked_for_again(tmp_path, ct, monkeypatch):
    """The snapshot is moved into place, then state.json is written. A full disk or a kill between the two
    leaves a state that still calls the update pending.

    Mutation: drop the look at the newest snapshot from download() and the second pass downloads the same
    update again, or counts it lost once CelesTrak has moved on."""
    spool = tmp_path / "spool"
    state = spool / "supgp" / "state.json"
    real = supgp_pull.poll.write_json_atomic
    writes = []

    def full_after_the_snapshot(path, obj):
        writes.append(path.name)
        if path.name == "state.json" and "record.json" in writes:
            raise OSError(28, "No space left on device")
        real(path, obj)

    monkeypatch.setattr(supgp_pull.poll, "write_json_atomic", full_after_the_snapshot)
    assert smain(spool, ct.base) == 1 and len(snaps(spool)) == 1
    assert json.loads(state.read_text())["pending_mtime"] == ct.mtime        # what the disk was left saying
    monkeypatch.setattr(supgp_pull.poll, "write_json_atomic", real)
    assert smain(spool, ct.base) == 0 and ct.downloads() == 1                # the same update: not asked for twice
    ct.mtime, ct.body = "2026 Dec 31 13:44:02 UTC", table(100001, 100300)
    monkeypatch.setattr(supgp_pull.poll, "write_json_atomic", full_after_the_snapshot)
    writes.clear()
    assert smain(spool, ct.base) == 1 and len(snaps(spool)) == 2
    monkeypatch.setattr(supgp_pull.poll, "write_json_atomic", real)
    ct.mtime, ct.body = "2026 Dec 31 15:40:51 UTC", table(100001, 100300, 100400)
    assert smain(spool, ct.base) == 0 and len(snaps(spool)) == 3
    assert "lost" not in json.loads(state.read_text())                       # CelesTrak moved on, and nothing was lost


def test_the_two_hours_count_from_the_download_and_cannot_be_shortened_against_celestrak(tmp_path, ct, monkeypatch):
    """Mutation: leave asked_utc at the time the directory was asked and the first half fails; drop the
    refusal from main() and the second half asks celestrak.org."""
    spool = tmp_path / "spool"
    ticks = iter(f"2026-12-31T13:{m:02d}:00Z" for m in range(60))
    monkeypatch.setattr(supgp_pull.poll, "utc_now", lambda: next(ticks))
    at_download = []
    real = supgp_pull.ask

    def asking(session, url):
        if "sup-gp.php" in url:
            at_download.append(json.loads((spool / "supgp" / "state.json").read_text())["asked_utc"])
        return real(session, url)

    monkeypatch.setattr(supgp_pull, "ask", asking)
    assert smain(spool, ct.base) == 0
    assert at_download == ["2026-12-31T13:01:00Z"]      # on the disk before the request, later than the pass began
    monkeypatch.setattr(supgp_pull.requests.Session, "get", lambda *a, **k: pytest.fail("asked the real CelesTrak"))
    real_site = ["--spool", str(tmp_path / "other"), "--contact", CONTACT, "--once"]
    assert supgp_pull.main([*real_site, "--min-interval", "60"]) == 5
    assert supgp_pull.main([*real_site, "--min-interval", "nan"]) == 5
    for same in ("https://celestrak.org:443/NORAD/elements/supplemental", "https://CelesTrak.org/NORAD/elements/supplemental/",
                 "https://www.celestrak.org/NORAD/elements/supplemental", "https://celestrak.org./NORAD/elements/supplemental"):
        assert supgp_pull.main([*real_site, "--base", same, "--min-interval", "0"]) == 5, same
