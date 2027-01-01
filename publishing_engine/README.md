# E.A.T. Media Publishing Engine

Finds a subject, writes a short video about one of your books, checks it, renders it, hands it to
your publishing tool, reads the results, and adjusts. It runs on your Mac every 15 minutes without
being restarted or prompted.

It is one program with one database. The eleven roles in the master prompt (strategist, trend
analyst, voice specialist and the rest) are stages of that program. Each owns named jobs, writes to
the same memory, and hands work to the next through a queue. `SPEC.md` holds the design and every
decision made where the master prompt was silent.

## What it will and will not do

| It does | It never does |
|---|---|
| Write only from text you gave it: your manuscripts, your sales pages, your sourced claims | Quote a book it has not been given, or state a price |
| Reject its own script when a check fails, and say which check | Let a high creative score override a failed accuracy check |
| Make a history video only from a claim in the ledger, with its source | State a date, figure or name for Black Genius Files that no cited claim carries |
| Record a post as scheduled only when the publishing tool returned an id | Report a post as published because it asked for one |
| Count a sale as TikTok's only when the order carries that video's code | Credit TikTok with a sale it cannot trace |
| Hold videos when the month's posting allowance is used up | Discard a finished video, or post past the allowance |
| Send YouTube uploads as private drafts for you to release | Publish to YouTube unattended, spend money, or buy reach |

## Set it up (once, on the Mac)

```bash
cd ~/ImaginariumOzone
bash publishing_engine/install.sh
```

That creates `~/EAT_MEDIA_AUTONOMOUS/` with the folder tree, a settings file, and a runner script,
then prints an audit. Nothing is scheduled and nothing can post yet.

Every command below is run through the runner, which loads your settings:

```bash
alias engine=~/EAT_MEDIA_AUTONOMOUS/system_config/run_tick.sh
engine doctor
```

The short way to a first video is one command. It finds your model server if the settings file
has the wrong address, runs the work, and opens the folder of finished videos. Nothing is posted.

```bash
engine first-run
```

It can take a while on the local model. If it stops, it says why in plain words. If it ends with
NO VIDEO YET, every script was rejected by the checks; run it again and it starts a fresh set.

To watch the videos from your phone, connect the engine to Google Drive. It needs Google Drive
for desktop on the Mac, signed in. Every finished video is then copied to the folder
`EAT_ENGINE_EXCHANGE/review/` in your Drive, with a short text card saying what it is and what is
said in it. The folder is for watching: nothing in it is sent anywhere.

```bash
engine exchange connect
engine exchange show
```

To narrate in your own voice from the VoiceStudio app, run one command. The engine finds the app on
this Mac, picks your saved voice, says one test line and saves the choice only if audio comes back.
With more than one saved voice it lists them and asks you to name one. Then re-voice the videos
already finished; one that was handed over for publishing is left alone.

```bash
engine narrator use voicestudio
engine narrator use voicestudio --voice "your voice name"
engine narrator voices
engine narrator tune
engine narrator redo
```

Scripts are sized for a voice that speaks 2.5 words a second. If your voice is faster or slower, the
engine matches it in the same step: it reads a short passage, measures the pace, changes
VoiceStudio's speed for your voice and measures again, and saves a speed only when the pace is
right. `engine narrator tune` does that by itself at any time. `engine narrator redo` also picks up
a video whose last render failed its checks.

VoiceStudio has to be installed and your voice saved in it. The engine opens the app when it is
closed. If the app cannot be reached, the video waits and the audit says why; it is never narrated
in another voice instead. Only a VoiceStudio on this Mac is used, so a script never leaves it.

For any other voice tool, give the engine the command that makes it speak. The
command must contain `{text_file}` (the words to say) and `{out_file}` (where the audio goes);
`{voice}` is there for a tool that takes a voice by name. The engine says one test line with it
and saves the command only if audio comes back, so a wrong command changes nothing.

```bash
engine narrator show
engine narrator set "/path/to/your/voice/tool --text-file {text_file} --out {out_file} --voice {voice}" --voice "your voice name"
engine narrator test
```

A cloned voice is still a synthetic voice, so these videos keep the platform's AI-content label.

## The books

The engine keeps a shelf: one file, `~/EAT_MEDIA_AUTONOMOUS/catalog/shelf.json`, that lists each
book, the proof that it is on sale, where to buy it and where its manuscript is on this Mac
(`.epub`, `.docx`, `.txt`, `.md`, `.html`, or `.pdf` when the Mac has `pdftotext`). A filled-in
example is in `publishing_engine/templates/shelf.json`.

```bash
engine library show
engine library sync
engine library add --title "Example Book" --link https://www.example.com/the-book --manuscript ~/Documents/Books/Example.epub
```

