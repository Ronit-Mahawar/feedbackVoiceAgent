// Every call in the workspace (D70): search, filters, paging and CSV export, like the call
// history pages of other voice-agent platforms. Filters live in the URL so a view can be shared.
import { Download, Search, TriangleAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { Empty, PageHeader, SentimentChip } from '@/components/bits'
import { AccessProblem, Loading } from '@/components/layout'
import { RangeFilter, ScopeFilter } from '@/components/scope-filter'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { saveBlob, useApiBlob, useApiQuery } from '@/lib/api'
import { duration, localTime } from '@/lib/format'
import type { CallRow, CallsResponse } from '@/lib/types'

const ANY = '__any__'
const SENTIMENTS: [string, string][] = [['positive', 'Positive'], ['neutral', 'Neutral'], ['mixed', 'Mixed'], ['negative', 'Negative']]
const STATUSES: [string, string][] = [['done', 'Extracted'], ['failed', 'Extraction failed'], ['skipped', 'No conversation'], ['pending', 'Waiting']]
const FILTER_KEYS = ['campaign', 'version', 'days', 'outcome', 'sentiment', 'status', 'search']

function useParam(key: string): [string | null, (v: string | null) => void] {
  const [params, setParams] = useSearchParams()
  return [params.get(key), (v) => {
    const p = new URLSearchParams(params)
    p.delete('page')
    if (v) p.set(key, v); else p.delete(key)
    setParams(p)
  }]
}

function FilterSelect({ param, label, options }: { param: string; label: string; options: [string, string][] }) {
  const [value, set] = useParam(param)
  return (
    <Select value={value ?? ANY} onValueChange={(v) => set(v === ANY ? null : v)}>
      <SelectTrigger className="w-44" aria-label={label}><SelectValue /></SelectTrigger>
      <SelectContent>
        <SelectItem value={ANY}>{`Any ${label.toLowerCase()}`}</SelectItem>
        {options.map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}
      </SelectContent>
    </Select>
  )
}

/** Search box: updates the URL a moment after typing stops, not on every key. */
function SearchBox() {
  const [value, set] = useParam('search')
  const [text, setText] = useState(value ?? '')
  useEffect(() => {
    const t = setTimeout(() => { if (text.trim() !== (value ?? '')) set(text.trim() || null) }, 350)
    return () => clearTimeout(t)
  }, [text]) // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="relative w-full sm:w-72">
      <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
      <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Search name, phone, product or summary"
        className="pl-8" aria-label="Search calls" />
    </div>
  )
}

function Summary({ c }: { c: CallRow }) {
  if (c.summary) return <span className="line-clamp-2">{c.summary}</span>
  if (c.extraction_status === 'failed') {
    return <span className="inline-flex items-center gap-1 text-destructive"><TriangleAlert className="size-3.5" />Extraction failed</span>
  }
  return <span className="text-muted-foreground">{c.extraction_status === 'skipped' ? 'No conversation to extract' : 'Waiting for extraction'}</span>
}

