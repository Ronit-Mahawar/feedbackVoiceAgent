# Decision Log

Each entry covers what we chose, what else we considered, and why.
New decisions get appended as the project grows. Entries marked **(to validate)** are early choices that we will confirm or revise after testing.

---

## D1. Pipecat instead of a hosted platform (Vapi/Retell) or raw websockets

**Chosen:** Pipecat, an open-source Python framework for real-time voice pipelines.

| Option | Pros | Cons |
|---|---|---|
| Vapi / Retell (hosted) | Demo in a day; latency already tuned | Black box. Per-minute cost. Hard to explain the internals in an interview |
| **Pipecat** | Full control over STT → LLM → TTS; plug-in providers; handles barge-in and VAD for us | We own the debugging and the latency tuning |
| From scratch | Maximum learning | Weeks spent on audio framing, resampling and interruption logic before any product work |

**Why:** It sits in the middle. We get control over each pipeline stage and can explain why it behaves the way it does, without rebuilding audio plumbing that already works.

---

## D2. Browser first, phone calls second

**Chosen:** Phase 1 uses a browser mic over WebRTC. Phase 2 adds Twilio outbound calls.

**Why:**
- Browser testing is free and fast to iterate on. There's no phone number, no ngrok and no per-minute billing.
- The conversation logic doesn't depend on the transport. Pipecat lets us swap the transport and keep the rest of the pipeline.
- **Tradeoff:** phone audio is 8 kHz μ-law, which is much worse than browser audio at 16–48 kHz. STT accuracy will drop on phone calls, so we have to re-test there and can't assume browser results carry over.

---

## D3. Python + Claude, with two models for two jobs

**Chosen:**
- **Live conversation:** `claude-haiku-5-5`, because time to first token matters most when the customer is waiting in silence.
- **Post-call extraction:** `claude-sonnet-5-5`, because it runs offline, where accuracy matters and latency doesn't.

**Why:** On a call, the latency budget is roughly STT (~200 ms) + LLM first token (~300–400 ms) + TTS first audio (~150 ms), which gives under ~800 ms in total. A bigger model in the live loop makes the agent feel slow. Extraction runs once per call afterwards, so it can use the stronger model.

**Tradeoff:** Haiku may occasionally miss subtle cues. We handle that through prompt design (D5) rather than paying for a bigger model in the live loop.

---

## D4. English + Hindi/Hinglish support (to validate)

**Chosen (initial):** a code-switching STT and a multilingual TTS voice. Providers get picked after a test with real Hinglish samples.

| Candidate | Role | Notes |
|---|---|---|
| Deepgram Nova-3 (multilingual) | STT | Low-latency streaming with code-switching support |
| Sarvam AI (Saarika / Bulbul) | STT / TTS | Built for Indian languages and Hinglish |
| Cartesia / ElevenLabs multilingual | TTS | Natural Hindi voices; need to check latency |

**Why:** Indian customers mix languages mid-sentence ("delivery thoda late tha but product accha hai"). An English-only STT would garble that, and the agent would reply to garbage.

**Tradeoffs:**
- Multilingual models are slightly less accurate on pure English than English-only models.
- The agent should **mirror the customer's language**: start in English and switch if the customer switches. Ignoring their language breaks the feeling of a natural conversation.
- Transcripts get stored as spoken (mixed script). The extraction step (D7) normalizes them into English fields.

---

## D5. Goal-based prompt instead of a fixed question script or a state machine

**Chosen:** one system prompt that lists **topics to learn about**, plus tool calls for control actions.

| Option | Feel | Control |
|---|---|---|
| Fixed question list | Viva / robotic | High |
| Pipecat Flows (node-per-step state machine) | Better, but still steps through stages | High |
| **Goal checklist + tools** | Conversational: follows the customer's thread | Medium |

**Why:** This is the core product requirement. The agent should react to what the customer says, follow up on it, and only cover the remaining goals when there's a natural opening. A state machine pushes the agent toward "next question" behavior.

**Tools the LLM can call:**
- `end_call(reason)`: wrap up politely, for example when the customer is busy, all goals are covered, or they want to stop
- `schedule_callback(time)`: customer is busy right now
- `escalate_to_human(issue)`: angry customer or a serious complaint

