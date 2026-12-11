import { Link } from 'react-router'
import { Empty, HBar, PageHeader, Panel, SentimentChip, SeverityMark } from '@/components/bits'
import { Check } from 'lucide-react'
import { useState } from 'react'
import { useSearchParams } from 'react-router'
import { duration, localTime, plural } from '@/lib/format'
import { AccessProblem, Loading } from '@/components/layout'
import { RangeFilter, ScopeFilter, useScopeQuery } from '@/components/scope-filter'
import { Card, CardContent } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useApiQuery } from '@/lib/api'
import type { Me, OverviewResponse } from '@/lib/types'
import { cn } from '@/lib/utils'

function Kpi({ label, value, note }: { label: string; value: React.ReactNode; note: React.ReactNode }) {
  return (
    <Card className="gap-1 py-4">
      <CardContent className="space-y-1 px-4">
        <div className="font-mono text-[11px] tracking-wider text-muted-foreground uppercase">{label}</div>
        <div className="font-heading text-3xl tabular-nums">{value}</div>
        <div className="text-xs text-muted-foreground">{note}</div>
      </CardContent>
    </Card>
  )
}

/** Getting started (D53, D70): the setup steps, ticked off from what the workspace really has.
 *  Shown until every step is done. */
function GetStarted({ setup }: { setup: Me['setup'] }) {
  const steps = [
    { to: '/campaigns', done: setup.campaigns > 0, label: 'Create a campaign',
      note: 'Your company, the agent (voice, tone, language), and the goals it should cover.' },
    { to: '/campaigns', done: setup.product_info, label: 'Describe your product',
      note: "On the campaign's Product tab, so the agent can answer customers' questions." },
    { to: '/customers', done: setup.customers > 0, label: 'Add customers who agreed to be called',
      note: 'One at a time or from a CSV. Only customers who consented can be called.' },
    { to: '/talk', done: setup.calls > 0, label: 'Make a test call',
      note: 'Play one of your customers in the browser. Results appear here a moment after the call.' },
  ]
  const done = steps.filter((s) => s.done).length
  return (
    <Panel title="Get your agent ready" sub={`${done} of ${steps.length} steps done. Your campaigns, customers and calls are only visible to you.`}>
      <div className="mb-4 h-1.5 overflow-hidden rounded-full bg-muted">
        <div className="h-full rounded-full bg-brand transition-all" style={{ width: `${(100 * done) / steps.length}%` }} />
      </div>
      <ol className="grid gap-4 sm:grid-cols-2">
        {steps.map((s, i) => (
          <li key={s.label} className="flex gap-3">
            <span className={cn('flex size-6 shrink-0 items-center justify-center rounded-full text-sm font-medium',
              s.done ? 'bg-pos text-white' : 'bg-brand/15 text-brand')}>
              {s.done ? <Check className="size-3.5" aria-label="Done" /> : i + 1}
            </span>
            <div><Link className={cn('font-medium hover:underline', s.done ? 'text-muted-foreground line-through' : 'text-brand')} to={s.to}>{s.label}</Link>
              <p className="text-sm text-muted-foreground">{s.note}</p></div>
          </li>
        ))}
      </ol>
    </Panel>
  )
}

/** Calls per day (D70): bars for all calls, the darker part the ones that gave feedback. Days
 *  without calls show as gaps, so a quiet week looks quiet. */
