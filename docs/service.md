# Shared service

`crosslayer serve` keeps the runs of several teams in one place: it verifies
and stores uploaded bundles, shows them on web pages, tells the owner of a
contract when it starts to fail, and holds the approved contracts.
It is one process with one data directory, and uses only the Python standard
library and PyYAML.

- [Quick start](#quick-start)
- [Who may do what](#who-may-do-what)
- [Uploading runs](#uploading-runs)
- [Pages](#pages)
- [Contract registry](#contract-registry)
- [Notifications](#notifications)
- [Audit log](#audit-log)
- [Objectives and metrics](#objectives-and-metrics)
- [Running it for others](#running-it-for-others): TLS, backup, limits
- [API](#api)
- [Threat model](#threat-model)
- [What it does not do](#what-it-does-not-do)

## Quick start

```bash
crosslayer token create ci --role uploader > ci.token      # the token is printed once
crosslayer token create alex --role viewer
crosslayer serve                                           # http://127.0.0.1:8420, data in ./crosslayer-data
```

In another terminal:

```bash
crosslayer run experiments/reference/fault_silent_drop.yaml --out runs
crosslayer push runs --server http://127.0.0.1:8420 --token-file ci.token
```

`push` prints the address of the run. Open it and log in with Alex's token.

## Who may do what

Access is by token. A token has a name, a role, and optionally a team and an
expiry date.

| Role | May also |
|---|---|
| `viewer` | read runs, contracts, the registry and `/metrics` |
| `uploader` | upload bundles, propose contract changes |
| `reviewer` | approve or reject contract changes for the token's team |
| `admin` | read the audit log and the notifications, retry a dead notification |

Each role includes the ones above it.

A **team** is a contract owner: the `owner` in contract files. A token with a
team sees the runs that team uploaded and the runs in which it owns a contract.
Any other run is reported exactly like one that does not exist. A token without
a team sees every run. An admin token cannot have a team.

```bash
crosslayer token create rx-lead --role reviewer --team firmware-rx --expires-days 90
crosslayer token list
crosslayer token revoke 1a2b3c4d          # also ends its web sessions, at once
```

These commands work on the data directory, so run them on the service's
machine, with `--data DIR` if it is not `crosslayer-data`. They work while the
service runs.

The **name** is the identity: nobody can approve a change proposed under their
own name, with any token. Give one person one name.

On the web, a person logs in with a token and gets a session of 12 hours.

## Uploading runs

```bash
export CROSSLAYER_SERVER=https://crosslayer.example.com
export CROSSLAYER_TOKEN=...                                # from the CI system's secret store
crosslayer push runs/                                      # bundle directories, exported .zip files, or folders of them
```

The token comes from `CROSSLAYER_TOKEN` or `--token-file`. There is no option
that takes the token itself, because other users of a machine can read the
arguments of a process.

| Exit code | Meaning |
|---|---|
| 0 | every bundle is stored; a failing *run* is not an error of `push` |
| 1 | the service refused a bundle; the others were still sent |
| 3 | no answer after three attempts |
| 4 | wrong address, token, role or path |

Pushing a bundle again changes nothing, so a CI job can be repeated safely.

The service checks a bundle before anything else sees it:

- The archive must hold one bundle directory of plain files: no absolute
  paths, `..`, links, duplicate names (also not by upper and lower case), or
  names that Windows treats specially.
- It may not exceed `--max-upload-mb` (256), 8 times that when unpacked,
  10,000 files, or 100 times its own size once past 32 MiB. A file may not
  unpack to more than it declares.
- Every file must match the manifest, and every file must be in it. This is the
  check `crosslayer verify` makes, plus the scratch files that command ignores.
- The documents the service reads must have the expected shape.
- A run may not start more than an hour in the future, because it would hide
  the runs that follow it.

A stored bundle is named by the SHA-256 of its manifest and never changes. A
second bundle with the same run id and other content is refused (409).

Hashes show that a bundle was not changed after it was made. They do not show
who made it: a person with an uploader token can invent one.

## Pages

| Page | Shows |
|---|---|
| `/` | the latest verdict of each experiment, and what fails now by owner, since when |
| `/runs` | runs, filtered by experiment, verdict and date |
| `/runs/ID` | verdict, first failure with its raw log line, likely origin, timeline, system graph, contracts with their findings |
| `/runs/ID/raw/FILE?line=N` | the lines around one piece of evidence |
| `/compare?base=ID&candidate=ID` | what changed between two runs, contract by contract |
| `/contracts/ID` | one contract's verdicts over time |
| `/registry`, `/proposals/N` | approved contracts and proposed changes, with the approval buttons |
| `/audit`, `/notifications` | for admins |

The pages are plain HTML and work without JavaScript; the content security
policy forbids scripts. The timeline and the graph each have a table with the
same facts.

## Contract registry

The registry holds the contract files that teams have agreed on.

```bash
crosslayer contracts propose sensors contracts.yaml        # role: uploader
crosslayer contracts pull sensors --out contracts.yaml     # the approved version, byte for byte
```

A proposal is compared with the active version, as `crosslayer diff-contracts`
does. The teams that must approve are the owners of the contracts that were added, changed
or removed. If a contract changes hands, its previous owner must approve too.
When the last team approves, the file becomes the next version.

- A contract whose meaning changes needs a new `version` number, or the proposal is refused.
- Nobody approves their own proposal, and an admin cannot approve for a team.
- Any affected team can reject. That closes the proposal.
- Open proposals against the version that was replaced become `outdated`: their
  reviewers saw another comparison. Propose them again.
- A contract id belongs to one file of the registry.
- Approved versions cannot be changed. To undo one, propose the older text with a new version number.

The registry does not force anyone to use the approved file. If a run used a
contract that differs from the approved one, its page and the API say so
(`differs_from_approved`), because the verdict is then about something else.

## Notifications

Pass a file that names a webhook for each owner:

```yaml
# webhooks.yaml: crosslayer serve --webhooks webhooks.yaml
schema_version: 1
owners:
  firmware-rx:
    url: https://hooks.example.com/rx
    secret_env: RX_WEBHOOK_SECRET          # at least 16 characters
  firmware-proc:
    url: https://hooks.example.com/proc
    secret_file: proc.key                  # relative to this file
```

The owner of a contract gets one `POST` when it starts to fail in an experiment,
and one when it passes again. Further failing runs send nothing. With several
seeds, the first failing seed sends `contract.failing` and the last recovering
one sends `contract.recovered`. Inconclusive and skipped results change nothing.
Late uploads of older runs do not either.

```json
{"event": "contract.failing", "text": "pipeline.rx_accounted started failing in sensor-pipeline-silent-drop: ...",
 "owner": "firmware-rx", "contract_id": "pipeline.rx_accounted", "severity": "critical", "verdict": "fail",
 "summary": "...", "first_violation_ns": 14021000, "experiment": "sensor-pipeline-silent-drop", "seed": 42,
 "run_id": "20261222T070010Z-46a0de8d", "started_at": "2026-12-22T07:00:10.112Z", "url": "https://crosslayer.example.com/runs/..."}
```

Check the signature before trusting a request. It covers the time, so refuse
old ones:

```python
import hashlib, hmac, time

def genuine(headers, body: bytes, secret: bytes) -> bool:
    sent_at = headers["X-CrossLayer-Timestamp"]
    expected = "sha256=" + hmac.new(secret, sent_at.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, headers["X-CrossLayer-Signature"]) and abs(time.time() - int(sent_at)) < 300
```

Any 2xx answer within 10 seconds counts as delivered. Anything else is repeated
after 5, 15, 45 seconds and so on, at most 6 hours apart. After 10 attempts, about
10.5 hours, the notification is `dead`: an admin sees it on `/notifications`
and can send it again with `POST /api/v1/deliveries/N/retry`. Waiting
notifications survive a restart. Redirects are failures and are not followed.

A receiver can get the same notification twice, for example if its answer was
lost. `X-CrossLayer-Delivery` is then the same number, so keep the numbers you
have handled. An owner without a webhook gets nothing, and the notification is
listed as `no webhook`.

## Audit log

Every login, refused credential that was once real, denied role, token change,
upload, contract decision and notification is recorded: when, who, what, and the
result. It holds no token, and from inside a bundle only ids, the names of the experiment
and the owner, and the verdict.

Each entry contains the hash of the one before, so a change or a gap shows:

```bash
crosslayer audit verify                       # exit 1 if an entry was changed or removed
crosslayer audit verify --expect 1042:9f3c... # and that this earlier head is still part of it
```

Someone who can rewrite the whole database can also rewrite every hash. Only
`--expect` finds that. Copy the `head` line that the command prints (it is also on
`/audit`) to another system every day, and check against it.

## Objectives and metrics

`/healthz` is public. It answers 200 while the service can read its data and its
notification thread runs, and 503 with the name of the failing part otherwise.
`/metrics` (role `viewer`, `Authorization: Bearer`) is Prometheus text.

| Objective, over 30 days | PromQL |
|---|---|
| 99.5% of requests are answered without a server error | `1 - sum(rate(crosslayer_service_requests_total{status=~"5.."}[30d])) / sum(rate(crosslayer_service_requests_total[30d]))` |
| 95% of overview requests take at most 1 s | `sum(rate(crosslayer_service_request_seconds_bucket{route="/",le="1.0"}[30d])) / sum(rate(crosslayer_service_request_seconds_count{route="/"}[30d]))` |
| 99.9% of uploads do not fail because of the service | `1 - sum(rate(crosslayer_service_uploads_total{outcome="failed"}[30d])) / sum(rate(crosslayer_service_uploads_total[30d]))` |
| 99% of delivered notifications arrive within 5 minutes | `sum(rate(crosslayer_service_webhook_delivery_seconds_bucket{le="300.0"}[30d])) / sum(rate(crosslayer_service_webhook_delivery_seconds_count[30d]))` |

These are targets to start from, not measurements: no installation has run for
30 days. Requests that never reach the process are not in its metrics, so also
probe `/healthz` from outside. Alert on `crosslayer_service_webhook_dead > 0`, on
`crosslayer_service_webhook_oldest_pending_seconds`, and on a rise of
`crosslayer_service_auth_failures_total`. The rest are
`crosslayer_service_webhook_attempts_total`, `crosslayer_service_webhook_queue_depth`,
`crosslayer_service_runs_stored` and `crosslayer_service_start_time_seconds`.

Median time of one page, in milliseconds, asked one at a time (Windows 11, 8 logical
cores, Python 3.11; copies of one failing reference run in 50 experiments):

| Stored runs | Overview | Runs | One run | Contract history | Upload |
|---|---|---|---|---|---|
| 100 | 47 | 17 | 28 | 15 | 252 |
| 1,000 | 109 | 21 | 27 | 28 | 280 |
| 10,000 | 703 | 60 | 72 | 128 | 341 |

The overview reads the history of everything that fails, so it is the first page
to become slow. The reference bundle is 48 KB as an archive and 490 KB stored.

## Running it for others

By default the service listens only on the machine it runs on. With another
`--host` it refuses to start until a usable token exists.

**TLS is not part of the service.** Tokens and sessions would cross the network in
clear text, so put a reverse proxy that ends TLS in front of it, and leave the
service on loopback:

```
# Caddyfile (an example; not tested here)
crosslayer.example.com {
    reverse_proxy 127.0.0.1:8420
}
```

```bash
crosslayer serve --data /srv/crosslayer --public-url https://crosslayer.example.com --webhooks webhooks.yaml
```

`--public-url` is used in links, and an `https` one marks the cookies `Secure`.
The proxy must allow bodies of `--max-upload-mb`, and should limit connections and
requests per client, because the service does not.

| In the data directory | |
|---|---|
| `service.sqlite` | tokens (hashed), sessions, audit log, registry, notifications |
| `index-v1.sqlite` | what the pages search; rebuilt from the bundles if it is missing |
| `bundles/` | the stored runs, never changed |
| `staging/` | uploads in progress; emptied at start |

Everything depends on this directory: whoever can write to it controls the
service. Give it to the service's own user. To back it up, stop the service and copy it, or
copy `bundles/` and take `service.sqlite` with SQLite's `.backup`. To check the
stored bundles against their hashes:

```bash
crosslayer index verify --db /srv/crosslayer/index-v1.sqlite
crosslayer audit verify --data /srv/crosslayer --expect SEQ:HASH
```

Only one service can use a data directory at a time; a second one refuses to start.

## API

Send `Authorization: Bearer TOKEN`. Answers are JSON. Errors have a status, a
stable code and a sentence: `{"error": {"code": "not_intact", "message": "..."}}`.

| Route | Role | |
|---|---|---|
| `POST /api/v1/bundles` | uploader | the `.zip` as the body; 201 stored, 200 already there |
| `GET /api/v1/overview` | viewer | latest runs and what fails, by owner |
| `GET /api/v1/runs` | viewer | `experiment`, `verdict`, `since`, `limit` |
| `GET /api/v1/runs/{run_id}` | viewer | verdict, contracts, first failure, suspects |
| `GET /api/v1/runs/{run_id}/bundle` | viewer | the bundle as a `.zip` |
| `GET /api/v1/compare` | viewer | `base`, `candidate` |
| `GET /api/v1/contracts/{contract_id}/history` | viewer | `limit` |
| `GET /api/v1/registry` | viewer | names, active versions, open proposals |
| `GET /api/v1/registry/{name}/versions/{version}` | viewer | a number, or `active` |
| `POST /api/v1/registry/{name}/proposals` | uploader | the contract file as the body |
| `GET /api/v1/proposals/{id}` | viewer | changes, approvals, who is waited for |
| `POST /api/v1/proposals/{id}/approve` | reviewer | for the token's team |
| `POST /api/v1/proposals/{id}/reject` | reviewer | for the token's team |
| `GET /api/v1/deliveries` | admin | `status`, `limit` |
| `POST /api/v1/deliveries/{id}/retry` | admin | a dead or unsent notification |
| `GET /metrics` | viewer | |
| `GET /healthz` | public | |

The registry and its proposals are visible to every token, whatever its team.

To add routes, put a module with a `ROUTES` table in `crosslayer/service/`:

```python
ROUTES = (Route("GET", "/api/v1/things/{thing}", Role.VIEWER, show_thing),)
```

The server finds it, and checks the role before the handler runs. The access test
covers the new route without being changed.

## Threat model

Protected: the integrity of runs, contracts and the audit log; the tokens; and,
between teams, who sees which run. The operator of the machine is trusted.

| Threat | What stops it | Shown by (in `tests/service/`) |
|---|---|---|
| Someone without a valid token | every route but login, `/healthz` and the stylesheet names a role, checked in one place | `test_access.py` asks every route with no, a wrong, an expired and a too weak token |
| A stolen copy of the database | only SHA-256 hashes of 256-bit random tokens and sessions are stored; compared in constant time | `test_access.py` |
| One team reading another's runs | runs are filtered by team; a hidden run looks like a missing one | `test_access.py` |
| A hostile archive (traversal, links, bombs, duplicates) | limits and names are checked before unpacking, sizes again while unpacking | `test_uploads.py` |
| A changed or half-written bundle | every hash is checked before anything is recorded; the record is the last step | `test_uploads.py` |
| Script or markup in a title, event, log or form | everything is escaped; the content security policy forbids scripts; raw files are only ever shown as text | `test_pages.py` |
| A link that sends the reader elsewhere | evidence links only to files in the manifest; login returns only to local paths | `test_pages.py`, `test_access.py` |
| Another site submitting a form (CSRF) | a token in each form, checked for every page route that changes something; `SameSite` cookies | `test_access.py` |
| Approving one's own change, or taking over a contract | approval is by team, never by the author; the previous owner must agree | `test_registry.py` |
| Loosening a contract locally to make a run pass | the run is marked as differing from the approved contract | `test_registry.py` |
| A contract file built to exhaust the parser | size, nesting depth and expanded size are bounded | `test_registry.py` |
| Someone else posting to a webhook receiver, or replaying | HMAC-SHA256 over time and body | `test_notify.py` |
| A webhook or service address that redirects | redirects are never followed, by the service or by `push` | `test_notify.py`, `test_server.py` |
| Editing the audit log | a hash chain, plus a head kept elsewhere | `test_audit.py` |
| Confusing the HTTP parser | one request per connection; ambiguous lengths are refused | `test_server.py` |

## What it does not do

- **No single sign-on.** No SAML, OpenID Connect or directory; people log in with
  tokens that an operator makes on the command line. Put an identity-aware proxy
  in front if you need it; the service would still ask for a token.
- **No TLS, no rate limit, no cap on connections.** The reverse proxy has to do this.
  Tokens cannot be guessed, but anyone who can connect can use up threads.
- **No signed bundles.** The service proves that a bundle is unchanged, and records
  which token sent it, not that the run really happened.
- **No deletion or retention.** Bundles and audit entries accumulate; watch the disk.
  An uploader can fill it, one bundle at a time.
- **No encryption at rest**, and no protection from the operator of the machine.
- **One process, one machine.** SQLite allows one writer at a time, and there is no
  failover. Uploads are checked in parallel but recorded one by one.
- **Teams are not a wall around the registry or the names.** Every token reads all
  approved contracts and proposals.
- **Notifications carry text from bundles** (`summary`, experiment names). Treat them as untrusted in the receiver.
- **Notifications are at least once, not exactly once** (see above).
- **A contract that is removed while it fails never sends a recovery**, because nothing passes.
- **No load test with many simultaneous users, and no outside security review** has been done.
