import { Link } from 'react-router'
import { Empty, HBar, Panel, SentimentChip, SeverityMark } from '@/components/bits'
import { duration, plural } from '@/lib/format'
import { AccessProblem, Loading } from '@/components/layout'
import { ScopeFilter, useScopeQuery } from '@/components/scope-filter'
import { Card, CardContent } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useApiQuery } from '@/lib/api'
import type { OverviewResponse } from '@/lib/types'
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

/** A new workspace (D53): nothing to show yet, so say how to get the first results. */
function GetStarted() {
  const steps = [
    { to: '/campaigns', label: 'Create a campaign', note: 'Your company name, what the agent should learn, and when it should escalate.' },
    { to: '/customers', label: 'Add customers', note: 'One at a time or from a CSV. Only those who agreed to be called can be called.' },
    { to: '/talk', label: 'Make a call', note: 'Play one of your customers in the browser. The results show up here.' },
  ]
  return (
    <Panel title="Welcome to your workspace" sub="Your campaigns, customers and calls are only visible to you.">
      <ol className="space-y-4">
        {steps.map((s, i) => (
          <li key={s.to} className="flex gap-3">
            <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-brand/15 text-sm font-medium text-brand">{i + 1}</span>
            <div><Link className="font-medium text-brand hover:underline" to={s.to}>{s.label}</Link>
              <p className="text-sm text-muted-foreground">{s.note}</p></div>
          </li>
        ))}
      </ol>
    </Panel>
  )
}

const segColor = { positive: 'bg-pos text-white', middle: 'bg-mid text-foreground', negative: 'bg-neg text-white' }

export function OverviewPage() {
  const qs = useScopeQuery()
  const { data, error, isPending } = useApiQuery<OverviewResponse>(`/api/overview${qs}`)
  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />
  const { overview: ov, scope } = data
  const ex = ov.extraction
  const totalSentiment = data.sentiment_parts.reduce((a, p) => a + p.n, 0)
  const issueMax = Math.max(1, ...data.issue_categories.map((c) => c.open))
  const outcomeMax = Math.max(1, ...data.outcomes.map((o) => o.n))
  const escLink = `/escalations${scope.campaign ? `?campaign=${scope.campaign}` : ''}`

  if (!scope.campaigns.length) return <GetStarted />

  return (
    <>
      <ScopeFilter scope={scope} />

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
                  <TableCell><Link className="text-brand hover:underline" to={`/calls/${i.call_id}`}>{i.created_at.slice(0, 10)}</Link></TableCell>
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
                  <TableCell><Link className="text-brand hover:underline" to={`/calls/${c.call_id}`}>{c.created_at.slice(0, 16)}</Link></TableCell>
                </TableRow>
              ))}</TableBody>
            </Table>
          </Panel>
        )}

        <Panel className="lg:col-span-12" title="Recent calls" sub="Click a call to read the transcript and its extracted feedback">
          {data.calls.length ? (
            <Table>
              <TableHeader><TableRow>
                <TableHead>When</TableHead><TableHead>Customer</TableHead><TableHead>Outcome</TableHead><TableHead>Sentiment</TableHead>
                <TableHead className="text-right">Rating</TableHead><TableHead className="text-right">Length</TableHead><TableHead>Summary</TableHead>
              </TableRow></TableHeader>
              <TableBody>{data.calls.map((c) => (
                <TableRow key={c.id}>
                  <TableCell><Link className="text-brand hover:underline" to={`/calls/${c.id}`}>{c.created_at.slice(0, 16)}</Link></TableCell>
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
          ) : <Empty>No calls yet. Make one with <code>python agent/textchat.py</code>.</Empty>}
        </Panel>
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
