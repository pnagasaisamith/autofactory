# Status

Updated: 2026-10-28. Everything below was run on this machine; nothing was spent and no credential was read or used.

| Phase | State | Acceptance evidence |
|---|---|---|
| 0 Inspect and plan | Done | `ARCHITECTURE.md` section 1 |
| 1 Foundation | **Done** | `scripts/acceptance_test.py` â†’ `acceptance_run.txt`: submit, hard-kill the server mid-job, restart, state recovered, no duplicates |
| 2 One real automation | **Done** | `scripts/acceptance_phase2.py` â†’ `acceptance_phase2_run.txt`: generated, tested in the sandbox, a bug caught and repaired, packaged, and the unzipped package re-tested with a plain interpreter |
| 3 GitHub | **Done against a local remote and a mock API only** | `acceptance_full_run.txt`, `tests/test_release.py`: passing project pushed after approval and verified; failed, secret-containing or unapproved projects blocked. **Never run against github.com** |
| 4 Demo and video | **Done** | `acceptance_full_run.txt`, `tests/test_reel.py`, `reel_frames/contact_sheet.png`: real demo output, a 1080x1920 30 fps MP4 with audio and captions that passes QC. Voice is a stock fallback, **not the owner's** |
| 5 Social publishing | **Done as READY_TO_PUBLISH + mock-tested publisher** | `tests/test_content.py`, `acceptance_full_run.txt`: approval gate, calendar, queue, Instagram adapter against a mock Graph API, metrics. **Never run against Instagram** |
| 6 Leads and revenue | **Done** | `tests/test_leads.py`, `acceptance_full_run.txt`: enquiry traced lead â†’ campaign â†’ reel â†’ project â†’ repo; booked, collected and pipeline kept separate |
| 7 Reliability and scale | **Done** | `tests/test_reliability.py`: concurrency, crash recovery, emergency stop, crash between push and record, backup/restore, analytics |

`acceptance_full_run.txt` is one run through a real server process covering phases 3 to 7.

**Test suite:** `pytest` 136 passed (about 16 minutes: real sandbox, headless Chrome, Windows speech, ffmpeg and git are exercised, not mocked). `ruff check` clean. All three acceptance scripts pass.

Two things the testing found and fixed that are worth knowing: (1) the system Git crashes on push (below); (2) the first version of the Phase 1 acceptance script only killed the venv launcher, not the server it spawned, so the "restart" was not a real restart. It now kills the whole process tree (`taskkill /T`) and the recovery it demonstrates is genuine.

## What is real and what is not

| Thing | Truth |
|---|---|
| Agents | Rule-based and template-based. **No LLM wrote any code or text.** No market research was done (the brief says `not_performed`). One project type exists (`lead_enquiry`); any other idea stops at the design stage as BLOCKED with that reason |
| Generated automation | Tested locally (41 tests in the sandbox + an independent re-run outside it). It sends nothing and has no WhatsApp or email integration |
| Sandbox | Windows Job Object limits and a scrubbed environment. **Network and filesystem are not restricted** (no Docker) |
| GitHub release | Real `git` and a real local bare remote; GitHub itself only via a mock API. A CI workflow is generated but has not run on GitHub |
| Instagram | Written against Meta's published rules (fetched 2026-10-28), tested against a mock. Needs a Business/Creator account, a token, and **a public URL where you host the video**, which the factory cannot provide |
| Voice | Windows offline stock voice. **Your own voice is not used**: the GPT-SoVITS folder was not touched. Every reel is flagged and every post asks you to confirm |
| Analytics | Observed values only; `None` means unavailable, never zero. Suggestions are proposals and change nothing |
| Revenue | Nothing is invented: all ledgers are empty until you record real events |
| Paid LLM adapter | Written, fake-client tests only, never run live, off by default |

## Needs you (nothing blocks the code; these unlock the real thing)

1. **Repair Git for Windows.** `C:\Program Files\Git` (2.55.0.windows.4) crashes with an access violation on every push and clone. GitHub Desktop's bundled Git works and is used automatically.
2. **GitHub:** a fine-grained token limited to one account (`FACTORY_GITHUB_TOKEN`, `FACTORY_GITHUB_OWNER`). Until then releases stay READY_TO_PUBLISH.
3. **Instagram:** Business/Creator account, a Meta developer app, token (`FACTORY_IG_TOKEN`, `FACTORY_IG_USER_ID`) and somewhere public to host the videos (`FACTORY_PUBLIC_MEDIA_BASE_URL`).
4. **Voice:** decide how your own voice will be produced (the GPT-SoVITS setup is on CPU and will be slow). Until then reels use a stock voice and say so.
5. **Decisions the QA gate lists:** confirm the default MIT licence (`FACTORY_LICENSE_CONFIRMED=1`), give a contact for custom requests (`FACTORY_OWNER_CONTACT`), choose a publishing policy per project.
6. **Docker or WSL2** (optional): would make the sandbox a real isolation boundary.
7. **An LLM provider with a budget** (optional): the only way to generate anything other than the lead-enquiry template.

## Known limitations

- A Python thread cannot be force-killed; on timeout or cancel its late result is discarded (fenced). Long work runs in killable subprocesses.
- **Lease versus slow disks:** this machine shows multi-second I/O stalls under bursts of file creation (probably real-time antivirus scanning). A job that loses its lease three times in a row is dead-lettered (visible in Health, retry by hand). The default lease is 10 s and a keeper thread extends it for the whole execution, but a lease shorter than the worst stall will produce false dead-letters. The chaos tests use a 5 s lease for that reason.
- Instagram has no idempotency key. Duplicate posts are prevented by saving the container and media ids at once and checking recent media for the same caption; a crash in the instant between the API accepting a post and the id being saved is mitigated, not impossible.
- SQLite means one host; restoring a backup needs the server stopped. Artifact files are not included in the database backup.
- The public lead form (`POST /lead/<campaign_ref>`) is unauthenticated by design (it is meant for a website form), rate limited and consent-required; the server binds to loopback, so it is not reachable from outside unless you expose it.
- The UI's proposal pricing/approval steps are API-only; everything else in the brief's control list is in the UI. The UI itself was exercised in the browser in Phase 1 and syntax-checked since; the new tabs were not clicked through.
- Windows only. `ruff format` not applied. Not under git.
