# Publishing Engine: specification

The source directive is the E.A.T. Media "Autonomous TikTok Publishing & Commerce Engine" master
prompt, v1.0 (cited below by its section numbers). This file is the loop spec built from it, and
the record of every decision the engine makes where that prompt is silent or contradicts itself.

## 1. The loop

```text
TASK:     Publishing engine for the E.A.T. Media catalog.
TRIGGER:  Every 15 minutes (launchd). Each tick runs queued jobs until the queue is empty,
          12 jobs have run, or 25 minutes have passed.
INPUT:    The catalog (seed/catalog.json plus the operator's shelf, catalog/shelf.json),
          manuscripts in manuscripts/<property>/, the claim ledger, the trend inbox, the analytics inbox,
          the sales inbox, receipts.
RULES:    The master prompt's §3 prohibitions and §24 boundaries; brand-voice.md; the repository
          hard rules (keys in env only, YouTube behind a human gate, no private data in the repo).
STEPS:    research -> score -> plan the day -> hooks -> script -> inspect -> render ->
          quality control -> publish request -> receipt -> measure -> review -> learn.
OUTPUT:   A 1080x1920 video with captions and sound, a publishing request carrying its tracking
          code, and a database row for every decision that led to it.
CHECK:    qa.py. Mechanical checks first, then an inspector role that did not write the script.
          Graded again after render by render.quality_control.
ESCALATE: Spending money, paid promotion, anything that cannot be undone, any YouTube release.
```

Done when, for one video: every mechanical check passes; the inspector's score is 75 or more; the
file is 1080x1920 with an audio track, a caption on every beat and a length inside its bucket; the
request exists; and, later, the publishing tool's id is on the post row.

Budget: 12 jobs or 25 minutes a tick; four attempts a job with waits of 2, 15 and 60 minutes; one
rewrite per rejected script. Log: `automation_logs/YYYY-MM-DD.jsonl` and the `runs` table.

## 2. Roles

One process, eleven roles. A role is a system prompt (`seed/roles.json`) plus the job kinds it
owns. Roles never call each other; each finishes its job and queues the next one.

| Role (§14) | Owns |
|---|---|
| Chief Publishing Strategist | `plan_day`, `monthly_audit`, `profile_book` |
| Trend Intelligence Analyst | `trend_scan`, `score_opportunity` |
| Audience Research Analyst | `classify_comments` |
| Literary Voice Specialist | `build_voice`, `library_sync` |
| Creative Director | `develop_hooks` |
| Scriptwriter and Story Editor | `write_script` |
| Video Production Agent | `render_video` |
| Distribution Manager | `publish`, `link_check` |
| Analytics and Experimentation Agent | `measure`, `review_48h`, `weekly_review` |
| Book Commerce and Conversion Agent | `sales_inbox` |
| Autonomous Operations Supervisor | `inspect_script`, `quality_control` |

## 3. States

```text
content: idea -> hooks_ready -> scripted -> approved -> rendered -> ready -> queued -> published
                                  |  ^          |                    |
                                  v  | (one     v                    v
                               rejected rewrite) failed          render_failed

post:    dry_run | requested -> scheduled | draft -> published
                      |              |
                      v              v
                    failed       unconfirmed (24 h past its time, not seen on the platform)

job:     queued -> leased -> done
                     |-> queued again (Retry: transient, with backoff) -> dead after 4 attempts
                     |-> blocked (a precondition is missing; released once a day, or by hand)
```

## 4. The gate

There is no human approval step for TikTok, so the gate is code.

| Check | Kind | Source |
|---|---|---|
| Required script elements; beats in order hook, development, escalation, payoff, conversion | counted | §8 |
| Length inside the bucket; words fit the seconds; enough words to fill them | measured | §8 |
| Opening text five words or fewer; opening visual specified; no banned opening line | counted | §7 |
| One call to action, from the list for its funnel stage | looked up | §17 |
| Five hashtags or fewer; caption within the platform limit | counted | brand-voice.md |
| Script names the source passages it was given | looked up | §4 |
| Quotes are word for word from the manuscript, the closing mark aside; none at all without a manuscript | compared | §4 |
| No invented proof ("bestseller", "award-winning", ...) unless the source text says it | scanned | §3 |
| No price (in history, a dollar amount only as a cited claim gives it); no machine-writing tells; no emojis; no credit to AI as author | scanned | §3, preferences |
| Any percentage, or number of ten or more, appears in the source text | compared | §3 |
| History: at least one cited claim; every cited claim verified and offered to the writer | looked up | §4 |
| History: every figure and every named person or institution appears in a cited claim | compared | §4 |
| A working destination exists for the property | checked daily | §15 |
| Inspector: eight-part rubric, 100 points, threshold 75 | judged | §25 |
| Inspector, shown the source text the writer had, lists no unsupported factual statement | judged, then weighed (R21) | §3 |

