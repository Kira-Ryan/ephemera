"""Behavioural tests for archive/ship.py against an in-memory S3 (moto), driven through main()
over real cycles built by poll.main. The guard is monkeypatched to a fake personal identity; the
real guard has its own tests. What must hold: a finished cycle's tar lands in DEEP_ARCHIVE with
its SHA-256 in metadata and is verified before being marked shipped; records sit beside it in
STANDARD and re-sync when they change; local files survive until --keep-days; an unshipped or
in-flight cycle is never deleted; a verification failure is recorded, not hidden."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import EndpointConnectionError
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra"))
import poll  # noqa: E402
import ship  # noqa: E402
import guard  # noqa: E402
from test_poll import CONTACT, Feed, build_site, run  # noqa: E402

BUCKET = "ephemera-test-raw"


@pytest.fixture
def s3(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setattr(guard, "enforce", lambda *a, **k: {"profile": "test", "account": "111111111111"})
    with mock_aws():
        c = boto3.client("s3", region_name="eu-west-1")
        c.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "eu-west-1"})
        yield c


@pytest.fixture
def cycle(tmp_path):
    site, names = build_site(tmp_path)
    feed = Feed(site, names)
    spool = tmp_path / "spool"
    rc, rec, cyc = run(feed, spool)
    assert rc == 0
    (cyc / "witness.json").write_text(json.dumps({"ots": {"stamped_utc": poll.utc_now()}, "wayback": {}}))
    yield feed, spool, rec, cyc
    feed.close()


def smain(spool: Path, *extra) -> int:
    return ship.main(["--spool", str(spool), "--bucket", BUCKET, "--region", "eu-west-1",
                      "--part-size-mb", "5", "--once", *extra])


def test_finished_cycle_ships_verified_with_records_beside_it(s3, cycle):
    _, spool, rec, cyc = cycle
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    key = f"cycles/{cyc.name[6:]}/files.tar"
    assert state["shipped"]["key"] == key and state["error"] is None
    head = s3.head_object(Bucket=BUCKET, Key=key)
    assert head["StorageClass"] == "DEEP_ARCHIVE"
    assert head["ContentLength"] == state["shipped"]["bytes"]
    assert head["Metadata"]["sha256"] == state["shipped"]["sha256"]
    assert head["Metadata"]["merkle_root"] == rec["merkle_root"]
    # A Deep Archive object cannot be read until restored (moto enforces this like AWS does); this
    # is the verifier's path: restore, read, compare with the recorded SHA-256.
    s3.restore_object(Bucket=BUCKET, Key=key,
                      RestoreRequest={"Days": 1, "GlacierJobParameters": {"Tier": "Bulk"}})
    body = s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    assert hashlib.sha256(body).hexdigest() == state["shipped"]["sha256"]
    tar_path = spool / "outbox" / f"{cyc.name}.tar.check"
    tar_path.write_bytes(body)
    with tarfile.open(tar_path) as tar:
        names = set(tar.getnames())
    assert {f"{cyc.name}/files/{n}.gz" for n in [f["name"] for f in rec["files"]]} <= names
    assert f"{cyc.name}/cycle.json" in names and f"{cyc.name}/root.txt" in names
    for name in ("cycle.json", "root.txt", "witness.json", "MANIFEST.txt"):
        assert s3.head_object(Bucket=BUCKET, Key=f"cycles/{cyc.name[6:]}/{name}").get("StorageClass", "STANDARD") == "STANDARD"
    assert not (spool / "outbox" / f"{cyc.name}.tar").exists()      # outbox tar removed after verify
    assert (cyc / "files").exists() and not state.get("local_files_deleted_utc")  # too young to delete


def test_records_resync_when_they_change_and_tar_is_not_reuploaded(s3, cycle):
    _, spool, rec, cyc = cycle
    assert smain(spool) == 0
    first = json.loads((cyc / "ship.json").read_text())
    (cyc / "witness.json").write_text(json.dumps({"ots": {"attested": {"block_height": 964904}}, "wayback": {}}))
    assert smain(spool) == 0
    second = json.loads((cyc / "ship.json").read_text())
    assert second["shipped"] == first["shipped"]                     # no second upload
    assert second["records"]["witness.json"] != first["records"]["witness.json"]
    body = s3.get_object(Bucket=BUCKET, Key=f"cycles/{cyc.name[6:]}/witness.json")["Body"].read()
    assert b"964904" in body


def test_local_files_deleted_only_after_keep_days(s3, cycle):
    """Mutation: drop the age check -> files vanish on the first pass, red."""
    _, spool, rec, cyc = cycle
    assert smain(spool) == 0
    assert (cyc / "files").exists()
    r = json.loads((cyc / "cycle.json").read_text())
    r["first_seen_utc"] = (datetime.now(timezone.utc) - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (cyc / "cycle.json").write_text(json.dumps(r))
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert not (cyc / "files").exists() and state["local_files_deleted_utc"]
    assert (cyc / "cycle.json").exists() and (cyc / "root.txt").exists()   # records stay local forever


def test_gapped_cycle_ships_but_in_progress_does_not(s3, tmp_path, monkeypatch):
    site, names = build_site(tmp_path)
    feed = Feed(site, names)
    try:
        (site / "MANIFEST.txt").write_text("\n".join(names + ["MEME_0_GONE_0_Operational_0_UNCLASSIFIED.txt"]) + "\n")
        monkeypatch.setattr(poll, "BACKOFF_S", 0.0)
        spool = tmp_path / "spool"
        rc, rec, gap = run(feed, spool)
        assert rc == 2
        prog = spool / "cycle_000000000000"
        (prog / "files").mkdir(parents=True)
        (prog / "cycle.json").write_text(json.dumps({"cycle": prog.name, "status": "in-progress",
                                                    "first_seen_utc": poll.utc_now(), "files": []}))
        assert smain(spool) == 0
        assert json.loads((gap / "ship.json").read_text())["shipped"]["key"].endswith("/files.tar")
        assert not (prog / "ship.json").exists()
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET)["Contents"]]
        assert not any(k.startswith("cycles/000000000000") for k in keys)
    finally:
        feed.close()


def test_verification_failure_is_recorded_and_nothing_is_marked_shipped(s3, cycle, monkeypatch):
    _, spool, rec, cyc = cycle
    real_head = s3.head_object

    def lying_head(**kw):
        h = real_head(**kw)
        if kw["Key"].endswith("files.tar"):
            h["ContentLength"] = h["ContentLength"] - 1
        return h

    monkeypatch.setattr(s3, "head_object", lying_head)
    monkeypatch.setattr(boto3, "client", lambda *a, **k: s3)
    assert smain(spool) == 1
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"] is None and "size mismatch" in state["error"]
    assert (cyc / "files").exists()
    assert (spool / "outbox" / f"{cyc.name}.tar").exists()          # kept for the retry


def test_max_cycles_bounds_uploads_per_pass(s3, cycle):
    """Mutation: ignore --max-cycles -> both cycles ship on pass 1, red."""
    feed, spool, rec, cyc1 = cycle
    extra = "MEME_9_STARLINK-9_1_Operational_1_UNCLASSIFIED.txt"
    (feed.site / extra).write_bytes(__import__("test_poll").make_file(9))
    (feed.site / "MANIFEST.txt").write_text("\n".join(feed.names + [extra]) + "\n")
    assert poll.main(["--base", feed.base, "--spool", str(spool), "--workers", "4",
                      "--contact", CONTACT, "--min-free-gb", "0"]) == 0
    assert smain(spool, "--max-cycles", "1") == 0
    shipped = [c for c in spool.glob("cycle_*") if (c / "ship.json").exists()
               and json.loads((c / "ship.json").read_text())["shipped"]]
    assert len(shipped) == 1
    assert smain(spool, "--max-cycles", "1") == 0
    shipped = [c for c in spool.glob("cycle_*") if (c / "ship.json").exists()
               and json.loads((c / "ship.json").read_text())["shipped"]]
    assert len(shipped) == 2


def test_guard_refusal_stops_everything_before_any_upload(s3, cycle, monkeypatch):
    _, spool, rec, cyc = cycle

    def refuse(*a, **k):
        raise guard.GuardRefused("guard: REFUSED - test")

    monkeypatch.setattr(guard, "enforce", refuse)
    with pytest.raises(guard.GuardRefused):
        smain(spool)
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)
    assert not (cyc / "ship.json").exists()


# --------------------------------------------------------------- audit, 6 Sep 2026


def test_a_healed_cycle_is_reshipped_not_left_incomplete_in_cold_storage(s3, cycle, monkeypatch):
    """A cycle can ship with gaps and be completed later by a resumed pull. The tar is written once
    and never refreshed, but the records beside it are re-synced, so cold storage ended up holding a
    tar missing the recovered file next to a cycle.json calling the cycle complete. Then the local
    files were deleted.

    Mutation: drop the tar_sha_of_files / reship logic and this goes red."""
    feed, spool, rec, cyc = cycle
    # ship it, then heal it: a file appears that the tar does not contain
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"]
    first_key = state["shipped"]["key"]

    def members(key):
        s3.restore_object(Bucket=BUCKET, Key=key,
                          RestoreRequest={"Days": 1, "GlacierJobParameters": {"Tier": "Bulk"}})
        body = s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()
        with tarfile.open(fileobj=io.BytesIO(body)) as t:
            return {m.name for m in t.getmembers() if "/files/" in m.name}

    before = members(first_key)

    raw = b"created: healed\n" + b"x" * 2000
    healed = cyc / "files" / "MEME_77_STARLINK-77_1_Operational_1_UNCLASSIFIED.txt.gz"
    healed.write_bytes(__import__("gzip").compress(raw))
    r = json.loads((cyc / "cycle.json").read_text())
    r["files"] = r["files"] + [{"name": healed.name[:-3],
                                "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}]
    r["files_recorded"] = len(r["files"])
    (cyc / "cycle.json").write_text(json.dumps(r))

    assert smain(spool) == 0
    after = members(first_key)
    assert len(after) == len(before) + 1, "the healed file never reached cold storage"
    assert any(healed.name in n for n in after)


def test_shipment_state_is_durable_before_anything_is_deleted(s3, cycle, monkeypatch):
    """Nothing may be destroyed before the upload that replaces it is recorded on disk.

    The failure this guards against is a chain, not a line: the outbox tar was deleted, retention
    deleted the local files in the same pass, and only then was ship.json written. A failure at that
    last step left a cycle with no local files and no record of having shipped, so the next pass
    packed what remained, which was the records alone, and uploaded that over the good object.

    Simulated by making every ship.json write fail. What must survive: the local files and the
    outbox tar, so that a later pass can finish rather than destroy.

    Mutation: move the durable write below `tar_path.unlink()` and this goes red, because with
    --keep-days 0 the retention step will already have deleted files/ by the time the write fails.
    """
    feed, spool, rec, cyc = cycle
    real_write = poll.write_json_atomic

    def refuse_ship_json(path, data):
        if Path(path).name == "ship.json":
            raise OSError("simulated failure writing ship.json")
        return real_write(path, data)

    monkeypatch.setattr(poll, "write_json_atomic", refuse_ship_json)
    with pytest.raises(OSError):
        smain(spool, "--keep-days", "0")

    assert (cyc / "files").exists() and any((cyc / "files").iterdir()), \
        "local files were deleted before the shipment was durably recorded"
    assert (spool / "outbox" / f"{cyc.name}.tar").exists(), \
        "the outbox tar was deleted before the shipment was durably recorded"

    monkeypatch.setattr(poll, "write_json_atomic", real_write)
    assert smain(spool, "--keep-days", "999") == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"] and state["shipped"]["files_count"] == len(rec["files"])
    s3.restore_object(Bucket=BUCKET, Key=state["shipped"]["key"],
                      RestoreRequest={"Days": 1, "GlacierJobParameters": {"Tier": "Bulk"}})
    body = s3.get_object(Bucket=BUCKET, Key=state["shipped"]["key"])["Body"].read()
    with tarfile.open(fileobj=io.BytesIO(body)) as t:
        stored = {m.name for m in t.getmembers() if "/files/" in m.name}
    assert len(stored) == len(rec["files"]), "cold storage holds a records-only tar"


def test_an_unfinished_cycle_does_not_consume_the_pass_budget(s3, cycle):
    """--max-cycles counted every unshipped directory, including ones that upload nothing, so an
    in-progress cycle sorting earlier by hash could block a finished one every pass, forever.

    Mutation: count attempts rather than uploads and this goes red."""
    feed, spool, rec, cyc = cycle
    blocked = spool / "cycle_000000000000"          # sorts first, and is still pulling
    (blocked / "files").mkdir(parents=True)
    (blocked / "cycle.json").write_text(json.dumps({
        "cycle": blocked.name, "manifest_sha256": "00" * 32, "first_seen_utc": poll.utc_now(),
        "status": "in-progress", "files_listed": 5, "files_recorded": 1, "files_failed": 0,
        "files_not_attempted": 4, "bytes_raw": 10, "merkle_root": None, "files": []}))
    assert smain(spool, "--max-cycles", "1") == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"], "the finished cycle was starved by an in-progress one"


def test_stored_files_are_verified_against_the_record_before_they_are_shipped(s3, cycle):
    """The shipper tarred whatever *.gz it found and checked only the upload's own size and the
    metadata it had just supplied. A locally corrupted file was archived as if it were the real
    thing, and the cycle was then marked shipped.

    Mutation: drop the pre-ship verification and this goes red."""
    feed, spool, rec, cyc = cycle
    r = json.loads((cyc / "cycle.json").read_text())
    victim = cyc / "files" / (r["files"][0]["name"] + ".gz")
    victim.write_bytes(__import__("gzip").compress(b"created: not the recorded bytes\n" + b"z" * 2000))
    assert smain(spool) == 1
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"] is None, "a corrupted cycle was marked shipped"
    assert "do not match the record" in (state["error"] or "")
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET, Prefix=f"cycles/{cyc.name[6:]}/files.tar")


def test_a_cycle_shipped_before_fingerprints_existed_is_adopted_not_reuploaded(s3, cycle):
    """Twenty-three cycles were already in cold storage when the tar-to-record binding was added.
    Re-uploading them all would cost days of uplink and the money to match, and treating the absence
    of a fingerprint as "stale" would do exactly that.

    The tar matches the record whenever the record was final before the upload, and both sides
    already record their times. Where that holds the fingerprint is adopted; where it does not, the
    cycle is re-shipped.

    Mutation: treat a missing fingerprint as stale and this goes red."""
    feed, spool, rec, cyc = cycle
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    key = state["shipped"]["key"]
    before = s3.head_object(Bucket=BUCKET, Key=key)["LastModified"]

    # rewind to the old shape: shipped, with no fingerprint, record final before the upload
    del state["shipped"]["files_fingerprint"]
    state["shipped"]["uploaded_utc"] = "2026-12-31T00:00:00Z"
    (cyc / "ship.json").write_text(json.dumps(state))
    r = json.loads((cyc / "cycle.json").read_text())
    r["finished_utc"] = "2026-01-01T00:00:00Z"
    (cyc / "cycle.json").write_text(json.dumps(r))

    assert smain(spool) == 0
    assert s3.head_object(Bucket=BUCKET, Key=key)["LastModified"] == before, "an intact cycle was re-uploaded"
    adopted = json.loads((cyc / "ship.json").read_text())
    assert adopted["shipped"]["files_fingerprint"] == ship.files_fingerprint(r), \
        "the fingerprint was not recorded, so the next pass has to guess again"

    # but a record that was still changing when the upload ran is not adoptable
    state = json.loads((cyc / "ship.json").read_text())
    del state["shipped"]["files_fingerprint"]
    state["shipped"]["uploaded_utc"] = "2026-01-01T00:00:00Z"
    (cyc / "ship.json").write_text(json.dumps(state))
    r["finished_utc"] = "2026-12-31T00:00:00Z"
    (cyc / "cycle.json").write_text(json.dumps(r))
    assert smain(spool) == 0
    reshipped = json.loads((cyc / "ship.json").read_text())["shipped"]
    assert reshipped["uploaded_utc"] != "2026-01-01T00:00:00Z", \
        "a cycle whose record was still changing at upload time was left unverified"
    assert reshipped["files_fingerprint"] == ship.files_fingerprint(r)


def test_a_cycle_another_host_already_shipped_is_adopted_not_uploaded_again(s3, cycle):
    """Two pollers pulling the same manifest produce the same cycle id and root (D10, P8), so a
    second host reaches a cycle the first already put in cold storage. A second upload would leave
    two byte-different versions under one key with contradicting digests. The shipper must read
    the object's own metadata, see the same root, and adopt it as its shipped state.

    Mutation: drop the adopt_remote call from ship_cycle and this fails on the version count."""
    _, spool, rec, cyc = cycle
    key = f"cycles/{cyc.name[6:]}/files.tar"
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    # what the first host left behind: some bytes, in DEEP_ARCHIVE, with this cycle's root
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"the first host's tar", StorageClass="DEEP_ARCHIVE",
                  Metadata={"sha256": "ab" * 32, "cycle": cyc.name, "merkle_root": rec["merkle_root"]})
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"]["key"] == key and state["shipped"]["sha256"] == "ab" * 32
    assert state["shipped"]["adopted_from_remote_utc"] and state["error"] is None
    assert state["shipped"]["files_fingerprint"] == ship.files_fingerprint(rec)
    versions = s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", [])
    assert len(versions) == 1, "a second version was uploaded over the existing cold copy"
    # a DEEP_ARCHIVE body cannot be read without a restore (moto is faithful), so the object being
    # untouched is shown by its size and its recorded digest
    head = s3.head_object(Bucket=BUCKET, Key=key)
    assert head["ContentLength"] == len(b"the first host's tar") and head["Metadata"]["sha256"] == "ab" * 32
    # and the local files are now eligible for retention exactly as if this host had shipped them
    assert ship.needs_upload(state, rec) is None


def test_a_foreign_object_at_the_cycle_key_is_a_refusal_never_an_overwrite(s3, cycle):
    """If the key holds an object whose metadata names a DIFFERENT root, two archives disagree
    about what this cycle is. No procedure resolves that by uploading over it: the cycle is
    refused, loudly, and left for a person.

    Mutation: make adopt_remote return None on a root mismatch and this uploads over it."""
    _, spool, rec, cyc = cycle
    key = f"cycles/{cyc.name[6:]}/files.tar"
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"somebody else's archive", StorageClass="DEEP_ARCHIVE",
                  Metadata={"sha256": "cd" * 32, "cycle": cyc.name, "merkle_root": "ff" * 32})
    assert smain(spool) == 1
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"] is None or not state["shipped"]
    assert "cold storage conflict" in state["error"] and "ffffffffffff" in state["error"]
    head = s3.head_object(Bucket=BUCKET, Key=key)
    assert head["ContentLength"] == len(b"somebody else's archive") and head["Metadata"]["merkle_root"] == "ff" * 32
    assert len(s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", [])) <= 1
    assert (cyc / "files").exists() and any((cyc / "files").iterdir()), "local files must survive a refusal"


def test_an_empty_key_still_uploads_as_before(s3, cycle):
    """The adopt path must not change the ordinary case: nothing at the key means upload."""
    _, spool, rec, cyc = cycle
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"]["key"] and "adopted_from_remote_utc" not in state["shipped"]
    assert s3.head_object(Bucket=BUCKET, Key=state["shipped"]["key"])["ContentLength"] == state["shipped"]["bytes"]


def test_a_key_another_host_is_still_uploading_is_deferred_not_raced(s3, cycle, monkeypatch):
    """Between the other host's first part and its last, no object exists at the key, so
    adopt_remote() sees nothing. Measured 26 Sep 2026: the home uplink takes about 45 minutes per
    cycle, the VPS three, and their timers fire five minutes apart, so this is the ordinary case,
    not a corner. The shipper must see the live multipart upload and wait for it.

    Mutation: drop the upload_in_progress call from ship_cycle and this fails on the object
    appearing at the key."""
    _, spool, rec, cyc = cycle
    key = f"cycles/{cyc.name[6:]}/files.tar"
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    other = s3.create_multipart_upload(Bucket=BUCKET, Key=key, StorageClass="DEEP_ARCHIVE",
                                       Metadata={"merkle_root": rec["merkle_root"]})
    # moto dates every multipart upload 2010-11-10; real S3 reports when it began. Widen the live
    # window so the placeholder date counts as live, which is what a real upload begun minutes ago is.
    monkeypatch.setattr(ship, "UPLOAD_LIVE_S", 10 ** 10)
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"] is None and state["error"] is None
    assert s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", []) == []
    uploads = s3.list_multipart_uploads(Bucket=BUCKET, Prefix=key).get("Uploads", [])
    assert [u["UploadId"] for u in uploads] == [other["UploadId"]], "this host started an upload of its own"
    assert not list((spool / "outbox").glob("*.tar")), "packed a tar it was not going to send"
    # the other host lands its tar; the next pass adopts it
    s3.abort_multipart_upload(Bucket=BUCKET, Key=key, UploadId=other["UploadId"])
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"the other host's tar", StorageClass="DEEP_ARCHIVE",
                  Metadata={"sha256": "cd" * 32, "cycle": cyc.name, "merkle_root": rec["merkle_root"]})
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"]["adopted_from_remote_utc"] and state["shipped"]["sha256"] == "cd" * 32
    assert len(s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", [])) == 1


def test_an_abandoned_upload_older_than_the_live_window_does_not_block_shipping(s3, cycle, monkeypatch):
    """A pass killed mid-upload leaves its multipart upload behind for up to seven days, when the
    bucket lifecycle aborts it. That must not hold the cold copy back for a week: past the window
    in which a live pass can still be running, it is ignored and this host ships."""
    _, spool, rec, cyc = cycle
    key = f"cycles/{cyc.name[6:]}/files.tar"
    stale = s3.create_multipart_upload(Bucket=BUCKET, Key=key)
    monkeypatch.setattr(ship, "UPLOAD_LIVE_S", -1)     # past the window whatever date moto gives the upload
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"] and not state["shipped"].get("adopted_from_remote_utc")
    assert s3.head_object(Bucket=BUCKET, Key=key)["Metadata"]["merkle_root"] == rec["merkle_root"]
    s3.abort_multipart_upload(Bucket=BUCKET, Key=key, UploadId=stale["UploadId"])


def test_an_upload_that_begins_while_this_host_is_packing_is_still_seen(s3, cycle, monkeypatch):
    """Packing a 22 GB cycle takes minutes on the home disk, and the first check runs before it.
    The other host can begin in that time. The check runs again after packing, seconds before this
    host's first part, and a live upload found then leaves the tar in the outbox for the next pass.

    Mutation: drop the second upload_in_progress call and this fails on the object appearing."""
    _, spool, rec, cyc = cycle
    key = f"cycles/{cyc.name[6:]}/files.tar"
    monkeypatch.setattr(ship, "UPLOAD_LIVE_S", 10 ** 10)   # moto's 2010 placeholder date, see above
    real_pack = ship.pack

    def pack_then_other_host_begins(cycle_dir, outbox, rec_):
        path = real_pack(cycle_dir, outbox, rec_)
        s3.create_multipart_upload(Bucket=BUCKET, Key=key)
        return path

    monkeypatch.setattr(ship, "pack", pack_then_other_host_begins)
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"] is None and state["error"] is None
    assert s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", []) == []
    assert len(s3.list_multipart_uploads(Bucket=BUCKET, Prefix=key).get("Uploads", [])) == 1
    assert [p.name for p in (spool / "outbox").glob("*.tar")] == [f"{cyc.name}.tar"], "the tar is kept for the next pass"


def test_adopting_a_cycle_removes_the_tar_this_host_had_packed(s3, cycle):
    """A pass that packed, deferred, and then finds the other host's tar landed must not leave its
    own nine gigabytes in the outbox forever: adopted means this tar is never sent."""
    _, spool, rec, cyc = cycle
    key = f"cycles/{cyc.name[6:]}/files.tar"
    (spool / "outbox").mkdir(exist_ok=True)
    (spool / "outbox" / f"{cyc.name}.tar").write_bytes(b"packed earlier, never sent")
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"the other host's tar", StorageClass="DEEP_ARCHIVE",
                  Metadata={"sha256": "cd" * 32, "cycle": cyc.name, "merkle_root": rec["merkle_root"]})
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"]["adopted_from_remote_utc"]
    assert not (spool / "outbox" / f"{cyc.name}.tar").exists()


def test_a_tar_that_lands_while_this_host_is_packing_is_adopted_not_uploaded_over(s3, cycle, monkeypatch):
    """2 Oct 2026, cycle d210271a3aef: both shippers found the key empty within two minutes of each
    other. The VPS packed and uploaded in four minutes; Windows packed for 22, then asked only
    whether an upload was still in flight, and put a second tar over the finished one. After
    packing, the question "is it there now" is asked again.

    Mutation: drop the second adopt_remote call from ship_cycle and this fails on two versions."""
    _, spool, rec, cyc = cycle
    key = f"cycles/{cyc.name[6:]}/files.tar"
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    real_pack = ship.pack

    def pack_then_other_host_finishes(cycle_dir, outbox, rec_):
        path = real_pack(cycle_dir, outbox, rec_)
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"the other host's tar", StorageClass="DEEP_ARCHIVE",
                      Metadata={"sha256": "cd" * 32, "cycle": cyc.name, "merkle_root": rec["merkle_root"]})
        return path

    monkeypatch.setattr(ship, "pack", pack_then_other_host_finishes)
    assert smain(spool) == 0
    state = json.loads((cyc / "ship.json").read_text())
    assert state["shipped"]["adopted_from_remote_utc"] and state["shipped"]["sha256"] == "cd" * 32
    versions = s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", [])
    assert len(versions) == 1, "a second tar went over the one that landed during packing"
    assert not list((spool / "outbox").glob("*.tar")), "the packed tar was left behind"


# --------------------------------------------------------------- the second copy, 26 Dec 2026


@pytest.fixture
def derived(tmp_path):
    """A spool holding every kind of file the second copy is about, and the kinds it leaves out."""
    spool = tmp_path / "spool"
    kept = {"gp/20261226T031200Z_0123456789ab/gp.json.gz": b"snapshot bytes",
            "gp/20261226T031200Z_0123456789ab/record.json": b'{"sha256": "ab"}',
            "supgp/20261231T131039Z_a38319ed179f/starlink.csv.gz": b"supplemental snapshot bytes",
            "supgp/20261231T131039Z_a38319ed179f/record.json": b'{"sha256": "a3"}',
            "first_states/first_28d241e5a49e.csv.gz": b"first states",
            "first_states/first_28d241e5a49e.json": b'{"rows": 1}',
            "score/visibility_28d241e5a49e.json": b'{"summary": {}}',
            "score/visibility_28d241e5a49e_rows.json.gz": b"rows",
            "daily/2026-12-25/daily.json": b'{"date": "2026-12-25"}',
            "daily/2026-12-25/root.txt": b"d4" * 32 + b"\n",
            "daily/2026-12-25/root.txt.ots": b"proof, no block yet"}
    left_out = {"score/globe_28d241e5a49e.json": b"published by infra/r2_packs.py",
                "score/run.json": b"{}", "daily/2026-12-25/root.txt.ots.bak": b"before the upgrade",
                "supgp/state.json": b"{}", "supgp/STOPPED.json": b"{}", "first_states/run.json": b"{}",
                "first_states/.tmp_first_28d241e5a49e.csv.gz": b"half a table"}
    for key, body in {**kept, **left_out}.items():
        (spool / key).parent.mkdir(parents=True, exist_ok=True)
        (spool / key).write_bytes(body)
    return spool, kept


def stored(s3) -> dict[str, bytes]:
    return {o["Key"]: s3.get_object(Bucket=BUCKET, Key=o["Key"])["Body"].read()
            for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents") or []}


def versions_of(s3, key: str) -> int:
    return len(s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions") or [])


def test_a_pass_keeps_a_second_copy_of_what_only_this_host_holds(s3, derived):
    """The snapshots every score names by hash and the score rows were on one disk and nowhere else.

    Mutation: drop the copy_derived call from ship.main, or a pattern from DERIVED, and this fails."""
    spool, kept = derived
    assert smain(spool) == 0
    assert stored(s3) == kept, "each file under its own path in the spool, and nothing else"
    head = s3.head_object(Bucket=BUCKET, Key="score/visibility_28d241e5a49e_rows.json.gz")
    assert head["Metadata"]["sha256"] == hashlib.sha256(b"rows").hexdigest()
    assert head.get("StorageClass", "STANDARD") == "STANDARD"        # readable at once, no restore
    state = json.loads((spool / "second_copy.json").read_text())
    assert (state["files"], state["copied"], state["failed"]) == (11, 11, [])


def test_the_second_copy_sends_only_what_is_new_or_changed(s3, derived, monkeypatch):
    """It runs every 30 minutes over thousands of files, so an unchanged one must cost nothing.

    Mutation: drop the size test, the time test, the content test, or either `continue`, and this fails."""
    spool, _ = derived
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    proof, report = "daily/2026-12-25/root.txt.ots", "score/visibility_28d241e5a49e.json"
    # as on the host: every file is older than its copy
    for p in spool.rglob("*"):
        if p.is_file():
            os.utime(p, (1_700_000_000, 1_700_000_000))
    assert smain(spool) == 0
    opened, real_read = [], Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: opened.append(p.name) or real_read(p))
    assert smain(spool) == 0
    assert json.loads((spool / "second_copy.json").read_text())["copied"] == 0 and opened == []
    # the witness writes every daily.json again on each tick: a later time and the same bytes
    day = "daily/2026-12-25/daily.json"
    later = s3.head_object(Bucket=BUCKET, Key=day)["LastModified"].timestamp() + 5
    os.utime(spool / day, (later, later))
    assert smain(spool) == 0
    assert json.loads((spool / "second_copy.json").read_text())["copied"] == 0 and opened == ["daily.json"]
    assert versions_of(s3, proof) == versions_of(s3, report) == versions_of(s3, day) == 1
    # the proof gains its block: another size, even with its old time kept
    (spool / proof).write_bytes(b"proof, with its Bitcoin block")
    os.utime(spool / proof, (1_700_000_000, 1_700_000_000))
    # and a cycle is scored again: the same size, a later time
    (spool / report).write_bytes(b'{"summary": []}')
    later = s3.head_object(Bucket=BUCKET, Key=report)["LastModified"].timestamp() + 5
    os.utime(spool / report, (later, later))
    assert smain(spool) == 0
    assert json.loads((spool / "second_copy.json").read_text())["copied"] == 2
    now = stored(s3)
    assert now[proof] == b"proof, with its Bitcoin block" and now[report] == b'{"summary": []}'
    assert versions_of(s3, report) == 2, "the replaced copy is kept by the bucket's versioning"


def test_a_file_rewritten_while_its_copy_was_on_the_way_is_copied_again(s3, derived, monkeypatch):
    """The scorer and the witness run beside the shipper. A file rewritten at the same length after it was
    read is older than its copy and the same size, and is not what the copy holds.

    Mutation: let size and time decide for a file written just before its copy, and this fails."""
    spool, kept = derived
    report, new = "score/visibility_28d241e5a49e.json", b'{"summary": []}'
    real_put = s3.put_object

    def put_then_rewrite(**kw):
        out = real_put(**kw)
        if kw["Key"] == report and kw["Body"] != new:
            (spool / report).write_bytes(new)
            landed = s3.head_object(Bucket=BUCKET, Key=report)["LastModified"].timestamp()
            os.utime(spool / report, (landed - 1, landed - 1))
        return out

    monkeypatch.setattr(s3, "put_object", put_then_rewrite)
    monkeypatch.setattr(boto3, "client", lambda *a, **k: s3)
    assert smain(spool) == 0 and smain(spool) == 0
    assert stored(s3) == {**kept, report: new}


def test_a_copy_that_is_gone_from_the_bucket_is_made_again(s3, derived):
    """second_copy.json says the pass was clean; the bucket is still what is asked.

    Mutation: decide from a local note instead of the listing and this fails."""
    spool, kept = derived
    assert smain(spool) == 0
    s3.delete_object(Bucket=BUCKET, Key="gp/20261226T031200Z_0123456789ab/gp.json.gz")
    assert smain(spool) == 0
    assert stored(s3) == kept


def test_a_bucket_that_cannot_be_listed_fails_the_pass_and_not_the_loop(s3, derived, monkeypatch):
    """second_copy.json keeps the time of the last pass that reached the bucket, which is what the alert reads.

    Mutation: let the error out of main(), or leave the pass clean, and this fails."""
    spool, kept = derived
    real, down = s3.get_paginator, [True]

    def paginator(name):
        if down:
            down.pop()
            raise EndpointConnectionError(endpoint_url="https://s3.eu-west-1.amazonaws.com")
        return real(name)

    monkeypatch.setattr(s3, "get_paginator", paginator)
    monkeypatch.setattr(boto3, "client", lambda *a, **k: s3)
    monkeypatch.setattr(ship, "pause", lambda seconds: None)
    assert smain(spool) == 1 and not (spool / "second_copy.json").exists()
    down.append(True)
    assert ship.main(["--spool", str(spool), "--bucket", BUCKET, "--ticks", "2"]) == 0
    assert stored(s3) == kept, "the second pass of the loop ran"


def test_a_second_copy_that_fails_is_counted_and_the_rest_still_go_up(s3, derived, monkeypatch):
    """Mutation: drop the read-back, swallow the failure, or ignore it in main(), and this fails."""
    spool, kept = derived
    real_head, bad = s3.head_object, "gp/20261226T031200Z_0123456789ab/gp.json.gz"

    def short_head(**kw):
        h = real_head(**kw)
        return {**h, "ContentLength": h["ContentLength"] - 1} if kw["Key"] == bad else h

    monkeypatch.setattr(s3, "head_object", short_head)
    monkeypatch.setattr(boto3, "client", lambda *a, **k: s3)
    assert smain(spool) == 1
    state = json.loads((spool / "second_copy.json").read_text())
    assert state["failed"] == [bad] and state["copied"] == len(kept) - 1
    assert set(stored(s3)) == set(kept)
