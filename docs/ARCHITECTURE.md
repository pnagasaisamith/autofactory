# Architecture: Autonomous AI Automation Factory

Status of this document: Phase 0 proposal, updated as Phase 1 was built. Items marked **(built)** exist and are tested; **(planned)** do not exist yet.

## 1. Phase 0 inspection findings

Inspected 2026-10-28. Secret values were never printed; only variable names were listed.

| Area | Finding |
|---|---|
| Project folder | Empty at start (no repo, no code, no `BRIEF.md` file; the brief was supplied in the prompt). Greenfield. |
| OS / hardware | Windows 11 Home, 15.7 GB RAM, about 85 GB free on C:, no NVIDIA GPU. |
| Python | 3.13.8 with `fastapi`, `uvicorn`, `pydantic` v2, `httpx`, `anthropic`, `openai`, `edge-tts`, `faster-whisper`, `imageio-ffmpeg` already installed. `pytest` and `ruff` were not; installed into the project venv `.venv` (free). |
| SQLite | Python's built-in `sqlite3` 3.50.4 (WAL and `RETURNING` supported). No `sqlite3` CLI, not needed. |
| Other tools | `git` present (identity configured). `node` present. **Missing on PATH:** `docker`, `gh` (GitHub CLI), `ffmpeg` (a binary exists inside `imageio-ffmpeg`), `psql`. Chrome is installed (headless capture for Phase 4). |
| Configured credentials (names only) | `ANTHROPIC_*` variables exist in the environment. They appear to belong to the Claude Code harness, so the factory **does not use them**. The factory reads its own `FACTORY_ANTHROPIC_API_KEY` and ships with the paid-LLM path off. No GitHub, Meta/Instagram, WhatsApp, telephony, voice-clone, or object-storage credentials were found. |
| Existing reusable code | The owner's reel tooling in an earlier private reel project (transcribe, HTML-to-MP4 reel pipeline, voice scripts) is **deliberately not read or modified** this session, as instructed. It is reuse material for Phase 4. |
| Services | None running. Ports 8765/8766 free. |

### Risks found

1. **No Docker.** Phase 2 must run generated code, and Docker is the usual sandbox. Fallback: a disposable temp directory, a subprocess with a scrubbed environment (no inherited secrets), Windows Job Object limits (memory, CPU time, process count), and no credentials. This is weaker than a container and is listed as a known limitation. Option to evaluate then: WSL2 or installing Docker Desktop (free for personal use; owner decision).
2. **No GitHub CLI.** Phase 3 will use the GitHub REST API with a fine-grained token scoped to one repo set, or `gh` once the owner approves installing it.
3. **CPU-only machine.** Local TTS/voice cloning will be slow; plain TTS fallback is required (Phase 4).
4. **Instagram publishing** needs a Business/Creator account and a Meta app. Eligibility must be checked against Meta's current rules before building (Phase 5). Until then the output state is `READY_TO_PUBLISH`. Verified in Phase 5: Reels also need a **publicly reachable video URL**, which the factory cannot provide without hosting.
5. **The system Git is broken for push and clone** (found in Phase 3). `C:\Program Files\Git` (2.55.0.windows.4) crashes with an access violation inside `receive-pack` and `upload-pack`. GitHub Desktop's bundled Git 2.53 works. The release adapter probes each candidate with a real push round-trip and uses the first that works; the owner should repair or update Git for Windows.

## 2. Key decisions and trade-offs

| Decision | Choice | Why / trade-off |
|---|---|---|
| Language / API | Python 3.13, FastAPI, pydantic v2 | Already installed; typed, validated artifacts are the core of the agent contract. |
| Database | **SQLite (WAL)** now; SQL kept in one place so Postgres can replace it | Zero cost, zero ops, survives restart, transactional claims. The brief suggests PostgreSQL for multi-user; that is a Phase 7 migration when there are several machines. |
| Queue | Own durable queue **in the same SQLite DB** (`jobs` table with leases) | No Redis/Celery to run or pay for. Gives retries with backoff, idempotency keys, timeouts, dead-letter state, cancellation, restart recovery. Limit: one host. |
| Process model | API and worker threads run in one process by default; `python -m autofactory worker` runs a worker alone | Simple for a laptop; a split API/worker is a flag, not a rewrite. |
| Agents | Plain Python functions that take a typed context and return a pydantic model | "Small understandable components"; no framework. Roles split only where it improves quality. |
| LLM | Provider adapter. Default `heuristic` (offline, free, **labelled as heuristic in every artifact**). `anthropic` adapter is available behind an explicit key and budget | Keeps paid services at zero. Heuristic output is rule-based, not research, and says so. |
| Success rule | A stage succeeds only after its artifact is written, re-read, hash-checked, schema-validated and passes stage-specific checks | The brief: text from an agent is not success. |

## 3. Component view

