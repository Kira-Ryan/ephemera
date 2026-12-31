# P12 - What does CelesTrak ask of a machine that keeps its Starlink SupGP file, and what is in it?

**Question.** CelesTrak publishes supplemental GP element sets (SupGP) that it fits to operator data, and
serves only the current ones. The plan was to keep each update of the Starlink file, as JSON, every two
hours. What do CelesTrak's rules allow today, and what does the file hold?

**Kills the plan if** the usage policy rules out a regular download, or the file carries no fit RMS.

**Result, 31 Dec 2026.** Allowed, on CelesTrak's terms, which were updated on 16 Nov 2026 and differ from
the plan in three ways: CSV and not JSON, a small directory query before any download, and a machine that
stops when it is answered with anything but HTTP 200. The file carries the RMS.

| Asked | Answer |
|---|---|
| The usage policy, `celestrak.org/usage-policy.php` | Dated 15 May 2026, "Updated 2026 Nov 16". For SupGP: "please use a 2-hour minimum", and "FORMAT=json is ~3 times the size of FORMAT=csv - please use FORMAT=csv". Compressed transfer is asked for. "Only download the data you need, when you are going to use it, and only download data once per update." The directory queries "show the same information as on the parent page. Please don't query these more than once per hour." Limits are being enforced for larger data sets, the Starlink list for GP and SupGP among them |
| What a machine does on an error, same page | It "should immediately stop querying when it receives any non-HTTP 200 responses and report the results to a human for investigation". A 301 or 404 will not go away by asking again; a 403 says what caused a block; on a 500 or 503 "all requests should stop for at least 15 minutes" |
| The directory, `NORAD/elements/supplemental/jsonDir.php`, at 13:10:22 UTC | HTTP 200, 338 bytes on the wire. 14 files, each with `FILE_NAME`, `FILE_SIZE` and `FILE_MTIME`. `starlink.csv`: 1,807,897 bytes, changed 11:42:12 UTC |
| The file, `sup-gp.php?FILE=starlink&FORMAT=csv`, at 13:10:39 UTC | HTTP 200 in 2.0 s, 550,854 bytes on the wire (gzip), 1,807,897 bytes of CSV, which is the directory's `FILE_SIZE`. CRLF line ends. No `ETag` and no `Last-Modified`: the directory is the only way to tell an update from a repeat |
| What is in it | 11,182 rows, one per `NORAD_CAT_ID`, 656 of them 100000 or above. 19 columns: the OMM keywords, then `RMS` and `DATA_SOURCE`. Every `DATA_SOURCE` is `SpaceX-E`. Epochs from 26 Dec 14:16 to 31 Dec 10:43 UTC, median 31 Dec 09:05. `RMS` median 0.218, largest 94.323, in the unit CelesTrak gives it in, which the file does not name |
| Where CelesTrak says it comes from, the supplemental data page | "Derived from latest Starlink ephemeris data from SpaceX's public data repository" |
| A licence | None stated on the three pages read: the supplemental data page, the usage policy and the SupGP query documentation |

Five requests were made, all from the server between 13:09 and 13:11 UTC, with the poller's own
User-Agent, and all were answered 200: the three pages, the directory and the file. The file's SHA-256 is
`a38319ed179fdcbc1832140082f40d1be3a9163522923ac00dd9507c70af5585`. It is kept as the first snapshot, so
that update was downloaded once.

**What it changed.** `archive/supgp_pull.py` asks the directory first and downloads the CSV only when its
`FILE_MTIME` is not the one last downloaded; refuses to ask sooner than two hours after its last request,
whoever started it; does not follow a redirect; and on any answer other than 200 ends the pass. A 500 to
599 is asked again at the next pass, two hours later. Anything else is written to `STOPPED.json`, and no
request is made until a person has read it and removed the file. The alert (`tools/site_watch.py`) reports
a stop, a recorder that has gone quiet, and a day with no new file.

**Not done.** The other 13 files in the directory are small (OneWeb 108,545 bytes, Kuiper 72,247, Intelsat
19,424) and are not kept: the policy asks that only data that is going to be used is downloaded, and
nothing here uses them yet. How often the Starlink file changes is not measured by one request; the
snapshots will show it.

## Method

`curl --compressed` with the poller's User-Agent, one request per URL, three seconds apart for the pages.
Policy text was read from the saved HTML with the tags removed. Column and row counts are from Python's
`csv` module over the saved file; bytes on the wire are curl's `size_download`.
