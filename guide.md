# Interview Guide: Conversational Feedback Voice Agent

This is a living document, updated each phase. Use it to rehearse explaining the project end to end.

---

## 1. The 30-second pitch

> "I built a voice agent that calls customers for product feedback and has a *real conversation*
> instead of reading a questionnaire. It supports English and Hinglish. The live agent focuses
> only on talking naturally: it reacts, follows up, and stops when the customer is busy. A separate
> step afterwards extracts structured feedback from the transcript. The hardest parts were Hinglish
> speech recognition and keeping response latency under about 800 ms."

## 2. The problem and the core insight

- Most feedback bots feel like a viva: fixed questions, no reaction to the answers.
- **Insight:** give the agent *goals to learn about*, not *questions to ask*, and keep data
  extraction out of the live call. The agent can then talk like a person, and we still get
  structured data (decision.md D5, D7).

## 3. Architecture (target)

```
Customer DB → start call (browser WebRTC now, Twilio later)
  → Pipecat pipeline: audio → VAD/turn detection → STT → LLM: Claude Haiku or Gemini Flash-Lite, via LLM_PROVIDER (goal prompt + tools) → TTS → audio
  → call ends via tool (end_call / schedule_callback / escalate_to_human)
  → transcript → Claude Sonnet extraction (JSON schema) → SQLite → dashboard
```

Latency budget: STT ~200 ms + LLM first token ~300–400 ms + TTS first audio ~150 ms ≈ **< 800 ms**.

## 4. Phase log

### Phase 0: provider spike

**Goal:** pick STT and TTS providers that handle Hinglish, based on measurements rather than guesses.

**What's in `spike/`:**
| File | What it does |
|---|---|
| `testset.json` | 12 utterances: English, Hindi, Hinglish, names/numbers, all things a feedback call would contain |
| `tts_bench.py` | Time-to-first-audio and total time for Cartesia / ElevenLabs / Sarvam; saves WAVs to listen to |
| `record.py` | Records *your* voice for each sentence (press Enter to start/stop) |
| `stt_bench.py` | Runs Deepgram + 3 Sarvam modes on clean and phone-quality audio; strict / loose WER + optional Claude judge |
| `common.py` | Audio conversion (ffmpeg), the phone simulation, the Hinglish-aware WER scorer |

**How to run:**
```bash
cp .env.example .env        # add the keys you have; providers without keys are skipped
uv sync
uv run python spike/tts_bench.py --runs 2
uv run python spike/record.py --speaker me
uv run python spike/stt_bench.py --judge
```
Results go to `spike/results/*.json`, with a summary table printed to the terminal.

