# P11 - Does GitHub start a check when it is asked to?

**Question.** Since 26 Dec 2026 a check outside the server reads the live site and fails if any part of the
archive has stopped (`tools/site_watch.py`). Its first version asked GitHub for a run every hour. Do the
runs come, and if not, what does start on time?

**Kills the plan if** nothing on GitHub does: the alert would then need a service of its own.

**Result, 26 Dec 2026, with counts to 29 Dec.** The schedule cannot be relied on. A push starts a run within
seconds, and a job it starts can be held for a set time.

| Asked for | What happened |
|---|---|
| A run every hour (`23 * * * *`), on `main` from 12:42 UTC | **None** at 13:23, 14:23 or 15:23, and still none at 15:52. By 10:12 on 29 Dec ten had come where 69 were due, 3.6 to 10.9 hours apart |
| A job started by a push and held 5 minutes | Started after 5 min 8 s |
| The same, held 60 minutes | Started after 60 min 7 s |
| The finished workflow on a test branch, started by a push and held 5 minutes | Started after 5 min 7 s, was given the time of the build, passed |
| The finished workflow, started by hand | Not held, passed |
| The finished workflow on `main`, started by the server's build of 17:04 UTC and held 310 minutes | Started after 310 min 6 s, found the build of 21:05, passed |
| The same for every build to 02:28 UTC on 29 Dec, 16 with that one | Each started after 310 min 6 s to 310 min 9 s, and all passed |
| A held job that fails, pushed with the server's own key | In the owner's GitHub notifications 22 s after it ended, and the email arrived |

GitHub's documentation says a scheduled run can be delayed, and dropped when load is high enough. Users
report far worse since 26 Aug 2026: one count of 636 public workflows, from 28 Nov to 4 Dec, found 547 of
them running one to three times a day whatever they had asked for
([discussion 207346](https://github.com/orgs/community/discussions/207346)). That count is theirs and was
not repeated here.

**What it changed.** Every build the server pushes now starts the check, which is held for 310 minutes and
then looks for a newer build. Builds are four hours apart, so a server that has stopped is found by the
check its last build started. The schedule stays, to repeat the alarm while a fault lasts.

## Method

A hold is a repository environment with a wait timer, made with
`gh api -X PUT repos/Kira-Ryan/ephemera/environments/<name> -F wait_timer=<minutes>` and named by the job
with `deployment: false`, which keeps it out of the repository's list of deployments. The 5 and 60 minute
jobs were pushed from the server, because GitHub reports a failure to the account the push belongs to.
Times are from the job's `created_at` to its `started_at` as GitHub gives them. Runs 51963917885,
51963917977, 51964708384, 51964708463 and, on `main`, 51979802478; the counts to 29 Dec are from GitHub's list
of this workflow's runs on `main`. The test branches and test environments were deleted afterwards.

## Limits

- Under three days. The schedule may recover, and nothing depends on it if it does not.
- The server has been running throughout, so no real stop has been caught yet.
- The email comes only while the owner's GitHub settings ask for failed workflows, and nothing here checks
  that they still do.
