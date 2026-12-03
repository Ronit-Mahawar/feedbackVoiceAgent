"use client";
// "Talk to Charcha" and dashboard buttons. Before leaving the page they check the server is
// running; if it isn't, a dialog says how to start it instead of a "can't connect" page.
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";

export type Target = "demo" | "dashboard";

const targets: Record<Target, { url: string; name: string; newTab: boolean; cmd: string; note: string }> = {
  demo: {
    url: process.env.NEXT_PUBLIC_DEMO_URL || "http://localhost:7860/client/",
    name: "Voice demo",
    newTab: true,
    cmd: "uv run python agent/bot.py",
    note: "It needs the speech and model keys in .env. Use Chrome and allow the microphone when asked.",
  },
  dashboard: {
    url: process.env.NEXT_PUBLIC_DASHBOARD_URL || "http://localhost:5173/",
    name: "Dashboard",
    newTab: false,
    cmd: "pnpm dev:app   (and the API: uv run python -m web)",
    note: "Sign in with an email on ALLOWED_EMAILS. Setup steps are in guide.md.",
  },
};

type State = Partial<Record<Target, boolean>>; // true = answered, false = not reachable

const Ctx = createContext<{ state: State; open: (t: Target) => void } | null>(null);

async function probe(url: string) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 2500);
  try {
    await fetch(url, { mode: "no-cors", cache: "no-store", signal: ctl.signal }); // opaque, but resolves only if something answered
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

function go(t: Target) {
  const { url, newTab } = targets[t];
  if (newTab) window.open(url, "_blank", "noopener");
  else window.location.href = url;
}

export function DemoProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<State>({});
  const [offline, setOffline] = useState<Target | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  const check = useCallback(async (t: Target) => {
    const up = await probe(targets[t].url);
    setState((s) => ({ ...s, [t]: up }));
    return up;
  }, []);

  useEffect(() => {
    check("demo");
    check("dashboard");
    const onFocus = () => check("demo"); // started it in a terminal? pick that up
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [check]);

  useEffect(() => {
    if (offline && !dialog.current?.open) dialog.current?.showModal();
  }, [offline]);

  const open = useCallback(async (t: Target) => {
    if (await check(t)) go(t);
    else setOffline(t);
  }, [check]);

  // Re-check with the dialog still open: closing it first would race its async `close` event.
  const [retrying, setRetrying] = useState(false);
  const [stillDown, setStillDown] = useState(false);
  const retry = async () => {
    if (!offline) return;
    setRetrying(true);
    const up = await check(offline);
    setRetrying(false);
    setStillDown(!up);
    if (up) {
      dialog.current?.close();
      go(offline);
    }
  };
  const t = offline ? targets[offline] : null;

  return (
    <Ctx.Provider value={{ state, open }}>
      {children}
      <dialog className="offline" ref={dialog} onClose={() => { setOffline(null); setStillDown(false); }}>
        {t && (
          <form method="dialog">
            <span className="mono label"><i className="dot" /><span>{t.name}</span> is offline</span>
            <h3 className="serif">Start it, then try again</h3>
            <p className="muted">Run this from the project folder:</p>
            <pre><code>{t.cmd}</code></pre>
            <p className="muted small">{t.note}</p>
            {stillDown && <p className="small" role="status">Still not answering. Check the terminal for errors.</p>}
            <div className="dialog-actions">
              <a className="open-anyway small" href={t.url} target={t.newTab ? "_blank" : undefined}
                rel="noopener" onClick={() => dialog.current?.close()}>Open anyway</a>
              <button className="btn btn-outline" value="cancel">Close</button>
              <button className="btn btn-dark" type="button" onClick={retry} disabled={retrying}>
                {retrying ? "Checking…" : "Try again"}
              </button>
            </div>
          </form>
        )}
      </dialog>
    </Ctx.Provider>
  );
}

export function DemoLink({ to, className, children }: { to: Target; className?: string; children: React.ReactNode }) {
  const ctx = useContext(Ctx);
  const t = targets[to];
  return (
    <a href={t.url} className={className} target={t.newTab ? "_blank" : undefined} rel={t.newTab ? "noopener" : undefined}
      onClick={(e) => {
        if (!ctx || ctx.state[to] === true) return; // known to be up: plain navigation
        e.preventDefault();
        ctx.open(to);
      }}>
      {children}
    </a>
  );
}

export function DemoStatus() {
  const up = useContext(Ctx)?.state.demo;
  if (up === undefined) return null;
  return (
    <p className={`demo-status ${up ? "up" : "down"}`}>
      <i />
      <span>
        {up
          ? <>Voice demo is running. Click <b>Talk to Charcha</b> and allow the mic.</>
          : <>Voice demo is offline. Start it with <code>uv run python agent/bot.py</code></>}
      </span>
    </p>
  );
}
