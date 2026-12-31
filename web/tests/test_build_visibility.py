"""The finding section, the brand assets and the globe.

A spool with one scored cycle must render the comparable headline, the age curve, the truth-health
line and the caveats, mark a hindsight pairing as not comparable, and copy the globe page, the icon
and the newest pack into the built site. A spool with no scores must say so instead of showing an
empty table, and a report written before the headline existed must be called out rather than
crashing the build or being printed as if it were comparable.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "archive"))
import build  # noqa: E402
import pages  # noqa: E402
import witness  # noqa: E402
from test_build import CHROME, REPO, make_spool, serve as _serve, write_root  # noqa: E402

NOW = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
TLE1 = "1 25544U 98067A   26245.50000000  .00016717  00000-0  10270-3 0  9005"
TLE2 = "2 25544  51.6400 208.9000 0006700  90.0000 270.0000 15.50000000000000"


def stats(n, med, p90, w10, w30, lost=0, age=21.4):
    return {"n": n, "median_km": med, "p90_km": p90, "mean_age_h": age, "median_age_h": age,
            "within_km": {"1": 0.1, "10": w10, "30": w30}, "lost": lost,
            "lost_fraction": round(lost / n, 4) if n else 0.0}


def add_score(spool: Path, cycle: str = "cycle_cccccccccccc", with_pack: bool = True,
              relation: str = "before_cycle", headline: bool = True,
              first_seen: str = "2026-09-01T04:00:00Z") -> None:
    sha12 = cycle[6:]
    (spool / "score").mkdir(exist_ok=True)
    start = stats(8897, 3.0, 16.9, 0.81, 0.955, lost=41, age=12.6)
    start["satellites"] = start.pop("n")
    report = {
        "schema": 1, "kind": "catalogue_visibility_v0", "as_of": "2026-09-01T11:30:00Z",
        "method": "Public element set propagated with SGP4 and differenced against the operator-published trajectory.",
        "inputs": {"cycle": cycle, "first_seen_utc": first_seen, "merkle_root": "c3" * 32,
                   "manifest_sha256": "cc" * 32, "catalogue_snapshot": "20260901T030000Z_0123456789ab",
                   "catalogue_sha256": "ab" * 32, "catalogue_fetched_utc": "2026-09-01T03:00:00Z",
                   "catalogue_sets": 12811, "limit": None, "snapshot_relation": relation},
        "eval_step_min": 360.0, "thresholds_km": [1.0, 10.0, 30.0],
        "counts": {"files": 8900, "scored": 8897, "no_public_set": 27, "uncatalogued": 27, "decayed_set": 1,
                   "propagation_failed": 0, "unreadable": 0},
        "summary": {"overall": stats(115000, 8.9, 87.5, 0.53, 0.73, lost=3726, age=51.2),
                    "at_file_start": start if headline else None,
                    "catalogue_age": {"sets": 8897, "mean_h": 15.1, "median_h": 12.3, "p90_h": 27.6, "over_72h": 26},
                    "by_age": [{"bin": "0-6 h", **stats(6151, 1.4, 5.6, 0.94, 0.978)},
                               {"bin": "12-24 h", **stats(17318, 4.6, 25.6, 0.75, 0.91)},
                               {"bin": "48-72 h", **stats(43546, 24.8, 218.2, 0.35, 0.54)}],
                    "by_shell": [{"bin": "400-500 km", **stats(116938, 8.7, 63.3, 0.53, 0.75)}]},
        "satellites": {"scored": [], "no_public_set": [], "decayed_set": [46173], "propagation_failed": [],
                       "unreadable": []},
        "rows_file": f"visibility_{sha12}_rows.json.gz",
    }
    (spool / "score" / f"visibility_{sha12}.json").write_text(json.dumps(report))
    if with_pack:
        (spool / "score" / f"globe_{sha12}.json").write_text(json.dumps({
            "schema": 1, "kind": "globe_pack_v0", "as_of": "2026-09-01T11:31:00Z", "inputs": report["inputs"],
            "method": "pack", "base": "2026-09-01T04:00:00Z", "step_s": 21600, "counts": report["counts"],
            "sats": [{"id": 25544, "name": "STARLINK-1", "l1": TLE1, "l2": TLE2,
                      "set_epoch": "2026-09-01T02:00:00Z", "t0_s": 0, "alt_km": 420.0, "max_km": 12.5,
                      "ric_m": [100, 200, 300, 400, 500, 600]}]}))


def add_catalogue(spool: Path) -> None:
    d = spool / "gp" / "20260901T030000Z_0123456789ab"
    d.mkdir(parents=True)
    (d / "record.json").write_text(json.dumps({"fetched_utc": "2026-09-01T03:00:00Z", "records": 12811,
                                               "sha256": "ab" * 32}))


def build_site(tmp_path: Path, with_score: bool = True, **kw):
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    if with_score:
        add_score(spool, **kw)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    return (json.loads((out / "ledger.json").read_text(encoding="utf-8")),
            (out / "index.html").read_text(encoding="utf-8"), out)


def page_at(out: Path, name: str) -> str:
    """The built page under name/ (finding, scored, archive, check)."""
    return (out / name / "index.html").read_text(encoding="utf-8")


def text(doc: str) -> str:
    """What the page says: tags dropped, whitespace flattened, for assertions on visible wording."""
    return " ".join(re.sub(r"<[^>]+>", " ", doc).split())


def test_headline_is_the_comparable_figure_and_carries_its_provenance(tmp_path):
    ledger, page, out = build_site(tmp_path)
    flat = " ".join(page.split())
    finding = " ".join(page_at(out, "finding").split())
    assert ledger["visibility"]["latest"] == "cycle_cccccccccccc"
    # the hero is the at-file-start cut, not the incomparable overall median
    assert "puts <b>81%</b> of the scored Starlink satellites within 10 km" in flat
    assert "At the first instant of each operator file" in flat
    assert "The middle satellite is <b>3.0 km</b> away, with the public information a median of 13 hours old" in flat
    assert "Where the public information is two to three days old" in flat and "<b>25 km</b> apart" in flat
    # the two pull figures are the same cut, say so, and name the cycle they came from
    assert ("<b>81%</b><span>of the scored Starlink satellites within 10 km of the operator's trajectory, at file "
            "start</span><small>cycle cccccccccccc, scored 2026-09-01 11:30 UTC</small>") in flat
    assert "<b>3.0 km</b><span>median separation between the two predictions, at file start</span>" in flat
    assert "Headline figures from cycle cccccccccccc" in text(page)
    # provenance and truth health, on the front page and again on the finding page
    for doc in (flat, finding):
        assert "scored 2026-09-01 11:30 UTC against the public catalogue snapshot fetched 2026-09-01 03:00 UTC" in doc
        assert "Feed health for this cycle." in doc
        assert "8,897 of 8,900 operator files scored" in doc
        # When every uncatalogued file is the whole no-public-set count, "of which 27 are" was a
        # tautology; the count and the reason are both still disclosed.
        assert "27 have no entry in the public catalogue, all of them new satellites the catalogue has not numbered yet" in doc
        # Only the failure modes that occurred are named. The fixture has one decayed set and no
        # other drops, so exactly that clause appears and the three empty ones do not.
        assert "; 1 marked decayed." in doc
        for absent in ("0 marked decayed", "0 failed to propagate", "0 unreadable",
                       "0 no longer matching the record"):
            assert absent not in doc, f"the page printed an empty failure bucket: {absent}"
        assert "mean of <b>15.1 h</b> old when the snapshot was taken" in doc
        assert "element age is 51.2 h: the difference is the file's own prediction horizon" in doc
        assert "Space-Track: 1 snapshots held" in doc
        # the lost category is its own statement and is never called a manoeuvre
        assert '<b class="warnk">41</b> satellites (0.5%)' in doc
        assert "does not label any separation as a manoeuvre" in doc
        # the age curve is drawn from the same numbers as the table
        assert re.search(r'<figure class="[^"]*\bcurve\b', doc) and "<polyline" in doc
    # the table itself is on the finding page; the front page never grows one
    assert "<td>0-6 h</td>" in finding and "<td>48-72 h</td>" in finding
    assert "<table" not in page
    assert 'href="globe/"' in page and "See it on the globe" in page
    assert 'href="../globe/"' in finding and "See it on the globe" in finding


def test_a_clean_cycle_says_nothing_was_dropped_rather_than_listing_zeroes(tmp_path):
    """The truth-health line used to print "0 marked decayed; 0 failed to propagate; 0 unreadable;
    0 no longer matching the record" whenever a cycle was clean, which was four clauses asserting
    that nothing happened and the most obviously machine-written sentence on the site. The register
    requires gapped and lost items to be printed; an empty bucket is neither, and the absence is
    still asserted in one clause rather than dropped silently.

    Mutation: restore the unconditional clauses in pages.health_line and this fails."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    rp = spool / "score" / "visibility_cccccccccccc.json"
    r = json.loads(rp.read_text())
    r["counts"].update({"decayed_set": 0, "propagation_failed": 0, "unreadable": 0, "corrupt": 0})
    rp.write_text(json.dumps(r))
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    flat = " ".join((out / "index.html").read_text(encoding="utf-8").split())
    assert "8,897 of 8,900 operator files scored." in flat
    assert "Nothing else was dropped." in flat
    for absent in ("0 marked decayed", "0 failed to propagate", "0 unreadable", "0 no longer matching the record"):
        assert absent not in flat, f"the page printed an empty failure bucket: {absent}"