**Tradeoff:** we get less deterministic coverage, so some calls will miss a goal. We accept that, because extraction (D7) records what *was* covered, and a natural 3-minute call beats a complete but robotic one.

---

## D6. Interruption, turn-taking and latency rules

**Chosen:**
- Silero VAD with barge-in enabled: the agent stops speaking as soon as the customer talks.
- A smart turn detector rather than a pure silence timeout. A pause after "hmm… well…" shouldn't let the agent cut in.
- Stream everything: STT partials, LLM tokens, and TTS starting on the first sentence.
- Spoken replies capped at 1–2 sentences, enforced in the prompt.

**Why:** Latency and interruption handling matter as much as the wording. A good reply that arrives after 2 seconds of silence still feels robotic.

---

## D7. Post-call extraction separated from the live conversation

**Chosen:** after the call ends, send the full transcript to Sonnet with a JSON schema: sentiment, per-topic ratings and comments, issues, follow-up needed, and language used.

**Why:** if the live agent had to fill structured fields while talking, it would drift back toward form-filling questions. Keeping extraction separate lets the live agent focus on conversation.

**Tradeoff:** there's one extra LLM call per call, which costs money, and nothing structured exists until the call ends. That's fine for feedback, which doesn't need real-time data.

---

## D8. SQLite + FastAPI for storage and dashboard

**Chosen:** SQLite for customers, calls, transcripts and extracted feedback. FastAPI serves the API and a simple dashboard.

**Why:** zero setup, a single file, and enough for a demo or interview project.
**Tradeoff:** it's not built for many concurrent writers at high call volume. The migration path is Postgres, and the data layer is isolated so the swap stays small.

---

## D9. Compliance built in from the start

**Chosen:** the opener discloses that the caller is an automated assistant and that the call is recorded, and asks whether now is a good time. The agent only calls customers flagged `consented=true`.

**Why:** TRAI DND rules (India) and TCPA (US) apply to automated outbound calls. Adding this later tends to get forgotten, so it goes in from day one.

---

## D10. Phase 0 spike: call providers directly, not through Pipecat

**Chosen:** small standalone scripts (`spike/`) that call each provider's HTTP API with `httpx`.

**Why:** we want to compare the providers themselves, without our own pipeline code in the measurement. If Pipecat had a bug or a bad setting, it would look like a slow or inaccurate provider.

**Tradeoff:** batch STT timing is **not** the streaming latency the live agent will see. The spike decides **accuracy** for STT and **time-to-first-audio** for TTS. Streaming STT latency gets measured inside Pipecat in Phase 1.

---

## D11. Spike candidates

