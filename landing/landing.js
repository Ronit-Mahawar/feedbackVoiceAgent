// Charcha landing page: pixel field, waveforms, small scroll effects. No dependencies.
(() => {
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ---------- Pixel field (hero + final CTA) ----------
     A grid of small squares whose brightness drifts like a slow noise field, with a
     speech-like band across the middle and a soft glow that follows the cursor. */
  function pixelField(canvas) {
    const ctx = canvas.getContext("2d");
    const kind = canvas.dataset.pixels;            // "hero" | "final"
    const CELL = 10, SQ = 6;
    let w = 0, h = 0, cols = 0, rows = 0, dpr = 1;
    let mouse = { x: -9999, y: -9999, a: 0 };
    let visible = true, last = 0, t0 = performance.now();

    function resize() {
      const r = canvas.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = r.width; h = r.height;
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      cols = Math.ceil(w / CELL); rows = Math.ceil(h / CELL);
    }

    // Cheap smooth pseudo-noise in [-1, 1].
    const noise = (x, y, t) =>
      (Math.sin(x * 0.021 + t * 0.35) * Math.cos(y * 0.027 - t * 0.22) +
       Math.sin((x + y) * 0.011 + t * 0.17) * 0.8 +
       Math.sin(x * 0.047 - y * 0.013 + t * 0.5) * 0.35) / 2.15;

    // Stable per-cell random value for sparkle.
    const hash = (i, j) => { const s = Math.sin(i * 127.1 + j * 311.7) * 43758.5453; return s - Math.floor(s); };

    function mask(nx, ny) {
      if (kind === "hero") {
        const side = Math.min(1, Math.max(0, (Math.abs(nx - 0.5) - 0.14) / 0.28)); // clear centre for the headline
        const top = Math.min(1, ny / 0.12);
        return side * top * (w < 700 ? 0.35 : 1);   // on phones the text spans the full width
      }
      // Final CTA: pixels hug the edges and stay clear of the centred headline.
      const ex = Math.abs(nx - 0.5) * 2, ey = Math.abs(ny - 0.5) * 2;
      const clear = Math.min(1, Math.max(0, (Math.hypot(ex * 0.9, ey * 1.25) - 0.62) / 0.4));
      return clear;
    }

    function draw(now) {
      if (!visible) return requestAnimationFrame(draw);
      if (now - last < 33) return requestAnimationFrame(draw);  // ~30 fps is plenty
      last = now;
      const t = reduceMotion ? 0 : (now - t0) / 1000;
      ctx.clearRect(0, 0, w, h);
      mouse.a += ((mouse.x > -999 ? 1 : 0) - mouse.a) * 0.08;

      const bandY = kind === "hero" ? h * 0.52 : h * 0.5;
      for (let j = 0; j < rows; j++) {
        const y = j * CELL, ny = y / h;
        for (let i = 0; i < cols; i++) {
          const x = i * CELL, nx = x / w;
          const m = mask(nx, ny);
          let a = 0;
          if (m > 0) {
            const n = noise(x, y, t);
            a = Math.max(0, n - 0.08) * 1.1 * m;
          }
          // Speech band: an envelope that rises and falls like a voice.
          const env = (Math.sin(x * 0.012 + t * 1.6) * 0.5 + 0.5) * (Math.sin(x * 0.031 - t * 2.3) * 0.5 + 0.5);
          const amp = 8 + env * (kind === "hero" ? 70 : 50);
          const dy = Math.abs(y - bandY);
          if (dy < amp) a = Math.max(a, (1 - dy / amp) * 0.22 * Math.min(1, m * 1.6 + 0.05));
          // Cursor glow.
          if (mouse.a > 0.01) {
            const dx = x - mouse.x, dyy = y - mouse.y, d2 = dx * dx + dyy * dyy;
            if (d2 < 140 * 140) a = Math.max(a, (1 - Math.sqrt(d2) / 140) * 0.55 * mouse.a);
          }
          if (a < 0.035) continue;
          a = Math.round(a * 6) / 6;                   // stepped brightness = pixel look
          const r = hash(i, j);
          ctx.fillStyle = r > 0.985 ? `rgba(240,160,90,${Math.min(1, a + 0.2)})` : `rgba(235,230,224,${a})`;
          const s = r > 0.6 ? SQ : SQ - 1.5;
          ctx.fillRect(x + (CELL - s) / 2, y + (CELL - s) / 2, s, s);
        }
      }
      requestAnimationFrame(draw);
    }

    const host = canvas.parentElement;
    host.addEventListener("pointermove", (e) => {
      const r = canvas.getBoundingClientRect();
      mouse.x = e.clientX - r.left; mouse.y = e.clientY - r.top;
    });
    host.addEventListener("pointerleave", () => { mouse.x = mouse.y = -9999; });
    new IntersectionObserver(([e]) => { visible = e.isIntersecting; }).observe(canvas);
    window.addEventListener("resize", resize);
    resize();
    requestAnimationFrame(draw);
  }
  document.querySelectorAll("canvas[data-pixels]").forEach(pixelField);

  /* ---------- Waveforms ---------- */
  document.querySelectorAll("[data-wave]").forEach((el, k) => {
    const N = el.classList.contains("wave-dark") ? 46 : 54;
    const base = Array.from({ length: N }, (_, i) =>
      0.2 + 0.8 * Math.abs(Math.sin(i * 0.37 + k) * Math.cos(i * 0.13 + k * 2)));
    const bars = base.map(() => el.appendChild(document.createElement("span")));
    let head = 0.42, tick = 0;
    function step() {
      tick++;
      head = (head + 0.006) % 1;
      el.style.setProperty("--head", (head * 100).toFixed(1) + "%");
      bars.forEach((b, i) => {
        const jitter = reduceMotion ? 1 : 0.75 + 0.25 * Math.sin(tick * 0.5 + i * 1.7);
        b.style.height = Math.max(8, base[i] * jitter * 100) + "%";
        b.classList.toggle("past", i / N < head);
      });
    }
    step();
    if (!reduceMotion) setInterval(step, 140);
  });

  /* ---------- Nav border + reveal on scroll ---------- */
  const nav = document.getElementById("nav");
  const onScroll = () => nav.classList.toggle("scrolled", window.scrollY > 10);
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  const io = new IntersectionObserver((entries) => {
    entries.forEach((e) => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } });
  }, { threshold: 0.12 });
  document.querySelectorAll(".stats, .split-head, .moments, .compare, .steps, .dash, .hood").forEach((el) => {
    el.classList.add("reveal"); io.observe(el);
  });

  /* ---------- Buttons: live voice demo + dashboard ----------
     Served by the dashboard (/landing/), config.js says where things are. Opened as a plain
     file, the local defaults apply. A button whose server isn't running explains how to
     start it instead of leading to a "can't connect" page. */
  const cfg = Object.assign(
    { demoUrl: "http://localhost:7860/client/", dashboardUrl: "http://127.0.0.1:8050/" },
    window.CHARCHA_CONFIG || {});
  const targets = {
    demo: {
      url: cfg.demoUrl, name: "Voice demo", newTab: true,
      cmd: "uv run python agent/bot.py",
      note: "It needs the speech and model keys in .env. Use Chrome and allow the microphone when asked.",
    },
    dashboard: {
      url: cfg.dashboardUrl, name: "Dashboard", newTab: false,
      cmd: "uv run python -m web",
      note: "To see sample calls instead: FEEDBACK_DB=data/demo.db uv run python -m web",
    },
  };
  const state = {};   // key -> true (running) | false (not reachable)

  const sameOrigin = (u) => location.protocol.startsWith("http") && new URL(u, location.href).origin === location.origin;
  async function check(key) {
    const url = targets[key].url;
    if (sameOrigin(url)) return (state[key] = true);
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 2500);
    try {
      await fetch(url, { mode: "no-cors", cache: "no-store", signal: ctl.signal });  // opaque, but resolves only if something answered
      state[key] = true;
    } catch {
      state[key] = false;
    } finally {
      clearTimeout(timer);
    }
    if (key === "demo") renderDemoStatus();
    return state[key];
  }

  const statusEl = document.querySelector("[data-demo-status]");
  function renderDemoStatus() {
    if (!statusEl) return;
    statusEl.hidden = false;
    statusEl.classList.toggle("up", state.demo === true);
    statusEl.classList.toggle("down", state.demo === false);
    statusEl.querySelector("span").innerHTML = state.demo
      ? "Voice demo is running. Click <b>Talk to Charcha</b> and allow the mic."
      : "Voice demo is offline. Start it with <code>uv run python agent/bot.py</code>";
  }

  function go(key) {
    const t = targets[key];
    if (t.newTab) window.open(t.url, "_blank", "noopener");
    else location.href = t.url;
  }

  const dialog = document.getElementById("offline");
  let pending = null;
  function showOffline(key) {
    const t = targets[key];
    pending = key;
    dialog.querySelector("[data-offline-what]").textContent = t.name;
    dialog.querySelector("[data-offline-cmd]").textContent = t.cmd;
    dialog.querySelector("[data-offline-note]").textContent = t.note;
    const anyway = dialog.querySelector("[data-offline-open]");
    anyway.href = t.url;
    anyway.target = t.newTab ? "_blank" : "";
    dialog.showModal();
  }
  dialog?.addEventListener("close", async () => {
    if (dialog.returnValue !== "retry" || !pending) return;
    const key = pending;
    if (await check(key)) go(key); else showOffline(key);
  });
  dialog?.querySelector("[data-offline-open]").addEventListener("click", () => dialog.close("cancel"));

  document.querySelectorAll("[data-link]").forEach((a) => {
    const key = a.dataset.link, t = targets[key];
    if (!t) return;
    a.href = t.url;
    if (t.newTab) { a.target = "_blank"; a.rel = "noopener"; }
    a.addEventListener("click", async (e) => {
      if (state[key] === true) return;          // known to be up: plain navigation
      e.preventDefault();
      if (await check(key)) go(key); else showOffline(key);
    });
  });

  check("demo");
  check("dashboard");
  window.addEventListener("focus", () => { check("demo"); });   // started it in a terminal? pick that up

})();