def test_a_partly_uncatalogued_cycle_still_gives_the_breakdown(tmp_path):
    """The "all of them" wording is only correct when the uncatalogued count IS the whole
    no-public-set count. When it is a subset the reader gets the number.

    Mutation: make the uncat branch unconditional either way and this fails."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    rp = spool / "score" / "visibility_cccccccccccc.json"
    r = json.loads(rp.read_text())
    r["counts"]["uncatalogued"] = 11          # 11 of the 27 are new; the rest are unexplained
    rp.write_text(json.dumps(r))
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    flat = " ".join((out / "index.html").read_text(encoding="utf-8").split())
    assert "27 have no entry in the public catalogue, of which 11 are new satellites" in flat
    assert "all of them new satellites" not in flat


def test_hindsight_pairing_is_marked_not_comparable(tmp_path):
    _, page, out = build_site(tmp_path, relation="after_cycle")
    flat = " ".join(page.split())
    finding = " ".join(page_at(out, "finding").split())
    scored = page_at(out, "scored")
    # the front page and the finding say why there is no headline, and show none of its figures
    for doc in (flat, finding):
        assert "No comparable cycle yet: 1 scored with hindsight, listed on the scored page." in doc
        assert "81%" not in doc and "3.0 km" not in doc
    # the scored page carries the row, amber, with the reason it is not comparable
    assert 'class="hind" id="s-cccccccccccc"' in scored and '<td class="warnk">scored with hindsight</td>' in scored
    assert "already know what the satellite did during the file" in " ".join(scored.split())
    assert "1 of 1 scored cycles are in that state" in " ".join(scored.split())


def test_report_without_the_headline_is_called_out_not_crashed(tmp_path):
    _, page, out = build_site(tmp_path, headline=False)
    flat = " ".join(page.split())
    finding = " ".join(page_at(out, "finding").split())
    scored = " ".join(page_at(out, "scored").split())
    for doc in (flat, finding):
        assert "No comparable cycle yet: 1 scored before the comparable headline existed, listed on the scored page." in doc
        assert "scored with hindsight" not in doc     # it was not, and the page must not say it was
        assert "81%" not in doc                       # no headline claimed from a report that lacks one
    assert 'class="warn" id="s-cccccccccccc"' in scored
    assert "scored before the comparable headline existed; rerun score/resummarise.py to fill it in" in scored
    assert "81%" not in scored


def test_no_scores_says_so(tmp_path):
    ledger, page, out = build_site(tmp_path, with_score=False)
    assert ledger["visibility"] == {"reports": [], "latest": None}
    assert "No cycle has been scored yet" in page and "See it on the globe" not in page
    assert (out / "globe" / "index.html").exists() and not (out / "globe" / "pack.json").exists()


def test_brand_assets_are_built_and_linked(tmp_path):
    _, page, out = build_site(tmp_path)
    for name in ("icon.svg", "icon-180.png", "icon-512.png", "social.png"):
        assert (out / name).exists() and (out / name).stat().st_size > 200, name
    assert '<link rel="icon" href="icon.svg" type="image/svg+xml">' in page
    assert '<meta property="og:image" content="https://ephemera.space/social.png">' in page
    assert '<link rel="canonical" href="https://ephemera.space/">' in page
    assert '<svg class="mark"' in page and 'aria-hidden="true"' in page      # the inline masthead mark
    assert (out / "globe" / "icon.svg").exists()


def test_witness_defects_are_visible_and_named(tmp_path):
    """A cycle whose own pull succeeded but whose independent copy failed must not render as ok."""
    ledger, page, out = build_site(tmp_path)
    archive = page_at(out, "archive")
    assert ledger["totals"]["witness_defects"] >= 1
    # the front page counts it in amber, and the cycle's block on the strip is amber and names the defect
    assert ('<b class="warnk">1</b><span>cycles whose independent copy has a defect, printed on their rows</span>'
            in " ".join(page.split()))
    assert re.search(r'<a href="archive/#c-cccccccccccc"><rect class="warn"[^>]*><title>cccccccccccc first seen '
                     r'2026-09-01 04:00 UTC, 8,900 files, 1 of 10 sample captures were lost</title>', page)
    # the archive row is marked, prints the loss, and the caption says what amber means
    assert 'class="warn" id="c-cccccccccccc"' in archive
    assert "manifest ok, 9/10 samples verified, 1 lost" in archive
    assert "Amber marks a cycle whose own pull succeeded but whose independent copy did not" in " ".join(archive.split())


def test_storage_says_where_the_bytes_actually_are(tmp_path):
    ledger, page, _ = build_site(tmp_path)
    t = ledger["totals"]
    assert t["bytes_stored_local"] + t["bytes_stored_cold_only"] == t["bytes_stored"]
    flat = " ".join(page.split())
    assert "Source bytes archived" in flat and "Stored gzipped as" in flat
    assert "exists only in cold object storage" in flat


def test_sections_are_present_and_linkable(tmp_path):
    """The single page's sections are pages now: the front page keeps their ids as landing stubs
    (D20), the tab bar links every page and marks the current one, and every table row has a
    permanent id that the links between pages land on."""
    _, page, out = build_site(tmp_path)
    site = {name: page_at(out, name) for name in ("finding", "scored", "archive", "check")}
    for anchor in ("finding", "archive", "check", "data", "next", "who"):
        assert f'id="{anchor}"' in page, anchor
    for tab in ("finding/", "scored/", "archive/", "check/", "globe/"):
        assert f'<a href="{tab}"' in page, tab
    assert '<a href="./" aria-current="page">' in page
    for name, doc in site.items():
        assert f'<a href="../{name}/" aria-current="page">' in doc, name
        assert 'id="who"' in doc and f'<link rel="canonical" href="https://ephemera.space/{name}/">' in doc, name
    assert 'href="check/#data"' in page and 'id="data"' in site["check"]
    # row ids are the permanent addresses, and the links between pages land on them
    for sha in ("aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc", "eeeeeeeeeeee"):
        assert f'id="c-{sha}"' in site["archive"], sha
        assert f'href="archive/#c-{sha}"' in page, sha                 # the strip on the front page
    assert 'id="s-cccccccccccc"' in site["scored"]
    assert 'href="../scored/#s-cccccccccccc"' in site["archive"] and 'href="../archive/#c-cccccccccccc"' in site["scored"]
    assert 'href="../archive/#c-aaaaaaaaaaaa"' in site["check"]
    flat, check = " ".join(page.split()), " ".join(site["check"].split())
    assert "ots verify root.txt.ots" in flat and "ots verify root.txt.ots" in check
    assert "Fetch an independent copy and hash it" in check
    assert "What you cannot do from this page alone is rebuild the Merkle root" in check
    for doc in (page, site["check"], site["archive"]):
        assert "web.archive.org/web/20260831060000id_" in doc          # a link a stranger can actually open
    assert "Code is MIT" in flat and "Code is MIT" in check
    assert "Ryan, K. (2026)" in flat and "A second poller on a different machine" in flat
    assert "mailto:KiraRyan27@gmail.com" in page and "linkedin.com/in/kira-ryan" in page


def test_no_typographic_characters_anywhere_in_the_built_site(tmp_path):
    _, page, out = build_site(tmp_path)
    globe = (out / "globe" / "index.html").read_text(encoding="utf-8")
    for ch in ("—", "–", "‘", "’", "“", "”", "·"):
        assert ch not in page, f"{ch!r} in index.html"
        assert ch not in globe, f"{ch!r} in globe/index.html"


def test_built_site_passes_the_claims_lint(tmp_path):
    _, _, out = build_site(tmp_path)
    r = subprocess.run([sys.executable, str(REPO / "tools" / "claims_lint.py"), str(out)],
                       capture_output=True, text=True, cwd=REPO)
    assert r.returncode == 0, r.stdout


def test_globe_keeps_its_caveats_at_every_width_in_a_real_browser(tmp_path):
    """Mutation: put `#foot { display: none }` back in the mobile media query and this fails."""
    if CHROME is None:
        pytest.skip("no Chrome/Chromium installed")
    _, _, out = build_site(tmp_path)
    src = (out / "globe" / "index.html").read_text(encoding="utf-8")
    probe = out / "globe" / "probe.html"
    probe.write_text(src.replace("</body>", """<script>
      addEventListener('load', () => setTimeout(() => {
        const box = (sel) => { const e = document.querySelector(sel); if (!e) return null;
          const r = e.getBoundingClientRect();
          return getComputedStyle(e).display === 'none' || r.height === 0 ? null : r; };
        const f = box('#foot');
        const hit = (b) => !!f && !!b && !(f.right <= b.left || f.left >= b.right
                                          || f.bottom <= b.top || f.top >= b.bottom);
        document.body.insertAdjacentHTML('afterbegin', '<div id=probe>' + innerWidth
          + '|' + (f ? 'CAVEATS-VISIBLE' : 'CAVEATS-HIDDEN')
          + '|' + (hit(box('.cesium-viewer-timelineContainer')) ? 'TIMELINE-COVERED' : 'TIMELINE-CLEAR')
          + '|' + (hit(box('.cesium-viewer-animationContainer')) ? 'CLOCK-COVERED' : 'CLOCK-CLEAR')
          + '</div>');
      }, 3000));
    </script></body>"""), encoding="utf-8")
    srv = _serve(out)
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/globe/probe.html"
        seen = {}
        for width in (400, 900, 1560):
            r = subprocess.run([CHROME, "--headless=new", "--use-angle=swiftshader",
                                "--enable-unsafe-swiftshader", "--force-device-scale-factor=1",
                                f"--window-size={width},900", "--virtual-time-budget=40000", "--dump-dom", url],
                               capture_output=True, timeout=180)
            seen[width] = " ".join(r.stdout.decode("utf-8", "replace").split())
    finally:
        srv.shutdown()
        probe.unlink(missing_ok=True)
    for width, dom in seen.items():
        assert "CAVEATS-VISIBLE" in dom, f"the required caveats are hidden at {width}px"
        # Cesium sizes its clock with the viewport, so a panel that clears it at one width can cover
        # it at another. Both widgets are checked at every width.
        assert "TIMELINE-CLEAR" in dom, f"the caveats cover the timeline at {width}px"
        assert "CLOCK-CLEAR" in dom, f"the caveats cover the clock at {width}px"


def test_globe_computes_from_the_pack_in_a_real_browser(tmp_path):
    if CHROME is None:
        pytest.skip("no Chrome/Chromium installed")
    _, _, out = build_site(tmp_path)
    srv = _serve(out)
    try:
        r = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--dump-dom", "--virtual-time-budget=30000",
                            f"http://127.0.0.1:{srv.server_address[1]}/globe/"], capture_output=True, timeout=120)
        dom = " ".join(r.stdout.decode("utf-8", "replace").split())
    finally:
        srv.shutdown()
    assert "1 satellites | cycle cccccccccccc | public set snapshot fetched 2026-09-01 03:00 UTC" in dom
    # the clock animates from the pack base, so the instant advances between runs: pin the day and
    # the shape, never the minute, or this test flakes under load
    shown = re.search(r"showing 2026-09-01 \d\d:\d\d UTC: \d+ within 1 km, (\d+) within 10 km, "
                      r"\d+ at 30 km or beyond, of (\d+)", dom)
    assert shown, dom[dom.find("showing"):dom.find("showing") + 200]
    assert shown.group(1) == "1" and shown.group(2) == "1"
    assert "Pack built 2026-09-01 11:31 UTC from cycle cccccccccccc (root c3c3c3c3c3c3)" in dom
    assert "STARLINK-1" in dom and "12.5 km at most" in dom


def test_headline_never_comes_from_a_hindsight_pairing(tmp_path):
    """Mutation: make headline_report() return reports[0] and this fails. A cycle scored against a
    later snapshot is not comparable, so it must not supply the top tiles or the hero sentence."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool, cycle="cycle_cccccccccccc", relation="after_cycle", first_seen="2026-09-01T04:00:00Z")
    add_score(spool, cycle="cycle_aaaaaaaaaaaa", relation="before_cycle", first_seen="2026-08-31T06:00:00Z")
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    ledger = json.loads((out / "ledger.json").read_text(encoding="utf-8"))
    page = (out / "index.html").read_text(encoding="utf-8")
    # the newest report is the hindsight one; the headline must come from the older comparable one
    assert ledger["visibility"]["reports"][0]["snapshot_relation"] == "after_cycle"
    assert build.headline_report(ledger["visibility"]["reports"])["cycle"] == "cycle_aaaaaaaaaaaa"
    front = text(page)
    assert "cycle aaaaaaaaaaaa, scored 2026-09-01 11:30 UTC" in front
    assert "cycle cccccccccccc, scored" not in front
    # the front page and the finding still disclose that a newer scored cycle exists and why it is
    # not the headline, so neither reads as if cycle a were the newest scored one
    disclosure = "1 newer scored cycle is not comparable (1 scored with hindsight), listed on the scored page."
    assert disclosure in front
    assert disclosure in text(page_at(out, "finding"))
    # the hindsight cycle stays on the record: on the scored page, marked, and hollow on the history figure
    scored = page_at(out, "scored")
    assert "cccccccccccc 8,897 scored with hindsight" in text(scored)
    assert "aaaaaaaaaaaa 8,897 scored live" in text(scored)
    assert re.search(r'<a href="#s-cccccccccccc"><circle class="hind"', scored)
    assert re.search(r'<a href="#s-aaaaaaaaaaaa"><circle class="live"', scored)
    assert "<b>2</b> scored, 1 live, 1 with hindsight" in " ".join(scored.split())


