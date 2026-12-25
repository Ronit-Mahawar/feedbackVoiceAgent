import { Fragment } from 'react'
import { Link, useParams } from 'react-router'
import { Empty, PageHeader, Panel, Quote, SectionTitle, SentimentChip, SeverityMark } from '@/components/bits'
import { CallTimeline, ExtractionFailed, RecordingPlayer } from '@/components/call-extras'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { duration, label, localTime, plural } from '@/lib/format'
import { AccessProblem, Loading } from '@/components/layout'
import { TicketStatus } from '@/components/ticket-status'
import { Badge } from '@/components/ui/badge'
import { useApiQuery } from '@/lib/api'
import type { CallContext, CallDetail } from '@/lib/types'
import { cn } from '@/lib/utils'

function Facts({ rows }: { rows: [string, React.ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2 text-sm">
      {rows.map(([k, v]) => <Fragment key={k}><dt className="text-muted-foreground">{k}</dt><dd>{v}</dd></Fragment>)}
    </dl>
  )
}

export function CallPage() {
  const { id = '' } = useParams()
  const { data: call, error, isPending } = useApiQuery<CallDetail>(`/api/calls/${encodeURIComponent(id)}`)
  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />
  const fb = call.feedback
  const agent = `${call.cv?.agent_name ?? 'Agent'} (agent)`

  return (
    <>
      <PageHeader
        back={<Link to="/calls" className="text-sm text-brand hover:underline">← All calls</Link>}
        title={call.name}
        sub={<>
          {call.product} · {localTime(call.created_at)} · {call.channel === 'webrtc' ? 'browser' : call.channel} · {duration(call.duration_s)}
          {call.cv && <> · <Link className="text-brand hover:underline" to={`/campaigns/${call.cv.campaign_id}`}>{call.cv.name}</Link> v{call.cv.version}</>}
        </>}
        actions={<Badge variant="outline" className="text-sm">{call.outcome_label}{call.callback_time && ` · call back ${call.callback_time}`}</Badge>}
      />

      {call.extraction_status === 'failed' && <ExtractionFailed callId={call.id} error={call.extraction_error} />}

      {call.has_audio && (
        <Panel title="Recording"><RecordingPlayer callId={call.id} /></Panel>
      )}

      <div className="grid gap-6 lg:grid-cols-12">
        <Panel className="lg:col-span-7" title="Conversation" sub="What was said, or every step with its timing">
          <Tabs defaultValue="transcript">
            <TabsList>
              <TabsTrigger value="transcript">Transcript</TabsTrigger>
              <TabsTrigger value="timeline" disabled={!call.has_events}>Step by step</TabsTrigger>
            </TabsList>
            <TabsContent value="timeline">{call.has_events && <CallTimeline callId={call.id} />}</TabsContent>
            <TabsContent value="transcript">
          {call.turns.length ? (
            <div className="space-y-2">
              {call.turns.map((t, i) => (
                // Customer speech is untrusted: it is only ever rendered as text, never as HTML.
                <div key={i} className={cn('rounded-lg px-3 py-2 text-sm',
                  t.speaker === 'agent' && 'mr-12 bg-muted',
                  t.speaker === 'customer' && 'ml-12 border',
                  t.speaker === 'system' && 'text-center text-xs text-muted-foreground')}>
                  {t.speaker !== 'system' && (
                    <span className="mb-0.5 block font-mono text-[11px] tracking-wide text-muted-foreground uppercase">
                      {t.speaker === 'agent' ? agent : call.name}
                    </span>
                  )}
                  {t.text}
                </div>
              ))}
            </div>
          ) : <Empty>Nothing was said on this call.</Empty>}
            </TabsContent>
          </Tabs>
        </Panel>

        <Panel className="lg:col-span-5" title="Extracted feedback"
          sub={fb ? <>{fb.model} · {localTime(fb.extracted_at)}{fb.dropped_quotes > 0 && ` · ${plural(fb.dropped_quotes, 'unverifiable quote')} removed`}</>
            : `Extraction ${call.extraction_status}`}>
          {fb ? (
            <>
              <p className="mb-4 text-sm">{fb.summary}</p>
              {call.missed_must_ask && call.missed_must_ask.length > 0 && (
                <p className="mb-4 rounded-md border border-destructive/40 bg-destructive/5 p-2 text-sm">
                  <strong>Missed must-ask:</strong> {call.missed_must_ask.join(', ')}. The campaign marks {call.missed_must_ask.length === 1 ? 'it' : 'them'} as must ask, but nothing about {call.missed_must_ask.length === 1 ? 'it' : 'them'} was extracted from this call.
                </p>
              )}
              <Facts rows={[
                ['Sentiment', <SentimentChip key="s" s={fb.overall_sentiment} />],
                ['Rating', fb.overall_rating != null ? `${fb.overall_rating} / 10` : 'Not stated'],
                ['Recommend', label(fb.would_recommend)],
                ['Depth', label(fb.feedback_depth)],
                ['Language', fb.languages.map((l) => label(l)).join(', ') || '-'],
                ...(fb.follow_up_needed ? [['Follow up', <><strong>Needed</strong> · {fb.follow_up_reason}</>] as [string, React.ReactNode]] : []),
              ]} />
              {fb.topics.length > 0 && <>
                <SectionTitle>Topics</SectionTitle>
                <div className="space-y-3">
                  {fb.topics.map((t, i) => (
                    <div key={i} className="text-sm">
                      <div className="flex items-center gap-2"><strong>{t.label}</strong><SentimentChip s={t.sentiment} /></div>
                      <div>{t.summary}</div>
                      {t.quote && <Quote>{t.quote}</Quote>}
                    </div>
                  ))}
                </div>
              </>}
              {fb.issues.length > 0 && <>
                <SectionTitle>Issues</SectionTitle>
                <ul className="space-y-2 text-sm">
                  {fb.issues.map((i, k) => (
                    <li key={k} className="grid grid-cols-[6rem_1fr] gap-2"><SeverityMark level={i.severity} />
                      <span>{i.description}{i.resolved ? <span className="text-muted-foreground"> (resolved)</span> : null}</span></li>
                  ))}
                </ul>
              </>}
              {fb.triggers_hit.length > 0 && <>
                <SectionTitle>Escalation triggers matched</SectionTitle>
                {fb.triggers_hit.map((h, k) => (
                  <div key={k} className="mb-3 text-sm"><Badge variant="outline">{h.trigger}</Badge> {h.summary}<Quote>{h.quote}</Quote></div>
                ))}
              </>}
              {fb.suggestions.length > 0 && <>
                <SectionTitle>Suggestions</SectionTitle>
                <ul className="list-disc space-y-1 pl-5 text-sm">{fb.suggestions.map((s, k) => <li key={k}>{s}</li>)}</ul>
              </>}
            </>
          ) : <Empty>{call.extraction_status === 'failed' ? 'Not extracted yet: see the message above.'
            : call.extraction_status === 'skipped' ? 'No conversation to extract (the customer gave no feedback).'
            : 'No feedback extracted for this call.'}</Empty>}

          {call.escalations.length > 0 && <>
            <SectionTitle>Escalations</SectionTitle>
            <div className="space-y-2 text-sm">
              {call.escalations.map((e) => (
                <div key={e.ticket} className="grid grid-cols-[6rem_5rem_1fr_auto] items-center gap-2">
                  <span><strong>{e.ticket}</strong><div className="text-xs text-muted-foreground">{e.source === 'post_call' ? 'post-call' : 'live'}</div></span>
                  <SeverityMark level={e.severity} />
                  <span>{e.issue}</span>
                  <TicketStatus t={e} />
                </div>
              ))}
            </div>
          </>}

          {call.context && <AgentKnew ctx={call.context} />}

          {call.latency && <>
            <SectionTitle>Response latency</SectionTitle>
            <Facts rows={[['Median', `${call.latency.median} ms`], ['p90', `${call.latency.p90} ms`],
              ['Slowest', `${call.latency.max} ms`], ['Replies', call.latency.n]]} />
          </>}
        </Panel>
      </div>
    </>
  )
}

/** The company and product details this call ran with, kept even if they're edited later (D72). */
function AgentKnew({ ctx }: { ctx: CallContext }) {
  const p = ctx.product
  const parts = [p.issues.length && plural(p.issues.length, 'known issue'), p.faqs.length && plural(p.faqs.length, 'FAQ'),
    p.never.length && `${p.never.length} never-promise`].filter(Boolean).join(' · ')
  return <>
    <SectionTitle>What the agent was told</SectionTitle>
    <Facts rows={[
      ['Company', ctx.company ?? '-'],
      ['Agent', `${ctx.agent_name ?? '-'} · ${ctx.agent.gender} voice (${ctx.agent.voice})`],
      ['Product', ctx.product_name ?? 'Not linked to a product'],
      ['Product facts', p.description || parts ? <>{p.description}{parts && <div className="text-xs text-muted-foreground">{parts}</div>}</> : 'None'],
      ['Support contact', ctx.support_contact || '-'],
    ]} />
  </>
}
