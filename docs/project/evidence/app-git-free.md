---
type: project
title: "Git in a Databricks App evidence: free environment"
description: "What a Databricks App can do with git, measured on the free Databricks environment (spec 699, epic 697): the command, the clone, the disk, restarts and simultaneous requests. The push was not run."
resource: "src/bricksmith/portal/**"
timestamp: "2026-12-26T14:00:00-03:00"
audience: both
authority: current
---

# Git in a Databricks App evidence: free environment

- Date: 2026-12-26
- Specification: spec 699 (epic 697), for the portal in an App (spec 698)
- Environment: `free` (explicit named profile, medium App compute). The workspace host, ids, the App's address and the
  identity are intentionally not recorded.
- Versions: Databricks CLI 1.22.1; in the App, Ubuntu 22.04.5, Python 3.11.18, dulwich 1.2.22
- Result: an App reads a public repository with the `git` command, and loses what it wrote on the disk at every restart.
  **The push was not run.**

## How it was taken

One disposable App ran a small server written with the Python standard library, plus `dulwich`, the git client in pure
Python. It answered fixed facts in JSON and had no credential. A local client called it with the caller's own login. The
repository read was `https://github.com/psf/requests.git`, branch `main`: 128 files, 4.5 MB. The git times were taken
inside the App and the start times from the client. Before each restart the App wrote a small marker file in every folder
it can write to, and looked for it afterwards. No script is kept: the open half, a push, needs another program.

## Facts, and what each one means for spec 698

| Question | Measured | Consequence |
|---|---|---|
| Is there a `git` command? | Yes: 2.34.1, with its HTTPS helper | The core can use `git` as it does on a laptop. The version is old: `git fetch --refetch`, for one, needs 2.36, and the core already has another message for that case. The core itself was not run in the App |
| Is there a way without the command? | Yes: `dulwich`, installed from `requirements.txt`, cloned and committed | Not needed. On average its clone took eight times longer, and the `.git` folder was fifteen times larger |
| Does it reach the git host over HTTPS? | Yes, 6 of 6 requests: 0.13 to 0.29 s for the list of refs. The API of the same host answered 403, 6 of 6, to one request without a credential | Git is a way in that works. The API was reached and refused that request; the reason was not looked into, so whether it could serve is not known. Another host, or a workspace with its own network policy, is not known |
| How long is a shallow clone of one branch? | `git`: 0.32 to 1.01 s in 12 clones, 3.2 MB in `.git`, 7.7 MB in all. `dulwich`: 3.6 to 4.4 s in 6 clones, 48.6 MB in `.git` | Cloning when the App starts is affordable. The store of this repository has 769 files and 13.1 MB (`git ls-tree -rl origin/quenching`, 2026-12-26 17:17 UTC); its own clone was not timed |
| How long is a fetch with nothing new? | 0.23 to 0.25 s each, in 4 runs of 5 fetches: one run alone, three beside a reader | Short enough to run before a read that must be fresh |
| Where can it write? | The source folder, the home folder, `/tmp`, `/var/tmp` and `/dev/shm`. Not `/`: the process is not root | The clone goes in `/tmp` |
| How much space is there? | The disk shows 205 GB, 177 GB free; 128 MiB took 0.1 to 1.4 s. `/dev/shm` has 64 MiB | Enough for the store. The figure looks like the whole machine's, so the App's own limit is not known |
| What is left after a restart? | Nothing, in none of the folders, after each of the three restarts below | The clone is a cache. A write is safe only after it is pushed |
| How long does the App take to start? | See the next table | A new deployment is quick, a stopped App takes over two minutes |
| Can two requests use one clone at once? | They can read. When both write, git refuses some and corrupts nothing | See [Two requests at once](#two-requests-at-once) |

### Start and restart

A time is how long the Databricks CLI command took, from the call to its return, unless the cell says "first answer".

| Event | Time | Files left | Note |
|---|---|---|---|
| Create the App and its compute | 180 s | — | once |
| First deployment | 26 s | — | once |
| New deployment over a running App | 13.5 s and 13.4 s; first answer of the new process 11.2 s and 10.9 s after the client started, launched together with the command | none, 2 of 2 | a client that asked again 1 s after each answer saw the old process, then the new one, and no error between them |
| The process ends by itself | not restarted in 900 s, nor in 150 s the second time | none, 2 of 2, after a new deployment | the address answered 502 all that time, with calls about 1.7 s apart in the part of the log that was kept. The platform said `CRASHED` when it was read by hand after the 900 s; it was not read the second time. A new deployment took 14 s and 15 s |
| Stop, then start | stop 43 s and 43 s; start 168 s and 136 s; first answer about 170 s after the first start | none, 2 of 2 | the start brings the last deployment back. The client asked only after the command returned, so the App may have answered earlier; the first answer after the second start was not timed from its beginning |

Free Edition also stops every App 24 hours after its start
([limits](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations)), so this loss is routine there.

### Two requests at once

Two HTTP requests ran on the same clone, each repeating one operation. Counts are of the `git` command.

| Both requests | Result |
|---|---|
| read a file | 80 of 80 answered; the requests overlapped in one of the two runs |
| one reads, the other fetches | all answered, in 3 runs |
| fetch | 13 of 20 worked; the others were refused (`shallow file has changed since we read it`, or a lock) |
| commit in the working folder | 16 of 80 worked; of the 64 refused, 62 met `index.lock` and 2 met `cannot lock ref 'HEAD'` |
| move the branch only if it is still at the commit that was read (`update-ref` with the old value) | 51 of 80 worked; the others were refused |

Every commit that git accepted was in the history afterwards, and `git fsck` found no error. For spec 698: put the
fetches and the writes of one clone in a queue, and treat a refusal as "read again and repeat", never as a failure of the
store. One instance of the App ran; two instances would have two clones, and that was not measured.

## What is still not known

- **The push.** It was not run, because it needs a disposable repository and a credential limited to it. The host answered
  401 to a request for its push service without a credential, 6 of 6 times: the way is open and the login is missing.
  Still to prove: where the App keeps the credential, whether the host accepts the push, how long it takes, and what the
  App does when the branch moved.
- A repository that needs a login to be read.
- The time with the real store and the quenching core in the App.
- A workspace that is not Free Edition.

What the facts already ask of spec 698: clone at the start; push before telling a person that a write was saved, because
an unsent write is lost with the disk; and keep the process alive after an error, because the platform did not restart it.

## Cleanup

The App was deleted, with its uploaded files and the folder that the platform had made for the App's own identity.
That folder was still there after the App was deleted. It held two folders, `.conversations` and `.db_internal`, and
nothing was listed inside them.
The list of Apps afterwards is identical to the one before.