def test_a_cycle_with_no_scored_rows_renders_instead_of_crashing(tmp_path):
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    rp = spool / "score" / "visibility_cccccccccccc.json"
    r = json.loads(rp.read_text())
    r["summary"]["overall"] = None
    r["summary"]["at_file_start"] = None
    r["counts"] = {"files": 10, "scored": 0, "no_public_set": 10, "uncatalogued": 0, "decayed_set": 0,
                   "propagation_failed": 0, "unreadable": 0}
    rp.write_text(json.dumps(r))
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    front = " ".join((out / "index.html").read_text(encoding="utf-8").split())
    scored = " ".join(page_at(out, "scored").split())
    assert "No comparable cycle yet: 1 with nothing scored, listed on the scored page." in front
    assert "scored with hindsight" not in front          # it was not: nothing was scored at all
    assert 'class="gap" id="s-cccccccccccc"' in scored
    assert "NOTHING SCORED: 0 unreadable, 0 no longer matching the record" in scored
    assert "1 with nothing scored" in scored


def test_pending_witnessing_is_not_painted_as_an_independent_copy(tmp_path):
    """A complete cycle whose Wayback copy has not been made yet is grey, not green.

    Mutation: drop the pending branch in cycle_strip and this cycle turns green, telling the reader
    an independent copy exists when witnessing has not run."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    d = spool / "cycle_dddddddddddd"
    (d / "files").mkdir(parents=True)
    (d / "cycle.json").write_text(json.dumps({
        "cycle": "cycle_dddddddddddd", "manifest_sha256": "dd" * 32, "first_seen_utc": "2026-09-01T11:00:00Z",
        "status": "complete", "files_listed": 9000, "files_recorded": 9000, "files_failed": 0,
        "bytes_raw": 18_000_000_000, "wall_seconds": 2400.0, "merkle_root": "d1" * 32, "files": []}))
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    page = (out / "index.html").read_text(encoding="utf-8")
    assert 'class="pending"' in page
    assert "grey is complete with the copy still pending" in " ".join(page.split())
    assert build.witness_defect({"wayback": {"attempted": False}}) is None


def test_catalogue_snapshot_total_survives_the_recent_list_cap(tmp_path):
    spool = make_spool(tmp_path, NOW)
    for i in range(15):
        d = spool / "gp" / f"2026090{i % 9}T0{i % 9}0000Z_{i:012d}"
        d.mkdir(parents=True)
        (d / "record.json").write_text(json.dumps({"fetched_utc": f"2026-09-0{1 + i % 3}T0{i % 9}:00:00Z",
                                                   "records": 12811, "sha256": f"{i:064d}"}))
    add_score(spool)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    ledger = json.loads((out / "ledger.json").read_text(encoding="utf-8"))
    assert ledger["catalogue_snapshots"] == 15 and len(ledger["catalogue"]) == 12
    assert "Space-Track: 15 snapshots held" in " ".join((out / "index.html").read_text(encoding="utf-8").split())


def test_daily_root_exclusion_reason_is_derived_from_the_cycle(tmp_path):
    """An incomplete pull left out of a daily root must not be described as merely still pulling."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    day = (NOW - __import__("datetime").timedelta(hours=16)).strftime("%Y-%m-%d")
    ddir = spool / "daily" / day
    ddir.mkdir(parents=True, exist_ok=True)
    (ddir / "daily.json").write_text(json.dumps({
        "date": day, "merkle_root": "e5" * 32, "built_utc": "2026-09-02T00:04:00Z",
        "cycles": [], "gapped_cycles_excluded": 1, "ots": {}}))
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    archive = " ".join(page_at(out, "archive").split())
    assert "excluded bbbbbbbbbbbb (incomplete pull, no root)" in archive
    assert "bbbbbbbbbbbb (still pulling" not in archive


