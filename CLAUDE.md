# ImaginariumOzone — System Constraints & Operating Guide

A multi-project repository. The components below are **independent** — they share a
git history and a Pages deploy, nothing else. Never wire one into another.

| # | Component | Path | What it is |
|---|-----------|------|-----------|
| 1 | **BGF Production OS** | `backend/`, `src/`, `start.sh` | The main system. Autonomous video-production pipeline for *The Black Genius Files*. Runs locally on the operator's Mac. |
| 2 | **Mission Control** | `docs/bgf/`, `status/` | Public read-only dashboard mirroring pipeline state. Static page on GitHub Pages. |
| 3 | **Published sites** | `docs/`, `site/`, `eatmedia/` | Three static sites deployed by one workflow. |
| 4 | **HoneyDrip Bot** | `honeydrip_bot/` | Python trading methodology framework. Live agentic trading via Robinhood Trading MCP — see Hard Rules. |
| 5 | **Marvel Release Tracker** | `marvel_tracker/` | Personal automation. Daily GitHub Actions cron watching TMDb. |
| 6 | **Circle of Morality / Screenplay Tracker** | `src/CircleOfMorality.jsx`, `src/ScreenplayTracker.jsx` | Earlier React features, preserved at `/circle` and `/tracker`. |
| 7 | **Dixon Grant Studio** | `dixon-grant-studio/` | Grant-writing pipeline and outreach assets. |
| 8 | **RS Options Engine** | `rs_options/` | Risk engine + MVE for the RS Options spec. **Co-pilot mode:** autonomous trade selection via the scan playbook; execution requires the operator's explicit word per trade session. Unattended execution stays locked behind the spec §67 release gate. See `rs_options/robinhood_copilot_playbook.md`. |
| 9 | **DEOS: Emergence** | `deos/` | Deterministic Emergence Operating Specification: the engineering spec for the game *Emergence: The Digital Rise*. Documentation-only subtree, self-contained so it can be extracted into its own repository. `python3 deos/tools/spec_lint.py` must pass before any change under `deos/` merges. |
| 10 | **CinemaWin** | `cinemawin/` | Film development SaaS: guided story intake → 100-point Greenlight Scorecard → finance package (capital stack, 12-slide deck). Vite/React frontend + its **own** FastAPI backend (port 8002), provider-agnostic (Gemini/Groq/Ollama/Anthropic/OpenAI), driven by the five CinemaWin doctrine docs. Also builds as a static browser-only site deployed to Pages at `/cinemawin/`. Self-contained and extractable. See `cinemawin/README.md` and `cinemawin/COOPERATION.md`. |
| 11 | **LaunchAI** | `LaunchAI/` | One-click launcher app for the operator's Mac: starts Ollama, ComfyUI and the BGF Production OS (through its own `start.sh`), opens Claude and Chrome. It only runs each tool's normal start command — it never imports, edits or reconfigures another component. See `LaunchAI/README.md`. |
| 12 | **Futures Co-Pilot** | `futures_copilot/` | Rule engine and playbook for the operator's MES/ES reversal day-trading plan: grades a setup against the 5-point checklist, sizes it, keeps the day's guardrails and a journal. **Decision support only** — it never routes an order. The co-pilot role loads from `.claude/skills/futures-copilot/`. See `futures_copilot/PLAYBOOK.md`. |
| 13 | **Publishing Engine** | `publishing_engine/` | Autonomous short-video publishing and book-sales engine for the E.A.T. Media catalog: research → script → gate → render → publishing request → measure → learn, as one queue-driven process with eleven roles sharing one SQLite file. Runs on the operator's Mac from a 15-minute timer. All state (manuscripts, database, sales, renders) lives in `~/EAT_MEDIA_AUTONOMOUS/`, never in this repo. See `publishing_engine/README.md` and `SPEC.md`. |

**Target platform:** macOS (Apple Silicon). `start.sh` uses BSD `sed -i ''`, narration
falls back to the macOS `say` command, and ComfyUI is tuned for MPS. Linux/CI runs of
the backend work for tests but not the full media pipeline.

---

## Hard Rules (Non-Negotiable)

### Trading — HoneyDrip

