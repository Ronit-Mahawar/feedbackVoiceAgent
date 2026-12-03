// Talk to the agent from the browser (decision.md D51). The API asks Pipecat Cloud for a
// Daily room with the bot in it; the browser joins that room. Signed-in users only.
import { PipecatClient } from '@pipecat-ai/client-js'
import {
  PipecatClientAudio, PipecatClientProvider, usePipecatClient, usePipecatClientTransportState,
  usePipecatConversation, type BotOutputText,
} from '@pipecat-ai/client-react'
import { DailyTransport } from '@pipecat-ai/daily-transport'
import { Mic, PhoneOff } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { Empty, Panel } from '@/components/bits'
import { AccessProblem, Loading } from '@/components/layout'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { ApiError, useApi, useApiQuery } from '@/lib/api'
import { cn } from '@/lib/utils'

interface TalkInfo {
  configured: boolean
  customers: { id: string; name: string; product: string | null; campaign_id: string | null }[]
}
interface Room { url: string; token: string; session_id: string | null }

export function TalkPage() {
  // One client for the page's lifetime; nothing touches the mic until a call starts.
  const [client] = useState(() => new PipecatClient({ transport: new DailyTransport(), enableMic: true, enableCam: false }))
  useEffect(() => () => { void client.disconnect() }, [client])
  return (
    <PipecatClientProvider client={client}>
      <Talk />
      <PipecatClientAudio />
    </PipecatClientProvider>
  )
}

const LIVE = new Set(['connected', 'ready'])
const BUSY = new Set(['initializing', 'initialized', 'authenticating', 'authenticated', 'connecting'])

function Talk() {
  const info = useApiQuery<TalkInfo>('/api/talk')
  const api = useApi()
  const client = usePipecatClient()
  const state = usePipecatClientTransportState()
  const [customer, setCustomer] = useState<string>()
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string>()
  const [startedAt, setStartedAt] = useState<number>()
  const live = LIVE.has(state)
  const busy = starting || BUSY.has(state)

  if (info.isPending) return <Loading />
  if (info.error) return <AccessProblem error={info.error} />
  const { configured, customers } = info.data
  const chosen = customer ?? customers[0]?.id

  async function start() {
    if (!client || !chosen) return
    setError(undefined)
    setStarting(true)
    try {
      const room = await api<Room>('/api/talk/start', { method: 'POST', body: { customer_id: chosen } })
      await client.connect({ url: room.url, token: room.token })
      setStartedAt(Date.now())
    } catch (e) {
      setError(e instanceof ApiError ? e.message
        : e instanceof Error && /permission|notallowed/i.test(e.name + e.message)
          ? 'The browser blocked the microphone. Allow it for this site and try again.'
          : `Couldn't connect: ${e instanceof Error ? e.message : String(e)}`)
      void client.disconnect()
    } finally {
      setStarting(false)
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-12">
      <Panel className="lg:col-span-5" title="Talk to the agent"
        sub="A real call over the browser, the same agent customers get. It's saved and extracted like any other call.">
        {!configured ? (
          <Alert>
            <AlertTitle>Browser calls are off</AlertTitle>
            <AlertDescription>
              <p>They need the bot on Pipecat Cloud and <code>PIPECAT_PUBLIC_KEY</code> set on the API (guide.md, Phase 6).</p>
              <p>Locally, run the bot and open <a className="text-brand underline" href="http://localhost:7860/client/">localhost:7860/client</a>.</p>
            </AlertDescription>
          </Alert>
        ) : !customers.length ? (
          <Empty>No customer has agreed to be called.</Empty>
        ) : (
          <div className="space-y-4">
            <div className="space-y-1.5">
              <label className="text-sm text-muted-foreground" htmlFor="talk-customer">The agent calls</label>
              <Select value={chosen} onValueChange={setCustomer} disabled={busy || live}>
                <SelectTrigger id="talk-customer" className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {customers.map((c) => (
                    <SelectItem key={c.id} value={c.id}>{c.name}{c.product ? ` · ${c.product}` : ''}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">You play this customer. The agent knows their order and past tickets.</p>
            </div>
            {live ? (
              <Button variant="destructive" className="w-full" onClick={() => void client?.disconnect()}>
                <PhoneOff /> Hang up
              </Button>
            ) : (
              <Button className="w-full" disabled={busy} onClick={() => void start()}>
                <Mic /> {busy ? 'Connecting… the agent can take a few seconds to start' : 'Start call'}
              </Button>
            )}
            <Status state={state} startedAt={live ? startedAt : undefined} />
            {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
            {state === 'disconnected' && startedAt && !error && (
              <p className="text-sm text-muted-foreground">
                Call ended. It shows up under <Link className="text-brand underline" to="/">Overview → Recent calls</Link> once the feedback is extracted (about 10 seconds).
              </p>
            )}
          </div>
        )}
      </Panel>
      <Panel className="lg:col-span-7" title="Live captions" sub="What the agent heard and said, as it happens.">
        <Captions />
      </Panel>
    </div>
  )
}

function Status({ state, startedAt }: { state: string; startedAt?: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!startedAt) return
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [startedAt])
  const s = startedAt ? Math.max(0, Math.floor((now - startedAt) / 1000)) : 0
  const live = LIVE.has(state)
  return (
    <p className="flex items-center gap-2 text-sm text-muted-foreground" aria-live="polite">
      <span className={cn('size-2 rounded-full', live ? 'bg-pos' : state === 'error' ? 'bg-neg' : 'bg-muted-foreground/40')} />
      {live ? `On the call · ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : state === 'error' ? 'Connection error' : state === 'disconnected' ? 'Not connected' : 'Connecting…'}
    </p>
  )
}

function partText(t: unknown): string {
  if (typeof t === 'string') return t
  if (t && typeof t === 'object' && 'spoken' in t) {
    const b = t as BotOutputText
    return `${b.spoken}${b.unspoken}`
  }
  return ''
}

function Captions() {
  const { messages } = usePipecatConversation()
  const end = useRef<HTMLDivElement>(null)
  const shown = messages.filter((m) => m.role === 'user' || m.role === 'assistant')
  useEffect(() => { end.current?.scrollIntoView({ block: 'nearest' }) }, [shown.length])
  if (!shown.length) return <Empty>Captions appear here once the call starts.</Empty>
  return (
    <div className="max-h-[28rem] space-y-2 overflow-y-auto pr-1 text-sm">
      {shown.map((m, i) => (
        <div key={`${m.createdAt}-${i}`} className={cn('max-w-[85%] rounded-lg px-3 py-2',
          m.role === 'assistant' ? 'bg-muted' : 'ml-auto bg-brand/10')}>
          <div className="mb-0.5 text-xs text-muted-foreground">{m.role === 'assistant' ? 'Agent' : 'You'}</div>
          {m.parts.map((p) => partText(p.text)).join(' ')}
        </div>
      ))}
      <div ref={end} />
    </div>
  )
}