`engine library show` lists every book: whether it is on sale, whether its text is loaded, and
whether it is being marketed or why not. `engine library sync` applies the shelf: it copies each
manuscript into the engine home, reads the ones that changed and builds the book's voice profile.
The timer runs the same sync every six hours, so a corrected manuscript or an edited shelf is picked
up without a command.

`engine library add` is the short way to put a new book on the shelf. It checks that the store
answers for the link, records that as the evidence, loads the manuscript, and asks the strategist
to draft who the book is for from the book's own text. A book added to a property that already has
a reader profile keeps that profile. Correct a drafted profile by editing the shelf.

A book that becomes ready is given its topics straight away and joins the next day's plan. The
plan is made once a day and shares the day's videos between the books that are ready, so a new
book's first video appears within a day of the timer's next run, not the moment it is added.

Three rules hold whatever the shelf says:

| Rule | Why |
|---|---|
| A book is marked on sale only with evidence and a link where it can be bought | Nothing is marketed that a viewer cannot buy |
| The manuscript of a book that is not on sale is kept but not read | A video cannot quote or describe a book before it is out. The text is read by itself once the shelf says the book is on sale |
| Black Genius Files still needs its claim ledger | History is made from sourced claims. Loading the book does not replace them |

For the claim ledger, fill in a copy of `publishing_engine/templates/claims.csv` and import it:

```bash
engine claims import ~/Desktop/claims.csv
engine catalog show
```

A manuscript can also be copied by hand into `~/EAT_MEDIA_AUTONOMOUS/manuscripts/<property>/`
(the property folder names are `feelings_messengers`, `black_genius_files`, `for_her`,
`path_to_greatness` and `young_owners`); the next sync reads it.

If the audit says the language model is unreachable, open
`~/EAT_MEDIA_AUTONOMOUS/system_config/engine.env` and set `EAT_LLM_BASE_URL` to the address of your
MLX server, ending in `/v1`, or run `engine first-run`, which finds it.

Metricool's free plan allows 20 posts a month, so `EAT_ENGINE_MONTHLY_POST_CAP=20` and the engine
makes only as many videos as that allowance can carry. Raise the number if you change plans.

## Feeding it

| You have | Put it here | Then |
|---|---|---|
| A trend you noticed | A copy of `templates/trends.json` in `trend_intelligence/inbox/` | Nothing. The next round reads it. It needs a source and a date |
| TikTok numbers from Metricool | A `.json` file in `analytics/inbox/` (shape: `templates/analytics_tiktok.json`) | Nothing |
| A Payhip or KDP sales export | `sales_data/inbox/payhip__december.csv` (the channel, two underscores, any name) | Nothing |
| A new sourced fact | A row in your claims CSV | `engine claims import ~/Desktop/claims.csv` |
| A new book, or a new edition of one | Its entry on the shelf (`catalog/shelf.json`) | Nothing, or `engine library sync` to load it now |

## Experiments

One variable at a time, one experiment per book property.

```bash
engine experiment new --name "Hook type, January" --property feelings_messengers --variable hook_type --arms curiosity,story --metric full_watch_rate --days 14
engine experiment list
engine experiment eval --id 1
```

A result is `inconclusive` until every arm has five measured videos. The report gives the case for
continuing and the case for changing course from the same numbers.

## Every command

```bash
engine first-run
engine exchange connect
engine narrator test
engine status
engine doctor
engine dashboard
engine review --days 7
engine catalog show
engine library show
engine catalog classify for_her growth
engine roles
engine run trend_scan
engine requeue-blocked
engine measure
engine sales import ~/Downloads/payhip.csv --channel payhip
engine stop
engine resume
```

`engine stop` is the kill switch: every tick does nothing until `engine resume`. To remove the
timer altogether: `bash publishing_engine/install.sh --unschedule`.

## Where things are

Everything the engine makes lives in `~/EAT_MEDIA_AUTONOMOUS/`, outside this repository. This
repository is public; manuscripts, sales figures, account ids and keys never enter it.

| Folder | Holds |
|---|---|
| `agent_memory/engine.sqlite` | The shared memory: catalog, ideas, scripts, scores, posts, results, lessons |
| `scripts/`, `rendered_videos/` | What was written and what was rendered |
| `publishing_queue/`, `published_archive/` | Requests waiting for a receipt, and those that got one |
| `reports/` | `dashboard.html`, weekly and monthly reviews |
| `automation_logs/` | One line per tick: every job, who ran it, how it ended |
| `system_config/engine.env` | Your settings |
| `EAT_ENGINE_EXCHANGE/` in Google Drive | Once connected: `review/` holds the newest 30 finished videos to watch; `outbox/`, `receipts/`, `analytics/` and `trends/` are how work crosses to the publishing agent |

## For developers

Python 3.9+, standard library plus Pillow and ffmpeg. No import from or into another component.

```bash
python3 -m pytest publishing_engine/tests -q
```