# --------------------------------------------------------------- audit, 6 Sep 2026


def test_the_headline_is_attributed_to_the_cycle_it_came_from(tmp_path):
    """The headline is taken from the newest comparable report, but the line under it named the
    newest report of any kind. With a hindsight-paired cycle on top, the page printed one cycle's
    figures under another cycle's name.

    Mutation: attribute to reports[0] and this goes red."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool, cycle="cycle_cccccccccccc", relation="after_cycle", first_seen="2026-09-01T04:00:00Z")
    add_score(spool, cycle="cycle_aaaaaaaaaaaa", relation="before_cycle", first_seen="2026-08-31T06:00:00Z")
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    front = text((out / "index.html").read_text(encoding="utf-8"))
    assert "Headline figures from cycle aaaaaaaaaaaa" in front
    assert "Headline figures from cycle cccccccccccc" not in front
    # and the pull figures beside it name the same cycle
    assert "cycle aaaaaaaaaaaa, scored 2026-09-01 11:30 UTC" in front and "cycle cccccccccccc, scored" not in front


def test_the_published_globe_pack_is_the_cycle_the_page_describes(tmp_path):
    """The page linked the globe from the headline report while the build published whichever pack
    was newest, so the globe could be showing a different cycle from the one the text describes."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool, cycle="cycle_cccccccccccc", relation="after_cycle", first_seen="2026-09-01T04:00:00Z")
    add_score(spool, cycle="cycle_aaaaaaaaaaaa", relation="before_cycle", first_seen="2026-08-31T06:00:00Z")
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    pack = json.loads((out / "globe" / "pack.json").read_text(encoding="utf-8"))
    assert pack["inputs"]["cycle"] == "cycle_aaaaaaaaaaaa", "the globe shows a different cycle from the page"