| Role | Candidates | Why these |
|---|---|---|
| STT | Deepgram Nova-3 `language=multi` | Officially supports code-switching; fast streaming |
| STT | Sarvam `saaras:v3` in three modes: `transcribe`, `codemix`, `translit` | Built for Indian languages. `translit` returns everything romanized, which is the easiest for the LLM and extraction to read |
| TTS | Cartesia Sonic 3.6 | Very low time-to-first-audio; explicitly improved romanized Hinglish |
| TTS | ElevenLabs Flash v2.5 | Low latency, multilingual, widely used baseline |
| TTS | Sarvam Bulbul v3 | Natural Indian voices (the REST call isn't streaming, so we measure total time) |

Sarvam `saarika` was left out because Sarvam marks it as legacy and plans to deprecate it.

---

## D12. Three accuracy metrics, because WER alone lies for Hinglish

**Problem:** the same correct transcript can come back in Devanagari ("अच्छा"), romanized ("accha"), or in a spelling variant ("acha"). Plain WER counts all of these as errors. On one smoke-test sentence, a fully correct transcript scored **0.75 WER** just because of script differences.

**Chosen:** report all three.
1. **Strict WER:** lowercase, no punctuation. It shows how much script mixing a provider does.
2. **Loose WER:** transliterate Devanagari → Latin, then fold spelling variants (doubled letters, aa/ee/oo, schwa, nasal endings). It shows whether the provider *heard* the words.
3. **LLM judge (optional):** Claude scores 0–2 for whether the *meaning* survived. This is what matters for feedback. Losing "nahi" (not) flips the sentiment.

**Tradeoff:** loose folding can hide a real error. For example, "then" and "the" fold to the same word. English loanwords written in Devanagari ("प्रोडक्ट") never match "product". The judge covers both blind spots, and we read the transcripts by eye as well.

---

## D13. Test on three kinds of audio: your voice, synthetic, and phone-degraded

- **Your recordings** (`record.py`): the real test, with natural accent, pace and background noise.
- **TTS audio** (from `tts_bench.py`): free and repeatable, but too clean and too standard, so it flatters every STT.
- **Phone variant:** every clip is also round-tripped through 8 kHz μ-law (Twilio's format). This previews Phase 5 now, so we don't pick an STT that falls apart on real calls.

Picking providers from TTS audio alone would be a mistake.

---

## D14. Providers chosen by env var, with provisional defaults

**Chosen:** `STT_PROVIDER` (deepgram | sarvam) and `TTS_PROVIDER` (cartesia | elevenlabs | sarvam). The defaults are **Deepgram Nova-3 multi + Cartesia Sonic 3.6**.

**Why:** Phase 1 started before the Phase 0 benchmarks ran. The defaults are a best guess: both have official code-switching or Hinglish support and very low streaming latency. Making the choice a config switch means the benchmark results, or a provider outage, can change providers without code changes.

**Tradeoff:** we carry three TTS integrations, but only one runs at a time. All six combinations are checked at construction during smoke tests.

---

## D15. The LLM writes Hindi in Roman script

**Chosen:** the prompt tells Claude to always write Hindi words in Roman script ("accha, samajh gayi"), never Devanagari. When Sarvam STT is used, it runs in `translit` mode so the customer's side is romanized too.

**Why:**
- Cartesia Sonic 3.6 explicitly improved *romanized* Hinglish pronunciation.
- One script across the whole transcript makes Phase 3 extraction and the dashboard simpler, and it's how Indian users actually type Hinglish.

**Tradeoff:** Sarvam Bulbul may pronounce Devanagari input better. If Sarvam TTS wins Phase 0, revisit this.

---

## D16. Haiku 5.5 at `effort: low`, not with thinking disabled

**Chosen:** `effort="low"`, prompt caching on, `max_tokens=1024`. Reply length is controlled in the prompt, not by `max_tokens`.

**Why:**
- Low effort gives the fastest first token among the settings that keep good behavior.
- Pipecat's source notes that with thinking *disabled*, Haiku 5.5 tends to narrate its tool decisions. In a voice agent, that means *speaking them aloud* to the customer. Low effort avoids that.
- A small `max_tokens` would cut replies off mid-sentence, because thinking tokens count toward the limit. A prompt rule ("1–2 short sentences") limits length without truncation.
- The system prompt is identical every turn, so caching saves cost and some latency.

---

## D17. Turn-taking: Silero VAD + Smart Turn v3 (Pipecat 1.x defaults), with latency logged per turn

**Chosen:** Silero VAD starts the user's turn and triggers barge-in. Smart Turn v3 (a local audio model) decides when the user has *finished*. Every agent reply logs voice-to-voice latency plus a per-stage breakdown to `calls/<id>/latency.jsonl`.

**Why:** a silence-only timeout either cuts people off mid-thought or feels sluggish. Smart Turn listens to intonation. Logging every turn means latency claims in interviews come from real numbers.

**Watch:** Smart Turn's accuracy on Hindi intonation is unverified. If the agent interrupts Hinglish speakers, this is the first suspect.

---

## D18. Scripted opener instead of an LLM-generated one

**Chosen:** the first line is a fixed template, spoken via `TTSSpeakFrame` the moment the call connects:
"Hi, is this Priya? This is Maya, Acme's AI assistant. This call is recorded. I'm calling about your PowerBlend 600 blender. Do you have two minutes?"

**Why:**
1. **Compliance:** the AI disclosure and the recording notice must be said every time, word for word. That can't depend on a model remembering an instruction.
2. **Latency:** there's no LLM round trip, so the customer hears the agent right away instead of after 1–2 seconds of silence.
3. **Transcript hygiene:** Phase 1 started the LLM with a "please greet the customer" message, and Claude requires the first message to be a user message. That instruction was saved as if *the customer* had said it. Pipecat also silently converts any `system`/`developer` message inside the context into a `user` message for Anthropic. Now the context starts with a bracketed system note, `[call connected]`, and the prompt tells the model that bracketed lines are system notes, not customer speech.

**Tradeoff:** the first sentence is always English and identical. That's acceptable, since it's the part with legal weight. Language mirroring starts from the customer's first reply.

---

## D19. Tools are control actions only, and `end_call` carries the goodbye

**Chosen:** three tools: `end_call(reason, goodbye)`, `schedule_callback(when)` and `escalate_to_human(issue, severity)`. There's no tool for recording feedback (D7).

**Why `goodbye` is a tool argument:** if the model wrote a goodbye and *then* called `end_call`, two things could go wrong: it might hang up without saying goodbye, or the tool result might trigger another LLM turn ("Is there anything else?") after it had already said bye. Instead the handler speaks `goodbye` via TTS, returns the tool result with `run_llm=False`, and pushes `EndWorkerFrame`, which ends the pipeline only after the queued audio has played.

**Other details:**
- `schedule_callback` stores the customer's own words ("kal shaam 6 baje"). Parsing them into a timestamp is the scheduler's job (Phase 5), not the conversation's.
- The ticket ID is returned with digits spaced out (`4 2 1 7`) so TTS reads it digit by digit rather than as "four thousand two hundred…".
- Tools use `strict: true` in the text harness, so arguments always match the schema.

---

## D20. Silence and call-length guards

| Situation | Behavior |
|---|---|
| 10 s of silence | A bracketed system note asks the agent to check gently whether the customer is still there (worded naturally by the LLM) |
| Silence again | A scripted "looks like I've lost you" line, then hang up. Outcome `no_response` |
| 4 min | A system note says to start wrapping up (`run_llm=False`, so it takes effect on the next turn instead of interrupting) |
| 6 min | A scripted apology, then hang up. Outcome `time_limit` |

**Why:** an agent with no exit conditions can sit on a dead line forever, or let a chatty customer run up the bill. The prompt asks for 2–4 minutes; these are the hard backstops.

---

## D21. Text-mode harness that shares the bot's logic

**Chosen:** `agent/textchat.py` uses the same prompt builder, opener, tool definitions and `run_tool()` as the voice bot, calls Claude directly through the Anthropic SDK, and writes transcripts in the same format.

**Why:** tuning a conversation through a microphone is slow and costs STT and TTS money. In text, a scenario ("angry customer with a leaking iron") takes about 30 seconds. Because the logic is shared, fixes found in text apply to voice. The harness is also the foundation for Phase 6 persona evals and for generating Phase 3 test transcripts.

**Tradeoff:** it doesn't exercise ASR errors, barge-in or latency. Those still need real calls. It reports full-response LLM latency, which is not time-to-first-token.

---

## D22. Fail closed: consent before dialing, hang up when a provider dies

- **Consent:** `load_customer()` raises `NotCallable` for `consented: false`. Both the bot's startup and the per-call entry point check this, before any audio flows.
- **Provider failure:** Pipecat's default when STT/TTS becomes unusable is `CONTINUE`, which leaves the customer talking to dead air. We set `ProcessorUnusablePolicy.END`: the call ends cleanly, the transcript is saved, and the outcome is `technical_failure` so it can be retried.

**Known limitation:** the system prompt is about 1.1K tokens, which may be below Haiku 5.5's minimum cacheable prompt length. In that case `enable_prompt_caching` silently does nothing. Check `cache_read_input_tokens` once real keys are in.

---

## D23. Extraction: structured outputs, a schema that allows "don't know", and a verbatim-quote check

**Chosen:** `client.beta.messages.parse(output_format=CallFeedback)` on Claude Sonnet 5.5 at medium effort, with server-side refusal fallbacks. Every quote is then checked against the transcript.

**Schema design (`extraction/schema.py`):**
- `overall_rating` is set **only if the customer said a number**. It's null otherwise and never inferred from tone. A made-up "7/10" in a dashboard is worse than a blank.
- `not_asked`, `unknown` and empty lists are valid answers, so the model is never forced to guess to fill a field.
- Summaries are in English; quotes are **verbatim** in the customer's language. PMs read English, but the evidence must stay untouched.
- `feedback_depth` (full / partial / none) separates "negative feedback" from "barely any feedback".

**Why the quote check:** structured outputs guarantee the *shape* of the JSON, not its *truth*. `verify_quotes()` drops any quote that isn't a substring of the **customer's** lines (ignoring case and punctuation). That catches invented quotes and the agent's own words being attributed to the customer. The count is stored in `feedback.dropped_quotes`, so a rising number is a measurable sign of extraction drift.

**Alternatives rejected:**
- *Tool-call extraction:* structured outputs are the direct mechanism, and forced `tool_choice` returns a 400 on Sonnet 5.5 anyway.
- *Asking for JSON in the prompt:* no guarantee it parses.
- *Haiku:* extraction runs once per call, offline, so accuracy is worth the price difference (D3).

---

## D24. One canonical turn format for both transcript sources

**Chosen:** `extraction/normalize.py` turns both raw formats into `[{speaker: agent|customer|system, text}]`:
- **Pipecat context** (OpenAI-style): `tool_calls` on assistant messages, `tool`-role results, `developer`-role notes. Checked against Pipecat's own source.
- **Anthropic blocks** (text harness): `thinking`, `text`, `tool_use` and `tool_result`.

**Rules:** thinking blocks and tool results are dropped; tool calls become `[tool] name: args` system events; bracketed lines are `system` even when stored as role `user` (D18); consecutive customer fragments are merged, because STT often splits one sentence in two.

**Why:** the extractor, dashboard and evals all read one format. Most importantly, nothing that isn't customer speech can ever be labelled `CUSTOMER` and treated as feedback evidence.

---

## D25. SQLite with JSON columns, idempotent writes, extraction outside the transaction

- **Tables:** `customers`, `calls`, `feedback` (1:1 with calls) and `escalations`. Topics, issues and suggestions are **JSON columns**, not child tables. They're always read together with their call, and SQLite's `json_each` can still aggregate them for the dashboard. With three child tables we'd have three joins and no benefit at this scale.
- **Plain `sqlite3`, no ORM:** four tables, and every query is visible in one file. Moving to Postgres means changing `db/database.py` only.
- **WAL mode:** the bot writes while the dashboard (Phase 4) reads.
- **Idempotent:** `INSERT … ON CONFLICT DO UPDATE` on the call ID, so re-running ingest never duplicates.
- **Write the call first, then extract:** if extraction fails (timeout, no key, refusal), the call is stored with status `failed`, and `python -m extraction.ingest` retries it. The ~10 s model call happens **outside** any DB transaction, so a write lock is never held during a network call.
- **Customers moved into SQLite.** `data/customers.json` is now only the seed, auto-loaded into an empty DB, and the consent check reads the DB.

---

## D26. When extraction runs, and when it doesn't

- **Trigger:** right after the call, in a background thread (the voice bot) or inline (the text harness). The CLI is the retry path.
- **Skipped, with no model call,** when the outcome is busy / declined / wrong person / no response / technical failure, or the customer said fewer than 5 words. That saves cost on the calls most likely to produce empty or invented output. The call itself is still stored, with outcome and callback time.

---

## D27. Testing extraction without calling the model

**Chosen:** `ingest_call(extractor=...)` accepts an injected extractor. The 11 pytest tests use a fake one and run in under 2 s with no API key, using three hand-written fixtures: a Hinglish voice call, a text-harness escalation with thinking/tool blocks, and a busy customer.

**What's covered:** both normalizer formats, the quote check (real, invented, and agent-attributed quotes), skipping without a model call, retry after failure, idempotency, nulling out-of-range ratings, consent from the DB, and the SDK accepting our schema.
**What's not covered:** the *quality* of Sonnet's extraction. That needs labelled transcripts and real API calls (Phase 6 evals).

---

## D28. Dashboard: server-rendered FastAPI + Jinja2, its own process, localhost only

**Chosen:** `web/` is a FastAPI app rendering Jinja2 templates, with one small JS file (the tooltip) and no build step. It runs as its own process (`python -m web`, port 8050), separate from the voice bot.

**Why:**
- **Server rendering:** the dashboard reads data and doesn't need live updates. A React SPA would add a build pipeline and a second language without adding anything users would see. The same query functions feed both the HTML pages and a JSON API (`/api/overview`, `/api/calls`), so a richer frontend could be added later without touching the queries.
- **Separate process:** a dashboard bug or slow query can never affect a live call. SQLite in WAL mode lets the bot write while the dashboard reads (D25).
- **Bound to `127.0.0.1`:** the pages show customer names and phone numbers, and there's no login yet.

**Known limitations (accepted for a local tool):** no authentication and no CSRF token on "Resolve escalation". Before exposing this anywhere, add login (SSO) and CSRF. Already done: the resolve redirect only follows a same-origin `Referer`, so it can't be used as an open redirect (tested).

**Port 8050, checked before start:** see Bug 7 in guide.md. Port 8000 was taken by another local app; uvicorn logged an error and exited, but the URL still answered with *that* app's 404.

---

## D29. Demo data lives in its own database and is labelled as demo

**Chosen:** `python -m db.demo` writes 12 hand-written calls to `data/demo.db`, never to the real `data/feedback.db`. Every feedback row has `model='demo'`, and the dashboard shows a "Demo data" banner whenever it sees one.

**Why:** the dashboard needs content to develop against and to show in an interview without API keys, but sample data must never be mistaken for real results. The demo data obeys the same rule as real extraction: `check_quotes()` asserts that every quote is verbatim in the demo transcript, and the test suite runs it.

---

## D30. Chart choices: following the dataviz method

| What it shows | Form | Why this form |
|---|---|---|
| Headline numbers | **KPI tiles** | Single values don't need a chart. Each tile names its **denominator** ("stated in 3 calls", "of 5 who were asked") so a 7.7 average from 3 ratings isn't read as a survey of everyone |
| Overall sentiment | **Tall segmented bar** (positive / neutral or mixed / negative) | One whole split into ≤ 6 parts, read at a glance |
| Sentiment per topic | **Diverging stacked bar**, centered on neutral | Ordered polarity per row: "where are people unhappy?" reads as "which bars reach left" |
| Open issues by category, call outcomes | **Ranked horizontal bars**, one hue | Comparing sizes; one hue, since color would add nothing |
| Issues to act on | **Table**, sorted by severity | People act on rows, not on bars |

**Color:** blue/red diverging poles and grays from the validated reference palette, with light and dark steps chosen separately. The validator flags the gray midpoint (low chroma, < 3:1 contrast), which is expected for a neutral midpoint. The required relief is in place: every bar has labels, a tooltip and a "Show table" view. Severity uses status colors that always come **with an icon and a word**, never color alone. Text is never colored by series; a colored dot or key sits beside it.

**Interaction:** one tooltip for every mark, on hover and on keyboard focus. Values go in through `textContent`.

---

## D31. Customer speech is untrusted input in the dashboard

Transcripts, summaries and quotes come from customers (via STT) or from an LLM reading them. Rendered as raw HTML, a customer saying something that STT writes down as `<script>` would run in a support agent's browser. Jinja2 autoescaping is on for all templates, and tooltip text is set with `textContent`. `test_customer_speech_is_escaped` saves a call whose transcript, summary, quote and suggestions all contain `<script>` and `<img onerror>` payloads, and asserts that both pages render them escaped.

---

## D32. Gemini as a switchable LLM provider (decided by Ronit)

**Decided by:** Ronit, 2026-11-28. This is the first decision made by the project owner; D1–D31 were made by Claude.

**Context:** the only LLM key available is Gemini (Google AI Studio), not Anthropic. Sarvam keys are in place, so the stack is Sarvam STT + Gemini + Sarvam TTS.

**Choices:**

| Question | Options considered | Chosen |
|---|---|---|
| Replace Claude or keep both? | Replace (less code, one SDK) vs. switchable setting | **Switchable:** `LLM_PROVIDER=anthropic \| gemini`, the same pattern as STT/TTS (D14) |
| Live model | `gemini-3.5-flash-lite` (fastest) · `gemini-3.6-flash` (Pipecat default) · `gemini-3.8-flash` (smartest Flash, slower first token) | **`gemini-3.5-flash-lite`**, because the customer waits in silence while it thinks (D3) |
| Extraction model | `gemini-3.1-pro-preview` (strongest, preview) · `gemini-3.8-flash` · same as live | **`gemini-3.8-flash`**: strong, stable, cheaper than Pro; keeps D3's "stronger model offline" split |

**How it's wired:**
- `llm_provider.py` holds the provider switch and per-role default models. `LIVE_MODEL`, `EXTRACTION_MODEL` and `JUDGE_MODEL` still override.
- Live call: Pipecat's `GoogleLLMService` with no explicit thinking config, so Pipecat sends the lowest level Google documents for the model (`minimal` on 3.5 Flash-Lite).
- Text chat: `google-genai` directly. The model's turns are kept untouched in the history because Gemini needs its thought signatures back after a function call. The saved transcript uses the same OpenAI-style format as the voice bot, so `normalize.py` didn't change.
- Extraction: `response_json_schema` from the same Pydantic `CallFeedback`, `thinking_level=medium`, then Pydantic validation and the same verbatim-quote check (D23). Safety-type finish reasons raise `ExtractionRefused`; the call is kept and marked for retry.

**Tradeoffs / to validate:**
- **D16 doesn't carry over automatically.** Haiku narrated tool decisions with thinking off; whether Flash-Lite at `minimal` does the same (says "I'll end the call now" aloud) is unknown. Check the first text-chat runs.
- **Prompt caching (D16, D22):** the Anthropic caching setting does nothing on Gemini. Gemini's implicit caching may apply; not measured.
- **Hinglish quality and the "1–2 sentences" rule** were tuned against Claude. Re-test both with Flash-Lite.
- **Server-side fallback on refusal** is Anthropic-only. On Gemini a blocked extraction fails and waits for a retry.
- **Two LLM SDKs** to keep working. The Anthropic path is untested without a key.

---

## D33. Fixing "follow the thread": measure first, then two prompt-only changes (decided by Ronit)

**Decided by:** Ronit, 2026-11-28.

**Problem:** in the first Gemini test call the customer said the motor was noisy, and the agent jumped to delivery. The prompt already had this exact rule, with this exact example. Flash-Lite at minimal thinking ignored it.

**Options considered:** (A) measure first · (B) stop the delivery note pulling the agent off-topic · (C) restructure the prompt around the rule · (D) more thinking · (E) a bigger live model · (F) code-level steering with injected notes.
**Chosen:** A, then B + C. Both are prompt-only and keep the Flash-Lite speed choice from D32. D and E stay in reserve; F was rejected because it moves toward the state machine D5 rejected.

**What changed in `agent/prompts.py`:**
- **B:** the delivery note is marked "background, not an agenda", to be raised only after the customer's own points are explored.
- **C:** "follow their thread" moved to the top as the most important rule, with a worked Hinglish example using a *different* product (an iron with low steam). The topics became a background checklist rather than a numbered sequence.

**How it was measured:** `evals/follow_thread.py`. Three complaints the prompt never mentions (noisy motor, leaking lid, hard-to-clean blades), 10 runs each, scoring the agent's reply right after the complaint.

| | Old prompt | New prompt |
|---|---|---|
| Hand-labelled ("does its question pursue the problem?") | **7/30 (23%)** | **30/30 (100%)** |
| Keyword scorer (upper bound) | 16/30 | 30/30 |

**Lessons about the eval itself:**
- **The first "100%" was contaminated.** The prompt's example used the eval's own customer line, so the model copied the answer. The example now uses a different product, and the eval only uses complaints the prompt doesn't contain.
- **Keyword scoring isn't enough.** It can't tell "asked about the problem" from "acknowledged it, then asked something else", and it misses follow-ups that say "it" instead of the problem's name. It overstated the old prompt (16 vs 7). Hand labels are the real numbers here; an LLM judge is the scalable next step.
- **The free tier is 15 requests/min** on Flash-Lite. The eval waits out 429s and leaves API errors out of the score.

**Watch (new risks from this change):**
- **Template copying:** 20 of the 20 noise and lid replies reused the example's question shape ("shuru se hai, ya kuch time baad?"). Across many calls the agent may sound scripted. Possible fixes: several varied examples, or the instruction "don't reuse the example's wording".
- **Only the first follow-up is tested.** Whether the agent eventually moves on, rather than turning into an interrogation, is not measured yet.
- **Reply length:** many replies run to 3 sentences against the "1–2" rule. That was true before the change too.
- One reply asserted "this is a common issue". That's a small invented claim, not covered by the eval.
