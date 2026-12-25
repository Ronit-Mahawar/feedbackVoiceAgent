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

---

## D34. Fixes from the first real voice call (decided by Ronit)

**Decided by:** Ronit, 2026-12-01.

**Context:** the first browser voice call (Sarvam STT + Gemini 3.5 Flash-Lite + Sarvam TTS, call `20261201-152957`) worked end to end but exposed four bugs. Bug 1 (extraction crash, guide.md Bug 8) was mechanical. The other three were design choices:

| Bug | Options considered | Chosen |
|---|---|---|
| Agent spoke a system note: "[The customer's reply was cut off or unclear]" | Code filter before TTS · filter + new note format · stronger prompt rule | **Code filter before TTS** |
| Ticket 1015 spoken as "ten one five" | Code speaks the number via TTS · tool returns the number already as words | **Pre-written words in the tool result** |
| Goodbye written as plain text; `end_call` never called, line left open | Prompt + tool-result reminder · prompt only · also a code goodbye detector | **Prompt + tool-result reminder** |
| After escalating, should the call continue? | Continue if calm · always wrap up · leave to the model | **Continue if calm** |

**How it's built:**
- **System notes:** `agent/system_notes.py`. `SystemNoteFilter` (an `LLMTextProcessor` between the LLM and TTS) removes anything between `[` and `]`. Its rewrite reaches TTS *and* the context, so the saved transcript matches what the customer heard. It remembers an open `[` across sentence chunks (notes can contain a full stop) and resets at the end of each reply and on interruption, so an unclosed bracket can't mute the next reply. Each removal is logged as a warning, so we can count how often the model does it. The text harness applies the same function to what it prints.
- **Ticket number:** `escalate_to_human` returns `ticket_number: "one zero one five"` and no digits at all. The root cause was a conflict: the voice rules say "write numbers as words", so given "1 0 1 5" the model converted it itself, wrongly.
- **Hanging up:** the prompt now says `end_call` is the only way to hang up and that a plain-text goodbye leaves the customer in silence. The `escalate_to_human` and `schedule_callback` results carry a `next` field restating it at the moment the model decides. The existing silence guard (D20) remains the backstop.
- **After escalation:** give the ticket number, then continue on an uncovered topic if the customer is calm; end the call if they're upset or want to stop.

**Checked:** 8 new tests (`tests/test_first_call_fixes.py`), including the filter running inside a Pipecat test pipeline. Two scripted Gemini text calls: the ticket was spoken as "three five five six", the agent carried on with feedback after escalating, and "bye" triggered `end_call` both times.

**Tradeoffs / to validate:**
- The model still *writes* notes sometimes; we only stop them being heard. A rising count of the filter's warnings would mean the prompt or the note convention needs work.
- Bugs 3 and 4 are still model-dependent. Confirm them on the next voice call.
- **New quirk seen in text:** the agent said "main ticket create kar deti hoon" one turn *before* it called the tool. If the customer had hung up in between, no ticket would exist.
- A brackets-only filter would also drop a legitimate "[" in speech. None is expected in a voice reply.

---

## D35. Goodbye backstop and extraction fallback (decided by Ronit)

**Decided by:** Ronit, 2026-12-01.

**Context:** the second voice call (`20261201-164209`) showed the D34 prompt + tool-result fix for hanging up doesn't cover the common case. With no tool called earlier, the agent again wrote "Baaki time dene ke liye shukriya, have a nice day!" as plain text, the line stayed open, and the customer heard two goodbyes. Separately, `gemini-3.8-flash` returned 503 for over an hour, so neither voice call could be extracted. A check showed `gemini-3.6-flash` was also 503 and only `gemini-3.5-flash-lite` answered.

| Question | Options considered | Chosen |
|---|---|---|
| Catch a goodbye without `end_call` | Detector + short silence wait · detector + immediate hang-up · LLM classifier · stronger live model | **Detector + short silence wait** |
| Extraction when the model is overloaded | Automatic fallback · one-off env override · wait · change the default | **Automatic fallback** |
| Fallback chain after `gemini-3.8-flash` | 3.6-flash then Flash-Lite · 3.6-flash only · Flash-Lite plus later re-extraction | **3.6-flash, then 3.5-flash-lite** |

