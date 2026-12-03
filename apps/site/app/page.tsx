import { DemoLink, DemoProvider, DemoStatus } from "./_components/demo-links";
import { ScrollEffects, Waveform } from "./_components/effects";
import { PixelField } from "./_components/pixel-field";

function LogoMark() {
  return (
    <svg viewBox="0 0 28 28" width="26" height="26" aria-hidden="true">
      <path d="M6 5h16a4 4 0 0 1 4 4v8a4 4 0 0 1-4 4h-9l-5 4v-4H6a4 4 0 0 1-4-4V9a4 4 0 0 1 4-4z" fill="none"
        stroke="currentColor" strokeWidth="1.6" strokeDasharray="1.2 2.6" strokeLinecap="round" />
      <circle cx="9" cy="13" r="1.6" fill="currentColor" />
      <circle cx="14" cy="13" r="1.6" fill="currentColor" />
      <circle cx="19" cy="13" r="1.6" fill="currentColor" />
    </svg>
  );
}

const learned = [
  { pill: "Pick one", q: "How does the customer feel overall?",
    chips: [["c-mint", "Positive"], ["c-butter on", "Mixed"], ["c-pink", "Negative"]] },
  { pill: "Topics", q: "What did they talk about?",
    chips: [["c-mint on", "Product +"], ["c-pink on", "Delivery −"], ["c-lav on", "Noise"]] },
  { pill: "Detect", q: "Which language did they speak?", chips: [["c-sky", "English"], ["c-peach on", "Hinglish"]] },
  { pill: "Next step", q: "Does anyone need to follow up?",
    chips: [["c-mint on", "None"], ["c-butter", "Call back"], ["c-pink", "Escalate"]] },
];

const stats = [
  [<>&lt;800<small>ms</small></>, "Reply latency budget, from end of speech to first audio"],
  ["2", "Languages, English and Hinglish, mirrored mid-call"],
  ["3", "Ways to end well: wrap up, call back later, or hand to a human"],
  ["0", "Made-up quotes. Each one is checked against the transcript"],
] as const;

const steps = [
  ["01", "Call", "Charcha opens with what it already knows: the order, the delivery, past tickets. Customers who didn’t consent are never called.", "WebRTC → phone next"],
  ["02", "Talk", "Speech to text, a fast model, then speech again. It starts speaking on the first sentence, and stops the moment the customer interrupts.", "STT → LLM → TTS"],
  ["03", "Extract", "After hang-up, a stronger model reads the transcript and fills a strict schema. Any quote that isn’t really in the customer’s words is dropped.", "Schema + quote check"],
  ["04", "See", "Sentiment, topics, issues and escalations land in one dashboard, with the full transcript one click away.", "SQLite → dashboard"],
];

const topics = [
  ["Product quality", 12, 14, 62], ["Delivery", 38, 18, 30], ["Noise", 44, 10, 8], ["Support", 20, 22, 41],
] as const;

// [code, comment] per line of the pipeline card; whitespace is kept by <pre>.
const pipeline: [string, string][] = [
  ["", "# one live call, every stage swappable"],
  ["transport.input()        ", "# browser mic, WebRTC"],
  ["→ stt                    ", "# Deepgram Nova-3, language=multi"],
  ["→ turn detection         ", "# Silero VAD + Smart Turn"],
  ["→ llm                    ", "# Claude Haiku or Gemini Flash-Lite"],
  ["→ tts                    ", "# speaks on the first sentence"],
  ["transport.output()", ""],
  ["→ transcript             ", "# only what the customer heard"],
];

const stack = [
  ["Pipeline", "Pipecat"], ["Live model", "Claude Haiku / Gemini Flash-Lite"], ["Extraction", "Claude Sonnet + schema"],
  ["Speech", "Deepgram, Sarvam, Cartesia"], ["Storage", "SQLite"], ["Dashboard", "React + FastAPI API"],
];

