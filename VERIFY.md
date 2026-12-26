# Verifying an Ephemera cycle

You should not have to trust this project. Every claim an archived cycle makes can be re-checked
from its own artefacts, offline, with one script - and the parts that need a third party
(OpenTimestamps, the Wayback Machine) are checkable against those third parties directly.

## What a cycle directory contains

```
cycle_<manifest sha256[:12]>/
  MANIFEST.txt      the manifest exactly as served by api.starlink.com
  files/<name>.gz   every listed file, gzipped; the recorded hash is of the RAW bytes
  cycle.json        the record: per-file SHA-256 and size, counts, the Merkle root
  root.txt          the root: 64 lowercase hex + one LF (65 bytes)
  root.txt.ots      the OpenTimestamps proof over root.txt's exact bytes
  witness.json      what was stamped and captured, when, and whether it verified
```

## The offline check

```
python archive/verify.py <cycle directory>          # full; add --sample 200 to spot-check
```

It re-hashes every stored file against the record, rebuilds the Merkle root from the recorded
hashes with an INDEPENDENT re-implementation of the documented construction, and checks the root
file's exact bytes and the record's internal counts. The construction, in full (D09): leaves are
the raw SHA-256 digests in manifest order; each layer hashes adjacent pairs as
SHA-256(left || right); an odd trailing node is paired with a copy of itself. That paragraph is
the whole specification - you can reimplement it yourself in a dozen lines rather than trust
`verify.py`.

## The third-party checks

**OpenTimestamps** proves the root existed no later than a Bitcoin block's timestamp. Every
cycle's `root.txt` and `root.txt.ots` are public at `https://ephemera.space/proofs/<sha12>/`, each
day's at `https://ephemera.space/proofs/daily/<date>/`, and each row of the archive page links its
own. With both files in one folder, `ots verify root.txt.ots` gives the full check but needs a
Bitcoin node. A proof can hold several blocks, because its calendars do not all land in the same
one; `ots verify` reports the lowest, and that is the block the site prints. Without a node:
`ots info root.txt.ots` prints each attestation's block height and block merkle root - compare
that merkle root against the same block on any block explorer you trust.

**Wayback Machine** captures prove the inputs existed at the source: each cycle's manifest and ten
files - chosen by index, counting from zero, as `int(sha256(root_hex + ":" + k), 16) mod n_files`
for k = 0, 1, ..., skipping repeats until there are ten - were submitted while live. Fetch a
capture's `id_` URL (in `ledger.json` and `witness.json`) with `curl -s --compressed`, or gunzip it
(the copy is the origin's gzip transfer encoding), and its SHA-256 must equal the recorded hash:
`python archive/verify.py <cycle> --wayback` does exactly that. The manifest is captured under
`MANIFEST.txt?cycle=<sha12>`: the origin serves the same bytes with or without the query (checked
2 Sep 2026), and the query is there because the Wayback Machine would otherwise hand back the
previous cycle's snapshot of that never-changing URL.

Operator ephemerides are predictions, not observations. Inputs are archived by this project and
witnessed by OpenTimestamps and the Wayback Machine; they are not re-fetchable from the source
after one cycle - which is why the witnessing exists.

## A worked example (the first archived cycle)

| Item | Value (as of 31 Aug 2026) |
|---|---|
| Cycle | `cycle_72bcd7796b49`, first seen 2026-08-30 13:32 UTC |
| Files | 17,861 recorded of 17,861 listed |
| Merkle root | `677d3043ef282de6ca7260c2b08e793f527321143ca991a37b9b72e468c520fd` |
| OpenTimestamps | attested at Bitcoin blocks **964903** and 964904 (stamped 15:55 UTC, upgraded 17:06 UTC, 31 Aug 2026) |

A historical footnote: the probe-P2 evidence proof (`probes/p2_witnessing/evidence/`, Bitcoin
blocks 964641, 964667 and 964715) commits to a root.txt whose bytes end in CRLF, because it was written on Windows
before D12 fixed the canonical form; it is kept exactly as stamped, and `ots verify` must be run
against those bytes as they are.

## Cold storage

Each finished cycle is also kept as one tar in S3 Glacier Deep Archive
(`s3://ephemera-space-raw/cycles/<sha12>/files.tar`, eu-west-1) with the tar's SHA-256 in the object
metadata and in the cycle's `ship.json`; the small records sit beside it in Standard class. A
restore takes 12 to 48 hours (Bulk tier); once restored, the SHA-256 of the downloaded tar must
equal the recorded one, and `verify.py` then runs over the unpacked directory as above. The first restore
to be completed, of `cycle_62b7aa5c6b57` on 26 Dec 2026, used the faster Standard tier and was readable
between 8 and 8.5 hours after the request. `archive/restore.py` found the tar, all 11,138 files and the
Merkle root equal to the record.

What the scores are computed from is copied there too, from 26 Dec 2026: the catalogue snapshots
(`gp/`), the score reports with their rows (`score/`) and the daily roots (`daily/`), in Standard
class, each under its path in the spool with its SHA-256 in the object metadata. The globe packs are
not in it, because each is published at packs.ephemera.space.
