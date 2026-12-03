import { Link, useSearchParams } from 'react-router'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import type { Scope } from '@/lib/types'

const ALL = '__all__'

/** Campaign (and optionally version) filter, kept in the URL like the Jinja pages' ?campaign=&version=. */
export function ScopeFilter({ scope, withVersion = true }: { scope: Scope; withVersion?: boolean }) {
  const [, setParams] = useSearchParams()
  const set = (campaign: string | null, version: number | null) => {
    const p = new URLSearchParams()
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
    </div>
  )
}

/** The current ?campaign=&version= as an API query string. */
export function useScopeQuery(withVersion = true) {
  const [params] = useSearchParams()
  const p = new URLSearchParams()
  const c = params.get('campaign')
  const v = params.get('version')
  if (c) p.set('campaign', c)
  if (c && v && withVersion) p.set('version', v)
  const s = p.toString()
  return s ? `?${s}` : ''
}