export function CallsPage() {
  const [params, setParams] = useSearchParams()
  const page = Math.max(1, Number(params.get('page') ?? 1))
  const query = new URLSearchParams()
  for (const k of FILTER_KEYS) { const v = params.get(k); if (v) query.set(k, v) }
  const filters = query.toString()
  query.set('page', String(page))
  const { data, error, isPending, isFetching } = useApiQuery<CallsResponse>(`/api/calls?${query}`, { keepPrevious: true })
  const blob = useApiBlob()
  const [exporting, setExporting] = useState(false)

  const exportCsv = async () => {
    setExporting(true)
    try {
      saveBlob(await blob(`/api/calls/export${filters ? `?${filters}` : ''}`), 'calls.csv')
    } catch (e) {
      toast.error(`Export failed: ${(e as Error).message}`)
    } finally {
      setExporting(false)
    }
  }
  const goTo = (n: number) => { const p = new URLSearchParams(params); p.set('page', String(n)); setParams(p) }

  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />
  const { calls, total, per_page: perPage, scope, outcomes } = data
  const first = total ? (page - 1) * perPage + 1 : 0
  const last = Math.min(page * perPage, total)
  const filtered = FILTER_KEYS.some((k) => params.get(k))

  return (
    <>
      <PageHeader title="Calls" sub="Every call your agent made: what happened, what the customer said, and what was extracted."
        actions={<Button variant="outline" onClick={exportCsv} disabled={exporting || !total}>
          <Download className="size-4" />{exporting ? 'Exporting…' : 'Export CSV'}</Button>} />

      <Card className="py-4">
        <CardContent className="flex flex-wrap items-center gap-3 px-4">
          <SearchBox />
          <ScopeFilter scope={scope} withVersion={false}>
            <RangeFilter />
            <FilterSelect param="outcome" label="Outcome" options={Object.entries(outcomes)} />
            <FilterSelect param="sentiment" label="Sentiment" options={SENTIMENTS} />
            <FilterSelect param="status" label="Status" options={STATUSES} />
          </ScopeFilter>
          {filtered && <Button variant="ghost" size="sm" onClick={() => setParams(new URLSearchParams())}>Clear filters</Button>}
        </CardContent>
      </Card>

      <Card className="py-0">
        <CardContent className="px-0">
          {calls.length ? (
            <Table>
              <TableHeader><TableRow>
                <TableHead className="pl-4">When</TableHead><TableHead>Customer</TableHead><TableHead>Outcome</TableHead>
                <TableHead>Sentiment</TableHead><TableHead className="text-right">Length</TableHead><TableHead className="pr-4">Summary</TableHead>
              </TableRow></TableHeader>
              <TableBody className={isFetching ? 'opacity-60 transition-opacity' : undefined}>
                {calls.map((c) => (
                  <TableRow key={c.id} className="align-top">
                    <TableCell className="pl-4 whitespace-nowrap">
                      <Link className="font-medium text-brand hover:underline" to={`/calls/${c.id}`}>{localTime(c.created_at)}</Link>
                      <div className="text-xs text-muted-foreground">{c.channel === 'webrtc' ? 'Browser' : c.channel}</div>
                    </TableCell>
                    <TableCell>{c.name}<div className="text-xs text-muted-foreground">{c.product}</div></TableCell>
                    <TableCell className="whitespace-nowrap">{c.outcome_label}
                      {c.callback_time && <div className="text-xs text-muted-foreground">call back: {c.callback_time}</div>}</TableCell>
                    <TableCell><SentimentChip s={c.overall_sentiment} /></TableCell>
                    <TableCell className="text-right tabular-nums">{duration(c.duration_s)}</TableCell>
                    <TableCell className="max-w-md pr-4 whitespace-normal">
                      <Summary c={c} />
                      <div className="mt-1 flex flex-wrap gap-1">
                        {(c.missed_must_ask ?? []).length > 0 &&
                          <Badge variant="outline" className="border-destructive/40 text-destructive">Missed: {c.missed_must_ask!.join(', ')}</Badge>}
                        {c.follow_up_needed ? <Badge variant="outline">Follow up</Badge> : null}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          ) : (
            <div className="p-6">
              <Empty>{filtered ? 'No calls match these filters.' : <>No calls yet. Try one from <Link className="text-brand hover:underline" to="/talk">Test call</Link>.</>}</Empty>
            </div>
          )}
        </CardContent>
      </Card>

      {total > 0 && (
        <div className="flex items-center justify-between text-sm text-muted-foreground">
          <span>{first}–{last} of {total} calls</span>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => goTo(page - 1)}>Previous</Button>
            <Button variant="outline" size="sm" disabled={last >= total} onClick={() => goTo(page + 1)}>Next</Button>
          </div>
        </div>
      )}
    </>
  )
}
