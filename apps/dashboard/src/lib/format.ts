// Same labels and durations as the Jinja filters in web/app.py.
export const label = (s: string | null | undefined) => {
  const t = (s || '-').replaceAll('_', ' ')
  return t.charAt(0).toUpperCase() + t.slice(1)
}

export const duration = (s: number | null) =>
  s == null ? '-' : s >= 60 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s` : `${s}s`

export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

/** A stored time ("2026-12-10 20:34:05", UTC, like SQLite's datetime('now')) in the viewer's own
 *  time zone, as "2026-12-11 02:04" (D70). Text that isn't such a time comes back unchanged. */
export const localTime = (utc: string | null | undefined) => {
  if (!utc) return '-'
  const d = new Date(`${utc.replace(' ', 'T')}Z`)
  if (Number.isNaN(d.getTime())) return utc
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
