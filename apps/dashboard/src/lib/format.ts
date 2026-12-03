// Same labels and durations as the Jinja filters in web/app.py.
export const label = (s: string | null | undefined) => {
  const t = (s || '-').replaceAll('_', ' ')
  return t.charAt(0).toUpperCase() + t.slice(1)
}

export const duration = (s: number | null) =>
  s == null ? '-' : s >= 60 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s` : `${s}s`

export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`