| Rule | Enforcement |
|------|-------------|
| `HONEYDRIP_MODE` controls execution | `"paper"` (default) → Alpaca paper endpoint; `"live_mcp"` → Robinhood Trading MCP |
| Abort if `HONEYDRIP_ARMED != "YES"` | Interlock in `config.py` + `engine.py` — required in every mode |
| Alpaca for paper mode only | `alpaca_client.py` hard-codes the paper endpoint |
| Robinhood via official Trading MCP | Authorized for agentic live execution via `https://agent.robinhood.com/mcp/trading` |
| Max position size: 5% of equity | Enforced in `risk_manager.py` |
| Max daily loss: 2% of equity | Hard stop in `risk_manager.py` — no further trades that session |
| All trades logged | `trade_logger.py` records every execution including result |
| Execution playbook | See `honeydrip_bot/robinhood_mcp_guide.md` |

### Trading — Futures Co-Pilot

| Rule | Enforcement |
|------|-------------|
| Decision support only | The package holds no broker or market-data client. Never add a code path that places, changes or cancels an order |
| The operator's plan is canon | The block in `futures_copilot/PLAYBOOK.md` §1 is fingerprinted by `tests/test_docs.py`; it changes only when the operator changes the plan |
| The journal never enters the repo | It lives in `~/.futures_copilot/` (or `FUTURES_COPILOT_HOME`). No journal, export, balance or P&L figure is ever committed |
| A NO TRADE is final | The engine and the co-pilot each hold a veto; neither turns the other's refusal into an approval |

### Secrets — all components

| Rule | Enforcement |
|------|-------------|
| API keys live in env vars only | Never write a key to a file, prompt, dossier, commit, or chat reply |
| `.env` is gitignored; `.env.example` holds empty keys only | Check before every commit that adds config |
| Nothing secret enters `status/production_status.json` | It is committed to a **public** repo — metadata only, never scripts, research text, or keys |

### Publishing

| Rule | Why |
|------|-----|
| Never link Mission Control (`docs/bgf/`) from a public page | It is deliberately unlisted (`noindex, nofollow`) |
| Never remove `rm -f _site/*/CNAME` from `pages.yml` | Custom domains only apply at the artifact root; leaving them breaks the deploy |
| Uploads to YouTube stay behind a human gate | No mode publishes without operator approval |

---

## 1. BGF Production OS

FastAPI backend (port **8001**) + Vite/React frontend (port **5173**), SQLite at
`backend/bgf.db`, media written to `OUTPUT_BASE_DIR`.

```bash
./start.sh          # creates venv, installs deps, runs both servers
```

First run copies `backend/.env.example` → `backend/.env` and exits, asking for
`ANTHROPIC_API_KEY`. That key is the only hard requirement; every other integration
degrades gracefully when unset.

### The 15-stage pipeline (Order v2)

Defined in `backend/pipeline/orchestrator.py` — the `stages` list is execution
order, `ROUTING` is the tier map. Doctrine lives in `BGF_PROMPT_STACK.md`
(stage contracts) and `BGF_PACING_CONSTITUTION.md` (§3 pacing, §6 Flux specs,
§14 gates). Both must stay in sync with `STAGE_ORDER` in
`backend/services/status_sync.py` and the `STAGES` array in `docs/bgf/index.html`.

Three things define v2: storyboard is pulled ahead of voiceover so ComfyUI
starts days earlier; QA gates the master **before** Shorts extraction so a
re-render never forces a 13-clip re-extract; and G0.25/G0.5 size the shot list
against measured VO duration instead of an estimate.

| # | Stage key | Spec | Tier | Pre-work | Autonomy |
|---|-----------|------|------|----------|----------|
| 1 | `batch_primer` | P0.5 Cluster Primer | Opus 4.8 | — | AUTO |
| 2 | `topic_scoring` | P1 Ideation/Score | Opus 4.8 | Ollama titles | CHECKPOINT |
| 3 | `research` | P2 Research | **Fable 5** | — | AUTO |
| 4 | `outline` | P3 Outline | Opus 4.8 | — | AUTO |
| 5 | `script` | P4 Script | Opus 4.8 | — | AUTO_REVIEW |
| 6 | `storyboard` | P6 Storyboard · runs G0.25 + G0.5 | Sonnet 4.6 | Ollama shots | AUTO |
| 7 | `generation` | Asset generation | ComfyUI (Flux Dev) | — | AUTO |
| 8 | `ken_burns` | Motion pass | ffmpeg | — | AUTO |
| 9 | `voice_ssml` | P5 Voiceover | Sonnet 4.6 | — | AUTO |
| 10 | `audio_prod` | P5.5 Audio Production | ffmpeg | — | AUTO |
| 11 | `titles_seo` | P7a Titles + P8 SEO | Haiku 4.5 | Ollama tags | AUTO |
| 12 | `assembly` | Episode assembly | ffmpeg | — | AUTO |
| 13 | `qa_gates` | P10 QA + G3–G5 | Opus 4.8 | code checks | CHECKPOINT |
| 14 | `shorts` | P9b Shorts (post-QA) | Sonnet 4.6 | Ollama captions | AUTO |
| 15 | `upload` | P10.5 Upload / release | YouTube | — | CHECKPOINT |