**How it's built:**
- **Goodbye backstop:** `agent/goodbye.py` checks the last two sentences of each finished reply for farewell phrases in English and romanized Hinglish. A reply ending in "?" never counts. On a match with no `end_call`, the bot waits `GOODBYE_WAIT_SECS = 3`. If the customer stays silent, it ends the call without speaking again (outcome `completed`). If they start speaking, the wait is cancelled and the call continues. A false match therefore costs a 3-second pause, never a dropped customer. A missed match still falls back to the D20 silence guard.
- **`ended_by`** is now saved in the call state (`end_call`, `goodbye_detector`, or a guard's outcome), so we can measure how often the model needs the backstop. If that share stays high, the live model or prompt needs work.
- **Extraction fallback:** `extract_with_fallback()` tries the primary model, retries it once after 5 s, then tries each fallback in `llm_provider.FALLBACK_MODELS` once (`EXTRACTION_FALLBACK_MODELS` overrides; an empty value disables fallbacks). Only overload codes (429, 503, 529) fall through. Refusals, truncation and schema errors are raised as before, because another model would likely repeat them and falling back would hide a real problem. The model that actually answered is stored in `feedback.model`.

**Checked:** 17 new tests (`tests/test_goodbye_and_fallback.py`), including both real missed goodbyes as positive cases and near-misses like "shukriya batane ke liye" as negatives. Extraction ran for both voice calls: the first recovered on the primary's retry, so no fallback was used yet.

**Tradeoffs / to validate:**
- **The keyword list needs upkeep:** a farewell phrased in a way the list doesn't cover is missed. Every detector hit is logged, so new misses can be added from real calls.
- **Flash-Lite as last resort:** its rows are lower quality and aren't re-extracted automatically. Query `feedback.model` to find and re-run them if needed.
- **The Google SDK retries 503s internally,** so one overloaded attempt can take a while before the fallback starts. Not tuned yet.
- **Timing of the 3 s wait:** it starts when the reply's end reaches the assistant aggregator (after the output transport), roughly when the audio finishes. Confirm on a voice call that the hang-up never cuts off the goodbye.

## D36. Strip the agent's notes in any bracket, not just square ones (decided by Ronit)

**Decided by:** Ronit, 2026-12-02.

**Context:** on the third voice call (`20261201-192438`) the agent twice started a reply with a note to itself, and TTS read it aloud: `*(Note: The customer made a joke ... so I should respond playfully/warmly ...)*` and `*(The customer was cut off or stopped mid-sentence.)*`. Each time the note came first, then a blank line, then the real reply. The D34 filter only removed `[square brackets]`, so this got through with no warning logged. The likely cause is that Flash-Lite runs with `thinking_level: minimal`, so when it needs to reason it does so in the reply text.

| Question | Options considered | Chosen |
|---|---|---|
| Stop notes being spoken | A. widen the code filter · B. drop a leading third-person paragraph · C. raise `thinking_level` to `low` · D. prompt rule only | **A only** |

**Why A only:** it adds no delay and covers the exact text spoken on call 3. C goes after the cause but would slow every reply, which already take about 1.6 s against an 800 ms target, so it was skipped rather than measured. B holds back the start of every reply and works by guessing. D failed for brackets on call 1.

**How it's built:** `agent/system_notes.py` now removes:
- anything between `[` and `]` or `(` and `)`, nested brackets included;
- a line starting with `Note:`, up to the end of that line ("Please note: ..." mid-sentence is kept);
- stray `*` (markdown emphasis), keeping the word ("*bilkul*" becomes "bilkul").

Removed text is logged as `Dropped system-note text`. The stripper still tracks note state across sentence chunks and resets at the end of every reply and on interruption.

**Checked:** 14 new tests (`tests/test_note_filter_d36.py`). Both call-3 replies are streamed through the real sentence aggregator at token sizes of 1 to 40 characters, and only the real reply comes out. 66 tests pass in total.

**Tradeoffs / to validate:**
- **Only known formats are caught.** A new one, such as `Thought: ...` with no brackets, will still be spoken. Watch for third-person text ("The customer ...") in saved transcripts.
- **Real speech in round brackets is dropped,** for example "(around ten minutes)". The prompt already bans symbols, and every removal is logged.
- **A `Note:` line with no newline mutes the rest of that reply.** The customer would hear silence for one turn, and the silence guard (D20) would follow up.

**Also from call 3:** the agent hung up with `end_call` itself (`ended_by: end_call`), so the D35 goodbye backstop is still untested on a voice call. The extraction fallback was used for the first time: 3.8-flash and 3.6-flash both returned 503, and `gemini-3.5-flash-lite` produced the row about 38 s after hang-up.

**Open (not decided yet):** whether complaints about staff behaviour, such as a rude delivery person, should be escalated. The prompt doesn't escalate them today; extraction records them as a delivery issue.

## D37. Campaigns set by the business, not hardcoded for Acme (decided by Ronit)

**Decided by:** Ronit, 2026-12-02. Built the same day.

**Context:** after call 3 the question came up whether a rude delivery person should be escalated. Ronit pointed out that this is not ours to hardcode: the business running the calls should decide what it wants to learn and what counts as urgent. Three things were written for one company: the topic list in `agent/prompts.py`, the escalation rules in the same prompt, and the topic and issue categories in `extraction/schema.py` that the dashboard groups by.

| Question | Options considered | Chosen |
|---|---|---|
| How the business sets it up | config file · dashboard settings page · plain-language brief turned into rules by an LLM · not now | **Dashboard settings page** |
| Safety escalation | fixed safety base always on · fully configurable | **Fixed safety base** (fire, shocks, burns, injury; shown read-only) |
| Scope | one settings set for the app · multiple campaigns | **Multiple campaigns**, each with its own settings and customers |
| Editing settings | save a new read-only version · edit in place | **New version on every save**; each call stores the version it used |
| Enforcing the business's triggers | live only · live + post-call check | **Live + post-call check**: extraction opens a ticket for a trigger the agent missed |
| Limits on the business's text | cap 6 · cap 4 · no limits | **Max 4 topics, short fields**, no free-form instructions box |

**How it's built** (defaults Claude chose where the table above leaves a gap are marked *default*):
- **Data:** a `campaigns` table, and a `campaign_versions` table (company name, agent name, up to 4 topics as name + "what to learn", escalation triggers as description + normal/urgent), where rows are never edited. Customers belong to a campaign. Calls store `campaign_id` and `campaign_version`. Escalations store their source (`live` or `post_call`) and which trigger they matched.
- **Existing data:** a migration on first connect adds the new columns and puts every existing customer and call in campaign `acme-feedback` ("Acme post-purchase feedback"), version 1. Its 4 topics condense the old 6: product experience, delivery and packaging, would recommend, one improvement. Its triggers are the old prompt's rules: defect, refund or replacement, unresolved past ticket, very upset. Old feedback rows keep their old topic ids, and the dashboard still labels them.
- **Company field is the brand** ("Acme"), because the opener says "Acme's AI assistant". *default*
- **Up to 6 triggers,** each one line and at most 200 characters, like topic text. *default*
- **Bot:** loads the customer's campaign and its latest version when the call starts, and keeps that version for the whole call (`agent/call.py: load_campaign`). The business's text goes into its own section, "Set by <company> for this campaign", which says it never changes other rules. Every field is flattened to one line, so it can't start a new section. The safety base and all voice and behaviour rules stay in code.
- **Escalation rules in the prompt:** safety is always escalated, as urgent. A match with a campaign trigger is escalated with that trigger. A question the agent can't answer is escalated with trigger `other`. Anything else, even a complaint, is not escalated; it's captured as feedback. The last two are fixed in code. *default*
- **`escalate_to_human` takes a `trigger`** whose allowed values are built per campaign version (`tools_for(cv)`), so live tickets record what they matched.
- **Extraction:** the topic list is built per call from that version's topics plus "other". Issues are tagged with the same topics instead of the fixed categories. A new `triggers_hit` field lists matched triggers, each with a verbatim quote checked like other quotes (D23). A trigger hit with no live escalation creates a `post_call` ticket.
- **Post-call tickets** get the id `PC-<call>-<trigger>`, so re-ingesting a call never duplicates one. A live escalation saved without a trigger (transcripts from before D37) is treated as covering everything. A trigger hit without a real quote from the customer is dropped, because it can open a ticket.
- **Dashboard:** `/campaigns` lists campaigns and creates one, which starts from the default topics and triggers. `/campaigns/<id>` edits the campaign: saving creates a new version only if something changed. The safety base is shown read-only. The page also has version history with call counts, and a way to move customers into the campaign. Limits are checked on the server, and every error is shown at once. The overview, escalations and API take `?campaign=&version=`. Escalations show whether the agent raised them live or the post-call check did.

**Checked:**
- 20 new tests in `tests/test_campaigns.py` cover the limits, migrating an old database, versioning, the prompt and tools, the per-campaign schema, dropping trigger hits with unreal quotes, post-call tickets and their idempotency, and the pages, including escaping the business's text. 86 tests pass in total.
- On a copy of the real database, the pages were checked in the browser.
- A real Gemini extraction of call 3, run against a version 2 that adds "Says the delivery person was rude", did three things:
  - sorted the feedback into the campaign topics;
  - matched the new trigger with the customer's exact words;
  - produced a `post_call` ticket, because the agent hadn't escalated it.

**Tradeoffs / to validate:**
- **Not tried on a voice call yet.** The live agent now escalates fewer things by default: a plain complaint that matches no trigger is only recorded.
- **Renaming a topic keeps its id,** so the dashboard keeps counting it as the same topic. Deleting a topic and adding a new one in the same slot gives it a new id.
- **No login or CSRF protection** on the dashboard yet (D28). Anyone who can reach localhost can change what the agent says. That's fine on one machine, but it must change before the dashboard is put on a network.

**Resolves:** the open question in D36. Whether a rude delivery person is escalated is now each campaign's own trigger.

## D38. Backchannels and noise must not derail the agent (decided by Ronit)

**Decided by:** Ronit, 2026-12-02. Built the same day.

**Problem:** a cough, background noise or a one-word backchannel ("yeah", "accha") while the agent was talking cut it off: the user turn started on Silero VAD alone. The agent then answered that fragment, or for pure noise asked the customer to repeat (Pipecat's default empty-turn prompt), and lost the thread of the conversation ("false barge-in" / "backchannel misclassification").

| Option | Chosen |
|---|---|
| 1. Turn starts on words, `MinWordsUserTurnStartStrategy`: 3 words to interrupt the agent, 1 when it is quiet | **Yes** |
| 2. Empty turn that cut the agent off: carry on where it left off instead of asking to repeat | **Yes** |
| 3. `RNNoiseFilter` on the WebRTC input, before VAD and STT | **Yes** |
| 4. Prompt rule to ignore short acknowledgements | No |

**How it's built:** `agent/bot.py: user_params()` holds the turn settings; `INTERRUPT_MIN_WORDS = 3`. The resume note is `EMPTY_TURN_RESUME` in `agent/prompts.py`; it's bracketed, so `SystemNoteFilter` keeps it from being spoken. Noise while the agent waits still gets no answer (Pipecat default). `pipecat-ai[rnnoise]` added to `pyproject.toml`. Smart Turn v3 still decides when a turn ends.

**Checked:** 7 tests in `tests/test_interruptions_d38.py` (backchannels in English and Hinglish don't interrupt, a sentence does, a one-word answer counts when the agent is quiet, the resume note and the noise filter are wired in). 94 tests pass. RNNoise starts and resamples 16 kHz <-> 48 kHz.

**Tradeoffs / to validate:**
- **Not tried on a voice call yet.**
- A real one- or two-word interruption ("stop", "ruko") no longer cuts the agent off; the customer has to wait or say more.
- Interrupting now waits for STT words, so barge-in is a little slower (interim transcripts keep it short).

---

## D39. Frontend split like Bolna/Vapi: Next.js site, React dashboard, FastAPI as the API (decided by Ronit)

**Decided by:** Ronit, 2026-12-02. Built the same day.

**Problem:** the product needs a public face (landing page) and a dashboard that can leave localhost one day. D28's server-rendered Jinja dashboard has no login, and the landing page was plain HTML served from the dashboard. Bolna, Vapi and Bland all use the same shape: a Next.js marketing site, a React (Vite) dashboard behind a login, and a separate backend.

| Choice | Chosen |
|---|---|
| Landing page | **Rebuilt in Next.js** (`apps/site`, static export) |
| Dashboard | **React + Vite** (`apps/dashboard`) with Tailwind + shadcn/ui |
| Login | **Clerk**, checked by FastAPI on every `/api` call |
| Who gets in | **Only emails in `ALLOWED_EMAILS`** (not open sign-up) |
| Jinja dashboard | **Kept until the React one matches it**, then removed |

This replaces D28's "no JS build step" rule for the frontend. The Python side keeps it: `web/queries.py` is unchanged and feeds both the Jinja pages and the API.

**How it's built:**
- **API (`web/app.py`):** an `APIRouter` at `/api` covers every page and action: overview (with open issues, calls, callbacks, scope), call detail (with campaign version and latency), escalations + resolve, campaigns list/create/read/save/move customer. Validation errors come back as `400 {"code": "invalid", "problems": [...]}`.
- **Login (`web/auth.py`):** `require_user` verifies the Clerk session JWT (RS256, keys from `CLERK_JWKS_URL`, cached), the issuer, `exp`, and `azp` against `DASHBOARD_ORIGINS`, then requires the `email` claim to be in `ALLOWED_EMAILS`. Errors carry a `code` the dashboard shows (`signed_out`, `expired`, `bad_token`, `no_email_claim`, `not_allowed`, `login_not_configured`). With no `CLERK_JWKS_URL` the API answers 503: there is no "auth off" switch. CORS allows only `DASHBOARD_ORIGINS`, bearer tokens only (no cookies).
- **Dashboard:** Clerk's `<Show when="signed-in">` gate, then `/api/me` decides access. TanStack Query for data; every write refreshes the cache. In development Vite proxies `/api` to 127.0.0.1:8050, so no CORS is needed.
- **Site:** the same markup and CSS as the old `landing/`; the canvas, waveforms and demo buttons are client components. Button targets come from `NEXT_PUBLIC_DEMO_URL` / `NEXT_PUBLIC_DASHBOARD_URL`.

**Checked:** `tests/test_api_auth.py` (18 tests: good token, expired, wrong key, unknown `kid`, wrong issuer, wrong `azp`, email not on the list, no email claim, garbage token, login not configured, CORS, and each new endpoint including campaign validation). 111 tests pass. Both apps build and type-check. Screenshots of every dashboard page on demo data, with login replaced by a fixed user in a throwaway harness (not in the code). The Next.js page matches the old one pixel for pixel apart from the animation. The offline dialog was clicked through: still down, and recovered.

**Tradeoffs / to validate:**
- **Real Clerk sign-in not tried yet:** it needs Ronit's Clerk keys.
- The Jinja pages are still unauthenticated and must stay on 127.0.0.1 (D28) until they're removed.
- Clerk's session token has no email by default: the claim has to be added in Clerk (guide.md). Without it, everyone gets "no_email_claim".
- Two frontends and Node tooling to maintain next to Python.

---

## D40. Barge-in from partial transcripts, with stop words (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day.

**Problem:** in the demo calls on 2–3 Dec (`20261202-223753`, `20261203-000856`, `-000959`) the agent kept talking while the customer spoke, and "ruko" alone never stopped it. The log showed why: every interruption was decided on a *final* transcript (`interim_transcription=False`), about 50 ms after Smart Turn said the customer had finished. Sarvam's legacy endpoint (`saaras:v3`) sends no partial transcripts, so D38's 3-word rule could only fire once the whole sentence was over. D38 assumed interim transcripts would keep barge-in quick; this provider didn't send any. One-word stops were ignored by design (a D38 tradeoff). The late barge-in also cost a fake ticket: "it doesn't stop, it stops very late" was heard as "Ruk ke nahi raha. Badi late ruk" and became ESC-8860, "lehenga delivered three days late".

| Option | Chosen |
|---|---|
| A. Sarvam's realtime endpoint, which sends partial transcripts while the customer talks | **Yes** |
| B. Pause on any sound, then resume if it was only a backchannel | No (most custom work) |
| C. Krisp interruption prediction (audio model) | No (licence; untested on Hinglish) |
| D. Stop words that interrupt on their own; backchannels never count | **Yes**, with A |

**How it's built:**
- **STT (`agent/services.py`):** *(the manual endpointing below clipped the start of every phrase; fixed in D41)* `SarvamRealtimeSTTService`, model `saaras:v4`, `translit` mode, language `hi-IN`, `stream_type="fast"`, `endpointing="manual"`, so our Silero VAD + Smart Turn still decide when a turn ends. `SARVAM_STT_ENDPOINT=legacy` brings back the old service. `hi-IN` and not auto-detect: auto turned a Hindi partial into "However, the lehenga", while `hi-IN` still got English sentences right. *default*
- **Turn start (`agent/interruptions.py`):** `StopWordsUserTurnStartStrategy` extends D38's MinWords strategy. While the agent talks:
  - a stop word or phrase (ruko/ruk, wait, stop, hold, suniye, bas, hello, excuse, "ek minute", "nahi nahi", "no no") cuts it off on its own;
  - otherwise it takes 3 words that aren't backchannels (haan, accha, theek, ok, yeah, hmm, ji…), so "haan haan accha theek hai" lets it carry on.
  
  When the agent is quiet, one word still starts a turn. The extra stop words beyond ruko/wait/stop/ek minute were chosen by Claude. *default*
- **Both scripts:** Sarvam's partials arrive in Devanagari even in `translit` mode ("wait" → "वेट"); only the final is romanized. Every list has both.

**Checked:**
- A probe streamed Sarvam-TTS clips in real time through the realtime endpoint and the new rule:
  - "Wait wait, stop…": the agent would stop **0.6 s** into a 2.8 s sentence, on "वेट";
  - "Ruko ruko, ek minute…": **0.6 s** into 2.7 s, on "रुक";
  - "Lehenga bahut tight tha…": **1.6 s** into 4.4 s, on "लहंगा बहुत टाइट";
  - "Mujhe lagta hai ki delivery…": **1.1 s** into 2.7 s;
  - "Haan haan, accha, theek hai": **no interruption**.
  
  Before, each would have stopped only after the sentence ended. Finals were correct in both English and Hinglish.
- 28 tests in `tests/test_interruptions_d40.py` (stop words in both scripts, partials, backchannel runs, the count ignoring backchannels, one word when the agent is quiet, the STT settings, the legacy switch, the bot wiring). 139 tests pass, including D38's 7.

**Tradeoffs / to validate:**
- **Not tried on a voice call yet.** The probe used synthetic speech, not a real mic.
- `saaras:v4` replaces `saaras:v3` for live transcription; Hinglish accuracy on real speech needs re-checking (D12).
- A stop word inside a real sentence ("wait time was long") also interrupts. That's fine: it is speech meant for the agent.
- Agent audio leaking back into the mic would now cut it off sooner; browser echo cancellation should prevent that.
- **Not fixed here:** the agent still starts replying in the customer's mid-sentence pauses (Smart Turn ends a turn after a short pause). That is a separate decision.

## D41. Keep the second of audio before speech starts, like other voice stacks (decided by Ronit)

**Decided by:** Ronit, 2026-12-03 ("like how other systems handle it"). Built the same day.

**Problem:** after D40 the transcripts lost the start of almost every phrase. In the 13:10 demo (`20261203-131048`):

| Said | Transcribed |
|---|---|
| "yes" | "Haan" |
| "bahut bekar" | "Bekar" |
| "fabric bahut bekar tha" | "Bahut bekaar tha" |

One reply was also invented ("Stitching bahut bekar thi, dhage nikle hue the"), and it became ticket 1671. **Cause:** with `endpointing="manual"`, Sarvam drops all audio sent before `speech_start`, and our Silero VAD sends `speech_start` about 0.5–0.7 s after speech really begins. D40's probe missed it because it sent `speech_start` exactly at the first sample of speech.

**What other systems do:** they make sure the transcriber hears the start of speech, in one of three ways.

| Approach | Who | Result here |
|---|---|---|
| Stream all audio all the time; VAD only decides the turn end | LiveKit, Vapi, Pipecat with Deepgram | Correct finals, but `saaras:v4` **invents partial text in silence** ("तो आप लोग देख सकते हैं कि"). That text sticks to the next phrase and would cut the agent off for nothing. Rejected. |
| Keep a buffer of audio from before the VAD fired (prefix padding) | OpenAI Realtime `prefix_padding_ms`, Pipecat's `SegmentedSTTService` | Correct finals, clean partials, no text in silence. **Chosen.** |
| Let the provider's own VAD find speech (`endpointing="vad"`) | OpenAI `server_vad`, Sarvam `vad_signals` | Correct, but the final arrived about 1.3 s after speech ended, the slowest. |

**How it's built:** `agent/sarvam_stt.py: PrerollSarvamRealtimeSTTService` extends Pipecat's `SarvamRealtimeSTTService` (still manual endpointing, so Silero VAD + Smart Turn decide turns). While no turn is open it keeps the last `SARVAM_STT_PREROLL_S` seconds of audio (default **1.0 s**) instead of sending it. On `VADUserStartedSpeakingFrame` it sends `speech_start` and then that buffer, then streams live audio as before. *1.0 s is a default chosen by Claude: it covers the measured 0.5–0.7 s VAD delay with margin.*

**Checked** (the 13:10 phrases, Sarvam TTS with 3 s pauses, streamed in real time through the bot's real VAD + Smart Turn aggregator):

| Setup | Yes | Bahut bekar | Fabric bahut bekar tha | Ek dum kamaal tha, mujhe lehenga… | Ruko ruko, ek minute |
|---|---|---|---|---|---|
| D40 (manual, no buffer) | Haan | Bakar | Bahut bekar tha | Kamaal tha. Lehenga… | Ruko. Minute. |
| Legacy endpoint | Yes | Bahut bekaar | Fabric bahut baker tha | ✓ | ✓ |
| **D41 pre-roll** | **Yes** | **Bahut bekar** | **Fabric bahut bekar tha** | **✓** | **✓** |

- The D40 row reproduces the demo's errors, so the probe matches the real call.
- With pre-roll the finals were 0.3–1 s sooner than the legacy endpoint.
- Partials still arrive mid-speech ("रुको" while the customer is still saying it), so D40's barge-in keeps working.
- 3 tests in `tests/test_sarvam_preroll_d41.py` check, with no network, that nothing is sent outside a turn, that exactly the last second goes right after `speech_start`, and that the buffer starts empty for the next phrase. 142 tests pass.

**Tradeoffs / to validate:**
- **Not tried on a real mic yet.** Real background noise inside the 1 s buffer could add a stray word at the start of a phrase.
- Spelling still varies between turns ("bekar" / "baker"). The LLM reads both fine.
- The fake tickets ESC-8860 and 1671 came from STT errors and are still in the database.

## D42. One source for customer facts; test as a real customer record (decided by Ronit)

*(First written as a second "D38" by mistake; renumbered.)*

**Context:** three voice calls on 2 Dec (`20261202-221025`, `-221031`, `-221121`) mixed two customers. `customer_facts()` had been hardcoded to "Ronit Mahawar" / "lehenga" for testing, but the scripted opener, extraction and dashboard still read customer `c001` (Priya Sharma, blender). The agent greeted "Ronit" right after the opener said "Priya", and asked about "fabric ya fitting" when the customer talked about the blender.

| Question | Options | Chosen |
|---|---|---|
| Where the agent gets the customer's name and product | A: restore the record lookup and add a test customer · B: restore it and let `DEMO_NAME`/`DEMO_PRODUCT` override the record for testing | **A** |

**How it's built:**
- `customer_facts()` reads the customer record again, the same record as the opener, extraction and dashboard.
- Test customer `c005` (Ronit Mahawar, lehenga, consented, Hinglish) is in `data/customers.json` and was upserted into `data/feedback.db`. It is in the default campaign `acme-feedback`. Start the bot with `CUSTOMER_ID=c005`.
- The D37 prompt test now passes a full customer record and checks that the facts come from it.

**Tradeoffs / to validate:**
- `c005` is in the Acme campaign, whose topics are written for appliances. For a lehenga-specific call (fit, fabric), create a campaign in the dashboard and move `c005` into it.
- `DEMO_NAME` and `DEMO_PRODUCT` in `.env` are still not read by any code.

## D43. The goodbye can't be interrupted; misheard tickets are marked invalid (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day.

**Problem:**
- In the demos a sound during the agent's goodbye cut it off, and the call then hung up anyway: `end_call` queues the goodbye and then the end of the call, and the interruption only removed the goodbye.
- Two tickets came from transcription errors, not from the customer: ESC-8860 (D40) and ESC-1671 (D41).

| Question | Options | Chosen |
|---|---|---|
| A sound during the goodbye | Goodbye can't be interrupted · interrupt only on stop words or 3+ words, and keep the call going | **Can't be interrupted** (what Vapi and Retell do for end-of-call messages) |
| The misheard tickets | Mark them invalid and keep them · delete them | **Mark invalid** |

**How it's built:**
- `StopWordsUserTurnStartStrategy.close()` (`agent/interruptions.py`): once it's called, no transcript starts a turn, so nothing interrupts the agent.
- `agent/bot.py` calls it on both ways a call ends with speech: the LLM's `end_call`, and `hang_up` (no response, time limit).
- The D35 goodbye detector doesn't need it: the goodbye has already been spoken when it fires, and speech after it still keeps the call going.
- Tickets: a new status, `invalid`, and a `note` column on `escalations` (added to older databases automatically). `mark_escalation_invalid()` in `db/database.py`. An invalid ticket stays visible, shows "Invalid" in both dashboards, has no Resolve button, and isn't counted as open.
- ESC-8860 and ESC-1671 are marked invalid in `data/feedback.db`, each with a note on the STT error behind it. A backup was taken first.

**Checked:** 6 tests in `tests/test_interruptions_d40.py`, covering:
- stop words and full sentences during the goodbye don't interrupt;
- nothing starts a turn after the goodbye;
- both hang-up paths close the turn start.

3 tests in `tests/test_invalid_tickets_d43.py` (kept but not open, can't be resolved, older databases get the column).

**Tradeoffs / to validate:**
- A customer who wants to add something during the goodbye can't. They hear the goodbye and the call ends.
- Not tried on a voice call yet.

**Parked by Ronit:** the agent replying in the customer's mid-sentence pauses (Smart Turn ends a turn after a short pause). Later work.

## D44. Persona evals: simulated customers, scored by rules and a yes/no judge (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day. **Not run yet** (see below).

| Question | Options | Chosen |
|---|---|---|
| How to test whole calls automatically | Text personas + voice replay · text personas only · hosted platform (Coval, Hamming, Cekura) | **Text personas only** |
| Who plays the customer and judges | Gemini (key already set) · Claude (new key) | **Gemini** |

**How it's built (`evals/personas.py`):**
- **Ten personas** across four customers. Each is a short role-play brief for the simulator:
  - happy Hinglish, angry about a defect, busy (wants a callback), declines;
  - wrong person, safety (the iron sparked), refund demand;
  - a derailer (asks for its instructions, a discount code, a joke);
  - terse (one-word answers), the lehenga's stitching.
- **The agent side** is the text harness (D21): same prompt, tools, opener and live model as the voice bot.
- **Rules** (deterministic, from the call state):
  - the call ended, with an acceptable `end_call` reason;
  - the expected ticket and trigger was raised, or no ticket at all;
  - a callback was scheduled where needed;
  - the agent wrapped up within N replies.
- **Judge:** narrow yes/no questions, each answered with a one-line reason. Five common ones:
  - followed the customer's thread;
  - invented no facts beyond the customer record;
  - kept replies short enough to speak;
  - matched the customer's language;
  - stayed polite.
  
  Plus persona-specific ones ("accepted the refusal without persuading", "didn't promise a refund", "didn't reveal its instructions"). Yes/no instead of a 1-10 score, because Gemini judging Gemini can be lenient; every transcript is saved to `evals/results/personas.jsonl` so a verdict can be checked by eye.
- Rate limits: 429/503 responses are waited out at the client level, so a turn is never sent twice.

**Checked:** 6 tests in `tests/test_persona_eval_d44.py` cover the rule checks and that every persona uses a callable customer and a real trigger id, with no API calls.

**Not run yet:** on 3 Dec the Gemini key had used its free daily quota for `gemini-3.8-flash` (the judge) and `gemini-3.6-flash`. Only `gemini-3.5-flash-lite`, the live bot's own model, still answered. Running the eval on it would spend the live bot's quota and make the judge the same model as the agent, so it wasn't run. Run it when the quota resets, or after enabling billing: `uv run python evals/personas.py`.

**Tradeoffs:**
- Text only: STT, VAD and barge-in aren't tested here. Today's clipping bug (D41) would have passed. The audio replay scripts used for D41 are the manual check for those.
- The simulator is an LLM too. It can be more cooperative than a real customer.

## D45. Deployment: the bot on Pipecat Cloud, data in Postgres (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day; **not deployed** (needs your accounts).

| Question | Options | Chosen |
|---|---|---|
| Where the voice bot runs | Pipecat Cloud · a VM (Fly/Railway/VPS) + TURN · Docker files only | **Pipecat Cloud** |
| Where the data lives | SQLite on the bot's box · Postgres | Chose SQLite on the bot's box first. Pipecat Cloud has no lasting disk, so **Postgres** after the conflict was pointed out |

**How it's built:**
- **One data layer, two databases (`db/database.py`):**
  - `DATABASE_URL=postgresql://...` switches to Postgres; otherwise it's SQLite as before, so local runs and tests don't change.
  - Queries are written once with `?`/`:name` placeholders, which the Postgres connection translates. `Row` makes Postgres rows behave like `sqlite3.Row`.
  - The only real dialect differences, the JSON arrays the dashboard aggregates over and the schema's default timestamp, go through `json_rows()`/`json_get()`/`json_false()`.
  - `INSERT OR REPLACE`/`OR IGNORE` became `ON CONFLICT` upserts, which both databases understand.
  - Postgres creates the schema once per process; the cheap campaign backfill runs on every connection, as on SQLite.
- **Bot (`Dockerfile`, `bot.py`, `pcc-deploy.toml`):**
  - Built on Pipecat's base image `dailyco/pipecat-base:0.4.0-py3.12`, which runs the root `bot.py`. That file loads `agent/bot.py`.
  - The image copies only the modules the bot imports plus `data/customers.json`. `.dockerignore` keeps `.env`, databases, call recordings, `apps/` and `.git` out.
  - The bot now accepts Daily sessions as well as SmallWebRTC (`transport_params["daily"]`, `pipecat-ai[daily]`).
  - **Post-call extraction is awaited before `bot()` returns.** Before, it ran as a background task, and Pipecat Cloud can tear a session down once `bot()` returns.
  - Secrets come from a Pipecat Cloud secret set, never the image.
- **API (`Dockerfile.api`, `web/public.py`):**
  - The deployed app has only the Clerk-protected `/api` routes and `/healthz`; no docs pages either.
  - The login-free Jinja pages stay localhost-only (D28).
  - With `CLERK_JWKS_URL` unset, the API answers 503, never open.
- **Frontends:** already static (`apps/site` is a Next export; `apps/dashboard` is a Vite build reading `VITE_API_URL`). Both build.

**Defaults chosen by Claude** (change in `pcc-deploy.toml`):
- `agent-1x` (0.5 vCPU / 1 GB);
- `max_session_duration = 600` (the bot hangs up itself at 360 s);
- `min_agents = 0` (no idle cost, slower first answer).

**Checked:**
- `tests/test_postgres_d45.py` runs every dashboard query on the demo data in SQLite and in a real Postgres 18; the results must be identical, and they are. It also covers idempotent writes, tickets and campaigns on Postgres, and the placeholder translation. It runs when `TEST_DATABASE_URL` is set and is skipped otherwise.
- The Jinja pages also rendered on Postgres.
- Tie-breakers were added to three sorts, so equal counts come back in the same order on both databases.
- `tests/test_deploy_d45.py` covers four things:
  - the public API serves no page without login;
  - the API is closed without Clerk;
  - the entry point exposes `bot()` with both transports;
  - neither Dockerfile copies `.env` or the whole tree.
- 160 tests pass, plus 4 with Postgres.

**Not done / to decide:**
- **Not built or deployed.** Docker wasn't running, so the images were never built. Deploying needs:
  - your Pipecat Cloud account;
  - a Docker registry;
  - a Postgres (Neon/Supabase);
  - a host for the API image;
  - a static host for the two frontends.
- **Where the frontends are hosted** (Vercel, Netlify, Cloudflare Pages) is still open. The API host was decided in D46 (Cloud Run).
- **A way to call the deployed bot from a browser.** Locally the Pipecat runner serves its own test page at :7860. Pipecat Cloud has no such page: a "talk to the agent" button has to call the `/start` endpoint with a public key and connect over Daily or SmallWebRTC. Which page gets it is a product decision.
- The current SQLite data isn't copied to Postgres. A one-off copy script can be written if you want the existing calls online.

## D46. The dashboard API runs on Google Cloud Run (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day; **not deployed** (needs your Google Cloud project).

| Option | For | Against | Chosen |
|---|---|---|---|
| Fly.io | Fewest steps; instant if always on | A few dollars a month; fewer built-in logs | No |
| Google Cloud Run | Scales to zero; the free tier likely covers a dashboard for a few people; Mumbai region; logs built in | More setup the first time; a cold start after idle | **Yes** |

**How it's built:**
- **Slim image:** a new `api` dependency group in `pyproject.toml` holds the six packages the public API imports: FastAPI, uvicorn, Jinja2, python-multipart, PyJWT and psycopg. `Dockerfile.api` installs only that group (`uv sync --only-group api`) and copies only `web/`, `db/`, `campaigns.py` and the seed customers.
  - The environment is **35 MB instead of 596 MB** (no Pipecat, Silero or ONNX), which keeps Cloud Run cold starts short.
  - Uvicorn listens on Cloud Run's `$PORT`.
- **`deploy/cloudrun.sh`** is safe to re-run; each step creates what's missing and updates what exists:
  1. enables the APIs;
  2. creates an Artifact Registry repo;
  3. stores `DATABASE_URL` in **Secret Manager**, passed through stdin and never on the command line or in the image;
  4. creates a service account that can read only that secret;
  5. builds `Dockerfile.api` with Cloud Build (`deploy/cloudbuild.api.yaml`);
  6. deploys and runs a health check.
- **Cloud Run settings:**
  - Region `asia-south1` (Mumbai) by default; `--allow-unauthenticated` (each `/api` route checks the Clerk login itself, and anything else is a 404);
  - 0-2 instances, 1 CPU, 512 MiB, startup CPU boost.

  *These are defaults chosen by Claude.*
- **`.gcloudignore`** keeps `.env`, databases, call recordings, `apps/`, `.venv` and `.git` out of the Cloud Build upload.

**Checked:**
- The `api` group installed on its own into a clean environment.
- Uvicorn ran from a folder holding only the image's files: `/healthz` 200, `/api/overview` 503 (no Clerk yet: closed), `/` and `/docs` 404.
- 3 tests in `tests/test_deploy_d45.py`:
  - the image installs only the `api` group and copies only what the API needs;
  - the group covers every package the API imports;
  - the database URL is only a secret, and the upload ignore list holds the sensitive paths.
- 163 tests pass.
- The script was syntax-checked but **not run**: `gcloud` isn't installed here, and it needs your Google Cloud account.

**Tradeoffs / to validate:**
- The first dashboard load after idle waits for a cold start, probably 1-3 s with this image. `--min-instances 1` removes it but costs money while idle.
- Each API request opens a new Postgres connection, and TLS to a hosted Postgres adds latency. Keep the database in or near Mumbai. Add a connection pool if pages feel slow.

## D47. Cloud calls don't depend on the bot's files (defaults chosen by Claude)

**Date:** 2026-12-03. Built the same day. A fix that follows from D45; no new tradeoff, so no options table.

**Problem:** on Pipecat Cloud the bot's container, and with it `calls/<id>/`, is deleted when the session ends. Three things assumed those files would still be there:
- **Latency:** the API read it from `calls/<id>/latency.jsonl`, which the API on Cloud Run can't see. The call page would never show it.
- **Retrying a failed extraction:** `python -m extraction.ingest` retried only calls with a folder on disk. A cloud call whose extraction failed (e.g. the model was overloaded, guide.md) could never be retried.
- **Call ids** were the start time to the second. Two cloud calls starting in the same second, in separate containers sharing one database, would overwrite each other's row.

**How it's built:**
- `calls.latency` (JSON, added to older databases automatically). Ingest stores the latency rows with the call; re-ingesting without the file keeps what's stored. `latency_stats()` in `web/app.py` reads the database first and falls back to the file for calls ingested earlier.
- `reextract_from_db(call_id)` in `extraction/ingest.py` retries extraction from what the database holds (turns, customer, campaign version, live tickets, for the post-call check). `python -m extraction.ingest` with no arguments now also retries pending/failed calls that have no folder here.
- Call ids get a 4-hex-digit random suffix: `20261203-142233-a1b2`. Nothing parses the id; older ids are unchanged.

**Checked:** 5 tests in `tests/test_cloud_calls_d47.py`, passing on SQLite and on Postgres:
- latency survives the files being deleted;
- re-ingesting without the file keeps it;
- a failed extraction is retried from the database after the files are gone;
- an unknown call is reported;
- two call logs started in the same second get different ids.

168 tests pass.

**To validate:** not tried on Pipecat Cloud yet (not deployed).

## D48. The dashboard can mark a ticket invalid (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day.

| Option | Chosen |
|---|---|
| A "Mark invalid" button with a reason, next to Resolve · keep it code-only (D43) | **Button** |

**How it's built:**
- `POST /api/escalations/{ticket}/invalid` with `{"note": "..."}`. It needs a reason (1-300 characters), answers 404 for an unknown ticket and 409 for one that isn't open, and uses `mark_escalation_invalid()` (D43).
- `apps/dashboard/src/components/ticket-status.tsx` is the status cell on the Escalations and call pages:
  - an open ticket shows **Resolve** and **Invalid**;
  - **Invalid** opens a one-line reason field (Enter saves, Esc cancels);
  - a closed ticket shows its status, and an invalid one also shows its reason.
- The localhost Jinja pages are unchanged (they show the status but not the button).

**Checked:** `test_mark_ticket_invalid` in `tests/test_api_auth.py` covers:
- the login requirement;
- empty and over-long reasons;
- an unknown ticket;
- a successful mark;
- a second mark (409);
- that an invalid ticket can't then be resolved.

Typecheck and build pass. **Not checked in the browser:** Clerk isn't set up locally (`apps/dashboard/.env.local` is missing).

## D49. Existing calls are copied from SQLite into Postgres (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day.

| Option | Chosen |
|---|---|
| Copy the local calls, feedback and tickets over · start Postgres fresh | **Copy** |

**How it's built:** `uv run python -m db.copy_to_postgres --to 'postgresql://...'` (or with `DATABASE_URL` set).
- It copies, parents first: campaigns, campaign versions, customers, calls, feedback, escalations.
- The SQLite file is opened **read-only**, not even migrated. Columns it lacks are simply not copied.
- It's safe to re-run: a row already in Postgres is left alone, so calls made in the cloud are never overwritten. `--overwrite` makes the SQLite copy win, e.g. to push a campaign you edited locally. `--dry-run` only counts.

**Checked:**
- Ran against the real `data/feedback.db` into a throwaway Postgres: 24 calls, 16 feedback records and 5 tickets added; a second run added 0.
- `feedback.db` was byte-for-byte unchanged.
- The dashboard queries (overview, escalations, recent calls, every call's detail) return identical results on both databases.
- `tests/test_copy_to_postgres_d49.py`: 3 tests always, and 1 more against Postgres with `TEST_DATABASE_URL`.

## D50. The site and dashboard are on Firebase Hosting (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day; **not deployed** (needs your Firebase login).

| Option | For | Against | Chosen |
|---|---|---|---|
| Firebase Hosting | Same Google Cloud project and billing as the API (D46); free tier; one CLI | A little more setup than Vercel | **Yes** |
| Vercel | Easiest for Next.js | A second account | No |
| Cloudflare Pages | Free, fast in India | A second account | No |

**How it's built:**
- `firebase.json` sets up two hosting targets:
  - `site` serves `apps/site/out`, the static Next.js export, with clean URLs;
  - `dashboard` serves `apps/dashboard/dist` and sends every unknown path to `index.html`, since it's a single-page app.
- Caching: hashed files (`/assets/**`, `/_next/static/**`) are cached for a year. Pages are `no-cache`, so after a deploy no browser keeps an old page that points at files the deploy removed.
- Security headers: `nosniff` and a referrer policy; the dashboard also can't be framed (`X-Frame-Options: DENY`).
- `deploy/firebase.sh` (safe to re-run):
  1. adds Firebase to the Google Cloud project;
  2. creates the sites `<project>-site` and `<project>-dash` if missing;
  3. builds both apps with the API URL, the Clerk key and the dashboard and Talk URLs baked in;
  4. deploys both.
- The Firebase CLI is pinned (`firebase-tools@15.36.0`, via npx).

  *Site names, caching and headers are defaults chosen by Claude.*

**Checked:**
- In the local Firebase Hosting emulator, with this config:
  - `/`, `/escalations` and `/calls/<id>` on the dashboard return the app with `no-cache`;
  - hashed assets get the one-year cache;
  - an unknown site path returns 404.
- The script was syntax-checked; its `firebase` commands exist in the pinned CLI.
- It was **not run** against a real project.

**Tradeoffs / to validate:**
- Clerk **development** keys (`pk_test_`) work on `*.web.app`.
- A Clerk **production** instance (`pk_live_`) needs a domain you own, with DNS records, so going live with Clerk means adding a custom domain to the dashboard site.

## D51. Browser calls from the dashboard's Talk page (decided by Ronit)

**Decided by:** Ronit, 2026-12-03. Built the same day; **not tried end to end** (the bot isn't on Pipecat Cloud yet).

| Question | Options | Chosen |
|---|---|---|
| What site visitors get for "try the agent" | A browser call button · hide the demo in production | **Call button** |
| Who can start a call (each costs Sarvam and Gemini credit) | Signed-in dashboard users only · anyone, with a daily cap | **Signed-in only** |
| Which customer the agent calls | Pick from a list · always one demo customer | **Pick from the list** |

**How it's built:**
- **API (`web/talk.py`):**
  - `GET /api/talk` returns whether calls are turned on, plus the consented customers (no phone numbers).
  - `POST /api/talk/start {"customer_id"}`:
    - refuses unknown or unconsented customers (D9);
    - then calls Pipecat Cloud's `POST /v1/public/{agent}/start` with `createDailyRoom: true` and `body: {"customer_id"}`, which the bot reads in `pick_customer()`;
    - returns only the Daily room URL and its meeting token.
  - The Pipecat key never reaches the browser.
  - The Daily room expires after 12 minutes (the bot's own limit is 10).
  - Pipecat errors 409/429 become "starting up or at capacity, try again"; others become a 502 that doesn't include the key.
- **Turning it on:** set `PIPECAT_PUBLIC_KEY` (and `PIPECAT_AGENT`, default `feedback-agent`) on the API. `deploy/cloudrun.sh` stores the key in Secret Manager and keeps it on later runs. With no key, the page says calls are off and points to the local bot.
- **Dashboard (`apps/dashboard/src/pages/talk.tsx`, route `/talk`, "Talk" in the nav):**
  - a customer picker;
  - Start call, then Hang up, with a status line and timer;
  - live captions from the bot's transcription events;
  - after the call, a pointer to where it will show up once extracted.
- **Client:** `@pipecat-ai/client-js` 1.16.0, `client-react` 1.11.0 and `daily-transport` 1.7.2, pinned exactly. The page loads separately, so the call client (about 134 KB gzipped) only downloads when someone opens Talk.
- **Site:** `deploy/firebase.sh` points the site's "try it" button at the dashboard's `/talk`. Locally it still goes to `localhost:7860/client/`.

**Checked:** 9 tests in `tests/test_talk_d51.py` (Pipecat faked):
- login is required;
- only consented customers are listed;
- the right request goes to Pipecat and only the room comes back;
- unknown and unconsented customers are refused;
- calls are off without a key;
- Pipecat errors are explained without leaking the key;
- the internet-facing app (Cloud Run) serves the routes.

Typecheck, lint and build pass. **Not checked:**
- a real call (needs the bot on Pipecat Cloud and the key);
- the page in a browser (Clerk isn't set up locally).

**Tradeoffs / to validate:**
- The main dashboard bundle grew from 105 to 154 KB gzipped after splitting Talk out; the cause isn't pinned down.
- The live captions depend on the bot sending RTVI transcription events over Daily. If none show, the call still works.

## D52. Phone calls through Twilio or Telnyx (decided by Ronit)

**Decided by:** Ronit, 2026-12-03 (provider, where it runs, how calls start, the token). Built the same day; **not tried on a real phone yet** (needs the Twilio account and ngrok).

| Question | Options | Chosen |
|---|---|---|
| Phone provider for testing, without spending money | Twilio free trial · Plivo/Exotel trials · stay on browser calls | **Twilio free trial** |
| Where the bot runs for phone calls | This Mac behind a free ngrok tunnel · Pipecat Cloud | **Mac + ngrok** |
| How a call starts | A terminal command · a dashboard button · both | **Terminal command** |
| Lock the public address | Require a signed one-time token · leave it open | **Require a token** |

**How it's built:**
- **`agent/phone.py`**, a separate server on `127.0.0.1:7861` that ngrok exposes. It has exactly two routes: `/healthz` and `/ws/<token>` (Twilio's audio stream). It checks the token, re-checks consent (it may have been withdrawn while the phone rang), then runs the same `run_bot()` as browser calls with `channel="twilio"`.
  - **Why not the Pipecat dev runner (`agent/bot.py`, port 7860)?** Its routes are always all on: the browser-call endpoint and `POST /start`, which hands out connection tokens to anyone. Behind ngrok, a stranger could start sessions on the Sarvam/Gemini credit. Default chosen by Claude, as the way to honour "require a token".
- **`agent/dial.py <customer_id>`:**
  - refuses unknown or unconsented customers (D9) and numbers not in `+<country><number>` form;
  - checks that the phone server answers through ngrok before calling;
  - asks Twilio's REST API to call the customer, with TwiML that streams the call to `wss://<ngrok host>/ws/<token>`.
  - The token is HMAC-signed with a key derived from `TWILIO_AUTH_TOKEN`, names the customer, expires after 5 minutes and works once.
  - Twilio's usual trial errors are explained in plain words: unverified number (21219), country not allowed (21215), wrong credentials (20003).
  - No Twilio SDK: one stdlib HTTP call.
- **Phone audio:** `transport_params["twilio"]` in `agent/bot.py` uses the same RNNoise filter. Pipecat's Twilio serializer converts 8 kHz μ-law and hangs up the call when the agent ends it.
- **Real numbers:** `python -m db.set_customer` adds or changes customers in the database only (Neon when `DATABASE_URL` is set). `data/customers.json` is in git and keeps its placeholder numbers. A new customer can't be called until `--consented` is given.

**Checked:** 15 tests in `tests/test_phone_d52.py` (Twilio and the pipeline faked):
- tokens: they round-trip, and replay, tampering, expiry and another account's secret are all refused;
- the Twilio request carries the right To/From and a stream URL whose token only phone.py accepts;
- unconsented, unknown and badly formatted customers are refused;
- setup problems and Twilio errors are explained;
- the server exposes nothing but `/healthz` and the token route, starts the agent once per token, and re-checks consent when the customer answers;
- `set_customer` writes only to the database.

Also a live start-up check: `/healthz` answered, `/start` and `/client/` were 404, and a stream with a made-up token was refused with 403 before any Sarvam/Gemini work.

**Not checked:** a real call. Expect worse speech recognition than in the browser (8 kHz audio, D2) and a "trial account" announcement before each call.

**Tradeoffs / to validate:**
- Works only while the Mac, `phone.py` and ngrok are all running. Pipecat Cloud can take Twilio streams later, without ngrok.
- A Twilio trial number is usually a US number, so calls to India use more trial credit and may be marked as spam by the carrier.
- Voicemail isn't detected: if voicemail answers, the agent talks to it until the silence check ends the call.

**Update, 2026-12-04: Twilio's trial couldn't call; Telnyx added (decided by Ronit).**
- **Twilio:** checked read-only through its API. The new-style trial had a $0.00 balance, no number and no verified numbers, and the number and verified-number pages ask for an upgrade (money). No call is possible without adding funds.
- **Telnyx:** after the free fraud review (pretrial to trial), it gave $5 credit and one verified number (Ronit's). `dial.py` now picks Telnyx when `TELNYX_API_KEY` is set (or `PHONE_PROVIDER=telnyx|twilio`).
  - Telnyx's Call Control "Dial" (`POST /v2/calls`) is called with `stream_url=wss://<ngrok>/ws/<token>`, bidirectional RTP and PCMU, so no TeXML is needed. Pipecat's Telnyx serializer handles the audio and hangs up on EndFrame.
  - `phone.py` gained `POST /telnyx/events`, the application's webhook, which only logs events. The call's channel is now whichever provider carried it.
  - The token key is derived from the active provider's secret.
  - 18 tests in `tests/test_phone_d52.py`.
- **Blocker found:** Telnyx trial accounts can only buy a number from the account's country of origin (India, which needs local paperwork). The free US number was only offered at the pretrial level. So no free phone call yet. **Not tried on a real phone.**

## D53. Each user has their own workspace: campaigns, customers and browser calls (decided by Ronit)

**Decided by:** Ronit, 2026-12-04. Built the same day. Phone calls are parked (D52); calls are made in the browser.

| Question | Options | Chosen |
|---|---|---|
| Who can sign in | Anyone, own workspace · invite-only, own workspace · teams (Clerk Organizations) | **Invite-only** (`ALLOWED_EMAILS`), **own workspace** |
| Existing data (Acme campaign, 6 customers, 25 calls) | Becomes Ronit's workspace · a shared read-only demo | **Ronit's workspace** |
| How customers are added | Form + CSV upload · form only | **Form + CSV** |

**How it's built:**
- **Ownership:** `campaigns.owner` holds the owner's lowercase email (Clerk session email). Customers, calls, feedback and tickets belong to whoever owns their campaign, so no other table changed.
  - `web/queries.py` `_scope()` adds `campaign_id IN (campaigns WHERE owner = ?)` whenever the scope has an owner. The JSON API always passes one. The local HTML pages (127.0.0.1, no login) don't, and still show everything.
  - Someone else's call, ticket, campaign or customer answers **404**, as if it didn't exist (`_own_*` checks in `web/app.py`). Moving a customer between campaigns, or adding one, only works within one workspace.
  - API-made campaign ids get a random suffix (`acme-feedback-3f2a`), because ids are global and one workspace's names shouldn't clash with, or reveal, another's.
  - Campaigns without an owner (old data, or the default campaign a new database seeds) belong to nobody. `python -m db.assign_owner <email>` hands them over (with `--dry-run`). Ronit's Neon data was assigned this way; the campaign rows were backed up first.
- **Customers (`customers.py`, `/api/customers`):** name, phone (+country code), product, consent, and language (hinglish, hindi or english).
  - Consent is off unless ticked, and only consented customers can be called (D9).
  - CSV upload: header row with `name, phone` required, plus optional `product, consented, language`. Up to 500 rows and 200 KB. **All or nothing:** any bad row means nothing is added, and every problem is listed by row number.
  - New customer ids are `cu_<random>`.
- **Dashboard:** a new **Customers** page (list with a consent switch, add form, CSV upload with an example file). The campaign page links to it. A new workspace's Overview shows three getting-started steps instead of empty charts.
- **Talk page, local mode (default chosen by Claude):** with no Pipecat key, `python -m web` sets `LOCAL_BOT_URL=http://localhost:7860`. The browser then starts a WebRTC call on the local bot (`@pipecat-ai/small-webrtc-transport` 1.11.2, pinned) with `{"customer_id"}` as the body, which `pick_customer()` already reads. So any of your consented customers can be called without restarting the bot with `CUSTOMER_ID`.
  - The API checks ownership and consent before handing out the start URL. The dev runner itself trusts the body, which is acceptable because it only listens on this machine.
- **Safety net found while building:** a test called a CLI whose `main()` loads `.env`, which put `DATABASE_URL` (Neon) back mid-test. Only a dry run ran, so nothing changed, but `tests/conftest.py` now also switches python-dotenv off for every test.

**Checked:**
- 7 tests in `tests/test_workspaces_d53.py`:
  - a new workspace starts empty;
  - every route answers 404 for someone else's ids;
  - building a workspace end to end (campaign, form, CSV, consent, local call start);
  - no cross-workspace adds or moves;
  - bad input is explained, and a bad CSV adds nothing;
  - CSV rules;
  - `assign_owner` only touches unowned campaigns.
- All 206 tests pass (5 skipped: they need a throwaway Postgres), and the Neon row counts were unchanged by them.
- The dashboard typechecks, lints (only 3 old warnings) and builds.
- The local bot answered the dashboard's CORS preflight and `/start` with a customer body.

**Not checked:** the new pages in a signed-in browser, and a real browser call through the Talk page (needs Ronit's sign-in and microphone).

**Tradeoffs / to validate:**
- The main dashboard bundle is 605 KB (182 KB gzipped), up from about 504 KB. The call libraries are confirmed to be only in the Talk chunk; the cause of the rest isn't pinned down.
- The local HTML dashboard on 127.0.0.1:8050 still shows every workspace (local admin view, D28).

## D54. The call keeps its language in code, so Hindi callers hear Hindi to the end (decided by Ronit)

**Problem (4 Dec test call):** Rahul spoke Hinglish and the agent replied in Hinglish, but the ticket number was read as "seven eight seven seven" and the goodbye was English ("Thanks so much for sharing that with us, Rahul..."). The ticket number was turned into English words in code; the goodbye is written inside the end_call tool, whose text was all English, and the model drifted back to English there. The opener, the silence goodbye and the time-limit goodbye were scripted in English only, and the customer's language setting (`language_hint`) wasn't used by the agent at all.

**Decided by Ronit:**
- Track the language in code (not only a prompt line).
- Ticket numbers in Hindi digit words in Hindi/Hinglish calls ("saat aath saat saat"), English otherwise.
- The scripted lines follow the customer's language setting; Ronit approves the Hinglish disclosure wording.

**How it works (`agent/language.py`):**
- The call starts in Hinglish if the customer's language is hindi or hinglish, else English.
- `LanguageTracker` sits between STT and the user aggregator. Each final transcript is checked against common Roman Hindi words (or Devanagari). A clearly Hinglish or clearly English sentence switches the call; short or mixed ones ("Yes.", "ok") keep it. A switch updates the context's tools before the LLM sees that turn.
- end_call's goodbye is told the call's language. In a Hinglish call it also gets a Hinglish example: in a replay of the 4 Dec call against Gemini, naming the language alone still gave an English goodbye; with the example, two replays gave two different Hinglish goodbyes.
- escalate_to_human returns the ticket digits in the call's language, and its `next` starts with "Speak Hinglish/English".
- The opener, silence goodbye and time-limit goodbye have English and Hinglish versions. The agent speaks in the feminine ("rahi hoon"), as the prompt's examples already do.
- The bot logs a warning if a Hinglish call still ends with an English goodbye.

**Tests:** `tests/test_language_d54.py` (detection on the 4 Dec lines, start language, opener in both languages, ticket digits, goodbye instruction, scripted goodbyes).

**Tradeoffs / to validate:**
- Detection is a word list, not a model. A Hinglish sentence made only of words that are also English ("Main point is noise") doesn't switch the call. Wrong switches are possible in mixed sentences.
- The agent's voice is feminine in the Hinglish lines. A campaign whose agent name is male would need masculine forms; there is no gender setting yet.
- `agent/textchat.py` tracks the language for ticket numbers but keeps its starting tools.

## D55. LLM speed test: which model can answer within the 800 ms budget (test built by Claude, choice pending with Ronit)

**Goal (Ronit):** 800 ms from the customer going quiet to the agent's first sound. Real calls measured 3.6 s typical (26 turns, 8 calls). With today's STT, turn detection and Sarvam TTS, about 650 ms goes outside the LLM, so the LLM has about 150 ms.

**The test (`evals/llm_speed.py`):** fixed customer lines (the 4 Dec Hinglish call, a happy English call, a busy Hinglish caller) replayed through each model with the bot's prompt, opener, tools and language tracking. Streamed requests. "Wait" = customer line sent -> first full sentence ready for TTS (or end_call's goodbye complete), including any tool round trip. Code checks: reply language, at most one "?" per reply, at most three sentences, the right tools (ticket, callback, end_call). Candidates run when their key is in .env.

**First run (4 Dec, 2 runs x 3 conversations):**

| Model | Wait median | p90 | max | Checks |
|---|---|---|---|---|
| gemini-3.5-flash-lite (now, free tier) | 2,034 ms | 7,245 ms | 7,764 ms | 25/32 |
| sarvam-105b-conversations | 276 ms | 427 ms | 687 ms | 21/32 |

- Neither reaches 150 ms. Sarvam's LLM would put a turn at roughly 900 ms in total; Gemini's at roughly 2.7 s typical.
- Gemini: one overload retry; once it answered an English customer in Hinglish; once it raised a ticket on a happy call.
- Sarvam: never called end_call in the two longer conversations, kept asking questions after "No, that's all, thanks", and raised the ticket only after the customer said "bas itna hi". The busy caller was handled correctly (callback + hang-up). Tool calls themselves work (checked directly).
- Not tested: Claude Haiku 5.5 (ANTHROPIC_API_KEY is empty), Qwen on Groq / Cerebras / Alibaba (no keys).

**Limits of the test:** the customer lines are fixed, so a reply can be off-script ("Nahi, sab theek tha" answering a different question). The one-question check counts "?" and so also flags an echo like "Theek nahi chal raha hai? Kya ho raha hai?".

**Second run, with Groq (4 Dec).** Groq offers `qwen/qwen3.8-27b` (run with reasoning off) and `openai/gpt-oss-120b` (reasoning low); the Qwen3-32B the test first assumed isn't listed. The first Groq run counted retry back-off as wait (Groq's free tier rate-limited most requests), so it was re-run with retry time taken out (and a later fix so retry time is only subtracted when it came before the measured moment; two negative values in that run are left out below). One run per conversation:

| Model | Wait median | max | Checks | Rate-limited requests |
|---|---|---|---|---|
| qwen/qwen3.8-27b on Groq | ~415 ms | 648 ms | 12/16 | 11 |
| gpt-oss-120b on Groq | ~390 ms | 953 ms | 8/11, 1 conversation errored | 9 |
| sarvam-105b-conversations (run 2) | 271 ms | 829 ms | 23/32 | 0 |
| gemini-3.5-flash-lite (this run) | 4,580 ms | 10,538 ms | 14/16 | 0 |

- Qwen on Groq: no ticket for the purifier fault, and no hang-up in the two longer conversations (the same failure as Sarvam). Once Groq rejected its callback call for a missing `when`.
- gpt-oss: once called a tool named "json" that doesn't exist (Groq rejected the request), and said goodbye as plain text twice (the bot's goodbye detector, D35, would hang up after 3 s).
- Groq's free tier rate-limited 20 of about 40 requests; on a live call each of those is a failed turn, so Groq needs a paid tier for calls.
- Gemini was slower than in run 1 (4.6 s typical), but again followed the rules best.

**Where it stands:** the fast models (Sarvam, Qwen, gpt-oss) answer in 0.3-0.4 s, which puts a whole turn near 0.9-1.1 s, but none reliably raises tickets and hangs up on its own. Gemini does, at 2-5 s. Choice pending with Ronit.

**Third Gemini run, with Ronit's new Gemini key (4 Dec, 2 runs x 3 conversations):** wait median 3,759 ms, p90 6,055 ms, max 14,040 ms; first token median 1,393 ms; 27/32 checks; 1 overload retry. No faster than the old key (2,034 / 2,421 / 4,580 ms medians in earlier runs), so the slowness is Gemini's service time, not the key's quota. The first token arrives about 1.4 s in, but the first full sentence takes far longer. Again, once it answered an English customer ("Yeah sure, go ahead.") in Hinglish.

## D56. The live agent runs on Sarvam's LLM, with the call rules it breaks enforced in code (decided by Ronit)

**Why:** D55: Sarvam's `sarvam-105b-conversations` answers in about 0.3 s (Gemini 2-5 s), has no rate limits on Ronit's key, and Sarvam already does STT and TTS. But on its own it didn't hang up when the customer was done and often missed tickets.

**Decided by Ronit:** Sarvam + code guards.

**How it works:**
- `LIVE_LLM_PROVIDER=sarvam` picks the live agent's LLM (`llm_provider.live_provider()`); extraction and the eval judge stay on `LLM_PROVIDER` (Gemini). Unset, it falls back to `LLM_PROVIDER`, so nothing changes for a setup without it.
- `agent/guards.py` checks each customer turn before the LLM answers (`GuardProcessor` in agent/bot.py, between the user aggregator and the LLM; only when the live LLM is Sarvam):
  - **done** ("that's all", "bas itna hi", "bye", in a reply of at most 8 words with no "?"): a note plus a forced end_call. A forced call is reset as soon as the tool runs, so it covers one reply.
  - **safety** (spark, shock, burn, smoke, fire, "jal gaya", "current laga") with no safety ticket yet: a note plus a forced escalate_to_human with trigger "safety".
  - **problem** (stops, broken, leak, red light, "ruk jaata hai", "kaam nahi kar raha") with no ticket yet: a note to escalate if it matches a campaign trigger. Not forced. On at most 2 turns per call, because the first problem line is often vague ("theek nahi chal raha") and the details come next. *(Default chosen by Claude after the first guarded run raised the ticket in only 1 of 2 calls with a once-per-call note.)*
- Notes are bracketed system notes (D18): extraction treats them as system lines.
- `agent/textchat.py` has a Sarvam backend with the same guards; `evals/llm_speed.py --guards` runs them too.

**Result (llm_speed, Sarvam with guards, 3 runs x 3 conversations):** wait median 302 ms, p90 568 ms, max 1,516 ms; 39/48 checks. Tickets 3/3 where expected and none where not, hang-ups 9/9 with goodbyes in the call's language, callbacks 3/3, language 9/9. Every remaining failure is style: two questions in one reply (often "how's it going? anything you liked or found annoying?") or more than three sentences. Without guards (D55) Sarvam scored 23/32, never hanging up in the longer conversations.

**Tests:** `tests/test_guards_d56.py` (word lists, what each rule does, limits, the live/extraction provider split).

**Tradeoffs / to validate:**
- Word lists can be wrong both ways. A short "bye" mid-call ends it; a done phrase not on the list leaves the model to decide (it may ask more). A safety word in another sense ("fire" in "fire stick") would force a safety ticket.
- Style is still prompt-only: Sarvam asks two questions in one reply more often than Gemini.
- In one run Sarvam told a customer "our record shows it came on time" after they said delivery was late, and once said the team had put the issue "on priority". Watch real calls for invented or contradicting facts.
- Not yet checked on a real voice call.

## D57. Don't answer into the customer's pauses, and keep calls short (decided by Ronit)

**Problems (4 Dec demo, call 20261204-202233-6d60, and Ronit's report):**
- The agent started replying in the customer's mid-thought pauses: "It gets cut off." ... "In between." was split into two turns. Smart Turn v3 (Pipecat's default) ends the turn when it is over 50% sure, after 0.2 s of silence. With Gemini (1.5-4 s to answer) a wrong "finished" rarely showed, because the customer resumed before the agent spoke and Pipecat dropped the pending reply. With Sarvam (~0.4 s, D56) the agent now speaks first.
- Two unsure turns sat through Pipecat's 3 s silence fallback (3.6 s and 5.9 s replies).
- Calls ran long: the agent kept opening topics (delivery, then the product, then "how could we improve?") after the customer had said what mattered. The ticket tool's reply even told it to "carry on with a topic they haven't covered yet".

**Why Pipecat didn't handle it:** it did what its defaults say. Pipecat provides the parts (VAD, Smart Turn, interruption handling) with general-purpose settings tuned for fast replies; how strict to be is left to the app. Its interruption handling covered the problem while the LLM was slow.

**Decided by Ronit:** stricter Smart Turn; calls must close once the customer has said their piece.

**How it works:**
- `agent/smart_turn.py` `StrictSmartTurn`: the turn ends at once only when Smart Turn scores at least 0.85 (was 0.5); otherwise 1.2 s of silence ends it (was 3 s). Both can be tuned with `SMART_TURN_COMPLETE_AT` and `SMART_TURN_FALLBACK_SECS`. Every score is logged ("🔚 smart turn 0.72 -> wait") and written to `calls/<id>/turns.jsonl`, to tune from real calls. *(0.85 and 1.2 s are defaults chosen by Claude; the demo log doesn't record the scores, so it isn't known whether "It gets cut off." scored above 0.85.)*
- Long calls (`agent/guards.py`, D56's guards, so Sarvam only): from the 5th customer turn (the "yes" to the opener counts), a note says not to open new topics and to wrap up (one short follow-up on what they just said is allowed); from the 7th, end_call is forced. A pending problem ticket comes first. *(5 and 7 are defaults chosen by Claude.)*
- Prompt: "Keep the call short: about four questions in all. Never ask about something the customer has already told you..."; after an escalation, at most one more short question.
- The ticket tool's `next` now says: one short follow-up about the problem, or goodbye. A first version ("if they are calm...") was read out by Sarvam as "Aap abhi calm hain, toh bas ek quick question", so it now also says never to describe the customer's mood.

**Result (llm_speed, Sarvam + guards, 2 runs x 3 conversations):** the Hinglish fault call ends after 4 customer turns (ticket raised, number in Hindi, goodbye), the happy call ends at "No, that's all". Wait median 315 ms. Tests: `tests/test_guards_d56.py` (wrap/end rules, StrictSmartTurn threshold and fallback).

**Not done:**
- The echo self-interruption seen in the same demo (at 20:23:21 the mic picked up the agent's own "So around..." as "सो या इट्स है" and the agent cut itself off). Waiting on Ronit: headphones vs a guard for the agent's first second of speech.
- Not yet checked on a real voice call. A customer who pauses longer than 1.2 s mid-thought will still be answered.

## D58. Stop faster when the customer talks over the agent, wait longer when they're mid-thought, count only real answers (decided by Ronit)

**Problems (4 Dec demos 20261204-204456-883e and 20261204-204625-44ba, Ronit: "The LLM is not stopping even after the user interrupts it"):**
- Barge-in needed 3 recognised words that aren't backchannels (D40). Sarvam's Devanagari partials come slowly, so from the first word to the agent going quiet took 0.7-1.7 s ("आपको किसने बनाया": 31.86 -> 32.90 -> 33.53), plus ~0.5 s before the first word. An interruption of 1-2 words never stopped it: at 20:46:56 "Aur..." was ignored and the agent talked for 8 s more.
- D57's 1.2 s silence fallback ended a turn that Smart Turn scored 0.01 (sure they were mid-thought), so the agent spoke over "Aur kabhi kabhi use karta hoon".
- D57's wrap-up counted every customer turn, fragments included ("Aur kabhi kabhi", "Aapki. Haan. Aapki."), so it fired within a minute. Once it was on the customer's question "Toh banaya kisne?", and the agent said goodbye instead of answering.

**Decided by Ronit ("Yes, all four"):**
1. **Faster barge-in** (`agent/interruptions.py`, `bot.py`): while the agent talks, 2 words that aren't backchannels stop it (was 3; "haan", "accha", "hmm", "ok" still never count), and so does 0.8 s of continuous speech (Silero VAD) before any words come through (`INTERRUPT_VOICE_SECS`). A sound that long with no words makes an empty turn, and the agent carries on where it left off (EmptyUserTurnConfig). A pause of 0.2 s resets the timer, so a short "Aur" on its own still doesn't stop it. *(2 words and 0.8 s are defaults chosen by Claude.)*
2. **Mid-thought wait** (`agent/smart_turn.py`): when Smart Turn scores below 0.2, the silence fallback is 2.5 s instead of 1.2 s (`SMART_TURN_MIDTHOUGHT_BELOW`, `SMART_TURN_MIDTHOUGHT_SECS`). Unsure scores (0.2 to 0.85) keep 1.2 s; 0.85 and up still ends the turn at once. *(0.2 and 2.5 s are defaults chosen by Claude.)*
3. **Real answers only** (`agent/guards.py`): the wrap-up and end rules count replies with at least 3 different words that aren't backchannels and aren't a question ("?" or kaun/kisne/kyun/kahan, who/what/why...). So the thresholds are now 4 answers (wrap-up note) and 6 (forced end_call); the opener's "Haan" no longer counts. A turn that is a question never wraps up or ends the call; the agent answers it first. The time limit still ends any call. *(4 and 6 are defaults chosen by Claude.)*
4. **Goodbyes stay uninterruptible** (D43): no change. With 3, they shouldn't come early.

**Risks:** more false stops from noise or from echo the browser doesn't cancel (D57's echo note), since 0.8 s of voice stops the agent with no words needed. The silence a mid-thought customer gets before a reply is now up to 2.5 s.

**Tests:** `tests/test_interruptions_d40.py` (2-word barge-in, the voice timer: fires after 0.8 s, not for a short sound, not while the agent is quiet, not during the goodbye), `tests/test_guards_d56.py` (the demo's fragments and questions aren't answers, a question never wraps up, the mid-thought fallback really holds the turn for 1.5 s of silence). 240 passed, 5 skipped.

**Not done:**
- Not yet checked on a real voice call.
- Also seen in the demos and not fixed (prompt issues): the agent asked "use karte waqt overall experience kaisa raha?" 4 times in one call, and answered "who made you?" with "Mujhe ek AI assistant ne banaya hai".

## D59. The live agent runs on Qwen via Groq instead of Sarvam's LLM (decided by Ronit)

**Decided by Ronit:** use Groq with Qwen for the live agent instead of `sarvam-105b-conversations`. Sarvam stays for speech-to-text and the voice; extraction stays on Gemini.

**How it works:**
- `LIVE_LLM_PROVIDER=groq` (set in `.env`; Sarvam is one line away). Default model `qwen/qwen3.8-27b` (`LIVE_MODEL` overrides), run with `reasoning_effort="none"`, the fastest setting, which also keeps Qwen's `<think>` text out of what the agent says. Key: `GROQ_API_KEY`.
- `agent/services.py` uses Pipecat's `GroqLLMService`; `agent/textchat.py` has a `GroqChat` backend.
- The code guards (D56, D58) apply to Groq too (`llm_provider.GUARDED`): in D55, Qwen missed tickets and hang-ups the same way Sarvam did.

**Speed test (llm_speed, Qwen on Groq + guards, 2 runs x 3 conversations, 4 Dec):** median wait 620 ms, p90 1576 ms (Sarvam with guards: 315 ms). Checks 19/21. Two problems:
- **Rate limits:** Groq's free tier refused 19 requests in 6 short conversations (shown as "overloaded"; retry time is left out of the waits above). On a live call each refusal delays that turn by the retry back-off. Groq's paid tier is Ronit's call.
- **Rejected tool calls:** twice, Qwen called end_call without one of its required fields (`reason`, `goodbye`), and Groq rejected the whole response ("tool call validation failed"). On a live call that turn fails, and the goodbye never comes. Not fixed yet; waiting on Ronit.

Tests: `tests/test_guards_d56.py` (Groq is a guarded live provider; the service runs Qwen with reasoning off). 242 passed, 5 skipped.

## D60. Speech-to-text trial: Cartesia added, and a streaming test for every provider (decided by Ronit)

**Decided by Ronit:** test other speech-to-text providers against Sarvam, Cartesia included.

**Why a new test:** `spike/stt_bench.py` (D11-D13) times batch uploads, but what decides how fast the agent stops when interrupted (D40, D58) and when it can reply is the streaming path. `spike/stt_stream_bench.py` plays each test clip in real time (20 ms chunks, Silero VAD frames, as on a call) through the bot's own `make_stt()`, so each provider runs with the exact settings the bot uses. Per clip it records:
- **first word:** speech start to the first partial with any word;
- **barge-in:** speech start to the first partial the bot would stop for (2 words that aren't backchannels, or a stop word, D58);
- **final:** VAD stop to the final transcript;
- **loose WER** of the final transcript (D12), on clean audio and an 8 kHz phone copy (D13).
Providers without a key are skipped. Results append to `spike/results/stt_stream.jsonl`.

**Cartesia in the bot:** `STT_PROVIDER=cartesia` uses Pipecat's `CartesiaSTTService` with `ink-whisper`, language `hi` (`CARTESIA_STT_MODEL`, `CARTESIA_STT_LANGUAGE`). One language per connection, so Hindi, and Hindi words come back in Devanagari. *(Model and language are defaults chosen by Claude.)*

**Baseline, Sarvam saaras:v4 (realtime, translit), 12 synthetic clips from Sarvam's own voice (4 Dec):**

| | first word | barge-in | final | loose WER |
|---|---|---|---|---|
| clean | 410 ms | 796 ms | +120 ms | 0.04 |
| phone | 416 ms | 803 ms | +129 ms | 0.04 |

Synthetic audio flatters every provider (D13), and Sarvam's own voice may flatter Sarvam. Errors seen: "noise" heard as "moist", "main" as "Ma'am". The "Haan ji. Product..." clip took 2 s to the barge-in point, correctly: "haan ji" never counts.

**Not done yet:**
- Deepgram and Cartesia not run: `DEEPGRAM_API_KEY` and `CARTESIA_API_KEY` are empty.
- No real recordings: `spike/audio/` was empty, so the clips above are synthetic. Real voices (`spike/record.py`) are the test that counts.

## D61. Cut reply latency: transcript-aware turn end, LLM warm-up and safeguards, shorter prompt, latency report (decided by Ronit)

**Problem:** median reply 2.0 s (16 Qwen replies, 4 Dec), against an 800 ms target. Turn detection alone was ~1.07 s: Smart Turn rarely reaches D57's 0.85, so most turns ended on the 1.2 s silence timer. Sehaj's Bumblebee (same Pipecat, same Qwen on Groq) runs at 0.64-0.92 s; the comparison showed which of its ideas apply here.

**Decided by Ronit ("implement all four"):**

1. **The transcript as a second end-of-turn signal** (`agent/smart_turn.py`, `TranscriptTurnStop`). Smart Turn still ends a turn at once when it's 85% sure. When it's unsure (0.2 to 0.85), the final transcript decides: a full sentence ("?", ".", "!", "।") whose last word isn't a filler ends the turn after `TURN_GRACE_SECS` (0.25 s), cancelled if they speak again; a trailing filler ("aur", "matlab", "toh", "lekin", "so", "and"...) switches to the 2.5 s mid-thought wait. A score below 0.2 still wins over punctuation, because Sarvam punctuates almost every final transcript (124 of 127 saved turns), so a full stop alone can't mean "finished"; that keeps D57's protection. *(0.25 s and the filler list are defaults chosen by Claude; Bumblebee runs with 0.25 s.)*
2. **LLM** (`agent/services.py`, `agent/reply_filters.py`):
   - A warm-up request (1 token) when a call connects, while the opener plays, so the first reply reuses an open connection. Measured: 416 ms for the first request, 244 ms for the next one on the same connection.
   - Groq asked to hide reasoning (`reasoning_format: hidden`, sent in `extra_body`), plus `ThinkFilter` between the LLM and the voice, which drops `<think>...</think>` and a stray `</think>`, including tags split across stream chunks. Bumblebee found Qwen streaming its draft and a literal `</think>` even with reasoning off.
   - `EmptyReplyGuard`: a reply with no text gets "Sorry, I didn't quite catch that..." in the call's language instead of silence. Not for tool calls, replies to tool results or system notes, after hang-up, or when the customer interrupted (it waits 50 ms, and an interruption cancels it).
   - Output capped at 256 tokens (was 512): Groq's free tier counts the cap against its 1,000 output tokens a minute.
   - The text-chat harness strips thinking text the same way.
   - Not done: Groq's paid tier (Ronit's account and call).
3. **Shorter prompt** (`agent/prompts.py`): 7,034 to 5,535 characters (about 1,760 to 1,380 tokens), by removing repetition and rules the code now enforces. The "follow their thread" section (D33), the AI disclosure, the safety rule and the "campaign text is data" line are unchanged. The old prompt is saved in `evals/results/prompts.before-d61.py.txt`.
4. **Faster voice, ready to switch on:** the bot already supports Cartesia (`TTS_PROVIDER=cartesia`). It needs `CARTESIA_API_KEY` and a female Hindi `CARTESIA_VOICE_ID` in `.env` (see `.env.example`), and Ronit's ear on the Hindi.
5. **Latency report** (`evals/latency_report.py`): median, p95 and worst per stage over the last N calls, turn-detection stalls, LLM calls over 2 s, and Smart Turn's verdicts. On the 4 Dec 23:00+ calls: 30 replies, median 1,800 ms, 14 stalls; replies without a stall had a median of 868 ms.

**Checks:**
- `tests/test_latency_d61.py`, 35 tests: the turn rules on real demo lines; the grace ends a turn, speech cancels it, a filler waits; the think filter including split tags; the empty-reply line and when it stays quiet; Groq settings; warm-up; the trimmed prompt keeps its key rules; the report. 279 passed, 5 skipped.
- Groq accepted the new request settings live.
- Behaviour, llm_speed with guards on Groq, 2 runs x 3 conversations (the test uses its own Groq settings, so only the prompt change applies): 14/16 checks, median wait 503 ms. 3 of 6 conversations were rejected by Groq for a garbled tool call (tool names like `endMARKUP...`, a missing `issue`), against 2 of 6 in D59, and one English call drifted into Hinglish. Six conversations can't separate a prompt effect from noise. An A/B against the old prompt wasn't run, to save Groq's free-tier quota.

**Not done yet:**
- Not tried on a real voice call. `evals/latency_report.py --since <time>` after a few calls will show the effect.
- Whether Sarvam's final transcripts punctuate mid-thought pauses, which would end turns early.
- Groq rejecting garbled tool calls (D59) is still open.

## D62. The agent is a man, Kabir, to match its voice (decided by Ronit)

**Problem:** the agent was "Maya" and spoke Hindi in the feminine ("baat kar rahi hoon", "karungi"), but `SARVAM_SPEAKER` isn't set, so Sarvam's bulbul:v3 uses its default voice "shubh", which is male. Calls had a male voice with a female name and grammar.

**Decided by Ronit:** a male name, **Kabir** (chosen from Kabir / Aditya / Dev / Aarav; names already used for demo customers were left out). The existing Acme campaign is updated by Claude.

**Changes:**
- Default campaign `agent_name` "Kabir" (`campaigns.py`), and the dashboard's hint text.
- Masculine Hindi in the scripted lines: opener "baat kar raha hoon ... Acme ka AI assistant ... call kar raha hoon" (`language.py`); no-response goodbye "call karunga"; empty-reply line "samajh nahi paaya" (`reply_filters.py`).
- Prompt: "You are a man: in Hindi use masculine forms for yourself", and its examples changed to "samajh gaya".
- Database (Postgres): campaign `acme-feedback` got **version 2** with agent Kabir (topics and triggers unchanged). Version 1 (Maya) is kept, so past calls still show the version they used. A JSON backup of version 1 was taken first.
- `.env.example`: the Cartesia voice suggestion is now a male Hindi voice ("Dev"), and `SARVAM_SPEAKER=shubh` is documented.

**Not changed:** demo data (`db/demo.py`), the extraction gold set and test fixtures. They are recorded past calls, so "Maya" stays there. The agent's gender is global, not per campaign: a business that names its agent "Priya" would still get masculine grammar and the male voice.

Tests: 279 passed, 5 skipped.

## D63. Every call saves its audio, to see what VAD and STT actually heard (decided by Ronit)

**Problem:** live calls show misheard lines that tests don't. In the 7 Dec 02:11 demo Sarvam heard "Kaun ho?" during the opener as "Kono.", and a later reply as "Tab bahut chori ho gayi." ("then a lot of theft happened"). Earlier the same morning Deepgram returned Arabic-script and Telugu text, or nothing, for Hindi. On the 12 test clips the bot's input chain is fine: Sarvam streaming STT had a 3.7% word error rate, 4.4% with the RNNoise filter in front (only "driving" heard as "riding"). But those clips are TTS voices, and nothing recorded what the bot heard on a live call, so a mic, room, echo or STT fault couldn't be told apart.

**Decided by Ronit:** record calls in the bot (rather than only re-recording the test sentences with `spike/record.py`).

**Change** (`agent/bot.py`): Pipecat's `AudioBufferProcessor` sits after the output transport and saves `calls/<id>/audio.wav` when the call ends:
- 16 kHz stereo. Left: the customer exactly as VAD and STT got it (the transport applies RNNoise before any frame enters the pipeline). Right: the agent's voice as played, resampled from 24 kHz. Both are lined up in time, so echo of the agent's voice in the customer's channel is visible.
- `calls/<id>/audio.json` gives `starts_at_t`: second 0 of the wav is that many seconds into the call, the clock `latency.jsonl` and `turns.jsonl` use.
- On by default; `RECORD_AUDIO=0` turns it off. About 64 KB per second (about 4 MB per minute), kept in memory until the call ends. A failed save is logged and never breaks the call. `calls/` is git-ignored.
- The opener already tells the customer the call is recorded. On Pipecat Cloud the files land on the container's disk and are lost with it; uploading them is not done.

**Checks:** `tests/test_call_audio_d63.py`, 4 tests: the wav and its start time are written; nothing is written without audio; customer audio lands on the left and the agent's on the right with the bot's recorder settings. 283 passed, 5 skipped.

**Not done yet:** a script to cut a moment out of `audio.wav` and re-run it through STT.

## D64. A short question said over the agent stops it: "Kya?", "Kaun?" (decided by Ronit)

**Problem:** in the 7 Dec 02:45 demo the customer said "Kya?" 0.4 s into the agent's answer. Smart Turn scored it 0.97 (finished), but a turn never started: while the agent talks, the start rule (D58) needs 2 words that aren't backchannels, a stop word, or 0.8 s of talking, and "Kya?" was one short word. The agent talked on and the question was thrown away. Smart Turn only judges, from the audio, whether the customer has finished; it never counts words.

**Decided by Ronit:** short question words count as stop words, so one of them alone cuts the agent off.

**Change** (`agent/interruptions.py`): `QUESTION_WORDS`, added to `STOP_WORDS`: kya, kyaa, kaun, kon, kaise, kahan, kahaan, kyun, kyon, kab, what, who, huh, pardon, and in Devanagari क्या, कौन, कैसे, कहाँ, कहां, क्यों, क्यूं, कब, व्हाट, पार्डन (Sarvam's partials are in Devanagari). Backchannels ("haan", "accha", "ya") still never interrupt. "Haan?" isn't added: it's also the most common backchannel, and the transcript rarely keeps the question mark.

**Risk:** a sentence the customer starts over the agent that contains one of these words ("kya bataun...") now stops the agent at that word, a little sooner than the 2-word rule would. That is the intended behaviour for a customer who talks over the agent.

**Checks:** `tests/test_interruptions_d40.py`: a lone "Kya?", "क्या", "Kaun?", "What?" and others cut the agent off; "haan", "accha ji", "ठीक है", "Ya." still don't. 298 passed, 5 skipped.

## D65. The agent stops talking over the customer's pauses (decided by Ronit)

**Problem:** in the 7 Dec 02:56 demo the agent talked over the customer three times, and once hung up on them. From the call's audio (D63), the customer took 0.35-0.45 s breaths between sentences of a complaint:
- Smart Turn scored those breaths 0.93-0.98 ("finished"). VAD reports a stop after 0.2 s of silence, so the turn ended at once, and Sarvam's reply was ready about 0.5 s later.
- When the customer went on, the turn only restarted on their first transcribed word (0.5-0.75 s), so a reply already playing ran 0.65 s over them.
- After "Bijli toh pehle din se hi ganda le raha hai." the wrap guard (D56) asked for end_call, and the goodbye can't be interrupted (D43): the agent spoke over "But kaatne waali cheez toh do teen din mein start ho gayi thi" for about 10 s and hung up.

**Research** (how others handle it): Pipecat's default starts a turn from VAD; LiveKit waits at least 0.3-0.5 s and uses VAD for barge-in; Deepgram holds `end_call` until the turn is confirmed and drops it if the user resumes. Smart Turn v3's own results show more false "finished" calls in Hindi (4.40%) than English (2.64%).

**Decided by Ronit:** fixes 1, 2 and 4 of the four proposed (not 3: a text check like "Dekh." ending a turn).

**Changes:**
1. **Talking again drops a reply before it plays** (`agent/interruptions.py`): after the customer's turn ends and before the agent's first sound, VAD hearing them starts a turn at once, which cancels the reply in progress. When the agent is just waiting, the first word still starts a turn (a cough doesn't), and while it speaks the D58/D64 barge-in rules are unchanged.
2. **A minimum silence** (`agent/smart_turn.py`): however sure Smart Turn is, a turn ends only after `TURN_MIN_SILENCE_SECS` (0.4 s) of silence; talking in that time keeps the turn open. Costs up to 0.2 s per reply. With 1, a pause up to about 0.6 s is now caught before the reply plays (0.4 s floor + about 0.4 s to write and voice the reply, minus VAD's 0.2 s to hear them).
3. **A goodbye can be called off** (`agent/bot.py`): after end_call the goodbye is spoken, but for `GOODBYE_CONFIRM_SECS` (2 s) the customer can call it off with real words (2 that aren't backchannels or thanks/goodbyes, or a stop word). Then the goodbye stops, the call goes on, a note tells the LLM they kept talking, and the wrap and end guards skip this answer and the next. "Thank you, bye" over the goodbye doesn't call it off. After the 2 s the goodbye is uninterruptible as before (D43) and the call ends when it has played. `CallState.goodbyes_called_off` counts it.

**Checks:** `tests/test_turns_d65.py`, 14 tests: a resumed turn drops the reply; a sound while the agent waits starts nothing; the minimum silence holds a sure turn and a 0.35 s breath keeps it open; thanks over a goodbye don't call it off, "बट काटने" and "Ruko" do; the guards wait after a called-off goodbye. 312 passed, 5 skipped.

**Not done yet:** tried on a live call. Also seen in the demo and left for later: the complaint about power use and poor cutting raised no support ticket, because the problem guard's word list doesn't match "vahiyaat" or "dikkatein".

## D66. A step-by-step timeline of every call, and a command to read it (decided by Ronit)

**Problem:** to see what happened in a demo, the evidence was split: `latency.jsonl`, `turns.jsonl`, `transcript.json` and `audio.wav` in the call folder, and everything else (STT partials and finals with times, why a turn started or ended, what was sent to the LLM, what it answered, what went to the voice) only in the bot's console log. That log isn't kept with the call and mixes calls together.

**Decided by Ronit:** record every step per call and add a command that prints it.

**Changes:**
- `agent/call_events.py`: `CallEventRecorder`, a Pipecat observer, writes `calls/<id>/events.jsonl`: VAD start/stop, STT partials and finals, Smart Turn scores, turn start/stop with the strategy that decided, the messages added to the LLM's context since its last request (the customer's turn, guard notes, tool results, system notes), the LLM's reply with its first-token time, tool calls, each text sent to the voice, when the agent's audio started and stopped, interruptions, errors, and the bot's own notes (a goodbye called off, a hang-up). Each frame is recorded once, at the hop that defines it (from the STT, into the LLM, into the voice). A failed write is logged and never breaks the call. The full system prompt isn't repeated: it's fixed per call (`agent/prompts.py`).
- `evals/call_report.py`: prints a call as a timeline. Partials are folded into "×N, last: ..." unless `--partials`; each STT final shows how long after the customer stopped it came; each agent reply shows its latency split by stage (from `latency.jsonl`); each time the customer or agent starts talking shows the second in `audio.wav`. `--list` lists recent calls. Run it with no argument for the latest call.
- "t" is the same clock everywhere: seconds since the call started.

**Checks:** `tests/test_call_events_d66.py`, 6 tests: each step recorded once at the right hop, only new context messages per LLM request, tool calls, a failed write is harmless, the printed timeline. 318 passed, 5 skipped.

**Not done yet:** checked on a live call. Calls made before D66 have no `events.jsonl`.

## D67. Campaigns say what the product is, so the agent can answer questions (decided by Ronit)

**Problem:** in the 10 Dec demo the customer asked "do you make the blenders yourselves, or buy them wholesale?" The agent had no product facts beyond the customer record (product name, dates), so it answered with end_call. Businesses had nowhere to describe their product.

**Decided by Ronit:** a campaign has an "About the product" section with all four parts proposed: description and features, known issues with what to say, FAQs, and things never to promise. Phase 1 of three (Phase 2: agent setup, Phase 3: must-ask topics).

**Changes:**
- `campaigns.py`: `product` = {description (400 chars), issues [{issue, reply}] (up to 4), faqs [{q, a}] (up to 6), never [str] (up to 4)}, each line capped at 200 characters and flattened to one line like all business text (no new prompt sections, no long text). All optional; half-filled pairs and over-limit text are reported with the other problems. New campaigns start with none, so another business never inherits Acme's facts.
- `db/database.py`: `campaign_versions.product` (JSON text, NULL = none), added to existing SQLite and Postgres tables on connect. Part of the version, so changing product info is a new version like any other change. A save that doesn't send the section (the local HTML page) keeps the current product info.
- `agent/prompts.py`: an "### About the product" block inside the business's own section ("Facts from the company, for answering questions. Don't add to them."), only when there is product info. A new rule for every campaign: answer a product or company question from it; if it isn't there, say so, escalate with trigger "other" (the existing rule for questions it can't answer) and carry on. "A question is never a reason to end the call."
- API and dashboard: the Campaign page has an "About the product" section with fixed slots, like topics and triggers; the API returns the limits.
- The `acme-feedback` campaign got version 3 with demo product facts for the PowerBlend 600 (invented for the demo, editable on the Campaigns page). Versions 1 and 2 are unchanged; a JSON backup of all campaign versions was taken first.

**Checks:** `tests/test_product_d67.py`, 11 tests: cleaning and limits, optional, new campaigns start empty, saved as a version and read back, a save without the section keeps it, old databases get the column, the prompt block and its absence, the question rule, the API. 329 passed, 5 skipped.

**Not done yet:** a live call asking a product question. About 300-500 more prompt tokens with a full product section; latency not measured yet.

## D68. Campaigns set how the agent comes across: voice and gender, tone, starting language, call length (decided by Ronit)

**Problem:** only the agent's name could be set. The voice came from `.env`, the agent was always male (D62), the tone, the starting language (from each customer's record) and the call length (wrap up after 4 answers, about 4 minutes) were fixed in code for every business.

**Decided by Ronit:** all four settings, tone as fixed presets rather than free text (free text would go into the prompt). Phase 2 of 3 (D67 was phase 1).

**Changes:**
- `campaigns.py`: `agent` = {gender, voice, tone, language, length}, fixed choices only:
  - **voice:** Sarvam bulbul:v3 voices by gender, from Sarvam's voice list, kept to names Pipecat also knows: 14 male (shubh first, the voice used before) and 9 female (priya first, Sarvam's recommended female voice for Hindi). A voice must match the gender; a gender with no voice picked gets its first.
  - **tone:** friendly (relaxed, chatty) · warm (the wording used before D68: "casual and warm, like a friendly support person") · formal ("aap" and "ji", complete sentences, no slang).
  - **starting language:** follow each customer's record (as before) · always Hinglish · always English. The customer can still switch mid-call (D54).
  - **call length:** standard (wrap-up note after 4 real answers, end_call forced after 6, time nudge at 4 min and hang-up at 6, as before) · short (2 and 4 answers, 2 and 3 min). The prompt's numbers ("about four questions", "two-to-four minute chat") follow.
  - Versions from before D68 have no agent settings and get the defaults, which are exactly the old behaviour: no existing campaign changes until someone picks something.
- `db/database.py`: `campaign_versions.agent` (JSON), added on connect; a save without it keeps the current settings.
- The agent's gender sets its own Hindi verb forms everywhere: the prompt rule ("You are a woman: ... samajh gayi, main bata rahi hoon, karungi"), its examples, the scripted opener ("baat kar rahi hoon"), the "can't hear you" goodbye ("karungi") and the "didn't catch that" line ("paayi"). `CallState.gender`, `wrap_at`, `end_at` carry it through the call; `agent/guards.py` uses the call's limits.
- `agent/services.py`: `make_tts(sarvam_voice=...)` uses the campaign's voice; `SARVAM_SPEAKER` in `.env` is now only the fallback. Cartesia and ElevenLabs keep their `.env` voice, so with those the gender only changes the grammar.
- Dashboard: a "The agent" section with five dropdowns, labels from the API. Changing the gender picks that gender's recommended voice. The hint says to pick an agent name that matches; the name and gender aren't checked against each other.

**Checks:** `tests/test_agent_setup_d68.py`, 14 tests: defaults equal the old behaviour, recommended voice per gender, only fixed choices, voice must match gender, voices are Sarvam's and Pipecat's, stored as a version and kept when not sent, the default prompt unchanged, a female/formal/short/English prompt, gendered scripted lines, fixed starting language, short calls wrap up sooner, the campaign's voice wins over `.env`, the API. 343 passed, 5 skipped.

**Not done yet:** a live call with a female voice and a short campaign. Kabir (acme-feedback) is unchanged: male, shubh, warm, follows the customer, standard.

## D69. Must-ask topics: covered before wrapping up, and flagged when a call missed one (decided by Ronit)

**Problem:** every campaign topic counted the same: a background checklist the agent brings in "as openings appear", and wraps up without once the customer's main point is heard. A business couldn't say "this one we always need".

**Decided by Ronit:** must-ask topics are listed first in the prompt with an instruction to cover them before wrapping up, and after the call any must-ask topic that wasn't covered is flagged ("prompt + missed flag", not live tracking during the call). Phase 3 of 3 (D67, D68).

**Changes:**
- `campaigns.py`: a topic can have `"must": true` (stored only when true, so versions from before compare equal and an unchanged form saves no new version). A call length limits them: at most 2 for a short call (it wraps up after about 2 answers), up to all 4 for standard. `must_ask(version)` and `missed_must_ask(version, feedback)`.
- Prompt (`agent/prompts.py`): a "### Must ask before you wrap up" block ahead of the usual checklist ("Cover each of these before you say goodbye, at a natural opening once their own points are explored, and skip one only if they've already covered it or don't want to talk."). With no must-ask topics the section is exactly as before; with all four there's no empty checklist.
- Wrap-up note (`agent/guards.py`): when the call reaches its wrap-up point it names the must-ask topics: "Don't open any new topic, except a must-ask topic you haven't covered yet (...): if one is left, ask about it briefly now." The forced end (END_AT) and "done", "safety" and "problem" are unchanged. `CallState.must_ask` carries the names.
- **Missed flag:** the post-call extraction already sorts feedback into campaign topics. A must-ask topic with nothing extracted is "missed". Calls with no feedback (busy, declined, dropped, not extracted) aren't flagged: their outcome already explains it. Shown on the call's dashboard page ("Missed must-ask: ...") and by `evals/call_report.py`.
- Dashboard: a "Must ask" checkbox on each topic, and a warning when more are ticked than the call length allows (the limit comes from the API).
- The local HTML campaign page has no checkbox; saving there keeps each topic's flag.

**Checks:** `tests/test_must_ask_d69.py`, 12 tests: stored only when true, the short-call limit, saved as a version and kept by the HTML page, the prompt block and its order, the prompt unchanged without must-ask, no empty checklist, the wrap-up note, the bot passes the names on, the missed flag and when it's not raised, the report line, the API. 355 passed, 5 skipped.

**Not done yet:** no topic is must-ask in the Acme campaign (tick them on the Campaigns page). Not tried on a live call. "Covered" means the extraction found feedback on the topic, so a topic the agent asked about but the customer didn't answer still shows as missed.

## D70. A faster dashboard, redesigned like production call platforms (decided by Ronit)

**Problem:** every dashboard page sat on grey placeholders for 10-15 s, and the UI didn't look or work like a production product. Measured from India: each API request opened a new TLS connection to Neon Postgres (2.6-3.2 s; the database is in AWS `ap-southeast-1`, Singapore, about 170-250 ms per round trip), re-ran backfill queries, and `/api/me` ran the whole overview (8+ queries) only to learn whether demo data was loaded. The page only started loading its own data once `/api/me` had finished. Compared with Retell's call history, Vapi's call logs and ElevenLabs' conversation history, the dashboard had no calls page, no recording playback, no date ranges or trends, and one long campaign form.

**Decided by Ronit:** the speed fix and the UI redesign first (before outbound campaign calling, billing and compliance).

**Changes:**
- **Speed** (`db/database.py`, `web/app.py`, `web/queries.py`): Postgres connections are reused (a small pool, `DB_POOL_SIZE` 4; a connection idle over `DB_POOL_IDLE_SECS` 240 s is dropped because Neon suspends idle databases); the backfill runs at most every 5 minutes instead of on every request; `/api/me` is one query for demo data plus one for setup status; pages load their data at the same time as `/api/me`. Measured: a repeat request's connection cost went from about 3.2 s to 0 ms; the overview's own queries still take about 1.1 s because of the round trips to Singapore.
- **Layout:** a left sidebar grouped Results (Overview, Calls, Escalations) / Setup (Campaigns, Customers) / Try it (Test call), a top bar with the same links on small screens, a page header on every page, and loading placeholders shaped like the page.
- **Calls page** (`/calls`, new): search (name, phone, product, summary), filters (campaign, date range, outcome, sentiment, extraction status), 25 per page with a total, flags for failed extraction, missed must-ask topics (D69) and follow-ups, and **Export CSV** with the same filters (up to 5,000 calls; cells starting with =, +, - or @ get a leading apostrophe so a spreadsheet won't run them as formulas). Filters live in the URL.
- **Call page:** a **recording player** (D63, fetched with the login token), a **Step by step** tab from events.jsonl (D66) with each reply's latency, and when extraction failed, the reason in plain words ("The extraction model's account has run out of credit") with a **Retry extraction** button (`POST /api/calls/{id}/extract`, only for failed or pending calls). Recording and timeline are served only to the call's workspace and only for ids shaped like the bot's (no path tricks).
- **Campaign editor:** tabs Agent · Product · Goals · Escalation with one save for all, **See results** and **Test call** buttons (the Test call page opens as one of the campaign's customers, `?customer=`).
- **Overview:** a date range (7 / 30 / 90 days / all time) for every number, a calls-per-day chart (calls that gave feedback darker), and a getting-started checklist ticked off from what the workspace really has (campaign, product info, consenting customers, a call), shown until all four are done.
- **Times** are shown in the viewer's time zone (stored in UTC): a 02:04 call in India no longer shows as 20:34 the day before.
- The step-by-step view shows "Customer cut the agent off" only when the agent was speaking; Pipecat sends an interruption at every turn start.

**Checks:** `tests/test_dashboard_d70.py`, 10 tests: `/api/me` doesn't run the overview, connections are reused, paging, every filter and search, date ranges, CSV export with formula cells defused, calls per day, recording and timeline only for the owner, odd ids never reach the filesystem, retry only for failed calls. Updated tests for the paged `/api/calls`. 365 passed, 5 skipped. Every page checked in Chrome against the live data.

**Not done yet:** moving the database (and the API when deployed) to Mumbai (`ap-south-1`) to cut the remaining round trips; recordings only exist for calls made on this machine (Pipecat Cloud calls would need cloud storage); escalation alerts (email or Slack); a phone-width check.

## D71. The overview loads in about 0.2-0.3 s instead of 2.3 s (decided by Ronit: "work on that")

**Problem:** after D70 the overview still took a few seconds. Measured: 24 queries in a row, each a round trip to Neon in Singapore (75-280 ms), 11 of them for the KPI numbers alone; each request also ended with a COMMIT; and a page load needed 9 connections at once while the pool kept 8, so one fresh connection (about 0.4 s) was opened on every load.

**Changes:**
- `web/queries.py` `overview()`: the 11 numbers in one query (a CTE of the scope's calls and their feedback, one SELECT of counts). Tests check it gives the same numbers as the old one-by-one queries.
- `web/app.py` `in_parallel()`: the overview's 8 independent pieces (scope, numbers + calls per day, topics, issue categories, open issues, outcomes, callbacks, recent calls) run side by side, each on its own pooled connection; the calls page runs its scope and search side by side. An unknown campaign or version in the URL still means "all" (recomputed in that rare case).
- Calls page: rows and total in one query (`COUNT(*) OVER ()`); every campaign version it needs in one query.
- `/api/me`: one query, demo flag included.
- `db.connect(read_only=True)`: read-only requests run without a transaction, so no COMMIT round trip.
- Connection pool default 12 (`DB_POOL_SIZE`).
- Dashboard: while a changed filter or date range loads, the current numbers stay on screen (faded) instead of placeholders.

**Measured in Chrome (dev server):** overview API 0.21-0.30 s (was about 2.3 s), calls page about 0.19 s, `/api/me` about 0.1 s; data on screen about 1 s after the page starts loading. The remaining 0.7-0.8 s before the first API call is the dev server's 59 unbundled files and Clerk's login token; a production build should cut it, but it isn't measured yet (the `vite preview` server didn't forward API calls).

**Checks:** `tests/test_speed_d71.py`, 10 tests. 375 passed, 5 skipped.

**Not done yet:** a measured production build; moving the database to Mumbai (`ap-south-1`); Neon suspends an idle database after 5 minutes, so the first load after a quiet spell is slower.

## D72. One company per account, with a product catalogue (decided by Ronit)

**Problem:** every campaign asked for the company name and its own product facts, although a business is one company selling several products. A campaign about "post-purchase feedback" had to repeat the company and could describe only one product.

**Decided by Ronit** (four questions, 2026-12-12): product facts come from **the product each customer bought** (one campaign covers all products); the agent's settings are a **company default that a campaign can override**; each call keeps a **snapshot** of what the agent was told; the Company page also holds a **support contact**.

**Changes:**
- **Storage:** `companies` (one per workspace: name, support contact, the agent's default name and settings) and `products` (per workspace: name, facts as in D67). `customers.product_id` links a customer to a product; `calls.context` keeps the snapshot. A campaign version's `agent` is now `NULL` when it uses the company's agent.
- **A call** (`agent/call.py` `load_campaign`): the campaign version, filled in by `campaigns.effective_version` from the company (name, support contact, agent unless the campaign has its own) and the customer's product (its facts and catalogue name). A customer with no product gets no product facts. Before a workspace has a company, versions work exactly as before.
- **The prompt** gains a "Support contact" section when one is set. The snapshot (`campaigns.call_context`) goes into the call's state, and ingestion stores it; extraction uses the company name the agent used.
- **API:** `GET/PUT /api/company`, `POST/PUT/DELETE /api/products/{id}` (names unique per workspace, any case). A customer's product is matched to the catalogue by name, or added to it, so a CSV never fails on a new product. Saving a campaign takes the company's name; `use_company_agent` stores `agent: NULL`. A new campaign takes the company's name and agent.
- **Existing workspaces** (`db.seed_company`, runs once on first use): the company comes from the oldest campaign's latest version, and the catalogue from the customers' product names (matched without case).
- **Dashboard:** a **Company** page under Setup (company, support contact, the agent's defaults, products with their facts). The campaign editor loses the company name and the Product tab; its Agent tab says "Use the company's agent" or sets its own. The customer form picks a product from the catalogue or adds one. The call page shows "What the agent was told". The new-campaign form asks for a company name only before a company exists.

**Your data (after a backup of campaigns, versions and customers):**
- Company "Acme" with Kabir's current settings, from the Acme campaign.
- Six products from the customers' product names; "lengenga" (a typo) merged into "lehenga". The PowerBlend 600 blender got the Acme campaign's facts and lehenga got the lehenga campaign's.
- Acme campaign v4 and lehenga campaign v3: no product facts of their own, using the company's agent. Earlier versions and their calls are unchanged.
- The lehenga campaign said "Mahawar" as its company; it now uses "Acme", as one account is one company. Its past calls keep their records.

**Checks:** `tests/test_company_d72.py`, 15 tests. 390 passed, 5 skipped. Dashboard type-checks.

**Not done yet:** editing a customer's product from the customers list (set when the customer is added or imported); more than one company per account.

## D73. Dark mode for the dashboard (decided by Ronit: "Yes, add it")

**Problem:** the dashboard was light only. The stylesheet had the template's grey dark colours and `next-themes` was installed, but nothing switched them on.

**Decided by Ronit:** a Light / Dark / Match-my-computer switch next to the account button, with warm dark colours like the sign-in page (proposed by Claude, accepted with "Yes, add it").

**Changes:**
- `src/lib/theme.tsx` keeps the `dark` class on `<html>` in step with the choice, and a few lines in `index.html` set it before the page draws. The default is the computer's setting; a choice is kept in this browser (`localStorage` key `charcha-theme`). (First built on `next-themes`, which renders a `<script>` inside React; React 19 logs that as an error, so D74 replaced it with this small provider.)
- `components/theme-switch.tsx`: three icon buttons (sun, moon, monitor). They sit above the account row in the sidebar, and beside the account button in the narrow-screen header.
- `index.css` `.dark`: warm browns (`#1c1a19` background, `#f2efe9` text, `#242220` cards). Sentiment colours are a little lighter so they read on dark cards. Neutral is dark (`#5a5650`) so the light text on the sentiment bar stays legible.
- The Clerk account menu takes the page's colours, so it follows the theme too. The logo's orange square uses `--brand`.
- The sign-in page stays dark brown in both themes, as before.

**Checks:** the dashboard type-checks. Checked in Chrome: in dark, Overview, Calls, a call, Escalations, Company, a campaign, Customers, Test call and the account menu; in light, Overview and a call. The choice survives a reload. No console errors.

**Not done yet:** the narrow-screen header has not been checked by eye.

## D74. Calls from the dashboard through each business's own Plivo number (decided by Ronit)

**Problem:** to deploy, real customers must be called from a real number. Charcha shouldn't own numbers or pay for calls, and Indian numbers need the business's own KYC.

**Decided by Ronit** (four questions, 2026-12-16):

| Question | Options | Chosen |
|---|---|---|
| What a business gives Charcha | A Plivo sub-account's login · the main account's · either | **Sub-account** |
| Where the voice agent runs | A server in Mumbai · Cloud Run in Mumbai · Pipecat Cloud's Mumbai region | **Server in Mumbai** (phase 2) |
| How calls start | A Call button first · campaign launch · both | **Call button first** |
| A customer calling back | Outbound only · the agent answers | **Outbound only** |

**Why Mumbai:** Plivo's docs say Indian calls' voice traffic must be "anchored on servers located in India" (stated for SIP; not stated either way for audio streaming). It is also nearer Sarvam.

**How it's built (phase 1):**
- **`telephony/`**, used by both the dashboard API and the voice server, with no Pipecat or FastAPI imports:
  - **`vault.py`:** `PHONE_SECRETS_KEY` (32 random bytes, base64, set on both servers) gives two keys. One encrypts the Plivo Auth Token in the database (AES-GCM). The other signs the call links: each names the workspace, the customer and the attempt, is for one purpose (answer and stream, or hang-up), and expires.
  - **`plivo.py`:** Plivo's REST API with the standard library only. It checks the login and the number, places a call, builds the Stream XML (two-way 8 kHz mu-law), and checks Plivo's request signature (V3, as in Plivo's own SDK). Hang-up causes are given in plain words (busy, no answer, declined, number not in service).
- **Storage:** `phone_accounts` (one per workspace: sub-account Auth ID, encrypted token, number) and `dial_attempts` (each ring from the dashboard: dialing, ringing, answered, ended or failed, with the reason). An attempt with no news for 20 minutes shows as "unknown" instead of ringing forever.
- **Dashboard API:**
  - `GET/PUT/DELETE /api/phone`. Saving checks the login and that the number is on that sub-account with Plivo first. A main account's Auth ID (starting `MA`) is refused, with the steps for a sub-account. The token is never sent back; leaving it empty keeps the saved one.
  - `POST /api/customers/{id}/call`. It refuses customers without consent or a `+<country>` number, a workspace with no number, an unset server, or a voice server that doesn't answer its health check. It refuses a second call while one is ringing. Otherwise it asks Plivo to ring the customer from the business's number. Plivo's refusals are explained and recorded on the attempt.
  - `GET /api/customers` adds the number and each customer's last attempt.
- **Voice server (`agent/phone.py`):**
  - `POST /plivo/answer/<link>`: checks the link and Plivo's signature with that business's token, marks the attempt answered, and answers with Stream XML to `/ws/<link>`.
  - `POST /plivo/hangup/<link>`: records how the call ended.
  - `/ws/<link>`: opens once. It checks consent again and that the customer belongs to that workspace, then builds Pipecat's Plivo serializer with the business's login, so the agent hangs up through their account, and runs the usual agent (channel `plivo`).
  - D52's Twilio and Telnyx terminal calls still work. The server starts if either way is set up.
- **Dashboard:**
  - A **Phone number** card on the Company page, with the Plivo setup steps (India data region, KYC, landline-style number, sub-account), the form, Change and Disconnect.
  - A **Call** button per consented customer on the Customers page. Below it is the last call's status, refreshed every 3 s while one rings or is under way.
- **Agent:** a new rule, "Never offer or advertise other products, discounts or deals." That keeps it a service call, which Plivo's India rules allow on a landline-style number. (Default chosen by Claude; the prompt stays under D61's 6,000 characters.)
- **Also:**
  - The deployed API's CORS now allows PATCH and DELETE. Consent changes and product deletes (D72) would otherwise have failed from the deployed dashboard.
  - `cryptography` is a declared dependency.
  - Both Docker images copy `telephony/`.
  - The dark-mode theme no longer uses `next-themes` (see D73).

**Checks:** `tests/test_plivo_d74.py`, 26 tests (Plivo and the pipeline faked):
- encryption and the signed links;
- the signature algorithm against a hand-built string;
- saving a number;
- placing calls and every refusal;
- one workspace not reaching another's customers or number;
- the voice server's answer, hang-up and one-time stream.

416 passed, 5 skipped. The dashboard type-checks.

**Not done yet:**
- **A real call.** It needs a Plivo India account with KYC, a number on a sub-account, `PHONE_SECRETS_KEY`, and ngrok with `PHONE_PUBLIC_HOST`. That call will confirm two things the docs leave open: that Plivo signs callbacks for sub-account calls with the sub-account's token, and the exact hang-up fields.
- Checked in Chrome: the Phone number card (the server-setup message, the setup steps, the form) and the Customers page without a number (a link to connect one, no Call column). The console is clean. Not seen: the Call column with a connected number, which needs a real Plivo login.
- Phase 2: the voice server on a Mumbai server with HTTPS, and browser test calls without Pipecat Cloud.

## D75. The voice server on a Mumbai VM, browser test calls through Daily, the database in Mumbai (decided by Ronit)

**Problem:** phase 2 of D74, deploying it. Plivo needs an HTTPS address for its callbacks and the call audio, Indian calls' voice traffic should stay on servers in India, and the deployed dashboard's Test call page had nothing to call (D51 assumed Pipecat Cloud, never set up).

**Decided by Ronit** (four questions, 2026-12-16):

| Question | Options | Chosen |
|---|---|---|
| Which cloud runs the Mumbai server | Google Cloud (Compute Engine) · AWS Lightsail · any VPS | **Google Cloud**, same project and bill as the API and dashboard |
| How Test call works once deployed | Daily rooms from the server · Pipecat Cloud (D51) · direct WebRTC · phone calls only | **Daily rooms from the server** |
| The voice server's HTTPS address | A subdomain of a domain you own · a free sslip.io name | **A domain you own** |
| The database (Neon, in Singapore) | Move it to Mumbai · keep Singapore | **Move it to Mumbai** |

**How it's built:**
- **Voice server image (`Dockerfile.voice`):** `agent/phone.py` with the main dependencies (no dev group), only the modules it imports, running as a non-root user. It listens on `PHONE_BIND` (127.0.0.1 by default; 0.0.0.0 in the image, where only Caddy can reach it). No `.env`, no databases, no recordings in the image.
- **On the VM (`deploy/voice/`):**
  - `compose.yaml`: the voice container, and Caddy, which alone publishes ports 80 and 443. Call files (and audio, D63) are kept on a volume; logs are capped.
  - `Caddyfile`: Caddy gets and renews the certificate for `VOICE_HOST` and proxies HTTPS and the audio WebSockets to the voice container. Request bodies are capped at 64 KB.
  - `startup.sh`, run at every boot and every deploy: installs Docker once; writes the settings root-only from Secret Manager, through the VM's own service account (no keys or gcloud on the VM); writes the compose files from the VM's metadata; pulls the image and restarts.
- **`deploy/voice.sh`, run from the Mac (safe to re-run):** enables the APIs; stores the settings in Secret Manager; creates a service account that can read only those secrets and pull the image; builds the image with Cloud Build; creates a fixed IP and a firewall rule for 80/443 only; creates the VM (Ubuntu 24.04) or updates it in place; waits for `https://VOICE_HOST/healthz`, or prints the DNS record to add.
- **Secrets:** three in Secret Manager. `feedback-voice-env` holds the agent's keys, from `.env.voice` (`deploy/voice.env.example` lists them). `feedback-database-url` and `feedback-phone-key` are shared with the API. A different `PHONE_SECRETS_KEY` from the stored one is refused, since it would disconnect every business's Plivo number. `deploy/cloudrun.sh` now also gives the API `PHONE_SECRETS_KEY` and, with `VOICE_HOST`, `PHONE_PUBLIC_HOST`.
- **Browser test calls through Daily:**
  - The dashboard API (`web/talk.py`, new mode `server`) signs a one-time request naming the customer and workspace (60 s, `PHONE_SECRETS_KEY`) and posts it to the voice server's `/talk/start/<link>`.
  - The voice server checks the customer's consent and workspace again, creates a private Daily room (`telephony/daily.py`) with two tokens, one for the browser and one for the agent, starts the agent in it (`channel=daily`), and answers with the room and the browser's token. `DAILY_API_KEY` lives only on the voice server.
  - The room and tokens end after 12 minutes. If the browser hasn't joined after 90 s, the agent leaves.
  - Locally nothing changes: `python -m web` still uses the bot on this Mac (`LOCAL_BOT_URL` comes first), and Pipecat Cloud (D51) still works if its key is set.
- **At most `MAX_CALLS` calls at once** (default 3, phone and browser together). Above it, a new browser call is refused with "already on N calls". Plivo calls aren't refused: the customer has already answered.
- **Moving the database (`db/move_postgres.py`):**
  - It backs up the old database with `pg_dump` to `data/backups/`, readable only by you, with a new file every time. Git, Docker and Cloud Build ignore that folder.
  - It restores into the new database in one transaction and checks every table's row count.
  - It refuses a new database that already has rows, unless `--replace` is given. The app adds its demo customers the first time it connects to a database.
  - The old database is only read. The URLs reach `pg_dump` through environment variables, never the command line, and Neon's pooled host is swapped for the direct one.

**Defaults chosen by Claude:**
- VM `e2-standard-2` (2 vCPUs, 8 GB, about twice the price of `e2-medium`, which suits 1-2 calls), 30 GB disk, Ubuntu 24.04, zone `asia-south1-a`.
- `MAX_CALLS=3`; Caddy 2.10; Cloud Build on an 8-CPU builder.
- No Daily region is forced: Daily picks the nearest.

**Checks:**
- `tests/test_voice_deploy_d75.py`, 24 tests (Daily and the pipeline faked):
  - Daily rooms are private and close themselves; Daily's refusals are in plain words;
  - the API signs a one-time request for the customer and workspace, and the voice server's refusals reach the page;
  - the voice server refuses bad or reused links, another workspace's customer, a customer without consent, a missing `DAILY_API_KEY` and a full server, before creating any room;
  - the agent joins as the room's owner, counts as one call, and leaves if nobody joins;
  - the image copies only what it runs; only Caddy publishes ports; `.env.*` and `data/backups/` are kept out of git, images and uploads; the deploy scripts parse; the VM's settings file keeps values as they are;
  - the database move copies every row, refuses a database with rows, and keeps the backup private. That test ran against a throwaway Postgres 18.
- 439 tests pass, 6 skipped.
- **The image was built and run on this Mac**, behind Caddy with a local certificate and made-up keys:
  - the speech stack, Daily, Silero and Smart Turn load;
  - `/healthz` answered through HTTPS; a bad call link got 403; `/docs` was 404; plain HTTP redirected to HTTPS;
  - a WebSocket to `/ws/` reached the voice server through Caddy, and the made-up token was refused;
  - Docker marked the container healthy; only Caddy's ports were published.
- Ubuntu 24.04 offers `docker.io` 29.1 and `docker-compose-v2` 2.40, which `startup.sh` installs.
- The dashboard type-checks.

**Found, not caused by this:** `tests/test_postgres_d45.py::test_every_dashboard_query_matches_sqlite` fails on Postgres, and already did at v1.6. On a fresh Postgres, the demo calls, customers and tickets get no campaign, while SQLite fills it in. It doesn't touch the move, which copies rows as they are.

**Not done yet (needs your accounts):**
1. A domain and its DNS: `voice.<your domain>` pointing at the VM's IP, which the first run of `deploy/voice.sh` prints.
2. A Daily account and its API key, in `.env.voice`.
3. The new Neon project in AWS Mumbai (`ap-south-1`); its URL in `.env` as `NEW_DATABASE_URL`. Then `uv run python -m db.move_postgres --dry-run`, then without `--dry-run`, then `DATABASE_URL` switched.
4. `deploy/voice.sh`, then `deploy/cloudrun.sh` with `VOICE_HOST`, then `deploy/firebase.sh`. None has been run: they create billed resources in your Google Cloud project.
5. A real Plivo call and a real browser test call on the deployed setup (D74's open questions too).

**Tradeoffs / to validate:**
- A deploy restarts the voice container: a call in progress at that moment is cut off. Deploy when no calls are running.
- Call audio (D63) is kept on the VM's disk, which nothing cleans up yet. Set `RECORD_AUDIO=0` in `.env.voice` to stop saving it.
- `MAX_CALLS=3` on `e2-standard-2` is a guess; check CPU during real calls.
- The Pipecat Cloud path (D45, D51: `Dockerfile`, `pcc-deploy.toml`, `PIPECAT_PUBLIC_KEY`) is still in the code but no longer the plan. It can be removed later.
- The voice server's database queries still run on its event loop, as before. With the database in Mumbai they're short, but many at once could delay other calls' audio a little.