function CallsTrend({ perDay, days }: { perDay: OverviewResponse['per_day']; days: number | null }) {
  const [end] = useState(() => new Date())  // "today", fixed for the life of the page
  if (!perDay.length) return <Empty>No calls in this period.</Empty>
  const byDay = new Map(perDay.map((d) => [d.day, d]))
  const start = days ? new Date(end.getTime() - (days - 1) * 86_400_000) : new Date(`${perDay[0].day}T00:00:00Z`)
  const series: { day: string; calls: number; feedback: number }[] = []
  for (let t = Date.UTC(start.getUTCFullYear(), start.getUTCMonth(), start.getUTCDate()); t <= end.getTime() && series.length < 400; t += 86_400_000) {
    const day = new Date(t).toISOString().slice(0, 10)
    series.push(byDay.get(day) ?? { day, calls: 0, feedback: 0 })
  }
  const max = Math.max(1, ...series.map((d) => d.calls))
  return (
    <div>
      <div className="flex h-36 items-end gap-[2px]" role="img"
        aria-label={`Calls per day: ${perDay.map((d) => `${d.day} ${d.calls}`).join(', ')}`}>
        {series.map((d) => (
          <div key={d.day} className="group relative flex h-full flex-1 flex-col justify-end" title={`${d.day}: ${d.calls} calls, ${d.feedback} with feedback`}>
            <div className="w-full rounded-t-sm bg-pos/30" style={{ height: `${(100 * (d.calls - d.feedback)) / max}%` }} />
            <div className={cn('w-full bg-pos', d.calls - d.feedback === 0 && 'rounded-t-sm')} style={{ height: `${(100 * d.feedback) / max}%` }} />
          </div>
        ))}
      </div>
      <div className="mt-2 flex justify-between text-xs text-muted-foreground">
        <span>{series[0]?.day}</span><span>{series[series.length - 1]?.day}</span>
      </div>
      <div className="mt-2 flex gap-4 text-xs text-muted-foreground">
        <span className="flex items-center gap-1.5"><i className="size-2.5 rounded-sm bg-pos" />Gave feedback</span>
        <span className="flex items-center gap-1.5"><i className="size-2.5 rounded-sm bg-pos/30" />Other calls</span>
      </div>
    </div>
  )
}

const segColor = { positive: 'bg-pos text-white', middle: 'bg-mid text-foreground', negative: 'bg-neg text-white' }

