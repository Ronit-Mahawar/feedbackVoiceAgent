import { Link, useSearchParams } from 'react-router'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import type { Scope } from '@/lib/types'

const ALL = '__all__'

/** Campaign (and optionally version) filter, kept in the URL like the Jinja pages' ?campaign=&version=. */
export function ScopeFilter({ scope, withVersion = true, children }: {
  scope: Scope; withVersion?: boolean; children?: React.ReactNode
}) {
  const [params, setParams] = useSearchParams()
  const set = (campaign: string | null, version: number | null) => {
    const p = new URLSearchParams(params)  // keep the date range and other filters (D70)
    p.delete('campaign'); p.delete('version'); p.delete('page')
    if (campaign) p.set('campaign', campaign)
    if (campaign && version) p.set('version', String(version))
    setParams(p)
  }
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm">
      <span className="text-muted-foreground">Campaign</span>
      <Select value={scope.campaign ?? ALL} onValueChange={(v) => set(v === ALL ? null : v, null)}>
        <SelectTrigger className="w-56" aria-label="Campaign"><SelectValue /></SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL}>All campaigns</SelectItem>
          {scope.campaigns.map((c) => <SelectItem key={c.id} value={c.id}>{c.name}</SelectItem>)}
        </SelectContent>
      </Select>
      {withVersion && scope.campaign && (
        <>
          <span className="text-muted-foreground">Version</span>
          <Select value={scope.version ? String(scope.version) : ALL}
            onValueChange={(v) => set(scope.campaign, v === ALL ? null : Number(v))}>
            <SelectTrigger className="w-44" aria-label="Version"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All versions</SelectItem>
              {scope.versions.map((v) => (
                <SelectItem key={v.version} value={String(v.version)}>v{v.version} · {v.calls} call{v.calls === 1 ? '' : 's'}</SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Link className="text-brand underline-offset-4 hover:underline" to={`/campaigns/${scope.campaign}`}>Edit campaign</Link>
        </>
      )}
      {children}
    </div>
  )
}

export const RANGES: [string, string][] = [['7', 'Last 7 days'], ['30', 'Last 30 days'], ['90', 'Last 90 days'], [ALL, 'All time']]

/** Date range (D70), kept in the URL as ?days=7|30|90; none means all time. */
export function RangeFilter() {
  const [params, setParams] = useSearchParams()
  return (
    <Select value={params.get('days') ?? ALL} onValueChange={(v) => {
      const p = new URLSearchParams(params)
      p.delete('page')
      if (v === ALL) p.delete('days'); else p.set('days', v)
      setParams(p)
    }}>
      <SelectTrigger className="w-40" aria-label="Date range"><SelectValue /></SelectTrigger>
      <SelectContent>{RANGES.map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}</SelectContent>
    </Select>
  )
}

/** The current ?campaign=&version= as an API query string. */
export function useScopeQuery(withVersion = true) {
  const [params] = useSearchParams()
  const p = new URLSearchParams()
  const c = params.get('campaign')
  const v = params.get('version')
  const d = params.get('days')
  if (c) p.set('campaign', c)
  if (c && v && withVersion) p.set('version', v)
  if (d) p.set('days', d)
  const s = p.toString()
  return s ? `?${s}` : ''
}