**How to read the results:**
- TTS: compare **warm p50 time-to-first-audio** (the first run includes TLS setup, so it's excluded), then *listen* to the `mx_*` clips. Naturalness can't be measured with a number.
- STT: compare **loose WER on Hinglish + phone audio** and the **judge score**. Pay special attention to negations and numbers ("nahi", "das baje"), because those flip the meaning.


### Phase 1: live voice loop

**Goal:** talk to the agent through a browser mic in English or Hinglish, with interruptions working and latency measured.

**What's in `agent/`:**
| File | What it does |
|---|---|
| `bot.py` | Builds the pipeline, greets on connect, saves the transcript, logs latency per turn |
| `services.py` | Env-driven STT/TTS/LLM factories plus a startup check for keys |
| `prompts.py` | Voice rules (short replies, mirror the customer's language, romanized Hindi) and a minimal Phase 1 persona |

**The pipeline (say this in interviews):**
```
transport.input()   browser mic audio over WebRTC
→ STT               streaming speech-to-text (Deepgram Nova-3, language=multi)
→ user aggregator   Silero VAD + Smart Turn v3 decide when the user's turn starts and ends
→ LLM               Claude Haiku 5.5 (low effort) or Gemini 3.5 Flash-Lite (minimal thinking), streaming tokens (D32)
→ TTS               starts speaking on the first sentence, before the reply has finished generating
→ transport.output()
→ assistant aggregator  records what was *actually spoken* (cut short on barge-in)
```
- **Barge-in:** when VAD detects the user speaking, Pipecat sends an interruption that flushes the LLM and TTS and stops audio playback.
- **Why the assistant aggregator comes after the output:** if the customer interrupts, the transcript stores only what they *heard*, not the full reply the LLM wrote. Extraction (Phase 3) should never credit the agent with words the customer didn't hear.

**How to run:**
```bash
uv run python agent/bot.py
```
Then open **http://localhost:7860** in Chrome (not an embedded preview, which blocks the mic), click **Connect**, and talk.
Each call writes `calls/<id>/transcript.json` and `calls/<id>/latency.jsonl`.

### Phase 2: conversation design

**Goal:** make it *feel* like a conversation (the original requirement) while still covering the useful topics, and handle the situations real calls throw at you.

**What changed:**
| File | What it does |
|---|---|
| `data/customers.json` | 4 seed customers: a late delivery (c001), a resolved ticket (c002), an open complaint (c003), no consent (c004) |
| `agent/prompts.py` | Goal-based prompt: *topics to learn about*, not questions; situation playbook; voice rules; scripted opener |
| `agent/call.py` | `CallState` plus the 3 tools and `run_tool()`, shared by voice and text |
| `agent/bot.py` | Tools wired in, scripted opener, silence and time-limit guards, `END` on provider failure |
| `agent/textchat.py` | The same conversation in a terminal: no mic, no STT/TTS keys needed |

**How the prompt avoids the "viva" feel (explain this in interviews):**
1. **Topics, not questions.** "Learn how delivery went" rather than "Q3: rate the delivery 1–10".
2. **Follow the thread.** "it's good but a bit noisy" → ask about the noise, don't jump to the next topic.
3. **React before asking**, one question per turn, 1–2 sentences.
4. **Use what we know.** The customer's facts are in the prompt, so the agent can say "it came a bit late, right?"
5. **Permission to skip.** Covering 3 topics well is explicitly better than rushing through 6.
6. **Extraction happens after the call**, so the agent never needs to "fill a field".

**How to try it (only needs the LLM key: `GEMINI_API_KEY` or `ANTHROPIC_API_KEY`, per `LLM_PROVIDER`):**
```bash
uv run python agent/textchat.py --customer c001
```
Try these:
- c001 in Hinglish ("haan, blender accha hai but thoda late aaya")
- "I'm driving right now" → should offer a callback
- c003: "the iron is still leaking and nobody replied!" → should escalate and give a ticket number
- "are you a bot?" → should say yes honestly
- `--customer c004` → refused (no consent)

### Phase 3: extraction and storage

**Goal:** turn every call into structured, trustworthy feedback in a database, without the live agent ever filling a form.

**Flow after a call ends:**
```
calls/<id>/transcript.json
→ normalize()        both raw formats → [{speaker, text}]; system notes, thinking, tool payloads removed
→ upsert call row    outcome, callback time, turns, escalations (always stored, even if extraction fails)
→ skip?              busy / declined / no response / < 5 customer words → status "skipped", no model call
→ Sonnet 5.5         structured output validated against the CallFeedback Pydantic schema
→ verify_quotes()    drop any quote that isn't really in the customer's words
→ feedback row       status "done"   (on any error: status "failed", retried by the CLI)
```

**Files:**
| File | What it does |
|---|---|
| `db/database.py` | Schema, auto-seed, all SQL in one place |
| `extraction/normalize.py` | Canonical turn format |
| `extraction/schema.py` | `CallFeedback`: what we extract and the rules for each field |
| `extraction/extract.py` | The Sonnet call and the quote check |
| `extraction/ingest.py` | The pipeline plus a CLI for retries and backfills |
| `tests/test_phase3.py` | 11 tests, no API key needed |

**How to run:**
```bash
uv run pytest -q
uv run python agent/textchat.py --customer c001     # chat, then extraction runs automatically
uv run python -m extraction.ingest                  # retry anything pending/failed
sqlite3 data/feedback.db "select call_id, overall_sentiment, summary from feedback"
```

### Phase 4: dashboard

**Goal:** let a product or support person see what customers are saying and what needs action, then drill into any call.

**Pages:**
- **Overview (`/`):** KPI tiles; sentiment split; sentiment per topic (diverging bars); open issues by category; call outcomes; an "issues to act on" table sorted by severity; recent calls.
- **Call (`/calls/{id}`):** the transcript as chat bubbles (system and tool events in grey) next to the extracted feedback: summary, topics with verbatim quotes, issues, suggestions, escalations with a Resolve button, and voice latency (median/p90) when `latency.jsonl` exists.
- **Escalations (`/escalations`):** every ticket the agent raised, open and urgent first.
- **JSON API:** `/api/overview`, `/api/calls` and `/api/calls/{id}`, built on the same queries.

**Files:** `web/queries.py` (all aggregation in SQL using `json_each`), `web/app.py`, `web/templates/`, `web/static/`, `db/demo.py`, and `tests/test_phase4.py` (6 tests).

**How to run:**
```bash
uv run python -m db.demo                                  # build demo data (no keys needed)
FEEDBACK_DB=data/demo.db uv run python -m web             # http://127.0.0.1:8050
uv run python -m web                                      # real calls from data/feedback.db
```

**Checked in the browser:** light and dark mode, hover tooltips, the call page, and phone width (no horizontal scroll).

### Phase 5: frontend split (D39)

**Goal:** a public site and a dashboard that can leave localhost, built the way Bolna, Vapi and Bland do it.

```
apps/site       Next.js landing page (static export)          http://localhost:3001
apps/dashboard  React + Vite + shadcn/ui, Clerk login         http://localhost:5173
web/            FastAPI: /api for the dashboard (+ old Jinja pages on :8050, localhost only)
```

**One-time Clerk setup (you do this; it needs your account):**
1. Create an application at clerk.com (email sign-in is enough).
2. **API keys:** copy the publishable key into `apps/dashboard/.env.local` as `VITE_CLERK_PUBLISHABLE_KEY=pk_test_...` (see `apps/dashboard/.env.example`).
3. **JWKS URL:** in the same page, copy the JWKS URL (`https://<your-app>.clerk.accounts.dev/.well-known/jwks.json`) into `.env` as `CLERK_JWKS_URL`.
4. **Sessions → Customize session token:** add `{"email": "{{user.primary_email_address}}"}`. Without it the API can't tell who you are.
5. In `.env`: `ALLOWED_EMAILS=you@example.com` (comma-separated) and `DASHBOARD_ORIGINS=http://localhost:5173`.
6. Optional: **Restrictions → Sign-up mode → Restricted**, so strangers can't even create an account.

**How to run (three terminals):**
```bash
uv run python -m web          # API on 127.0.0.1:8050 (FEEDBACK_DB=data/demo.db for sample data)
pnpm install                  # once
pnpm dev:app                  # dashboard on http://localhost:5173
pnpm dev:site                 # landing page on http://localhost:3001
```

**Files:** `web/auth.py`, `web/app.py` (the `/api` router), `tests/test_api_auth.py`, `apps/dashboard/src/` (`lib/api.ts`, `pages/`), `apps/site/app/` (`page.tsx`, `_components/`).

### Phase 6: evals and deployment (D44-D51)

**Persona evals** (text, Gemini plays the customer and judges):
```bash
uv run python evals/personas.py                    # 10 personas, once each
uv run python evals/personas.py --only safety_iron busy_callback --runs 3
```
Each line shows `x/y checks`, the outcome and tickets, then every failed check with its reason. Full transcripts go to `evals/results/personas.jsonl`.

**Deploying** (needs your accounts; nothing is live yet). In this order, because each step needs the URL the previous one printed:
1. **Postgres:** create a database (Neon or Supabase, in or near Mumbai) and copy its URL. The bot and the API both use it as `DATABASE_URL`. Tables and the sample customers are created on first connect. To bring your existing calls along (D49):
   ```bash
   uv run python -m db.copy_to_postgres --to 'postgresql://...' --dry-run   # counts only
   uv run python -m db.copy_to_postgres --to 'postgresql://...'             # copy (safe to re-run)
   ```
2. **Bot on Pipecat Cloud:**
   ```bash
   docker build --platform linux/arm64 -t <you>/feedback-agent:0.1 .
   docker push <you>/feedback-agent:0.1
   # put the production keys (SARVAM_API_KEY, GEMINI_API_KEY, LLM_PROVIDER, STT_PROVIDER,
   # TTS_PROVIDER, DATABASE_URL...) in .env.production, never in the image
   pipecat cloud secrets set feedback-agent-secrets --file .env.production
   pipecat cloud deploy        # reads pcc-deploy.toml; set `image` there first
   ```
   A session takes `{"customer_id": "c005"}` as its body. In the Pipecat Cloud dashboard, create a **public API key** (`pk_...`) for step 3.
3. **API on Google Cloud Run (D46):** install the Google Cloud CLI, run `gcloud auth login`, then:
   ```bash
   GCP_PROJECT=<project-id> DATABASE_URL='postgresql://...' \
   CLERK_JWKS_URL=https://<app>.clerk.accounts.dev/.well-known/jwks.json \
   ALLOWED_EMAILS=you@example.com DASHBOARD_ORIGINS=http://localhost:5173 \
   PIPECAT_PUBLIC_KEY=pk_... \
   ./deploy/cloudrun.sh
   ```
   It prints the API URL. The API serves only `/api` and `/healthz`; the database URL and the Pipecat key are kept in Secret Manager. `DASHBOARD_ORIGINS` is temporary until step 4 gives the dashboard's address.
4. **Site and dashboard on Firebase Hosting (D50):** `npx firebase-tools@15.36.0 login` once, then:
   ```bash
   GCP_PROJECT=<project-id> VITE_API_URL=<URL from step 3> VITE_CLERK_PUBLISHABLE_KEY=pk_test_... \
   ./deploy/firebase.sh
   ```
   It prints `https://<project>-site.web.app` and `https://<project>-dash.web.app`.
5. **Let the dashboard call the API:** re-run step 3 with `DASHBOARD_ORIGINS=https://<project>-dash.web.app` (comma-separate to keep `http://localhost:5173`). The Pipecat key can be left out; once stored it stays.

Then sign in to the dashboard and open **Talk** to call the agent from the browser (D51). The site's "try it" button goes there too.

**Retrying failed extractions from cloud calls (D47):** the bot's files are gone after a Pipecat Cloud session, so retries read the call from the database:
```bash
DATABASE_URL='postgresql://...' uv run python -m extraction.ingest    # retries every pending/failed call
```

**Testing the Postgres path locally:**
```bash
TEST_DATABASE_URL=postgresql://user@127.0.0.1:5432/throwaway uv run pytest tests/test_postgres_d45.py   # wipes that database
```

### Phase 7: real phone calls through Twilio or Telnyx (D52)

The agent rings a real phone. Twilio streams the call audio to `agent/phone.py` on this Mac through ngrok; the conversation, transcript and extraction are the same as for browser calls (`channel` is `twilio`).

**One-time setup** (all free):
1. **Twilio:** sign up at twilio.com (free trial). Verify your own number at sign-up.
   - Get a phone number: Console → Phone Numbers → Buy a number. It's paid from the trial credit.
   - Allow India: Voice → Settings → Geo permissions → tick India.
   - Add a friend: Phone Numbers → Verified Caller IDs → add their number. They read you the code they get.
2. **ngrok:** sign up at ngrok.com (free), `brew install ngrok`, then `ngrok config add-authtoken <token>`. Claim your free static domain in the ngrok dashboard (Domains), so the address doesn't change between runs.
3. **`.env`** (root): `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` (the Twilio number, `+1...`) and `PHONE_PUBLIC_HOST` (the ngrok domain, no `https://`).
4. **Real numbers** (database only; `data/customers.json` is in git):
   ```bash
   uv run python -m db.set_customer c005 --phone +91XXXXXXXXXX
   uv run python -m db.set_customer c006 --name "Friend" --phone +91XXXXXXXXXX --product "Acme kettle" --consented
   uv run python -m db.set_customer --list
   ```

**Each time** (three terminals):
```bash
uv run python agent/phone.py                                  # 1. phone server on 127.0.0.1:7861
ngrok http 7861 --url <your-static-domain>.ngrok-free.app     # 2. public address
uv run python agent/dial.py c005                              # 3. rings c005's phone
```
Pick up, press a key after Twilio's trial announcement, and talk. The call shows up in the dashboard like any other once it's extracted.

**Telnyx instead of Twilio** (used automatically when `TELNYX_API_KEY` is in `.env`): create a Call Control application with webhook `https://<ngrok host>/telnyx/events` and your outbound voice profile (allow India under its destinations), assign your Telnyx number to it, then set `TELNYX_CONNECTION_ID` and `TELNYX_FROM_NUMBER`. Trial accounts call only their one verified number and can only buy numbers from their own country (see D52).

**Security:** only `phone.py` is exposed, never the dev runner on 7860 (its `/start` and browser routes are open to anyone). `phone.py` starts the agent only for a stream URL carrying a token from `dial.py`: signed, names the customer, valid for 5 minutes, works once.

### Phase 8: workspaces, customers and browser calls from the dashboard (D53)

Everyone on `ALLOWED_EMAILS` signs in with Clerk and gets **their own workspace**: their campaigns, plus the customers, calls and tickets in them. Nobody sees anyone else's.

**Run it locally** (three terminals):
```bash
uv run python -m web          # API on 127.0.0.1:8050 (reads .env)
uv run python agent/bot.py    # the agent on localhost:7860; the Talk page calls it
pnpm dev:app                  # dashboard on http://localhost:5173
```

**A new user's first steps:** Campaigns → create one; Customers → add some (form or CSV) and tick consent; Talk → pick a customer and start the call; the results appear on Overview.

**CSV format** (header row required; only consented customers can be called):
```
name,phone,product,consented,language
Priya Sharma,+919812345678,Acme blender,yes,hinglish
```

**Adding a person:** put their email in `ALLOWED_EMAILS` (comma-separated) and restart the API. They start with an empty workspace.

**Data from before workspaces** belongs to nobody until assigned:
```bash
uv run python -m db.assign_owner you@example.com --dry-run
uv run python -m db.assign_owner you@example.com
```

## 5. Bugs and difficulties (good interview material)

### Bug 1: WER said a perfect transcript was 75% wrong
- **Symptom:** the reference "delivery thoda late tha but product accha hai" and the transcript
  "Delivery थोड़ा late था but product अच्छा है" scored WER 0.75, even though every word was correct.
- **Cause:** WER compares strings. Hinglish STT often writes Hindi words in Devanagari and English words in Latin.
- **Fix:** a "loose" scorer that transliterates Devanagari → Latin and folds spelling variants. Score: 0.75 → 0.0.
- **Lesson:** an off-the-shelf metric can be wrong for your domain. Test the test.

### Bug 2: the transliteration library produced junk characters
- **Symptom:** `थोड़ा` → `thoR3A`; `प्रॉब्लम` split into two words, `pr blam`.
- **Cause:** the Harvard-Kyoto scheme has no clean mapping for the nukta (`ड़`) or the English-loan vowel `ॉ`, so they came out as stray symbols.
- **Fix:** normalize those characters *before* transliterating (`ड़→ड`, `ॉ→ो`, drop the nasal marks).
- **Detail that mattered:** I first mapped `ड़→र` (linguistically closer), but everyday Hinglish writes it
  as "d" ("thoda"), so it still mismatched. **Match how users actually type, not the linguistics.**

### Bug 3: nasal endings
- `nahi` vs `nahin` vs `नहीं`, and `main` vs `मैं`: the same word spelled three ways. Fixed by folding a trailing vowel+n.
- **Known tradeoff:** "then" and "the" now fold together. Accepted, because the LLM judge catches meaning-level errors.

### Difficulty: an unsolved blind spot
- English loanwords written in Devanagari ("प्रोडक्ट" for "product") can't be matched by spelling rules.
  This is why a meaning-based LLM judge exists alongside WER.


### Bug 4: "Agent CONNECTED" while the bot was dead
- **Symptom:** with a missing API key, the playground still showed *Client ready / Agent connected*. Nothing would ever answer.
- **Cause:** the WebRTC connection completes first, then the bot runs in a background task. The missing-key exception was raised there and only logged on the server, so the UI never learned about it.
- **Fix:** `check_env()` runs at startup and refuses to start the server with a list of the missing variables.
- **Lesson:** in async and real-time systems, failures in background tasks are silent by default. Fail fast at the boundary you control.

### Difficulty: framework API drift (Pipecat 1.x)
- Most tutorials use `PipelineTask`, `PipelineRunner` and `EndTaskFrame`. In Pipecat 1.17 these are deprecated aliases for `PipelineWorker`, `WorkerRunner` and `EndWorkerFrame`, and services take a `Settings(...)` object.
- **Approach:** I read the *installed* source instead of blog posts, then constructed all 6 provider combinations with `-W error::DeprecationWarning` so any deprecated call fails the smoke test.

### Bug 5: a dead provider meant a silent call, not a hang-up
- **Symptom:** with a bad Deepgram or Cartesia key, Pipecat logged "can no longer do its job", but the call stayed open. A real customer would hear nothing and keep saying "hello?".
- **Cause:** `PipelineWorker`'s default `processor_unusable_policy` is `CONTINUE`, which makes sense for apps that fail over to another provider, but not for ours.
- **Fix:** `ProcessorUnusablePolicy.END`. Tested with fake keys: the call now ends about 5 s after the failure, the transcript is saved with outcome `technical_failure`, and the browser shows Disconnected.
- **Lesson:** check every framework default against the worst experience it can cause the *end user*.

### Resolved: the greeting instruction was stored as something the customer said
- **Root cause, found while reading the source:** Pipecat's Anthropic adapter converts every `system`/`developer` message in the context to role `user`, because Anthropic only accepts system text in the top-level `system` field. So *any* mid-call instruction looks like customer speech to the model, and in the transcript.
- **Fix:** a scripted opener (no instruction needed), and all system notes are wrapped in `[square brackets]`, which the prompt says are never customer speech. Extraction (Phase 3) can filter on the same convention.

### Bug 6: text and voice transcripts had different shapes
- **Symptom:** while writing the normalizer I noticed that text-harness transcripts ended at the `end_call` tool result, with no goodbye, while voice transcripts included it.
- **Cause:** the voice bot speaks the goodbye through TTS, and Pipecat appends spoken text to the context. The text harness only *printed* it.
- **Fix:** the harness now appends the goodbye as an assistant message. **Lesson:** when two code paths are meant to be "the same", diff what they *produce*, not just the code.

### Designed against: non-customer text being labelled as customer speech
- Three things are stored with role `user` but aren't the customer: bracketed system notes (D18), Anthropic `tool_result` blocks, and Pipecat's async tool notes (role `developer`, converted to user for Claude).
- If any of them reached the extractor as `CUSTOMER:`, Sonnet could quote `{"status": "hanging_up"}` as feedback. The normalizer filters all three, and tests check each case.

### Designed against: hallucinated quotes
- Structured outputs guarantee valid JSON, not true JSON. `verify_quotes()` removes any quote that isn't in the customer's words. The test includes an invented quote *and* one taken from the agent's own words; both are dropped.

### Bug 7: "my route returns 404", but it wasn't my server
- **Symptom:** `/` returned `{"detail":"Not Found"}` in the browser, even though the same route passed in tests.
- **Cause:** port 8000 was already used by another local app. Uvicorn logged "address already in use" and **exited**, but the URL kept answering from the *other* app, whose 404 looked exactly like a FastAPI routing bug in mine.
- **Fix:** default port 8050, and `python -m web` checks whether the port is free *before* starting, exiting with a clear message if not.
- **Lesson:** when the tests pass but the browser disagrees, check **which process** is answering before debugging the code.

### Bug 8: the first voice call never reached the database
- **Symptom:** after the first real voice call the log said `Ingest failed: 'str' object has no attribute 'get'`. The call wasn't in the DB or the dashboard.
- **Cause:** with Gemini, Pipecat keeps the model's *thought signatures* in the context as `LLMSpecificMessage` objects, not dicts. The transcript was saved with `json.dumps(default=str)`, which quietly turned them into strings, and the normalizer expected every message to be a dict. The Gemini voice path had never run before, and every test fixture came from Claude or the text harness.
- **Fix:** the bot drops provider-specific entries when saving; the normalizer skips any non-dict entry, so the already-saved call is readable. A regression test builds a real `LLMContext` with a signature.
- **Lesson:** `default=str` hides type problems instead of failing. And a fixture set is only as good as the paths it came from: add a fixture from every provider × channel you actually run.

### Bugs 9–11: what the first voice call showed about the live model (D34)
- **Spoke a system note aloud:** Flash-Lite copied our `[bracketed note]` convention and wrote its own, which TTS read out. The prompt already forbade this, so the fix is in code: a text processor between the LLM and TTS strips `[...]`, keeping its state across sentence chunks.
- **Said "ten one five" for ticket 1015:** two instructions conflicted. The tool returned "1 0 1 5" and the voice rules said "write numbers as words", so the model converted it, wrongly. Now the tool returns only words.
- **Said goodbye but never hung up:** the goodbye was plain text, not `end_call`. The tool results now carry a `next` field telling the model how to finish, at the moment it decides.
- **Lesson:** text evals passed on all three. Voice-only failures need voice calls, and prompt rules alone don't hold on a small, fast model: put guarantees in code when the cost of failure is something the customer hears.

### Bug 12: the prompt fix for hanging up held only half the time (D35)
- **Symptom:** on the second voice call the agent again said goodbye in plain text and left the line open. The D34 reminder came back with the escalate and callback results, but this call had no tool call at all.
- **Fix:** a goodbye detector on each finished reply. On a match the bot doesn't hang up straight away: it waits 3 s, hangs up if the customer is silent, and carries on if they speak. A false positive costs a pause, not a dropped call.
- **Lesson:** design a backstop so its *failure mode* is cheap. Hanging up on a keyword match would have been simpler, but its mistakes land on the customer.

### Difficulty: the extraction model was down for over an hour
- `gemini-3.8-flash` returned 503 ("high demand") all afternoon, and the next model down was overloaded too. The calls were safe because the call row is stored before extraction (D25), but the dashboard had nothing.
- **Fix:** retry once, then fall back down a model chain, and record which model actually produced each row. Only overloads fall back: a refusal or a schema error is a real problem, not something to route around.

### Bug 13: the agent's notes came back in round brackets (D36)
- **Symptom:** on the third voice call the agent spoke "*(Note: The customer made a joke ... so I should respond playfully)*" aloud before its real reply. The D34 filter only removed square brackets.
- **Fix:** the filter now also removes round brackets, lines starting with "Note:", and stray asterisks. Tests stream the exact call-3 replies through the real sentence aggregator.
- **Lesson:** a filter built from one example catches that example. The model will find another wrapper, so log every removal and look at real transcripts after each change.

### Change: campaigns instead of a hardcoded Acme setup (D37)
- **Trigger:** after call 3, the question was whether a rude delivery person should be escalated. Ronit's point was that this isn't ours to decide. The business running the calls should say what it wants to learn and what's urgent.
- **What changed:** topics, escalation triggers and the company and agent names now come from a campaign the business edits in the dashboard. Every save is a new version, and each call records the version it used. The safety base stays in code. After the call, extraction checks the transcript against the triggers and opens a ticket for any trigger the agent missed.
- **Lesson:** when a design question keeps coming up as "should we handle case X?", check whether X is a product decision someone else owns. If it is, the right move is to make it configurable, with a fixed floor for the parts nobody should turn off.

### Bug 14: the agent mixed up two customers (D42)
- **Symptom:** on three short calls on 2 Dec, the opener said "Hi, is this Priya? … your blender", and the next reply said "Hi Ronit… the lehenga". When the customer said the blender was "bahut hi bekaar", the agent asked about "fabric ya fitting".
- **Cause:** to test as himself, Ronit had hardcoded his name and "lehenga" in `customer_facts()`. That only changed the agent's background facts. The opener, extraction and dashboard still read customer `c001` (Priya, blender) from the database, so the model was given two customers.
- **Fix:** `customer_facts()` reads the customer record again, and a test customer `c005` (Ronit Mahawar, lehenga) was added to `data/customers.json` and the database. Run the bot with `CUSTOMER_ID=c005`.
- **Lesson:** test data belongs in the same place as real data. A shortcut that overrides one consumer of a record leaves the others disagreeing, and an LLM shown both will blend them.

### Bug 15: the agent kept talking over the customer (D40)
- **Symptom:** in the demo the agent talked through whole sentences and ignored "ruko". One misheard complaint about this ("it stops very late") became a fake ticket for a late delivery.
- **Cause:** interruptions were decided on transcribed words (D38), but Sarvam's legacy endpoint only sends a transcript after the customer stops. Every barge-in in the log came about 50 ms after the end of the sentence.
- **Fix:** Sarvam's realtime endpoint, which sends partial transcripts as the customer speaks, plus stop words that interrupt on their own and backchannels that never count. On a probe, "ruko" stopped the agent 0.6 s in.
- **Lesson:** check what a setting assumes about the provider. "Interim transcripts keep it fast" was true in general and false for this provider; the debug log said so on every line (`interim_transcription=False`).

### Bug 16: the fix for barge-in chopped the start of every phrase (D41)
- **Symptom:** after D40, "yes" came back as "Haan", "bahut bekar" as "Bekar", "fabric bahut bekar tha" as "Bahut bekaar tha", and one reply was invented and turned into a ticket.
- **Cause:** in manual mode Sarvam ignores audio before `speech_start`, and our VAD only sends it about half a second after the customer starts talking. The D40 probe sent `speech_start` at the exact first sample, so it never saw the delay.
- **Fix:** keep the last second of audio while no one is speaking and send it right after `speech_start`. This is the same idea as OpenAI's `prefix_padding_ms` and Pipecat's own segmented STT. Streaming everything all the time (what LiveKit and Vapi do with Deepgram) was tested and rejected: Sarvam's model invents words in silence.
- **Lesson:** a test has to include the real system's timing. The probe was "ideal VAD"; the bug lived entirely in the 0.5 s it left out. Replaying the demo's own phrases through the real aggregator reproduced the call's errors exactly, and only then was the fix measured.

### Bug 17: the goodbye was cut off, and the call still hung up (D43)
- **Symptom:** a sound while the agent said goodbye stopped it mid-sentence, and then the line went dead with no goodbye.
- **Cause:** `end_call` queues two things, the goodbye and the end of the call. An interruption clears queued speech but not the end-of-call frame.
- **Fix:** once the agent decides to end the call, nothing the customer says starts a turn, so the goodbye always finishes. Tickets raised from the STT errors are marked `invalid` instead of being deleted, so the mistake stays visible.
- **Lesson:** when two frames must happen together, check what an interruption removes. It removed one and kept the other.

### Small catches while building
- **Template name clash:** the overview passed a `sentiment` list *and* imported a `sentiment()` macro, so one would have hidden the other. Caught by reading the template before running it; renamed to `sentiment_parts`.
- **Invalid dependency extra:** `pipecat-ai[local-smart-turn-v3]` doesn't exist (uv warned). Smart Turn v3 ships in the core package, so the extra was removed and the import checked.
- **Honest denominators:** the first draft showed "Average rating 7.7" with no context. Only 3 of 8 customers actually *said* a number (D23), so the tile now says "stated in 3 calls". "Would recommend 80%" likewise says "of 5 who were asked".

## 6. Likely interview questions (with answers so far)

- **Why not just use Vapi/Retell?** Black box, cost per minute, and I couldn't explain or tune the latency. (D1)
- **Why two different Claude models?** The live loop is latency-bound, so it uses Haiku. Extraction is accuracy-bound and runs offline, so it uses Sonnet. (D3)
- **How did you pick STT for Hinglish?** I built a benchmark with three metrics, because WER alone misjudges mixed-script output. I tested on my own voice *and* on phone-degraded audio. (D12, D13)
- **Why test on phone-quality audio during a browser phase?** 8 kHz μ-law loses a lot of information, so a provider that wins on clean audio can lose on calls. (D13)
- **How do you handle the customer interrupting?** VAD triggers an interruption that flushes the LLM and TTS. The context only keeps what was actually spoken. (D17)
- **Why not just turn thinking off for speed?** With thinking off, Haiku 5.5 narrates its tool decisions, which in voice means saying them aloud. Low effort is nearly as fast without that problem. (D16)
- **How do you know your latency?** Every turn logs voice-to-voice time plus a per-stage breakdown (STT, turn detection, LLM TTFB, TTS TTFB) to `latency.jsonl`. (D17)
- **How do you stop it feeling like a survey?** Goals instead of questions, follow-the-thread rules, customer facts in the prompt, and extraction moved out of the live call. (D5, D7)
- **Why is the first line scripted?** The AI and recording disclosure must be said word for word every time, and it plays with zero LLM latency. (D18)
- **How does the call end?** `end_call` carries the goodbye text; the handler speaks it, skips another LLM turn, and ends the pipeline after the audio drains. (D19)
- **What if the customer goes silent or the line drops?** One gentle check-in, then a scripted goodbye. There's also a 4-minute nudge and a 6-minute hard stop. (D20)
- **How do you test conversation quality without phone calls?** A text harness that shares the exact prompt, tools and state code with the voice bot. (D21)
- **How do you make sure extracted feedback is accurate?** A schema where "unknown" is a valid answer, ratings only when the customer said a number, a verbatim check on every quote, and a `dropped_quotes` metric to watch for drift. (D23)
- **What happens if extraction fails?** The call is stored first; extraction status becomes `failed`, and the CLI retries it. The model call never runs inside a DB transaction. (D25)
- **Why not normalize topics into their own table?** They're always read with their call; JSON columns plus `json_each` are enough at this scale, and the data layer is isolated if that changes. (D25)
- **How do you test LLM pipelines without calling the LLM?** Dependency-inject the model call and test everything around it deterministically. Model *quality* is a separate, eval-based question. (D27)
- **Why server-rendered and not React?** It's a read-mostly internal tool. Jinja keeps it to one language with no build step, and the JSON API sits on the same queries if a SPA is ever needed. (D28)
- **How did you choose the charts?** By the job each one does: KPI tiles for single numbers, a segmented bar for one split, diverging bars for sentiment per topic, ranked bars for comparisons, a table for things to act on. Colors come from a validated palette, with labels, tooltips and table views so color is never the only channel. (D30)
- **Any security concerns in a dashboard?** Customer speech is untrusted input: autoescaping plus a test with XSS payloads. It's bound to localhost because there's no auth, and the resolve redirect is same-origin only. (D28, D31)
- **How do you demo without real calls?** A separate, clearly labelled demo database whose quotes pass the same verbatim check as real extractions. (D29)
- **What would you do differently at scale?** Postgres instead of SQLite, login and CSRF on the dashboard, streaming STT benchmarks, and more speakers in the test set (accents, noise).