def paths_in(value, trail: str = "report") -> list[str]:
    """Every string inside value that reads as a filesystem path: a drive letter, a backslash
    separator, or a leading slash. Recursive, so a field added inside a summary cut is covered
    too."""
    if isinstance(value, str):
        looks_like_a_path = (re.match(r"^[A-Za-z]:[\\/]", value) or "\\" in value
                             or value.startswith("/"))
        return [f"{trail} = {value!r}"] if looks_like_a_path else []
    if isinstance(value, dict):
        return [hit for k, v in value.items() for hit in paths_in(v, f"{trail}.{k}")]
    if isinstance(value, list):
        return [hit for i, v in enumerate(value) for hit in paths_in(v, f"{trail}[{i}]")]
    return []


def test_the_ledger_never_publishes_a_path_from_the_build_machine(tmp_path):
    """ledger.json is committed and served, so a report field holding the pack's absolute path
    published the poller machine's filesystem layout: every one of the 40 reports in the ledger
    committed on 13 September 2026 read Z:\\ephemera\\spool\\score\\globe_<sha12>.json. The field
    still says which pack the report refers to, by name.

    Mutation: publish str(pack) instead of pack.name in build.load_scores and this goes red."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    reports = json.loads((out / "ledger.json").read_text(encoding="utf-8"))["visibility"]["reports"]
    assert reports, "the fixture scored nothing, so this test would pass vacuously"
    for r in reports:
        assert not paths_in(r), f"the published ledger leaks a path: {paths_in(r)}"
    assert [r["pack"] for r in reports] == ["globe_cccccccccccc.json"]


def test_a_published_pack_is_linked_not_copied_into_the_site(tmp_path):
    """The pack is 5.2 MB and a new one lands three times a day. Once it is in object storage the
    site must link it and stop carrying it, or the repository keeps growing for nothing. The ledger
    records the URL, the site links that URL in both places it mentions the pack, the globe fetches
    it, and no pack.json is written into the build at all.

    Mutation: keep the shutil.copyfile in build.main's published branch, or drop the pack_url from
    load_scores, and this goes red."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    out = tmp_path / "dist"
    base = "https://packs.example.test/globe/"
    assert build.main(["--spool", str(spool), "--out", str(out), "--pack-base-url", base]) == 0

    url = base + "cccccccccccc.json"
    reports = json.loads((out / "ledger.json").read_text(encoding="utf-8"))["visibility"]["reports"]
    assert [r["pack_url"] for r in reports] == [url]
    assert not (out / "globe" / "pack.json").exists(), "the pack was copied into the site as well"
    assert f'const PACK_URL = "{url}"' in (out / "globe" / "index.html").read_text(encoding="utf-8")
    for page in ((out / "index.html").read_text(encoding="utf-8"), page_at(out, "check")):
        assert url in page
        assert "globe/pack.json" not in page, "a page still links the copy that is no longer written"