export default function Home() {
  return (
    <DemoProvider>
      <ScrollEffects />

      <div className="announce">
        <span className="tag">New</span>
        <span><strong>Hinglish speech recognition</strong>, tested on phone-quality audio</span>
        <a href="#how" aria-label="See how it works">&rsaquo;</a>
      </div>

      <header className="nav" id="nav">
        <a href="#top" className="logo" aria-label="Charcha home"><LogoMark /><span>charcha</span></a>
        <nav className="links">
          <a href="#conversation">Conversation</a>
          <a href="#how">How it works</a>
          <a href="#insights">Insights</a>
          <a href="#stack">Under the hood</a>
        </nav>
        <DemoLink to="demo" className="btn btn-light btn-sm">Talk to Charcha</DemoLink>
      </header>

      <main id="top">
        <section className="hero">
          <PixelField kind="hero" />
          <div className="hero-inner">
            <h1 className="serif">Feedback calls that feel<br />like a real <em>charcha</em></h1>
            <p>Charcha calls your customers and talks with them in English or Hinglish. It reacts, follows up and
              knows when to stop. Every call becomes structured feedback, without a single questionnaire.</p>
            <div className="cta-row">
              <DemoLink to="demo" className="btn btn-light">Talk to Charcha</DemoLink>
              <DemoLink to="dashboard" className="btn btn-ghost-dark">See the dashboard</DemoLink>
            </div>
            <DemoStatus />
          </div>
        </section>

        <section className="showcase wrap">
          <div className="showcase-card">
            <div className="call-panel">
              <div className="call-card">
                <div className="call-head">
                  <div>
                    <div className="serif call-title">Feedback call</div>
                    <div className="muted small">Priya · PowerBlend 600 blender</div>
                  </div>
                  <span className="live"><i />Live</span>
                </div>
                <Waveform seed={0} />
                <div className="controls">
                  <button aria-label="Play" className="ctl">&#9654;</button>
                  <button aria-label="Pause" className="ctl ctl-on">&#10074;&#10074;</button>
                  <button aria-label="Stop" className="ctl">&#9632;</button>
                  <span className="mono small muted">01:42</span>
                </div>
                <div className="bubbles">
                  <p className="b agent">Blender ka experience kaisa raha?</p>
                  <p className="b user">Accha hai, but thoda late aaya.</p>
                  <p className="b agent">Teen din late tha na? Uski wajah se koi dikkat hui?</p>
                </div>
              </div>
            </div>
            <div className="learned">
              <div className="learned-head">
                <span className="mono label">What Charcha learned</span>
                <span className="muted small">Extracted after the call</span>
              </div>
              {learned.map((r) => (
                <div className="row" key={r.pill}>
                  <span className="pill">{r.pill}</span>
                  <span className="q">{r.q}</span>
                  <span className="chips">{r.chips.map(([c, t]) => <b key={t} className={`chip ${c}`}>{t}</b>)}</span>
                </div>
              ))}
              <div className="row quote-row">
                <span className="pill">Quote</span>
                <span className="q">&ldquo;blender accha hai, but thoda late aaya&rdquo;</span>
                <span className="verified">&#10003; In transcript</span>
              </div>
            </div>
          </div>
        </section>

        <section className="stats wrap">
          <div className="stat-intro">
            <span className="mono label"><i className="dot" />Built for real calls</span>
            <h2 className="serif">Measured,<br />not guessed</h2>
          </div>
          {stats.map(([n, p], i) => (
            <div className="stat" key={i}><div className="serif num">{n}</div><p>{p}</p></div>
          ))}
        </section>

        <section className="section wrap" id="conversation">
          <div className="split-head">
            <h2 className="serif">There is more to feedback<br />than a 1&ndash;10 score.</h2>
            <p>A survey asks question three whether or not you answered question two. Charcha gets goals to learn about,
              not questions to read. It follows the thread, reacts before it asks, and covers three topics well
              instead of rushing through six.</p>
          </div>
          <div className="moments">
            <article className="moment m-1">
              <div className="moment-art" />
              <div className="float-stack">
                <p className="b user">I&rsquo;m driving right now.</p>
                <div className="tool"><span className="mono">schedule_callback</span><b>Fri, 10:00</b></div>
              </div>
              <span className="moment-label">Busy customer</span>
            </article>
            <article className="moment m-2">
              <div className="moment-art" />
              <div className="float-stack">
                <p className="b user">The iron is still leaking and nobody replied!</p>
                <div className="tool"><span className="mono">escalate_to_human</span><b>Ticket raised</b></div>
              </div>
              <span className="moment-label">Unhappy customer</span>
            </article>
            <article className="moment m-3">
              <div className="moment-art" />
              <div className="analysis">
                <span className="analyzing"><i />Listening&hellip;</span>
                {[["Thread", "Noise", 80], ["Language", "Hinglish", 65], ["Next", "Follow up", 45]].map(([k, v, w]) => (
                  <div className="meter" key={k}><span>{k}</span><b>{v}</b><div className="bar"><i style={{ width: `${w}%` }} /></div></div>
                ))}
              </div>
              <div className="float-quote">
                <p className="b user">Aur thoda noisy bhi hai.</p>
                <p className="b agent">Noisy matlab, high speed pe ya hamesha?</p>
              </div>
              <span className="moment-label">Follows the thread</span>
            </article>
          </div>
        </section>

        <section className="section wrap">
          <div className="split-head">
            <div>
              <h2 className="serif">From questionnaire<br />to conversation</h2>
              <DemoLink to="demo" className="btn btn-outline">Try the live demo</DemoLink>
            </div>
            <p>The live agent only has to talk. Pulling structured data out of the call happens afterwards,
              so it never needs to &ldquo;fill a field&rdquo; while your customer is waiting.</p>
          </div>
          <div className="compare">
            <article className="cmp">
              <span className="mono label"><i className="dot" />Today</span>
              <h3 className="serif">Fixed questions, no reactions, feels like a viva</h3>
              <div className="cmp-art cmp-today">
                <div className="queue">
                  {["Rate the product from 1 to 10", "Rate the delivery from 1 to 10", "Would you recommend us?", "Any other comments?"].map((q, i) => (
                    <div className="qi" key={q}><span className="qn">Q{i + 1}</span>{q}<em>queued</em></div>
                  ))}
                </div>
                <div className="hangup"><span className="mono">Customer hung up</span><span>after Q2</span></div>
              </div>
            </article>
            <article className="cmp">
              <span className="mono label"><i className="dot dot-on" />With Charcha</span>
              <h3 className="serif">Goals to learn about. It reacts, follows up and stops on time</h3>
              <div className="cmp-art cmp-charcha">
                <div className="goals">
                  <span className="goal done">Product &#10003;</span>
                  <span className="goal done">Delivery &#10003;</span>
                  <span className="goal active">Noise &hellip;</span>
                  <span className="goal">Support</span>
                </div>
                <div className="player">
                  <button aria-label="Pause" className="pp">&#10074;&#10074;</button>
                  <Waveform dark seed={1} />
                </div>
              </div>
            </article>
          </div>
        </section>

        <section className="section how-sec" id="how">
          <div className="wrap">
            <div className="split-head">
              <h2 className="serif">How a call works</h2>
              <p>Four steps, each one swappable. The call runs in the browser today; the same pipeline moves to
                phone calls by changing only the transport.</p>
            </div>
            <ol className="steps">
              {steps.map(([n, h, p, tag]) => (
                <li key={n}>
                  <span className="mono step-n">{n}</span>
                  <h3 className="serif">{h}</h3>
                  <p>{p}</p>
                  <span className="mono tagline">{tag}</span>
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section className="section wrap" id="insights">
          <div className="split-head">
            <h2 className="serif">Every conversation,<br />one clear picture</h2>
            <p>Read the trend across hundreds of calls, then open any single one to hear exactly what was said.</p>
          </div>
          <div className="dash">
            <div className="dash-side">
              <span className="mono label">Overview</span>
              <div className="kpi"><span className="muted small">Calls completed</span><b className="serif">248</b></div>
              <div className="kpi"><span className="muted small">Positive</span><b className="serif">61%</b></div>
              <div className="kpi"><span className="muted small">Open escalations</span><b className="serif">4</b></div>
              <p className="muted tiny">Sample numbers for illustration</p>
            </div>
            <div className="dash-main">
              <span className="mono label">Sentiment by topic</span>
              {topics.map(([name, neg, mid, pos]) => (
                <div className="topic" key={name}>
                  <span>{name}</span>
                  <div className="div-bar">
                    <i className="neg" style={{ width: `${neg}%` }} />
                    <i className="mid" style={{ width: `${mid}%` }} />
                    <i className="pos" style={{ width: `${pos}%` }} />
                  </div>
                </div>
              ))}
              <div className="legend">
                <span><i className="pos" />Positive</span><span><i className="mid" />Neutral or mixed</span><span><i className="neg" />Negative</span>
              </div>
            </div>
          </div>
        </section>

        <section className="section wrap" id="stack">
          <div className="split-head">
            <h2 className="serif">Under the hood</h2>
            <p>Open source where it matters, with every stage measured. Two models for two jobs: a fast one while the
              customer waits, a careful one when nobody is waiting.</p>
          </div>
          <div className="hood">
            <div className="code-card">
              <div className="code-tabs"><span className="on">pipeline</span><span>extraction</span></div>
              <pre><code>{pipeline.map(([code, comment], i) => (
                <span key={i}>{code}{comment && <span className="c">{comment}</span>}{i < pipeline.length - 1 && "\n"}</span>
              ))}</code></pre>
            </div>
            <ul className="stack-list">
              {stack.map(([k, v]) => <li key={k}><span className="mono">{k}</span><b>{v}</b></li>)}
            </ul>
          </div>
        </section>

        <section className="final">
          <div className="final-box">
            <PixelField kind="final" />
            <div className="final-inner">
              <h2 className="serif">Start a <span className="dim">real</span> charcha<br /><span className="dim">with your</span> customers</h2>
              <div className="cta-row">
                <DemoLink to="demo" className="btn btn-light">Talk to Charcha</DemoLink>
                <DemoLink to="dashboard" className="btn btn-ghost-dark">Open the dashboard</DemoLink>
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="footer">
        <div className="wrap foot-grid">
          <div>
            <a href="#top" className="logo logo-foot"><LogoMark /><span>charcha</span></a>
            <p className="serif foot-line">Feedback calls that feel<br /><span className="dim">like a conversation.</span></p>
          </div>
          <div>
            <h4 className="mono">Product</h4>
            <DemoLink to="demo">Live voice demo</DemoLink>
            <DemoLink to="dashboard">Dashboard</DemoLink>
            <a href="#how">How it works</a>
          </div>
          <div>
            <h4 className="mono">Project</h4>
            <a href="#stack">Under the hood</a>
            <a href="#conversation">Conversation design</a>
            <a href="#insights">Insights</a>
          </div>
        </div>
        <div className="wrap foot-bottom">
          <span>&copy; 2026 Charcha</span>
          <span>English &middot; Hinglish</span>
        </div>
      </footer>
    </DemoProvider>
  );
}