Steps 6–8 are Track A (visual), 9–10 Track B (audio), 11 Track C (metadata).
Execution is currently sequential in that order; the outputs are identical
either way, so true concurrency is an optimization, not a correctness fix.

Model IDs are centralized in `backend/config.py` (`MODEL_FABLE`, `MODEL_OPUS`,
`MODEL_SONNET`, `MODEL_HAIKU`), and the constitution's constants — word rate,
buffer multipliers, FLEX share, ASL-per-phase, Flux dimensions — live there too
as `BGF_*`. Never hard-code a model string or a doctrine number in a service.

**Tier discipline:** the tier assignment is the product, not an implementation
detail. Research goes to Fable because claim verification is the highest-stakes
step; titles+SEO go to Haiku because they are mechanical. Do not "upgrade" a
stage to a larger model to fix a bad output — fix the prompt in
`backend/prompts/` first.

### Gates G0.25 – G5

G0.25 and G0.5 are computed in the orchestrator; G1–G5 are judged by Opus in
`backend/services/claude_client.py`. All persist to `gate_decisions`. A FAIL raises `HardHalt`, writes a remediation row, and stops the
pipeline — it never silently continues.

| Gate | Stage | Criteria | Pass condition |
|------|-------|----------|----------------|
| **G0.25** VO Pilot | P6 | Renders ~250 words, measures real duration, derives `pilot_scale_factor` and `calibrated_VO_sec` | closes on write; blocks ComfyUI until then |
| **G0.5** Visual Budget | P6 | Per-phase min visual events x buffer (1.20 piloted / 1.25 not); FLEX = last 15–20% | closes when the budget doc exists |
| **G1** Editorial Perspective | P1 | Real institution/person, systems framing, primary-source reconstructable, extends the BGF thesis | binary PASS |
| **G2** Topic Score | P1 | Virality 30 · Retention 20 · Emotional 20 · Monetization safety 15 · Brand 15 | ≥70 PRODUCE · 60–69 REVISE · <60 KILL |
| **G3** Hook Diagnostic | P10 | Cold open /15 · question posed /10 · stakes /10 · visual hook /15 | ≥28/50; auto-fail if cold open ≤4 |
| **G4** Predictive | P10 | CTR + retention likelihood vs. benchmarks (CTR ≥6%, retention ≥45% AVD) | Opus verdict |
| **G5** Monetization + Ethics | P10 | Advertiser safety /50, sensitive content, accuracy risk, exploitative framing | ≥36/50 and ethics clear |

The operator can override a halt from the Control Room. Overrides are recorded — never
add a code path that clears a gate without writing to `mutation_log`.

### Operating modes

Human review pauses, from `human_gates` in the orchestrator:

| Mode | Pauses after |
|------|-------------|
| `ASSISTED` | script · generation · assembly · qa_gates · upload |
| `SEMI_AUTO` | assembly · qa_gates · upload |
| `FULL_AUTO` | qa_gates · upload |

`upload` (P10.5) is a CHECKPOINT in every mode — it assembles the release
package and stops. There is no unattended-publish path.

### Backend layout

```
backend/
  main.py            FastAPI app; routers mounted here
  config.py          all env config + model IDs (single source of truth)
  database.py        schema + async SQLite helpers
  pipeline/          orchestrator.py — stages, routing, gates, SSE events
  services/          claude_client · ollama_client · comfyui_client
                     elevenlabs_client · vidiq_client · status_sync
                     mac_notify
  routers/           episodes · pipeline · assets · analytics · discovery
  prompts/           production_bible.txt + per-stage prompt templates
  ffmpeg/            assembler.py — narration, Ken Burns, xfade, shorts
  youtube/           resumable upload client
```