def test_without_object_storage_the_pack_is_still_copied_in(tmp_path):
    """Every build that has no R2 configured, which is every test and any fresh checkout, must keep
    working exactly as before: the pack copied beside the site and linked relatively. The published
    path is the exception, not the default.

    Mutation: make the published branch unconditional in build.main and this goes red."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    reports = json.loads((out / "ledger.json").read_text(encoding="utf-8"))["visibility"]["reports"]
    assert [r["pack_url"] for r in reports] == [None]
    published = out / "globe" / "pack.json"
    assert published.exists()
    assert published.read_bytes() == (spool / "score" / "globe_cccccccccccc.json").read_bytes()
    assert 'const PACK_URL = "pack.json"' in (out / "globe" / "index.html").read_text(encoding="utf-8")
    assert 'href="globe/pack.json"' in (out / "index.html").read_text(encoding="utf-8")


def test_the_build_finds_the_headline_pack_from_any_working_directory(tmp_path, monkeypatch):
    """The ledger names the pack; the file to copy is that name rejoined to the spool the build
    read. Copying the published field as if it were a path resolves it against the process working
    directory instead, which under the site publisher's service unit is not the spool: the copy
    raises FileNotFoundError, nothing in build.main or web/publish.py catches it, and the 4-hourly
    publish dies with the site frozen at whatever it last held.

    Mutation: copy head["pack"] directly in build.main and this goes red."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    out = tmp_path / "dist"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)                   # a working directory that holds no pack at all
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    published = out / "globe" / "pack.json"
    assert published.read_bytes() == (spool / "score" / "globe_cccccccccccc.json").read_bytes()
    head = build.headline_report(json.loads((out / "ledger.json").read_text(encoding="utf-8"))
                                 ["visibility"]["reports"])
    assert (spool / "score" / head["pack"]).is_file(), "the published name cannot find the pack again"


def test_a_rebuild_with_nothing_to_publish_removes_a_stale_pack(tmp_path):
    """A build with no scored cycle left the previous pack in place, so the globe went on serving
    figures the page no longer mentions and no longer stands behind."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    assert (out / "globe" / "pack.json").exists()

    for f in (spool / "score").glob("*.json"):
        f.unlink()
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    assert not (out / "globe" / "pack.json").exists(), "a stale globe pack survived a rebuild"


def test_a_name_from_the_pack_cannot_run_script_in_the_page(tmp_path):
    """The page escapes what the pack gives it, whatever the pack builder already did.

    Mutation: drop esc() at either innerHTML sink and this goes red."""
    if CHROME is None:
        pytest.skip("no Chrome/Chromium installed")
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    packs = list((spool / "score").glob("globe_*.json"))
    pack = json.loads(packs[0].read_text())
    pack["sats"][0]["name"] = '<img src=x onerror="window.__pwned=1">'
    packs[0].write_text(json.dumps(pack))
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0

    src = (out / "globe" / "index.html").read_text(encoding="utf-8")
    probe = out / "globe" / "probe.html"
    probe.write_text(src.replace("</body>", """<script>
      addEventListener('load', () => setTimeout(() => {
        const imgs = document.querySelectorAll('#worst img, #sel img').length;
        document.body.insertAdjacentHTML('afterbegin',
          '<div id=probe>' + (window.__pwned ? 'PWNED' : 'clean') + '|imgs=' + imgs + '</div>');
      }, 1500));
    </script></body>"""), encoding="utf-8")
    srv = _serve(out)
    try:
        r = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--virtual-time-budget=25000",
                            "--dump-dom", f"http://127.0.0.1:{srv.server_address[1]}/globe/probe.html"],
                           capture_output=True, timeout=120)
        dom = " ".join(r.stdout.decode("utf-8", "replace").split())
    finally:
        srv.shutdown()
        probe.unlink(missing_ok=True)
    # Read the probe's own verdict, not the whole document: the probe's source contains the word
    # it reports with, so searching the dump would always match.
    verdict = re.search(r'<div id="?probe"?>(.*?)</div>', dom)
    assert verdict, dom[-400:]
    assert verdict.group(1) == "clean|imgs=0", f"a catalogue name reached the DOM as markup: {verdict.group(1)}"


def _with_failing_copies(spool: Path, n: int) -> list[str]:
    """Add n complete, rooted, attested cycles NEWER than the fixture's, each with an attempted
    Wayback capture that produced nothing. Returns their sha12s, newest first. This is the shape
    the live archive was in from 13 Sep 2026: an unbroken run of failures on the most recent
    cycles, with the healthy ones stranded behind them."""
    base = NOW + timedelta(hours=1)
    shas = []
    for i in range(n):
        sha = f"{i:02d}" * 6
        d = spool / f"cycle_{sha}"
        (d / "files").mkdir(parents=True)
        seen = base + timedelta(hours=8 * i)
        (d / "cycle.json").write_text(json.dumps({
            "cycle": f"cycle_{sha}", "manifest_sha256": sha * 5 + "00",
            "first_seen_utc": seen.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "complete",
            "files_listed": 9000, "files_recorded": 9000, "files_failed": 0, "files_not_attempted": 0,
            "bytes_raw": 18_000_000_000, "wall_seconds": 2400.0, "merkle_root": sha[:2] * 32, "files": []}))
        (d / "witness.json").write_text(json.dumps({
            "ots": {"stamped_utc": seen.strftime("%Y-%m-%dT%H:%M:%SZ"), "attested": {"block_height": 967000 + i}},
            "wayback": {"manifest": {"error": "no capture timestamp in SPN response (HTTP 500)"},
                        "samples": {str(k): {"name": f"f{k}", "verified": False, "gave_up": "x",
                                             "error": "HTTP 500"} for k in range(10)}}}))
        shas.append(sha)
    return list(reversed(shas))


def test_a_run_of_failing_independent_copies_is_named_not_just_counted(tmp_path):
    """A defect count presents an outage as historical blemish. On 24 Sep 2026 the 35 most recent
    cycles had no verified Wayback copy in an unbroken run since 12 Sep, and no prose anywhere said
    so: the page printed "43 with a defect" and left the reader to notice.

    Mutation: delete the copy_gap() call from archive_asof and this fails."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    _with_failing_copies(spool, 4)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    for doc in (text((out / "index.html").read_text(encoding="utf-8")), text(page_at(out, "archive"))):
        assert "The independent copies have been failing since" in doc
        assert "4 cycles caught since then have no verified copy of their file list" in doc
        assert "Why is not diagnosed yet." in doc


def test_healthy_copies_say_nothing_at_all(tmp_path):
    """The sentence must disappear by itself when the copies recover, and a run of one or two is
    ordinary throttling rather than an outage.

    Mutation: drop the `if run < 3` guard and the one-failure case starts announcing an outage."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    assert "The independent copies have been failing" not in (out / "index.html").read_text(encoding="utf-8")


class Wayback:
    """Save Page Now answers success and a timestamp, and the copy's own address answers `status`. The records
    below come from the witness's own code, so they are what it writes on the server."""

    def __init__(self, status: int, body: bytes = b""):
        self.status, self.body = status, body

    def reply(self, status: int, body: bytes):
        return type("Reply", (), {"status_code": status, "content": body, "text": body.decode("latin-1"),
                                  "json": lambda _: json.loads(body)})()

    def post(self, url, **kw):
        return self.reply(200, b'{"job_id": "j"}')

    def get(self, url, **kw):
        return (self.reply(200, b'{"status": "success", "timestamp": "20260901130000"}') if "/save/status/" in url
                else self.reply(self.status, self.body))