```
 Browser UI (static HTML/JS)          CLI (serve | worker | submit | status)
        │ HTTP + token                         │
        ▼                                      ▼
 ┌────────────────────────── FastAPI app (api.py) ──────────────────────────┐
 │ auth token · Host check · intake validation · secret redaction · controls │
 └──────────────┬───────────────────────────────────────────────────────────┘
                │ calls
        ┌───────▼────────┐        ┌───────────────────────────┐
        │ Coordinator    │◄──────►│ SQLite (WAL): projects,   │
        │ (pipeline.py)  │        │ jobs, artifacts, events,  │
        │ stage graph,   │        │ questions, cost_records,  │
        │ next-stage,    │        │ settings                  │
        │ status derive  │        └───────────▲───────────────┘
        └───────▲────────┘                    │ claim / heartbeat / complete
                │ complete_job()      ┌───────┴────────┐
                └─────────────────────┤ Worker threads │  run handler with timeout,
                                      │ (worker.py)    │  heartbeat, fencing
                                      └───────┬────────┘
                                              │ ctx → typed output
                                  ┌───────────▼────────────┐
                                  │ Agents (agents/*)      │  heuristic or LLM provider
                                  └───────────┬────────────┘
                                              ▼
                              data/artifacts/<project>/<kind>.json  (+sha256)
                              data/logs/factory.jsonl (redacted)
```

Rules that keep it maintainable: every state change goes through `jobs.py` / `store.py` functions that take a connection, so the Coordinator can combine several changes in one transaction. Agents never touch the database.

## 4. Data model (built)