**Conventions:**
- Every external service exposes `is_configured()` and returns `None`/`[]` on failure.
  A missing key must degrade the feature, never crash the pipeline.
- `production_bible.txt` is the system prompt for every Claude call. Editorial doctrine
  changes belong there, not in Python string literals.
- State changes emit SSE via `orchestrator.emit()` — which also triggers Mission Control
  sync. Any new state transition should go through it.

### Frontend routes (`src/App.jsx`)

`/` dashboard · `/new` create · `/discover` topic feed · `/war-room` analytics ·
`/episodes/:id/{pipeline,script,assets,preview,upload,control-room}` ·
`/circle` · `/tracker`

Production UI lives in `src/components/production/`; the API client is
`src/components/production/api/client.js` — add endpoints there, not inline in components.

---

## 2. Mission Control (public dashboard)

**URL:** `https://dixon8303.github.io/ImaginariumOzone/bgf/` — unlisted, `noindex`.

```
Mac (pipeline runs) ──debounced 5s──▶ status/production_status.json (Contents API)
                                              │
docs/bgf/index.html ──pages.yml──▶ GitHub Pages ──fetched client-side──▶ any browser
```

- `backend/services/status_sync.py` commits the status file when
  `GITHUB_SYNC_TOKEN` is set (fine-grained PAT, Contents R/W, this repo only).
  Unset → silent no-op.
- The page fetches the Contents API (fresh) with a raw.githubusercontent fallback
  (~5 min CDN cache) and localStorage as last resort; refreshes every 60 s.
- `docs/bgf/index.html` is intentionally **self-contained** — no build step, no
  external JS. Keep it that way so it can never break the Pages deploy.
- Payload is metadata only. Adding a field means checking it is safe to publish.

---

## 3. Published sites

One workflow, `.github/workflows/pages.yml`, triggered by pushes to `docs/**`,
`site/**`, `eatmedia/**`:

| Source | Deployed to | Site |
|--------|-------------|------|
| `docs/` | `/` | The Genius Index (assessment) |
| `site/` | `/book/` | Book promo — CNAME `blackgeniusfiles.com` |
| `eatmedia/` | `/eatmedia/` | Company site — CNAME `eatmediatv.com` |
| `docs/bgf/` | `/bgf/` | Mission Control (unlisted) |

`site/404.html` is copied to the artifact root; it is the only 404.

Sign-ups on `eatmedia/pathtogreatness/` post to a private Google Sheet through a Google Apps Script web app, and a local n8n workflow sends the welcome email. Code, email and setup live in `automation/pathtogreatness-signups/` (see its README). The page reads the endpoint from `FORM_ENDPOINT` in `assets/ptg.js`; the endpoint URL is not a secret, but the Sheet holds personal data and stays private.

`eatmediatv.com` itself is served by the separate repo `Dixon8303/eat.media`, a
hand-synced copy of `eatmedia/` with production URLs; this repo's `eatmedia/` is the
staging mirror at `/eatmedia/`. The book's say-able short links (eatmediatv.com/book,
/abe, /quiz, /challenge; Addendum A02) live there and forward to `site/` pages, so a
renamed funnel page needs its redirect updated in both repos.

---

## 4. HoneyDrip Bot

Live agentic trading via Robinhood's official Trading MCP. Signal generation and risk gating run in Python; Claude Code executes approved signals via the MCP.

### Execution modes

| Mode | `HONEYDRIP_MODE` | Platform | Use |
|------|-----------------|----------|-----|
| Paper | `paper` (default) | Alpaca paper endpoint | Backtesting, methodology validation |
| Live MCP | `live_mcp` | Robinhood Trading MCP | Live agentic execution |

### Running — paper mode
```bash
export APCA_API_KEY_ID=your_paper_key
export APCA_API_SECRET_KEY=your_paper_secret
export HONEYDRIP_ARMED=YES
pip install -r honeydrip_bot/requirements.txt
python -m honeydrip_bot.engine
```

