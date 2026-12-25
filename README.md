# Charcha

**A voice agent that calls customers and has a real conversation about a product, in Hindi, English or a mix of both.**

Most feedback bots read out a questionnaire. Charcha is given topics to learn about instead of questions to ask, so it reacts to what the customer says and follows up on it. It stops when it's interrupted, and offers to call back if the customer is busy. After the call, a separate step turns the transcript into structured feedback on a dashboard.

- **Replies in about 1 second** (median, measured on browser test calls)
- **Hinglish throughout:** speech recognition, replies and voice
- **Each business has its own workspace:** products, campaigns, customers, calls and tickets
- **Only calls people who agreed to it,** and says up front that it's an AI and that the call is recorded

> **Status:** browser calls work today. Phone calls through Plivo and the Google Cloud deployment are built and covered by tests, but haven't been used for real calls yet.

## How it works

```mermaid
flowchart LR
    C([Customer]) <-->|browser or phone| V

    subgraph V [Voice agent · Pipecat]
        direction LR
        STT[Speech to text] --> T[Turn detection] --> L[LLM + tools] --> TTS[Text to speech]
    end

    V -->|transcript| X[Extraction<br/>stronger LLM]
    X --> D[(SQLite or<br/>Postgres)]
    D <--> A[FastAPI] <--> R[React dashboard]
    R -->|start a call| V
```

- **The live agent only talks.** Its three tools control the call: end it, schedule a callback, or hand a problem to a human. It never fills in a form while talking.
- **Extraction runs after the call,** when accuracy matters more than speed. It returns sentiment, ratings, topics, issues and quotes. Every quote is checked against the transcript, and any the customer didn't say are dropped.
- **Escalations are checked twice.** If the agent missed something serious during the call, such as smoke or a shock, the extraction step opens the ticket.

## Try the dashboard (no API keys)

You need Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Ronit-Mahawar/feedbackVoiceAgent.git
cd feedbackVoiceAgent
uv sync
uv run python -m db.demo
DATABASE_URL= FEEDBACK_DB=data/demo.db uv run python -m web
```

Open <http://127.0.0.1:8050> to see 12 made-up calls. This is a basic built-in view with no login, so it only listens on your own machine.

## Talk to the agent

1. Copy the settings file:

   ```bash
   cp .env.example .env
   ```

2. In `.env`, choose the providers and add their keys. The simplest setup needs two keys, one from [Sarvam](https://www.sarvam.ai/) and one from [Gemini](https://aistudio.google.com/):

   ```ini
   STT_PROVIDER=sarvam
   TTS_PROVIDER=sarvam
   LIVE_LLM_PROVIDER=sarvam
   LLM_PROVIDER=gemini
   SARVAM_API_KEY=...
   GEMINI_API_KEY=...
   ```

3. Start the agent:

   ```bash
   uv run python agent/bot.py
   ```

4. Open <http://localhost:7860> in Chrome, click **Connect** and talk.

To try the conversation without a microphone, type it instead with `uv run python agent/textchat.py`.

Each call is saved in `calls/<id>/`: the transcript, the audio, and the timing of every reply.

**Providers you can switch between in `.env`:**

| Part | Options |
|---|---|
| Speech to text | Sarvam, Deepgram, Cartesia |
| Live LLM | Sarvam, Groq (Qwen), Gemini, Claude |
| Text to speech | Sarvam, Cartesia, ElevenLabs |
| Extraction LLM | Gemini, Claude |

## Run the full dashboard

The React dashboard also needs Node, [pnpm](https://pnpm.io/) and a free [Clerk](https://clerk.com/) app for sign-in.

1. In Clerk, under **Sessions → Customize session token**, add `"email": "{{user.primary_email_address}}"`.
2. In `.env`, set `CLERK_JWKS_URL`, and set `ALLOWED_EMAILS` to the emails that may sign in.
3. Copy `apps/dashboard/.env.example` to `apps/dashboard/.env.local` and add your Clerk publishable key.
4. Run `pnpm install` once, then start each of these in its own terminal:

| Command | What it runs | Address |
|---|---|---|
| `uv run python -m web` | API | <http://127.0.0.1:8050> |
| `pnpm dev:app` | Dashboard | <http://localhost:5173> |
| `uv run python agent/bot.py` | Voice agent, for the Test call page | <http://localhost:7860> |
| `pnpm dev:site` | Landing page (optional) | <http://localhost:3001> |

In the dashboard you can set up products and campaigns, add customers or import them from a CSV file, make a test call, and read the results. A campaign sets the topics to cover, what to escalate, and the agent's voice, tone and language.

Data is stored in SQLite at `data/feedback.db`. Set `DATABASE_URL` to use Postgres instead.

## Phone calls

Each business connects its own [Plivo](https://www.plivo.com/) number on the **Company** page, then calls customers from the **Customers** page. Plivo login tokens are encrypted in the database. Call links are signed, they expire, and each opens the call audio only once.

To run it locally, set `PHONE_SECRETS_KEY` and `PHONE_PUBLIC_HOST` in `.env`, then start these two:

```bash
uv run python agent/phone.py
```

```bash
ngrok http 7861
```

`PHONE_PUBLIC_HOST` is your ngrok address without `https://`. This command makes a new `PHONE_SECRETS_KEY`:

