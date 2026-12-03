"use client";
// A grid of small squares whose brightness drifts like a slow noise field, with a speech-like
// band across the middle and a soft glow that follows the cursor. Same maths as the old landing.js.
import { useEffect, useRef } from "react";

const CELL = 10, SQ = 6;

// Cheap smooth pseudo-noise in [-1, 1].
const noise = (x: number, y: number, t: number) =>
  (Math.sin(x * 0.021 + t * 0.35) * Math.cos(y * 0.027 - t * 0.22) +
    Math.sin((x + y) * 0.011 + t * 0.17) * 0.8 +
    Math.sin(x * 0.047 - y * 0.013 + t * 0.5) * 0.35) / 2.15;

// Stable per-cell random value for sparkle.
const hash = (i: number, j: number) => {
  const s = Math.sin(i * 127.1 + j * 311.7) * 43758.5453;
  return s - Math.floor(s);
};

export function PixelField({ kind }: { kind: "hero" | "final" }) {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let w = 0, h = 0, cols = 0, rows = 0;
    const mouse = { x: -9999, y: -9999, a: 0 };
    let visible = true, last = 0, raf = 0;
    const t0 = performance.now();

    function resize() {
      const r = canvas!.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = r.width; h = r.height;
      canvas!.width = Math.round(w * dpr); canvas!.height = Math.round(h * dpr);
      ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);
      cols = Math.ceil(w / CELL); rows = Math.ceil(h / CELL);
    }

    function mask(nx: number, ny: number) {
      if (kind === "hero") {
        const side = Math.min(1, Math.max(0, (Math.abs(nx - 0.5) - 0.14) / 0.28)); // clear centre for the headline
        const top = Math.min(1, ny / 0.12);
        return side * top * (w < 700 ? 0.35 : 1); // on phones the text spans the full width
      }
      // Final CTA: pixels hug the edges and stay clear of the centred headline.
      const ex = Math.abs(nx - 0.5) * 2, ey = Math.abs(ny - 0.5) * 2;
      return Math.min(1, Math.max(0, (Math.hypot(ex * 0.9, ey * 1.25) - 0.62) / 0.4));
    }

    function draw(now: number) {
      raf = requestAnimationFrame(draw);
      if (!visible || now - last < 33) return; // ~30 fps is plenty
      last = now;
      const t = reduceMotion ? 0 : (now - t0) / 1000;
      ctx!.clearRect(0, 0, w, h);
      mouse.a += ((mouse.x > -999 ? 1 : 0) - mouse.a) * 0.08;

      const bandY = kind === "hero" ? h * 0.52 : h * 0.5;
      for (let j = 0; j < rows; j++) {
        const y = j * CELL, ny = y / h;
        for (let i = 0; i < cols; i++) {
          const x = i * CELL, nx = x / w;
          const m = mask(nx, ny);
          let a = 0;
          if (m > 0) a = Math.max(0, noise(x, y, t) - 0.08) * 1.1 * m;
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
          a = Math.round(a * 6) / 6; // stepped brightness = pixel look
          const r = hash(i, j);
          ctx!.fillStyle = r > 0.985 ? `rgba(240,160,90,${Math.min(1, a + 0.2)})` : `rgba(235,230,224,${a})`;
          const s = r > 0.6 ? SQ : SQ - 1.5;
          ctx!.fillRect(x + (CELL - s) / 2, y + (CELL - s) / 2, s, s);
        }
      }
    }

    const host = canvas.parentElement!;
    const onMove = (e: PointerEvent) => {
      const r = canvas.getBoundingClientRect();
      mouse.x = e.clientX - r.left; mouse.y = e.clientY - r.top;
    };
    const onLeave = () => { mouse.x = mouse.y = -9999; };
    host.addEventListener("pointermove", onMove);
    host.addEventListener("pointerleave", onLeave);
    const io = new IntersectionObserver(([e]) => { visible = e.isIntersecting; });
    io.observe(canvas);
    window.addEventListener("resize", resize);
    resize();
    raf = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(raf);
      io.disconnect();
      window.removeEventListener("resize", resize);
      host.removeEventListener("pointermove", onMove);
      host.removeEventListener("pointerleave", onLeave);
    };
  }, [kind]);

  return <canvas ref={ref} className="pixels" aria-hidden="true" />;
}