### Running — live MCP mode
```bash
export HONEYDRIP_MODE=live_mcp
export HONEYDRIP_ARMED=YES
export HONEYDRIP_EQUITY_ESTIMATE=<your account equity>
pip install -r honeydrip_bot/requirements.txt
python -m honeydrip_bot.engine
# Engine writes approved signals to honeydrip_bot/pending_signals.json
# Then ask Claude Code (with Robinhood MCP connected) to execute them
# See honeydrip_bot/robinhood_mcp_guide.md for the full playbook
```

### One-time MCP setup (on your local machine)
```bash
claude mcp add robinhood-trading --transport http https://agent.robinhood.com/mcp/trading
# Then: /mcp → select robinhood-trading → authenticate
```

Without `HONEYDRIP_ARMED=YES` the engine aborts immediately in any mode.

---

## 5. Marvel Release Tracker

Watches TMDb for new/changed Marvel Studios releases, syncs a dedicated iCloud
calendar, sends push/SMS. Runs daily at 13:00 UTC via
`.github/workflows/marvel_tracker.yml`. Setup in `marvel_tracker/README.md`.

---

## 9. DEOS: Emergence

Specification-only component. `deos/DEOS.md` is the root contract (identity,
identifier scheme, canonical vocabulary, shared registry, game-facing invariants);
the module specs live in `deos/docs/` in dependency order: Foundation → Core →
ECS → Runtime → Protocol → Play → MVS. There is no code to build or run.

- **The product is a game.** Every mechanism must state its player-facing
  consequence; DEOS-Play owns the loops, Catalyst interface, Chronicle, and
  retention rules. Never strip that layer to "simplify" the engineering.
- **Identifiers are enforced.** Requirements are defined once as
  `### REQ-PREFIX-nnn:` headings under the module that owns the prefix
  (`deos/DEOS.md` §3.2). `python3 deos/tools/spec_lint.py` must report 0 errors
  before commit. Retired `EESS-` IDs appear only in lineage/Supersedes rows.
- **Extraction path.** The subtree has its own README, LICENSE, CHANGELOG and
  CONTRIBUTING; split it out with `git subtree split -P deos` when it graduates
  to a standalone repo. Nothing under `deos/` may import from or link to the
  other components, and `pages.yml` does not deploy it.

---

## 10. CinemaWin

Self-contained product at `cinemawin/`: React frontend (`cinemawin/src/`, Vite on
port **5174**) and its own FastAPI + SQLite backend (`cinemawin/backend/`, port
**8002**, both configurable via `CINEMAWIN_PORT`). `cinemawin/start.sh` runs both.
Ported from a Base44 app: the UI is unchanged, the Base44 SDK is replaced by
`cinemawin/src/api/client.js`. Nothing under `cinemawin/` imports from `backend/`
or `src/`.

- **Two build modes, one codebase.** The default build is served by the FastAPI
  backend. `npm run build:static` (`CINEMAWIN_MODE=static`) produces a
  browser-only site — hash routing, projects in `localStorage`, sample AI output
  — which `pages.yml` deploys to `/cinemawin/`. Never write code that assumes
  `window.location.pathname` is the route.
- **Provider-agnostic.** `services/providers.py` speaks the Anthropic protocol
  and the OpenAI-compatible protocol, which covers Gemini, Groq, OpenRouter,
  Cerebras, Together, Ollama and OpenAI. Several have a free tier, so no paid
  account is required. Provider, key and models resolve in `config.py`; never
  hard-code a model string or a base URL in a service.
- **Doctrine numbers live in `cinemawin/doctrine.json`**, loaded by
  `backend/config.py` and imported by `src/lib/doctrine.js` so Python and the
  browser cannot drift. Editorial doctrine lives in
  `backend/prompts/doctrine/*.md`, with one deliberate exception: the
  house-style preamble in `services/llm.py` (`HOUSE_STYLE_PREAMBLE`).
- **Hard rules are enforced in code, not trusted to the model.**
  `services/postprocess.py` forces the 12 scorecard categories and maximums,
  recomputes the total, applies the §II verdict thresholds, renames and
  re-balances the 4 capital-stack layers to exactly 100%, computes the equity
  gap from the ceiling, snaps the budget tier, and pads the deck to the 12 §V
  slide titles. Add a model-backed number, add its enforcement.
- **Paid content is withheld server-side, not blurred.** `pad_deck_slides` and
  the waterfall gate on the caller's plan, so locked slides never reach the
  browser. A CSS blur alone is a data leak; do not regress this.