export function OverviewPage() {
  const qs = useScopeQuery()
  const [params] = useSearchParams()
  const me = useApiQuery<Me>('/api/me')
  const { data, error, isPending, isPlaceholderData } = useApiQuery<OverviewResponse>(`/api/overview${qs}`, { keepPrevious: true })
  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />
  const { overview: ov, scope } = data
  const ex = ov.extraction
  const totalSentiment = data.sentiment_parts.reduce((a, p) => a + p.n, 0)
  const issueMax = Math.max(1, ...data.issue_categories.map((c) => c.open))
  const outcomeMax = Math.max(1, ...data.outcomes.map((o) => o.n))
  const escLink = `/escalations${scope.campaign ? `?campaign=${scope.campaign}` : ''}`

  const setup = me.data?.setup
  const setupLeft = setup && !(setup.campaigns && setup.product_info && setup.customers && setup.calls)
  if (!scope.campaigns.length) {
    return <>
      <PageHeader title="Welcome" sub="Set up your first campaign, then see what customers say here." />
      {setup && <GetStarted setup={setup} />}
    </>
  }
  const days = Number(params.get('days')) || null

  return (
    <>
      <PageHeader title="Overview" sub="What customers are saying across your calls, and what needs your attention." />
      {setupLeft && <GetStarted setup={setup} />}
      <ScopeFilter scope={scope}><RangeFilter /></ScopeFilter>

      <div className={cn('space-y-6 transition-opacity', isPlaceholderData && 'opacity-60')} aria-busy={isPlaceholderData}>
      <section className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
        <Kpi label="Calls" value={ov.calls}
          note={<>{ex.done ?? 0} extracted · {ex.skipped ?? 0} skipped{ex.failed ? ` · ${ex.failed} failed` : ''}</>} />
        <Kpi label="Gave feedback" value={`${ov.feedback_rate}%`} note={`${ov.with_feedback} of ${ov.calls} calls`} />
        <Kpi label="Average rating" value={ov.rating_avg ?? '-'} note={`out of 10 · stated in ${plural(ov.rating_n, 'call')}`} />
        <Kpi label="Would recommend" value={ov.recommend_yes_pct != null ? `${ov.recommend_yes_pct}%` : '-'}
          note={`of ${ov.recommend_asked} who were asked`} />
        <Kpi label="Open escalations" value={ov.open_escalations}
          note={<Link className="text-brand hover:underline" to={escLink}>View tickets</Link>} />
        <Kpi label="Callbacks requested" value={ov.pending_callbacks} note="customer was busy" />
      </section>

      <div className="grid gap-6 lg:grid-cols-12">
        <Panel className="lg:col-span-12" title="Calls per day" sub={days ? `Last ${days} days` : 'Since the first call'}>
          <CallsTrend perDay={data.per_day} days={days} />
        </Panel>

        <Panel className="lg:col-span-5" title="Overall sentiment" sub="Calls with extracted feedback">
          {totalSentiment ? (
            <>
              <div className="flex h-10 overflow-hidden rounded-md text-xs font-medium" role="img"
                aria-label={data.sentiment_parts.map((p) => `${p.label} ${p.n}`).join('; ')}>
                {data.sentiment_parts.filter((p) => p.n).map((p) => (
                  <div key={p.key} className={cn('flex items-center justify-center', segColor[p.key])} style={{ flex: p.n }}
                    title={`${p.label}: ${plural(p.n, 'call')} · ${p.pct}%`}>
                    {p.pct >= 12 && `${p.pct}%`}
                  </div>
                ))}
              </div>
              <Legend order={['positive', 'middle', 'negative']} />
            </>
          ) : <Empty>No extracted feedback yet.</Empty>}
        </Panel>

        <Panel className="lg:col-span-7" title="What customers talk about"
          sub="Mentions per topic, negative to the left and positive to the right">
          {data.topics.length ? (
            <div className="space-y-1.5">
              <div className="grid grid-cols-[9rem_1fr_1fr] text-xs text-muted-foreground">
                <span /><span className="pr-2 text-right">Negative</span><span className="pl-2">Positive</span>
              </div>
              {data.topics.map((t) => (
                <div key={t.label} className="grid grid-cols-[9rem_1fr_1fr] items-center text-sm">
                  <span className="truncate" title={t.label}>{t.label}</span>
                  <div className="flex h-4 justify-end border-r border-foreground/30">
                    {t.negative > 0 && <div className="rounded-l-sm bg-neg" style={{ width: `${t.w_neg}%` }} title={`${t.label}: ${t.negative} negative`} />}
                    {t.middle > 0 && <div className="bg-mid" style={{ width: `${t.w_mid}%` }} title={`${t.label}: ${t.middle} neutral or mixed`} />}
                  </div>
                  <div className="flex h-4">
                    {t.middle > 0 && <div className="bg-mid" style={{ width: `${t.w_mid}%` }} aria-hidden="true" />}
                    {t.positive > 0 && <div className="rounded-r-sm bg-pos" style={{ width: `${t.w_pos}%` }} title={`${t.label}: ${t.positive} positive`} />}
                  </div>
                </div>
              ))}
              <Legend />
            </div>
          ) : <Empty>No topics extracted yet.</Empty>}
        </Panel>

        <Panel className="lg:col-span-6" title="Open issues by topic" sub="Unresolved problems customers reported">
          {data.issue_categories.some((c) => c.open)
            ? data.issue_categories.filter((c) => c.open).map((c) => (
              <HBar key={c.label} name={c.label} value={c.open} max={issueMax}
                note={c.high ? <small className="text-muted-foreground"> ({c.high} high)</small> : null} />
            ))
            : <Empty>No open issues.</Empty>}
        </Panel>

        <Panel className="lg:col-span-6" title="Call outcomes" sub="How each call ended">
          {data.outcomes.length
            ? data.outcomes.map((o) => <HBar key={o.label} name={o.label} value={o.n} max={outcomeMax} />)
            : <Empty>No calls yet.</Empty>}
        </Panel>

        <Panel className="lg:col-span-12" title="Issues to act on" sub="Unresolved, most severe first">
          {data.open_issues.length ? (
            <Table>
              <TableHeader><TableRow>
                <TableHead>Severity</TableHead><TableHead>Issue</TableHead><TableHead>Topic</TableHead>
                <TableHead>Customer</TableHead><TableHead>Product</TableHead><TableHead>Call</TableHead>
              </TableRow></TableHeader>
              <TableBody>{data.open_issues.map((i, k) => (
                <TableRow key={k}>
                  <TableCell><SeverityMark level={i.severity} /></TableCell>
                  <TableCell className="whitespace-normal">{i.description}</TableCell>
                  <TableCell>{i.category_label}</TableCell>
                  <TableCell>{i.name}</TableCell>
                  <TableCell className="text-muted-foreground">{i.product}</TableCell>
                  <TableCell><Link className="text-brand hover:underline" to={`/calls/${i.call_id}`}>{localTime(i.created_at).slice(0, 10)}</Link></TableCell>
                </TableRow>
              ))}</TableBody>
            </Table>
          ) : <Empty>Nothing open.</Empty>}
        </Panel>

        {data.callbacks.length > 0 && (
          <Panel className="lg:col-span-12" title="Callbacks requested" sub="The customer was busy and asked to be called back">
            <Table>
              <TableHeader><TableRow><TableHead>Customer</TableHead><TableHead>Phone</TableHead><TableHead>Call back</TableHead><TableHead>Call</TableHead></TableRow></TableHeader>
              <TableBody>{data.callbacks.map((c) => (
                <TableRow key={c.call_id}>
                  <TableCell>{c.name}</TableCell>
                  <TableCell className="text-muted-foreground">{c.phone}</TableCell>
                  <TableCell>{c.callback_time}</TableCell>
                  <TableCell><Link className="text-brand hover:underline" to={`/calls/${c.call_id}`}>{localTime(c.created_at)}</Link></TableCell>
                </TableRow>
              ))}</TableBody>
            </Table>
          </Panel>
        )}

        <Panel className="lg:col-span-12" title="Recent calls" sub="The latest ten; every call, with search and filters, is on the Calls page"
          action={<Link className="text-sm text-brand hover:underline" to={`/calls${qs}`}>All calls →</Link>}>
          {data.calls.length ? (
            <Table>
              <TableHeader><TableRow>
                <TableHead>When</TableHead><TableHead>Customer</TableHead><TableHead>Outcome</TableHead><TableHead>Sentiment</TableHead>
                <TableHead className="text-right">Rating</TableHead><TableHead className="text-right">Length</TableHead><TableHead>Summary</TableHead>
              </TableRow></TableHeader>
              <TableBody>{data.calls.map((c) => (
                <TableRow key={c.id}>
                  <TableCell><Link className="text-brand hover:underline" to={`/calls/${c.id}`}>{localTime(c.created_at)}</Link></TableCell>
                  <TableCell>{c.name}<div className="text-xs text-muted-foreground">{c.product}</div></TableCell>
                  <TableCell>{c.outcome_label}{c.callback_time && <div className="text-xs text-muted-foreground">call back: {c.callback_time}</div>}</TableCell>
                  <TableCell><SentimentChip s={c.overall_sentiment} /></TableCell>
                  <TableCell className="text-right tabular-nums">{c.overall_rating ?? '-'}</TableCell>
                  <TableCell className="text-right tabular-nums">{duration(c.duration_s)}</TableCell>
                  <TableCell className="max-w-md truncate">
                    {c.summary ?? <span className="text-muted-foreground">
                      {c.extraction_status === 'skipped' ? 'No conversation to extract' : `Extraction ${c.extraction_status}`}</span>}
                  </TableCell>
                </TableRow>
              ))}</TableBody>
            </Table>
          ) : <Empty>No calls yet. Try one from <Link className="text-brand hover:underline" to="/talk">Test call</Link>.</Empty>}
        </Panel>
      </div>
      </div>
    </>
  )
}

const legendItems = {
  negative: ['bg-neg', 'Negative'],
  middle: ['bg-mid', 'Neutral or mixed'],
  positive: ['bg-pos', 'Positive'],
} as const

/** Legend in the same left-to-right order as the bars it explains. */
function Legend({ order = ['negative', 'middle', 'positive'] }: { order?: (keyof typeof legendItems)[] }) {
  return (
    <div className="mt-3 flex flex-wrap gap-4 text-xs text-muted-foreground">
      {order.map((k) => (
        <span key={k} className="flex items-center gap-1.5"><i className={cn('size-2.5 rounded-sm', legendItems[k][0])} />{legendItems[k][1]}</span>
      ))}
    </div>
  )
}
