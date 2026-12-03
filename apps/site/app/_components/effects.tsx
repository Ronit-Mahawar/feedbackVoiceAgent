"use client";
// Animated waveform bars, the nav border once scrolled, and reveal-on-scroll.
import { useEffect, useRef } from "react";

export function Waveform({ dark = false, seed }: { dark?: boolean; seed: number }) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const N = dark ? 46 : 54;
    const base = Array.from({ length: N }, (_, i) =>
      0.2 + 0.8 * Math.abs(Math.sin(i * 0.37 + seed) * Math.cos(i * 0.13 + seed * 2)));
    el.replaceChildren();
    const bars = base.map(() => el.appendChild(document.createElement("span")));
    let head = 0.42, tick = 0;
    function step() {
      tick++;
      head = (head + 0.006) % 1;
      el!.style.setProperty("--head", (head * 100).toFixed(1) + "%");
      bars.forEach((b, i) => {
        const jitter = reduceMotion ? 1 : 0.75 + 0.25 * Math.sin(tick * 0.5 + i * 1.7);
        b.style.height = Math.max(8, base[i] * jitter * 100) + "%";
        b.classList.toggle("past", i / N < head);
      });
    }
    step();
    const timer = reduceMotion ? 0 : window.setInterval(step, 140);
    return () => window.clearInterval(timer);
  }, [dark, seed]);

  return <div ref={ref} className={dark ? "wave wave-dark" : "wave"} aria-hidden="true" />;
}

const REVEAL = ".stats, .split-head, .moments, .compare, .steps, .dash, .hood";

export function ScrollEffects() {
  useEffect(() => {
    const nav = document.getElementById("nav");
    const onScroll = () => nav?.classList.toggle("scrolled", window.scrollY > 10);
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();

    const io = new IntersectionObserver((entries) => {
      entries.forEach((e) => {
        if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
      });
    }, { threshold: 0.12 });
    document.querySelectorAll(REVEAL).forEach((el) => { el.classList.add("reveal"); io.observe(el); });
    return () => { window.removeEventListener("scroll", onScroll); io.disconnect(); };
  }, []);
  return null;
}
