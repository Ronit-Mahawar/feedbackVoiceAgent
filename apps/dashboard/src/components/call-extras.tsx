// The call page's recording, step-by-step timeline and extraction retry (D70).
import { RotateCw, TriangleAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Empty } from '@/components/bits'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { useApiBlob, useApiMutation, useApiQuery } from '@/lib/api'
import type { CallEvent, CallEvents } from '@/lib/types'
import { cn } from '@/lib/utils'

/** The recording (D63) is fetched with the login token, so it plays from a local object URL. */
export function RecordingPlayer({ callId }: { callId: string }) {
  const blob = useApiBlob()
  const [url, setUrl] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let made: string | null = null
    blob(`/api/calls/${encodeURIComponent(callId)}/audio`)
      .then((b) => { made = URL.createObjectURL(b); setUrl(made) })
      .catch(() => setFailed(true))
    return () => { if (made) URL.revokeObjectURL(made) }
  }, [blob, callId])
  if (failed) return <p className="text-sm text-muted-foreground">The recording couldn't be loaded.</p>
  if (!url) return <Skeleton className="h-10 w-full" />
  return (
    <div className="space-y-1.5">
      <audio controls src={url} className="w-full" preload="metadata" />
      <p className="text-xs text-muted-foreground">Left channel: the customer, as the agent heard them. Right channel: the agent.</p>
    </div>
  )
}

/** Why an extraction failed, in plain words, from the provider's error text. */
export function extractionReason(error: string | null | undefined): string {
  const e = (error ?? '').toLowerCase()
  if (e.includes('402') || e.includes('credits') || e.includes('billing')) {
    return "The extraction model's account has run out of credit. Top it up, then retry."
  }
  if (e.includes('429') || e.includes('rate') || e.includes('quota')) return 'The extraction model was rate-limited. Retry in a minute.'
  if (e.includes('503') || e.includes('overloaded') || e.includes('unavailable')) return 'The extraction model was overloaded. Retry in a minute.'
  if (e.includes('api key') || e.includes('401') || e.includes('403')) return "The extraction model's API key was refused."
  return 'The extraction model returned an error.'
}

export function ExtractionFailed({ callId, error }: { callId: string; error: string | null }) {
  const retry = useApiMutation<void, { status: string }>('POST', () => `/api/calls/${encodeURIComponent(callId)}/extract`)
  return (
    <Alert variant="destructive">
      <TriangleAlert className="size-4" />
      <AlertTitle>Feedback wasn't extracted from this call</AlertTitle>
      <AlertDescription className="space-y-2">
        <p>{extractionReason(error)}</p>
        {error && <details className="text-xs"><summary className="cursor-pointer">Error details</summary><code className="break-all">{error}</code></details>}
        <Button size="sm" variant="outline" disabled={retry.isPending}
          onClick={() => retry.mutate(undefined, {
            onSuccess: (r) => toast.success(r.status === 'done' ? 'Feedback extracted.' : `Extraction ${r.status}.`),
            onError: (e) => toast.error(`Still failing: ${extractionReason(e.message)}`),
          })}>
          <RotateCw className={cn('size-3.5', retry.isPending && 'animate-spin')} />
          {retry.isPending ? 'Extracting…' : 'Retry extraction'}
        </Button>
      </AlertDescription>
    </Alert>
  )
}

const clock = (t: number) => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, '0')}`

function describe(e: CallEvent): { who: 'you' | 'agent' | 'system'; text: string } | null {
  const s = (k: string) => String(e[k] ?? '')
  switch (e.kind) {
    case 'stt_final': return { who: 'you', text: `Heard: “${s('text')}”` }
    case 'turn_stop': return { who: 'system', text: `Customer's turn ended (${s('by')})` }
    case 'score': return { who: 'system', text: `Smart Turn ${Number(e.probability).toFixed(2)} → ${e.finished ? 'finished' : 'waiting'}` }
    case 'llm_out': return e.text ? { who: 'agent', text: `LLM: “${s('text')}”${e.first_token_s != null ? ` · first token ${Number(e.first_token_s).toFixed(2)} s` : ''}` } : null
    case 'tool': return { who: 'agent', text: `Tool ${s('name')}` }
    case 'bot_start': return { who: 'agent', text: 'Agent starts speaking' }
    case 'turn_start': return { who: 'you', text: 'Customer starts talking' }
    case 'note': return { who: 'system', text: s('text') }
    case 'error': return { who: 'system', text: `Error: ${s('error')}` }
    default: return null
  }
}

/** The rows worth showing. Pipecat sends an interruption every time the customer's turn starts;
 *  it only cut the agent off if the agent was speaking then. */
function timelineRows(events: CallEvent[]) {
  const rows: { e: CallEvent; d: NonNullable<ReturnType<typeof describe>> }[] = []
  let speaking = false
  for (const e of events) {
    if (e.kind === 'bot_start') speaking = true
    if (e.kind === 'bot_stop') speaking = false
    const d = e.kind === 'interrupt'
      ? (speaking ? { who: 'system' as const, text: 'Customer cut the agent off' } : null)
      : describe(e)
    if (d) rows.push({ e, d })
  }
  return rows
}

/** The call step by step (D66): what was heard, decided, asked and said, with each reply's time. */
export function CallTimeline({ callId }: { callId: string }) {
  const { data, isPending, error } = useApiQuery<CallEvents>(`/api/calls/${encodeURIComponent(callId)}/events`)
  if (isPending) return <Skeleton className="h-64 w-full" />
  if (error) return <Empty>No step-by-step record for this call.</Empty>
  const latencyAt = (t: number) => data.latency.find((r) => Math.abs(r.t - t) < 0.5)
  const rows = timelineRows(data.events)
  return (
    <ol className="space-y-1 text-sm">
      {rows.map(({ e, d }, i) => {
        const lat = e.kind === 'bot_start' ? latencyAt(e.t) : undefined
        return (
          <li key={i} className="grid grid-cols-[4rem_1fr] gap-3">
            <span className="pt-0.5 font-mono text-xs text-muted-foreground tabular-nums">{clock(e.t)}</span>
            <span className={cn(d!.who === 'system' && 'text-muted-foreground', d!.who === 'agent' && 'text-foreground', d!.who === 'you' && 'font-medium')}>
              {d!.text}
              {lat && <span className="ml-2 rounded bg-muted px-1.5 py-0.5 font-mono text-xs">reply in {(lat.total_ms / 1000).toFixed(2)} s</span>}
            </span>
          </li>
        )
      })}
    </ol>
  )
}