- `projects`: id, title, status (derived), priority 1 (high) to 5, `paused`, `cancelled`, publishing preference, the redacted intake JSON.
- `jobs`: one row per project per stage. `status` in `QUEUED, RUNNING, SUCCEEDED, DEAD, CANCELLED, BLOCKED`; `attempt`, `max_attempts`, `run_after` (backoff), `lease_expires`, `worker_id`, unique `idempotency_key`, `last_error`.
- `artifacts`: one row per project per kind with path, sha256, size, schema name, version, `proof_level` (`Generated` in Phase 1; the brief's ladder is Generated, Built, Tested locally, Tested against a sandbox, Tested against a live service, Deployed, Verified in production).
- `events`: audit and log trail (level, source, message, redacted JSON data) per project and job.
- `questions`: the single focused question the requirements agent may ask.
- `cost_records`: per-call provider, model, tokens, USD, `estimated` flag.
- `settings`: global pause, emergency stop.

Project status is **derived** from jobs and flags by one function, so it cannot drift: `CANCELLED`, `NEEDS_INPUT`, `FAILED`, `RUNNING`, or `AWAITING_NEXT_STAGE` (all built stages done, next stage not built).

## 5. Job lifecycle (built)

```
 enqueue ──► QUEUED ──claim──► RUNNING ──verified artifact──► SUCCEEDED ──► next stage enqueued
               ▲                 │  │
               │   backoff retry │  ├─ lease expired / worker died (reaper) ─┐
               └─────────────────┘  ├─ error or timeout, attempt < max ──────┴─► QUEUED (run_after = backoff)
                                    ├─ error, attempt == max ───────────────────► DEAD (dead-letter, retry by hand)
                                    ├─ missing credential / budget / question ──► BLOCKED
                                    └─ cancel ──────────────────────────────────► CANCELLED
```

- **Claim** is one `BEGIN IMMEDIATE` transaction: pick the next runnable job (not paused, not cancelled, `run_after` reached, under the global concurrency cap), set RUNNING, bump `attempt`, set a lease.
- **Heartbeat** extends the lease while the handler runs. A job whose lease expires (process killed) is requeued by the reaper, which every worker runs each tick. That is the restart recovery path.
- **Fencing:** completion only applies if the job is still RUNNING with the same `attempt` and `worker_id`. A stale worker (timed out, cancelled, emergency-stopped) cannot overwrite newer state.
- **Idempotency:** `idempotency_key = project:stage`; enqueue is `INSERT OR IGNORE`, so a crash between steps cannot create duplicate stage jobs. Artifacts are upserted per project and kind.
- **Limits:** handler timeout per stage, max attempts per stage, exponential backoff with cap, global concurrency cap, global pause, per-project pause, emergency stop (running jobs are released back to QUEUED without burning an attempt).
- Known limit: a Python thread cannot be force-killed. On timeout the result is discarded (fencing). Long or untrusted work (Phase 2 builds, Phase 4 renders) runs in a **subprocess** that can be killed.

## 6. Pipeline

The pipeline is a linear chain; each stage is one job with a typed, verified artifact.

| Stage | Built | What it produces | Honest label |
|---|---|---|---|
| intake | yes (P1) | validated, secret-redacted idea; project record | Recorded |
| requirements | yes (P1) | `RequirementsSpec`: confirmed vs assumed, integrations, credentials, costs, one question at most | Generated (rule-based) |
| research_prd | yes (P1) | `ProductBrief`; research is `not_performed`, never invented | Generated (rule-based) |
| design | yes (P2) | `TechnicalDesign` from a matching template, or BLOCKED if none matches | Generated (template) |
| generation | yes (P2) | runnable package rendered from a versioned template; every file hashed | Generated (template) |
| build_test + self_repair | yes (P2) | `TestReport`: sandboxed syntax, lint, tests, static safety, dependency, secret scan, smoke; bounded repair (default 2 rounds) with full regression; escalates instead of looping | Tested locally |
| documentation | yes (P2) | README, architecture diagram, demo script, test report, real example output, regression run, zip + sha256 | Tested locally |
| quality_review | yes (P3) | verdict `ready / needs_owner_decision / not_ready` with disclosures | n/a |
| github_release | yes (P3) | deterministic local git repo + CI workflow; push only after approval; verified remote head | READY_TO_PUBLISH, or PUBLISHED (local remote / mock-tested GitHub) |
| demo | yes (P4) | the package run in the sandbox on synthetic data; transcript + screenshot tied to the package hash | Local demo |
| reel | yes (P4) | 1080x1920 30 fps MP4, SRT captions, script with sourced claims, QC report, metadata; queued as a content item | Built |
| social_publish | **module** (P5) | content queue, approvals, calendar, Instagram adapter, metrics | READY_TO_PUBLISH unless configured |
| lead_capture, conversion | **module** (P6) | leads, stages, drafts, proposals, ledgers | n/a |
| analytics, improvement | **module** (P7) | observed metrics (None = unavailable), proposal-only suggestions | n/a |

`social_publish`, `lead_capture`, `conversion`, `analytics` and `improvement` are ongoing services driven by the API and a scheduler thread, not per-project jobs; the UI shows them under Content, Leads & revenue and Insights.

### Added by Phases 2 to 7

- **Sandbox** (`sandbox.py`): disposable copy, scrubbed environment, Windows Job Object limits (memory, process count, CPU time, kill-tree on timeout, kill-on-close), `python -E -s -B`. Not a network or filesystem sandbox (no Docker here); recorded in every test report.
- **Templates** (`templates/`): the project type is a registered `Template` (files, keyword match, test-to-source map for repair, demo faults). One exists (`lead_enquiry`). No match means the design stage is BLOCKED; free-form generation needs an LLM and is not built.
- **Approvals**: `approvals` table and API. A job raises `ApprovalRequired` and parks as BLOCKED; approving resumes it, rejecting cancels it. Used for releases and for every public post.
- **Publishers** (`adapters/`): GitHub (REST + git push, never overwrites different history), a local bare remote, Instagram Graph API (container, poll, publish, verify, resume without duplicates), media (Chrome, TTS, ffmpeg).
- **Idempotency**: `publications` has a unique idempotency key per release commit and per post; commits are deterministic so a retry rebuilds the same commit; Instagram container and media ids are saved immediately and the recent-media list is checked before publishing.
- **Operations** (`ops.py`): health and integrity checks, SQLite online backup with verification and pruning, restore that refuses to overwrite without `force`.
- **Writer fairness** (`db.py`): in-process writes queue on a lock; idle workers use read-only pre-checks so they never take the write lock for nothing.

Unbuilt stages are shown in the UI as `NOT BUILT`, never as progress.

## 7. Security (Phase 1 scope)

Built: loopback-only bind (`127.0.0.1`), per-install admin token required on every API call, `Host` header allow-list (blocks DNS rebinding), strict input validation (`extra=forbid`, length limits), secret-pattern redaction on intake, logs and events, UI renders all stored text with `textContent` (no HTML injection), idea text is treated as untrusted data and never executed or used as an instruction source, no secrets in the repo (`.gitignore`, `.env.example` placeholders only), audit events for every control action.

Planned: sandboxed build execution (Phase 2), scoped GitHub token and secret scanning (Phase 3), approval gates for risky actions (Phase 3 onward), backups and Postgres (Phase 7).

## 8. Provider adapters (Module S)

| Adapter | State |
|---|---|
| LLM: `heuristic` (default) | built, free, deterministic |
| LLM: `anthropic` | built, **not tested against the live service** (fake-client tests only); off unless `FACTORY_LLM_PROVIDER=anthropic` and a key and budget are set |
| GitHub | built; **mock API + real git only, never run against github.com** |
| Local git remote | built, tested for real (git push to a bare repo) |
| Instagram Graph API | built against Meta's rules as read on 2026-10-28; **mock Graph API only**; blocked without token, account id and a public video URL |
| Voice: stock TTS (Windows speech) | built, offline, free. The owner's voice clone is **not configured and not touched** |
| Voice: edge-tts | written, **untested** (network), off by default |
| Video: headless Chrome frames + ffmpeg | built, tested for real |
| Notifications | file only (`data/notifications.jsonl`) |
| Object storage, email, WhatsApp, telephony, CRM | not built; each would be one adapter degrading to a saved state |

## 9. Phase plan and state

All seven phases have a working vertical slice with tests; see `STATUS.md` for what is proven and what is not. Each phase closes only when its acceptance condition is demonstrated, not when code exists.