def _captured(session: Wayback, name: str) -> dict:
    url = f"https://api.example.invalid/{name}"
    return {"name": name, **witness.capture(session, "https://web.archive.org", url, "00" * 32, auth=("a", "s")), "attempts": 1}


def _given_up(session: Wayback, name: str) -> dict:
    old = {**_captured(session, name), "submitted_utc": "2026-08-20T00:00:00Z"}
    assert witness.verify_late(session, old, "00" * 32, name, "cycle") is None and old["gave_up"]
    return old


MATCHED = {"verified": True, "timestamp": "1", "id_url": "https://web.archive.org/web/1id_/x", "sha256_of_copy": "ab" * 32}
COPY_STATES = {
    # state: (manifest, samples not verified, what the row says, the defect, the block on the strip)
    "nothing shown yet": (lambda: _captured(Wayback(404), "MANIFEST.txt"), 3, lambda n: _captured(Wayback(404), n),
                          "manifest copy made, not shown yet, 7/10 samples verified, 3 not shown yet", None, "pending"),
    "the server is busy": (lambda: _captured(Wayback(503), "MANIFEST.txt"), 0, None,
                           "manifest copy made, not shown yet, 10/10 samples verified", None, "pending"),
    "one sample not shown": (lambda: dict(MATCHED), 1, lambda n: _captured(Wayback(404), n),
                             "manifest ok, 9/10 samples verified, 1 not shown yet", None, "pending"),
    "another cycle's list": (lambda: _captured(Wayback(200, b"other"), "MANIFEST.txt"), 0, None,
                             "manifest COPY DOES NOT MATCH (the archived copy is another cycle's manifest), 10/10 samples verified",
                             "the archived manifest copy is another cycle's file", "warn"),
    "never shown in a week": (lambda: _given_up(Wayback(404), "MANIFEST.txt"), 1, lambda n: _given_up(Wayback(404), n),
                              "manifest copy made, NEVER SHOWN, 9/10 samples verified, 1 lost",
                              "the copy made of the manifest was never shown", "warn"),
    "a sample lost while the list waits": (lambda: _captured(Wayback(404), "MANIFEST.txt"), 1, lambda n: _given_up(Wayback(404), n),
                                           "manifest copy made, not shown yet, 9/10 samples verified, 1 lost",
                                           "1 of 10 sample captures were lost", "warn"),
    "a sample that does not match": (lambda: dict(MATCHED), 1, lambda n: _captured(Wayback(200, b"other"), n),
                                     "manifest ok, 9/10 samples verified", "only 9 of 10 samples verified", "warn"),
}


def _in_state(spool: Path, sha: str, state: str) -> None:
    manifest, unverified, sample = COPY_STATES[state][:3]
    w_path = spool / f"cycle_{sha}" / "witness.json"
    w = json.loads(w_path.read_text())
    w["wayback"] = {"manifest": manifest(), "samples": {
        str(k): sample(f"f{k}") if k < unverified else {"name": f"f{k}", **MATCHED} for k in range(10)}}
    w_path.write_text(json.dumps(w))


@pytest.mark.parametrize("state", COPY_STATES)
def test_a_copy_is_called_wrong_or_lost_only_once_that_is_known(tmp_path, monkeypatch, state):
    """The Wayback Machine can make a copy and show it hours or days later. Until 31 Dec 2026 the row of such a
    cycle said that the archived copy was another cycle's manifest, which nobody had compared.

    Mutations: make build.waiting always False, or drop the manifest_waiting test from either
    witness_defect or from archive_row, and the first two states fail; drop copy_not_shown from the strip
    and the third fails; call every unread copy waiting and the last week's state fails."""
    monkeypatch.setattr(witness, "pause", lambda s: None)
    says, defect, block = COPY_STATES[state][3:]
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    sha = _with_failing_copies(spool, 1)[0]
    _in_state(spool, sha, state)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    ledger = json.loads((out / "ledger.json").read_text(encoding="utf-8"))
    c = next(c for c in ledger["cycles"] if c["cycle"] == f"cycle_{sha}")
    assert build.witness_defect(c) == pages.witness_defect(c) == defect
    assert ledger["totals"]["witness_defects"] == 1 + bool(defect)          # the fixture has one of its own
    row = re.search(rf'<tr class="(\w*)" id="c-{sha}">.*?</tr>', page_at(out, "archive"), flags=re.S)
    assert row.group(1) == ("warn" if defect else "")
    assert re.search(r'<td class="state wrap">(.*?)</td>', row.group(0)).group(1) in (
        says.replace("'", "&#x27;"), says, f'<a href="{MATCHED["id_url"]}">{says}</a>')
    rect = re.search(rf'#c-{sha}"><rect class="(\w+)"[^>]*><title>([^<]*)</title>', (out / "index.html").read_text(encoding="utf-8"))
    assert rect.group(1) == block
    assert rect.group(2).endswith("9,000 files, " + (defect.replace("'", "&#x27;") if defect else
                                                     "copy made, not shown by the Wayback Machine yet"))


def test_copies_not_shown_yet_are_not_a_failure_and_never_the_worked_example(tmp_path, monkeypatch):
    """On 31 Dec 2026 the front page offered the newest cycle as the copy to check, with an address that
    answered 404 and no hash, and said the copies had been failing.

    Mutations: drop manifest_verified from pages.verify_kit, or manifest_waiting from kit_is_stale or from
    copy_gap, and this fails."""
    monkeypatch.setattr(witness, "pause", lambda s: None)
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    shas = _with_failing_copies(spool, 4)
    for i, sha in enumerate(shas):
        _in_state(spool, sha, "nothing shown yet")
        write_root(spool / f"cycle_{sha}", sha[:2] * 32, 967000 + i)       # so only the copy stands in its way
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    front, check = (out / "index.html").read_text(encoding="utf-8"), page_at(out, "check")
    assert "have been failing" not in text(front) + text(page_at(out, "archive")) + text(check)
    for doc in (front, check):
        assert "20260831060000id_" in doc and "20260901130000id_" not in doc
        assert "<code></code>" not in doc
    assert "for cycle aaaaaaaaaaaa , the newest" in text(front) and "is not the newest one" in text(check)
    assert "cycles since then do not have all of these yet" in text(check) and "since then failed" not in text(check)
    # a copy that is another cycle's list has an address and a hash, and is no example either
    _in_state(spool, shas[0], "another cycle's list")
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    assert "20260831060000id_" in (out / "index.html").read_text(encoding="utf-8")
    assert "the independent copies of 1 cycle since then failed" in text(page_at(out, "check"))


