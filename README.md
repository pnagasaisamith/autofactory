<img src="assets/banner.png" width="100%" alt="autofactory" />

# Automation Factory (autofactory)

A durable pipeline that turns an idea into a tested, documented automation package, then a demo, a vertical reel, a release, a content queue, and a lead/revenue ledger, with a control-centre UI. Read `docs/STATUS.md` first: it says exactly what is proven, what runs only against mocks, and what needs your credentials. Design is in `docs/ARCHITECTURE.md`.

## Run (Windows, Python 3.11+)

```powershell
python -m venv --system-site-packages .venv
.venv\Scripts\python.exe -m pip install -e ".[dev,video]"   # "video" adds ffmpeg for the reel stage
.venv\Scripts\python.exe -m autofactory serve      # http://127.0.0.1:8765
```

Data (database, artifacts, workspaces, logs, admin token, backups) goes to `./data` (override with `FACTORY_HOME`). The server binds to loopback only; every `/api` call needs the per-install token, which the served UI includes automatically. Copy settings from `.env.example` into real environment variables.

Other commands: `submit --idea "..."`, `status`, `worker`, `health`, `backup`, `restore <file> [--force]` (stop the server first).

## What you get per idea

intake → requirements → product brief → design → generated package → sandboxed build/test with bounded repair → docs + zip → quality review → release (asks you first) → demo → reel (1080x1920, captions, QC) → content queue (asks you before any post). Leads, revenue and analytics are separate services with their own tabs.

Only one project type exists so far (`lead_enquiry`, in `src/autofactory/templates/`). Other ideas stop at the design stage with a clear BLOCKED reason; adding a type means adding a template.

## Test

```powershell
.venv\Scripts\python.exe -m pytest                         # full suite (several minutes: real sandbox, Chrome, ffmpeg)
.venv\Scripts\python.exe scripts\acceptance_test.py        # Phase 1: kill the server mid-job, restart, recover
.venv\Scripts\python.exe scripts\acceptance_phase2.py      # Phase 2: generate, test, repair, package, re-verify
.venv\Scripts\python.exe scripts\acceptance_full.py        # Phases 3-7 end to end through a real server
```

## Cost and safety

Everything runs free and offline by default. The paid LLM path is off and fails closed. Nothing is published, posted, sent or spent without your approval, and publishing adapters degrade to READY_TO_PUBLISH when unconfigured. No secret is stored in the repo; `.env.example` has placeholders only.