- **Sample output must announce itself.** Demo responses carry `demo: true` and
  the UI renders `<SampleNotice />`. A user must never mistake canned text for a
  reading of their film.
- **Demo mode** (`CINEMAWIN_DEMO_MODE=1`) runs the whole UI with no key;
  `/api/health` reports it. With demo off and no provider, the functions return
  503 — they never fabricate a result.
- **Plans gate the paywall.** `score_locked` / `pitch_deck_unlocked` are derived
  from the owner's plan on every read and client writes are ignored. No billing
  exists; operators use `tools/set_plan.py`.
- **Contributor contract:** `cinemawin/COOPERATION.md` — file ownership, work
  packages, and the verification gate. Point external contributors there.
- **Verify before you claim:** `cd cinemawin && npm run build && npm run build:static`,
  then `cd backend && .venv/bin/python -c "import main" && .venv/bin/python -m pytest -q tests`
  (pytest comes from `requirements-dev.txt`).

---

## 11. LaunchAI

Desktop launcher for the operator's Mac. `LaunchAI/install.sh` builds `LaunchAI.app`; the app is a
copy of `launchai.sh`, which also answers `stop` and `diagnose`.

- **Settings live outside the repo** — `~/.launchai/config.sh` (the operator's, never overwritten) and
  `env.sh` (written by `install.sh`). Never hard-code a path, port or app name in `launchai.sh`: add a
  default at the top and a commented line to `config.example.sh`.
- **PATH.** A Finder-launched app gets a bare `PATH`, so `ollama`, `docker` and `node` look missing.
  `install.sh` saves the Terminal's PATH; do not decide a tool is absent from the bare one.
- **Readiness is checked over HTTP, never by port.** Docker, Vite and Open WebUI accept connections
  before they can answer. The checks are `/api/health`, `/system_stats`, `/api/version` and `/health`.
- **Secrets.** Only test that `ANTHROPIC_API_KEY` is non-empty and read `OLLAMA_MODEL`; never print
  `backend/.env`. `diagnose` hides any log line that looks like a key.
- **Open WebUI + Qwen is an opt-in extra** (`START_OPEN_WEBUI="yes"`). The BGF Production OS does not use it.
- **bash 3.2** (the macOS system bash): no associative arrays, `mapfile` or `${var,,}`.
- **Verify before you claim:** `bash LaunchAI/tests/run_tests.sh` and
  `shellcheck LaunchAI/*.sh LaunchAI/tests/run_tests.sh`. The icon is drawn by `LaunchAI/make_icon.py`
  and committed; the Mac never runs it.

---

## 12. Futures Co-Pilot

Deterministic rule engine for one discretionary plan: 1-minute reversals on MES/ES at pre-marked
15-minute zones, 09:30–11:30 New York time. The model reads the chart and grades criteria 1–4; the
engine checks those grades against the prices, the clock and the journal, does all arithmetic, and
keeps the day's counters. `python3 -m futures_copilot status` is the entry point; `README.md` is the
operator's guide and `PLAYBOOK.md` the operating protocol.

- **The plan is canon; everything else is labelled.** Every enforced number lives in `config.py`
  as PLAN (the operator's words), RESOLUTION (the engine's reading where the plan is silent),
  OPTION (a rule the plan does not contain, off by default) or ASSUMPTION (costs). Never write one
  inline. A new rule the plan does not state goes in as an OPTION and a row in `PLAYBOOK.md` §6.
- **State is the journal.** Nothing is stored but an append-only JSONL file; settings, zones,
  trades and the day's counters are rebuilt from it on every run, in any line order. Violations are
  derived from the whole journal on every run, so a record logged late is judged against everything
  around it. Records are never deleted (`void` cancels one). An unreadable journal answers NO TRADE.
- **The mirror is checked.** In a cloud session the journal is copied to a private Google Sheet and
  restored from it. Every export ends with a digest of the whole journal, and `journal import`
  refuses rows that do not match it or that contradict a record already held. Rows no digest vouches
  for still import, but their settings, zones and removals count from the moment of the import, such
  an import locks a session day before the close, and every import leaves an `import` record that
  cannot be voided. A digest cannot vouch for rows that never reached the mirror, so a restore made
  inside the window holds every approval until the trader confirms the day against the broker
  (`journal confirm`). Nor can it tell a copy that lost its newest rows from an older one, so
  every restore ends with the co-pilot reading the settings and zones back to the trader. Do not weaken that check, and never commit the sheet's address. The rows are
  saved outside the repository (`~/.futures_copilot/`), never in the working tree.
- **Exact arithmetic.** Prices are whole ticks and money is whole cents. No floats decide a verdict.
- **Controls freeze at the open.** A change that loosens a rule waits for the next session; one
  that tightens applies at once. Do not add a path around this.
- **Market hours are terse.** `check` prints the verdict twice: the bullets-only brief the co-pilot
  relays (inside the plan's 150 words), then the full detail. Keep both.
- **Documents are tested.** Every command shown in `README.md`, `PLAYBOOK.md` and the skill file
  must parse, and the sample answers must be the engine's real output (`tests/test_docs.py`).
- **Self-contained.** Standard library only, Python 3.9+, no import from or into another component.
- **Verify before you claim:** `python3 -m pytest futures_copilot/tests -q`.

---

## 13. Publishing Engine

One deterministic Python process, eleven roles, one SQLite database. `python3 -m publishing_engine tick`
is the only thing the scheduler runs; each role is a system prompt in `seed/roles.json` plus the job
kinds it owns, and roles hand off through the job queue. `README.md` is the operator's guide,
`SPEC.md` the loop spec and the record of every RESOLUTION, `operator/OPERATOR.md` the instructions
for the agent that holds the publishing connection.

- **The gate is code.** TikTok has no human approval step, so `qa.py` is the approval step:
  mechanical checks first, then an inspector role that did not write the script. A failed
  mechanical check cannot be outvoted by a score. Add a rule, add its check and its test.
  The inspector reads the source text the writer had. `qa.weigh_findings` sets one kind of finding
  aside, on the record: a quoted script line made only of the source's own words, and never for a
  history property (SPEC R21). Do not widen it.
  The writer counts its own draft first and is asked to fix what a count finds (SPEC R27). That
  count approves nothing: the draft goes to the gate either way.
- **History is made from the claim ledger or not at all.** A property with `requires_claim_ledger`
  takes its subjects from verified claims, and every figure and name in the narration must appear
  in a cited claim. Never loosen this to get more Black Genius Files output.
- **Nothing is invented.** Without a manuscript the engine writes from the seeded sales-page copy
  and may not quote the book. The `stub` model provider exists for tests; its output is marked and
  `publish.py` refuses it. Never seed a title as published without `status_evidence`.
- **Publication is proved, not assumed.** A post is `scheduled` only on a receipt carrying the
  publishing tool's id and `published` only when platform analytics show it. Do not add a path
  that marks either without that evidence.
- **YouTube stays gated.** Requests for a network in `GATED_NETWORKS` are private drafts. The
  operator's "no approval gates" instruction covers the short-form networks only (SPEC R2).
- **Rehearsal is the default.** `EAT_ENGINE_PUBLISH_MODE` is `dry_run` unless set to `live`, and a
  monthly cap holds output inside the publishing plan's allowance.
- **The first run is one command.** `first-run` finds the model server when the configured address
  is silent (never Ollama's port), corrects that one line of `engine.env` with a copy kept, runs
  the work and reports in plain words. Only it, `exchange connect`, `narrator set`,
  `narrator use` and `narrator tune` edit the operator's settings file, one line at a time through `firstrun.save_setting`, which keeps a copy
  of the file as it was.
- **The voice is the operator's tool.** The engine calls it through one template (`EAT_VOICE_CMD`)
  and saves a command only after it has spoken a test line (SPEC R23). `narrator redo` re-renders a
  finished video only while every post for it is a rehearsal. A cloned voice is still synthetic:
  never clear `ai_generated` for one.
- **VoiceStudio is spoken to, never replaced.** With `EAT_VOICE_PROVIDER=voicestudio` the engine
  asks the app on this Mac, over its local speech API, for each line in a voice the operator saved
  there (SPEC R24). Keep it to a loopback address, keep the check that the saved voice is still
  listed before every line, and never fall back to another voice when the app is silent: the render
  waits and says why. `narrator tune` saves a speed only after measuring that it brings the voice to
  the pace scripts are sized for (SPEC R25); do not save one on arithmetic alone.
- **The catalog changes through the shelf.** `catalog/shelf.json` in the engine home lists each book,
  the evidence that it is on sale, where to buy it and where its manuscript is; `library sync` applies
  it, on demand and from the timer (SPEC R26). A title is marked published only with evidence and a
  buy link, the text of a book that is not on sale is kept but never read, and the shelf cannot switch
  the claim-ledger rule off. A drafted reader profile is marked as drafted and never replaces one the
  operator wrote. The shelf names files on the operator's Mac, so it never enters the repository.
- **The review folder is for watching.** With an exchange folder set, every finished video is
  copied to `review/` in any publish mode (SPEC R22). Nothing reads that folder back, and a rehearsal
  still puts nothing in `outbox/`. Never treat a file in `review/` as a request.
- **The repo is public; the engine home is not.** Manuscripts, the database, sales, analytics,
  account and brand ids, and `engine.env` live in `~/EAT_MEDIA_AUTONOMOUS/`.
  `tests/test_catalog.py` scans the package for identifiers and keys.
- **Every number is labelled** in `config.py` as DIRECTIVE (the master prompt), RESOLUTION (this
  engine's decision, listed in `SPEC.md` §5) or ENV. Never write one inline.
- **Documents are tested.** Every `engine ...` command in the three documents must parse, and the
  numbers they quote are checked against `config.py` (`tests/test_docs.py`).
- **Self-contained.** Standard library plus Pillow and ffmpeg, Python 3.9+, bash 3.2 for
  `install.sh`. No import from or into another component. ComfyUI is shared with the BGF line, so
  the adapter is off by default and only adds work to an empty queue.
- **Verify before you claim:** `python3 -m pytest publishing_engine/tests -q`.

---

## Credentials

| Variable | Component | Notes |
|----------|-----------|-------|
| `ANTHROPIC_API_KEY` | BGF | **Required.** Everything else is optional. |
| `GITHUB_SYNC_TOKEN` | Mission Control | Fine-grained PAT, Contents R/W, this repo only |
| `ELEVENLABS_API_KEY` | BGF voiceover | Falls back to macOS `say` |
| `VIDIQ_API_KEY` | BGF intelligence | Falls back to model estimates |
| `COMFYUI_BASE_URL` / `OLLAMA_BASE_URL` | BGF | Local services; skipped if down |
| `YOUTUBE_CLIENT_SECRETS` | BGF upload | OAuth client JSON path |
| `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` | HoneyDrip | Paper keys only, never committed |
| `HONEYDRIP_ARMED` | HoneyDrip | `YES` only in a confirmed paper environment |
| `CINEMAWIN_LLM_API_KEY` / `CINEMAWIN_SECRET_KEY` | CinemaWin | Own `.env` in `cinemawin/backend/`. Any provider (Gemini/Groq/Ollama free tiers); `CINEMAWIN_DEMO_MODE=1` runs with no key at all |
| `METRICOOL_USER_TOKEN` / `EAT_LLM_API_KEY` | Publishing Engine | Optional. In `~/EAT_MEDIA_AUTONOMOUS/system_config/engine.env`, outside the repo. The default publisher needs neither |

Copy `backend/.env.example` → `backend/.env`, `honeydrip_bot/.env.example` →
`honeydrip_bot/.env`, and `cinemawin/backend/.env.example` → `cinemawin/backend/.env`
locally. All three `.env` files are gitignored.

---

## Working in this repo

- **Verify before you claim.** `cd backend && .venv/bin/python -c "import main"` and
  `npx vite build` both pass before any commit touching those trees. The frontend build
  has broken twice from merges — always run it.
- **Keep the four stage lists in sync** (orchestrator `stages`, orchestrator `ROUTING`,
  `status_sync.STAGE_ORDER`, dashboard `STAGES`). Changing the pipeline means changing
  all four plus `BGF_USER_GUIDE.md` and this file. A mismatch is silent: the dashboard
  renders segments that never light up and drops stages it doesn't recognize.
- **Doctrine lives in `BGF_PACING_CONSTITUTION.md` and `BGF_PROMPT_STACK.md`.** Pacing
  numbers, buffers, and Flux specs belong in `config.py` as `BGF_*` constants sourced
  from those docs — never inline in a stage function.
- **The operator is non-technical.** `BGF_USER_GUIDE.md` is the user-facing manual —
  update it whenever behavior the operator sees changes, in plain language, and give
  exact commands rather than describing them.
- **Never commit a secret**, including in an example file or a test fixture.