```bash
python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

Telnyx and Twilio also work for calls started from the terminal: `uv run python agent/dial.py <customer id>`.

## What makes it feel like a conversation

- **Knowing when someone has finished.** The agent combines a turn-detection model (Smart Turn) with the live transcript. A complete sentence gets a quick reply; trailing off on "aur…" or "matlab…" gets more time.
- **Being interrupted.** "Ruko", "wait" or a short "Kya?" stops the agent. "Haan" and "accha" don't, because people say those while listening.
- **Rules in code, not only in the prompt.** Fast models don't always follow instructions, so [`agent/guards.py`](agent/guards.py) enforces the most important call rules.

## Measured results

**Reply time:** 73 replies from 15 browser test calls (5–12 December 2026), mostly with Sarvam for speech and the LLM.

| | Time |
|---|---|
| Median reply | 987 ms |
| Median, before the turn-detection work (30 replies, 4 December) | 1,800 ms |
| Slowest 1 in 20 (p95) | 3.4 s |

12 of the 73 replies were slow because the agent waited too long to decide the customer had finished. The usual cause is a short answer such as "Haan." being scored as unfinished. This is the main known issue.

**Extraction accuracy:** 92–93% of all fields and 96.7% of the five key fields, on 24 hand-labelled transcripts in English, Hinglish and Hindi (two runs, 3 December 2026, on Gemini Flash models). This is a small set written for this project, so treat it as a regression check and not a benchmark.

## Tests and evals

```bash
uv run pytest
```

The tests need no API keys. A few Postgres tests are skipped unless `TEST_DATABASE_URL` is set.

| Command | What it shows |
|---|---|
| `uv run python evals/latency_report.py` | Where the time went in recent calls |
| `uv run python evals/call_report.py` | One call, step by step |
| `uv run python evals/extraction_accuracy.py` | Extraction against the labelled transcripts |
| `uv run python evals/personas.py` | Whole calls with simulated customers, scored by rules and an LLM judge |
| `uv run python evals/follow_thread.py` | Whether the agent follows up on what was said |
| `uv run python evals/llm_speed.py` | How fast each live LLM answers |

The first two read your saved calls. The others call the LLM providers and use your API credit.

## Deploy

| Script | Deploys | To |
|---|---|---|
| [`deploy/voice.sh`](deploy/voice.sh) | Voice server, with HTTPS from Caddy | A Google Compute Engine VM in Mumbai |
| [`deploy/cloudrun.sh`](deploy/cloudrun.sh) | API | Google Cloud Run |
| [`deploy/firebase.sh`](deploy/firebase.sh) | Dashboard and landing page | Firebase Hosting |

Each script lists the settings it needs at the top and is safe to re-run. They create resources that Google Cloud bills for. The voice server and API keep their keys in Secret Manager, not in the images.

## Project layout

| Folder | What's in it |
|---|---|
| `agent/` | The voice agent: pipeline, prompts, turn detection, interruptions, call rules |
| `extraction/` | Transcript to structured feedback |
| `web/` | FastAPI API and the basic built-in dashboard |
| `apps/dashboard/`, `apps/site/` | React dashboard and Next.js landing page |
| `telephony/` | Plivo, Daily, and encryption for phone credentials |
| `db/` | Database layer, demo data, Postgres move |
| `evals/`, `tests/` | Evals and tests |
| `spike/` | Early speech provider benchmarks |
| `deploy/` | Deploy scripts |

[`decision.md`](decision.md) records the design decisions and the reasons for them. [`guide.md`](guide.md) walks through the project phase by phase.