A mechanical failure cannot be outvoted by the score.

## 5. Resolutions

Each line is a decision this engine makes that the master prompt does not state. Each is a
constant in `config.py` marked RESOLUTION. Change one there and here together.

| # | Decision | Why |
|---|---|---|
| R1 | The eleven agents are stages of one process, not eleven registered OpenClaw agents | The gateway already runs more agents than its store cap was built for, the model server is efficient at four concurrent requests, and agents cannot fan out to each other inside a turn. A queue gives the same division of labor with one tenant on the model |
| R2 | "No approval gates" applies to TikTok and the other short-form networks. YouTube requests are created as private drafts | The repository rule that YouTube uploads stay behind a human gate is older and stricter; the stricter rule holds |
| R3 | The default is rehearsal (`dry_run`). Going live is one setting | A fresh install must not be able to post by accident |
| R4 | Posts per month are capped (default 20) and the day's plan is cut to fit | The publishing plan in use allows 20. §16's 3 to 5 a day is an "initial test" and "not a permanent requirement" |
| R5 | A history property makes nothing until its claim ledger has a verified claim, and takes its subjects from the ledger | With no reviewer, a source on file is the only thing that can stand in for one |
| R6 | Without a manuscript the engine writes from sales-page copy and may not quote | §4: never manufacture book content |
| R7 | A post is `scheduled` only on a receipt, `published` only when the platform's numbers show it | §16: never claim a publication the integration has not confirmed |
| R8 | A sale is `tracked` only when the order row carries a code that belongs to a real video | §18: no attribution without a defensible mechanism |
| R9 | Readings are taken at 48 hours, 7 days and 30 days. Comparisons use medians | Views are heavy-tailed; one outlier moves a mean |
| R10 | An experiment arm needs 5 measured videos; a difference under 25% is "no difference" | Smaller samples reverse on one video |
| R11 | Flatline: the latest 5 against the 5 before, a drop of 40% or more | §20 gives the window, not the size of drop |
| R12 | A link is broken only on 404, 410, or no answer while other links answer | Stores answer bots with 403 and 503; an outage on this Mac is not a dead link |
| R13 | Speaking rate 2.5 words a second; a script needs at least 60% of the words its length could hold | The voice sets the pace, so too few words render short |
| R14 | Synthetic voice or generated imagery sets the platform's AI-content flag | Platform disclosure rules (§24) |
| R15 | Interest and purchase videos set TikTok's "promoting own brand" flag | Commercial disclosure (§24) |
| R16 | ComfyUI is used only when its queue is empty; otherwise stock plates, then typography | It is shared with the BGF line and with the model server's memory |
| R17 | Comments are stored as text only, with no author | §12: protect commenter identities |
| R18 | A blocked job is retried once a day; a job out of attempts closes its video as `failed` with the reason | §24: retry under a controlled policy, never silently discard |
| R19 | The first run looks for the model server when the configured address is silent: ports named by the Mac's own MLX launch agents, then a short list of common ones, never Ollama's. It changes that one line of the settings file and keeps a copy of the file as it was. At most 3 rounds of work | A wrong port is the likeliest first failure, and the operator should not have to find it by hand |
| R20 | The writer is given a word count for each beat, and a rewrite is told why the last draft was rejected. A narrated beat's length is computed from its words; the writer's own figure is kept on the record and not used | The voice sets the pace at render, so the checks must measure what will be rendered. A length in seconds alone was not followed by the local model |
| R21 | An inspector finding is set aside in one case only: it quotes a line that is in the script, every content word of that line is in the source text the writer was given, and the property is not history. It is recorded as set aside, never dropped. Every other finding rejects the script | The inspector flagged the book's own sales line as an invention. A line built only from the source's words restates the source. History keeps the strict rule |
| R22 | `exchange connect` looks for Google Drive for desktop, uses the folder `EAT_ENGINE_EXCHANGE` in it, and writes that one line of the settings file with a copy kept. With several Google accounts it takes the one that already holds the folder, and asks when none does. Every finished video is copied to `review/` there with a text card, in any publish mode; the newest 30 are kept. A rehearsal still puts nothing in `outbox/` | The operator could not see a finished video without sitting at the Mac, and a path inside Drive is long and has a space in it. Watching a video is not publishing it, so the review copy does not wait for live mode |
| R23 | A voice command is saved only after it has said a test line into a file that decodes; otherwise the settings file is left as it was. The test reports the voice's pace and says so when it is more than 20% from the speaking rate in R13. `narrator redo` renders a finished video again only while every post for it is a rehearsal; one with a request out, a receipt or a live post is left alone. A cloned voice keeps the AI-content flag (R14) | The operator's voice tool is theirs and the engine cannot see it, so the only proof a command works is audio. A video already handed over may be scheduled, and changing its file would make the receipt describe something else |
| R24 | With `EAT_VOICE_PROVIDER=voicestudio` narration is made by the VoiceStudio app through its own local speech API, at `http://127.0.0.1:3900` or the address the app publishes in its data folder. Only an address on this machine is used. Only a voice saved in the app is chosen, and every line first confirms that voice is still listed. `narrator use voicestudio` saves the choice only after the test line of R23 has been spoken. When the app does not answer, the engine opens it and waits up to 90 seconds; after that the render is blocked with the reason, and no other voice is used in its place | The operator's cloned voice lives in that app. A script is unpublished writing and stays on the Mac. Some versions of the app answer an unknown voice in a stock one, so a refusal cannot be relied on. A video in the wrong voice would pass every other check, so waiting is the safer failure |
| R25 | `narrator tune` matches a VoiceStudio voice to the speaking rate in R13 through the app's own speed control. It speaks a fixed passage, measures the pace, sets speed to the old speed times target over measured, and repeats, at most 4 times. A speed is saved only when the measured pace is within 8% of the target, and only between 0.5 and 2.0; otherwise nothing is changed. `narrator use voicestudio` runs it when the test line is off pace. `narrator redo` also takes a video stopped at the render checks, under the same rehearsal-only rule as R23 | A clone speaks at the pace of its reference recording, which can be far from the pace scripts are sized for. Sizing scripts to a rushed voice would make narration too fast to follow, so the voice is matched to the scripts. Only a measurement can say a speed worked |
| R26 | The catalog changes through the operator's shelf, `catalog/shelf.json` in the engine home, applied by `library sync` on demand and every 6 hours. The shelf wins over the seed. A title is marked published only with evidence and a link where it can be bought; otherwise the entry is refused and the title stays as it was. `library add` records as evidence that the store answered for the link on that date. Each manuscript is copied into `manuscripts/<property>/<title>/` and read only when its contents change, so a script keeps pointing at the passages it was written from. The manuscript of a title that is not on sale is kept and not read. Manuscripts may be .txt, .md, .docx, .epub or .html; a .pdf is read only through the machine's own `pdftotext`. A property with text and no reader situations gets a profile drafted by the strategist from that text, with 4 to 8 situations of at most 16 words each, marked as drafted; one written by the operator is never replaced, and sample output is never saved. A property that becomes ready through a sync, a drafted profile or a claims import gets its topics from a scan queued at once, not at the next scheduled one. The shelf can switch the claim-ledger rule on for a property and cannot switch it off | §4: the manuscripts are the authority on what each book says, and the catalog must follow the books as they are released. A shelf in the engine home keeps file paths and unreleased text out of the public repository |
| R27 | Before a draft goes to the gate the writer counts what can be counted or looked up (words of narration against the range, words on the opening screen, beats with no narration, a line listed as a quote that is not in the manuscript) and is asked to put it right, up to 2 times (when the length alone is wrong, by writing only the five spoken lines again, each inside its share of the words); the draft then goes to the gate whatever the count says. The brief names passages and claims in words (`passage 12:`, `claim 34:`), a history script is told to rest on at most 3 sourced claims, the creative director sees those claims before writing a history opening, and an id the model copied into the narration (`[34]`) is taken out of the copy and a claim id written as text is read as its number. In the gate a quote may end on a mark the book does not have, provided its words are the book's in order with none skipped, and in a history property a dollar amount is a price unless a claim the script cites gives that amount | The first scripts written from four full manuscripts were all refused, mostly on arithmetic: twice the words allowed, claim numbers read aloud, a passage number cited as a claim. A count is not a judgment, so the writer can make it first and keep the one rewrite for what the inspector finds. None of this admits a fact the ledger or the book does not hold: an invented claim id, a figure no cited claim gives and a quote with words skipped are refused as before |

## 6. What is not built

| Item | State |
|---|---|
| Wan 2.2 video generation, Qwen image edit | Not wired. Plates are stills with slow movement |
| Whisper caption timing | Not used. Captions are timed from the narration's length |
| ComfyUI and VoiceStudio adapters | Written, never run against the Mac |
| Metricool REST publisher | Written from the official client's request shapes; needs a plan with API access; untested against a live account |
| Buffer, Postiz, TikTok direct posting | Not built |
| Automatic sales pulls | Not built. Sales arrive as exports dropped in the inbox |
| Grok supervisor | Not used. The supervisor role runs on the local model, or on a second model if one is configured |
