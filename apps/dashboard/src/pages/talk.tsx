// Talk to the agent from the browser (decision.md D51, D53, D75). Signed-in users only, and only
// their own consented customers. Three ways, chosen by the API:
// - server: the voice server (agent/phone.py) creates a Daily room with the agent in it (D75).
// - cloud: the API asks Pipecat Cloud for a Daily room with the bot in it; the browser joins it.
// - local: the browser starts a WebRTC call on the bot running on this computer (agent/bot.py),
//   telling it which customer to play.
import { PipecatClient } from '@pipecat-ai/client-js'
import {
  PipecatClientAudio, PipecatClientProvider, usePipecatClient, usePipecatClientTransportState,
  usePipecatConversation, type BotOutputText,
} from '@pipecat-ai/client-react'
import { DailyTransport } from '@pipecat-ai/daily-transport'
import { SmallWebRTCTransport } from '@pipecat-ai/small-webrtc-transport'
import { Mic, PhoneOff } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { Empty, PageHeader, Panel } from '@/components/bits'
import { AccessProblem, Loading } from '@/components/layout'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { ApiError, useApi, useApiQuery } from '@/lib/api'
import { cn } from '@/lib/utils'

interface TalkInfo {
  configured: boolean
  mode: 'server' | 'cloud' | 'local' | 'off'
  customers: { id: string; name: string; product: string | null; campaign_id: string | null }[]
}
type Room =
  | { mode: 'server'; url: string; token: string }
  | { mode: 'cloud'; url: string; token: string; session_id: string | null }
  | { mode: 'local'; start_url: string; customer_id: string }

export function TalkPage() {
  const info = useApiQuery<TalkInfo>('/api/talk')
  if (info.isPending) return <Loading />
  if (info.error) return <AccessProblem error={info.error} />
  return <TalkWithClient info={info.data} />
}

function TalkWithClient({ info }: { info: TalkInfo }) {
  // One client for the page's lifetime; nothing touches the mic until a call starts.
  const [client] = useState(() => new PipecatClient({
    transport: info.mode === 'local' ? new SmallWebRTCTransport() : new DailyTransport(),
    enableMic: true, enableCam: false,
  }))
  useEffect(() => () => { void client.disconnect() }, [client])
  return (
    <PipecatClientProvider client={client}>
      <Talk info={info} />
      <PipecatClientAudio />
    </PipecatClientProvider>
  )
}

const LIVE = new Set(['connected', 'ready'])
const BUSY = new Set(['initializing', 'initialized', 'authenticating', 'authenticated', 'connecting'])

function Talk({ info }: { info: TalkInfo }) {
  const api = useApi()
  const client = usePipecatClient()
  const state = usePipecatClientTransportState()
  const [customer, setCustomer] = useState<string>()
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string>()
  const [startedAt, setStartedAt] = useState<number>()
  const live = LIVE.has(state)
  const busy = starting || BUSY.has(state)

  const { mode, customers } = info
  // ?customer= from a campaign's "Test call" button (D70), if that customer can be called
  const [params] = useSearchParams()
  const asked = params.get('customer')
  const chosen = customer ?? (customers.some((c) => c.id === asked) ? asked! : customers[0]?.id)

  async function start() {
    if (!client || !chosen) return
    setError(undefined)
    setStarting(true)
    try {
      const room = await api<Room>('/api/talk/start', { method: 'POST', body: { customer_id: chosen } })
      if (room.mode === 'local') {
        await client.startBotAndConnect({
          endpoint: room.start_url,
          requestData: { transport: 'webrtc', body: { customer_id: room.customer_id } },
        })
      } else {
        await client.connect({ url: room.url, token: room.token })
      }
      setStartedAt(Date.now())
    } catch (e) {
      const text = e instanceof Error ? e.name + ' ' + e.message : String(e)
      setError(e instanceof ApiError ? e.message
        : /permission|notallowed/i.test(text)
          ? 'The browser blocked the microphone. Allow it for this site and try again.'
          : mode === 'local' && /fetch|network|start/i.test(text)
            ? "Can't reach the agent on this computer. Start it with: uv run python agent/bot.py"
            : `Couldn't connect: ${e instanceof Error ? e.message : String(e)}`)
      void client.disconnect()
    } finally {
      setStarting(false)
    }
  }

  return (
    <>
    <PageHeader title="Test call" sub="Call your agent from the browser as one of your customers. It uses the campaign's latest version, and the call is saved and extracted like any other." />
    <div className="grid gap-6 lg:grid-cols-12">
      <Panel className="lg:col-span-5" title="Talk to the agent"
        sub="A real call over the browser, the same agent customers get. It's saved and extracted like any other call.">
        {mode === 'off' ? (
          <Alert>
            <AlertTitle>Browser calls are off</AlertTitle>
            <AlertDescription>
              <p>They need the voice server: <code>PHONE_SECRETS_KEY</code> and <code>PHONE_PUBLIC_HOST</code> set on the API, and <code>DAILY_API_KEY</code> on the voice server (D75).</p>
            </AlertDescription>
          </Alert>
        ) : !customers.length ? (
          <Empty>
            No customer in your campaigns has agreed to be called.{' '}
            <Link className="text-brand underline" to="/customers">Add or update customers</Link>
          </Empty>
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
            {mode === 'local' && (
              <p className="text-xs text-muted-foreground">
                Uses the agent running on this computer (<code>uv run python agent/bot.py</code>).
              </p>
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
    </>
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