def test_a_stale_worked_example_says_which_cycle_it_is(tmp_path):
    """verify_kit takes the newest cycle with a root, an attestation AND an independent copy, so
    when the copies are failing the front page shows its best remaining case. That is innocent and
    indistinguishable from choosing the flattering one, which is what /check exists to rule out.

    Mutation: drop the kit_is_stale call from home() or check() and this fails."""
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    _with_failing_copies(spool, 4)
    out = tmp_path / "dist"
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    front = text((out / "index.html").read_text(encoding="utf-8"))
    assert "the newest one with a Bitcoin attestation and a verified independent copy" in front
    check = text(page_at(out, "check"))
    assert "is not the newest one" in check
    assert "It is the most recent cycle with a Bitcoin attestation, a published proof and a verified independent copy" in check
    assert "the independent copies of 4 cycles since then failed" in check


def test_the_finding_page_does_not_reprint_the_front_page(tmp_path):
    """/finding/ opened with three paragraphs byte-identical to the front page's, in the same
    order, so a reader arriving from the front page met them twice. It keeps the headline figures
    and the lost-category line, which the tables below depend on, and says what the page is for
    instead of repeating the explainer.

    Mutation: put EXPLAINER back in finding() and this fails."""
    ledger, page, out = build_site(tmp_path)
    finding = text(page_at(out, "finding"))
    assert "Everyone outside SpaceX sees Starlink through the public catalogue" in text(page)
    assert "Everyone outside SpaceX sees Starlink through the public catalogue" not in finding
    assert "The front page gives the headline. This page is the shape behind it" in finding
    # what EXPLAINER was carrying that the tables need is still here
    assert "It is not an error of the satellite, and it is not a statement about which side is right" in finding
    assert "At the first instant of each operator file" in finding          # the headline cut
    assert "does not label any separation as a manoeuvre" in finding        # the lost category


def test_the_licence_wording_flips_by_itself_on_1_october(tmp_path, monkeypatch):
    """D06 gave the request to SpaceX thirty days, closing 30 September 2026. The site must say
    "unanswered as of this build" up to that day and the dated thirty-day statement from 1 October,
    keyed on the build's own timestamp so nobody has to remember a Wednesday.

    Mutation: hard-code either sentence in home() or check() and one of the two builds fails."""
    import pages
    spool = make_spool(tmp_path, NOW)
    add_catalogue(spool)
    add_score(spool)
    out = tmp_path / "dist"
    for when, expect, forbid in (
        (datetime(2026, 9, 30, 23, 59, tzinfo=timezone.utc), "is unanswered as of this build", "thirty days"),
        (datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc), "had received no answer by 30 September 2026", "unanswered as of this build"),
    ):
        monkeypatch.setattr(build, "utc_now", lambda w=when: w)
        assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
        for doc in (text((out / "index.html").read_text(encoding="utf-8")), text(page_at(out, "check"))):
            assert expect in doc, f"at {when:%Y-%m-%d}: expected {expect!r}"
            assert forbid not in doc, f"at {when:%Y-%m-%d}: still says {forbid!r}"
        if when.month == 10:
            assert "come down on request" in text(page_at(out, "check"))


def test_a_long_gap_the_poller_did_not_watch_is_not_a_cadence_hold(tmp_path, monkeypatch):
    """Two watcher outages in September 2026 were counted as feed holds: the manifest was not held
    nine hours, the poller was down. With a heartbeat hole inside the 14-hour gap between cycles a
    and b, the gap is reported as unwatched, not as a hold, and the page says so.

    Mutation: make cadence_holds ignore its ticks argument and this fails on both counts."""
    from datetime import datetime, timedelta, timezone
    from test_build import make_spool, PAGES  # noqa: F401
    now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    spool = make_spool(tmp_path, now)
    a = now - timedelta(hours=30)
    hole_from, hole_to = a + timedelta(hours=5), a + timedelta(hours=5, minutes=40)
    kept = [l for l in (spool / "heartbeats.jsonl").read_text(encoding="utf-8").splitlines()
            if not (hole_from <= build.parse_utc(json.loads(l)["utc"]) < hole_to)]
    (spool / "heartbeats.jsonl").write_text("\n".join(kept) + "\n", encoding="utf-8")
    out = tmp_path / "dist"
    monkeypatch.setattr(build, "utc_now", lambda: now)
    assert build.main(["--spool", str(spool), "--out", str(out)]) == 0
    t = json.loads((out / "ledger.json").read_text(encoding="utf-8"))["totals"]
    assert (t["cadence_holds"], t["cadence_unobserved"]) == (0, 1)
    home = (out / "index.html").read_text(encoding="utf-8")
    assert "fell while the poller was down" in home and "not counted as a hold" in home


def test_the_finding_page_says_whose_result_the_gp_gap_is(tmp_path):
    """The comparison against the public catalogue repeats a result T.S. Kelso published in 2007.
    The finding page says so in the owner's words and links his paper, the supplemental element
    sets and the talk; the front page does not grow the paragraph.

    Mutation: drop {PRIOR_WORK} from the finding page's template and this fails."""
    _, page, out = build_site(tmp_path)
    finding = page_at(out, "finding")
    said = text(finding)
    assert "The gap between GP and operator data is a known result, not a finding of mine." in said
    assert "more than 20,000 km" in said and "Dr T.S. Kelso confirmed the almanac was right" in said
    assert "fitted to operator data since January 2008" in said
    for url in ("https://celestrak.org/publications/AAS/07-127/",
                "https://celestrak.org/NORAD/elements/supplemental/",
                "https://celestrak.org/publications/SDA-TAP-Lab/2025/"):
        assert f'<a href="{url}">' in finding, url
    assert "a known result" not in text(page)


def test_the_colophon_says_where_the_archive_runs(tmp_path):
    """Since 3 Oct 2026 the whole pipeline runs on one rented server; every page's colophon went on
    saying "on a home computer" until 8 Oct. Mutation: put the old words back and this fails."""
    _, page, out = build_site(tmp_path)
    for doc in (page, page_at(out, "finding"), page_at(out, "archive")):
        said = text(doc)
        assert "on one rented server" in said
        assert "home computer" not in said
