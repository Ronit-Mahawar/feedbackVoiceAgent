// The business's own number (decision.md D74): a Plivo sub-account whose Auth ID and Token
// Charcha uses to ring customers from that number. Plivo bills the business for the calls.
// The token goes to the API once, is checked with Plivo, stored encrypted and never shown again.
import { useState } from 'react'
import { toast } from 'sonner'
import { Phone } from 'lucide-react'
import { Panel } from '@/components/bits'
import { Problems } from '@/pages/campaigns'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { useApiMutation, useApiQuery, type ApiError } from '@/lib/api'
import { localTime } from '@/lib/format'
import type { PhoneResponse } from '@/lib/types'

interface PhoneIn { auth_id: string; auth_token: string; number: string }

const problemsOf = (e: ApiError | null) => (e ? (e.problems.length ? e.problems : [e.message]) : [])

export function PhoneNumber() {
  const { data, error } = useApiQuery<PhoneResponse>('/api/phone')
  const [editing, setEditing] = useState(false)
  const remove = useApiMutation<void, PhoneResponse>('DELETE', () => '/api/phone')
  const account = data?.account ?? null

  return (
    <Panel title="Phone number" sub="Customers see your own number. Calls go through your Plivo account, and Plivo bills you for them.">
      {error && <Problems title="Couldn't load:" problems={[error.message]} />}
      {data && data.missing.length > 0 && (
        <Alert className="mb-4">
          <AlertTitle>Calling isn't set up on the server yet</AlertTitle>
          <AlertDescription><ul className="list-disc pl-5 [overflow-wrap:anywhere]">{data.missing.map((m) => <li key={m}>{m}</li>)}</ul></AlertDescription>
        </Alert>
      )}
      {data && account && !editing && (
        <div className="space-y-3">
          <div className="flex items-center gap-3 rounded-md border p-3">
            <Phone className="size-4 text-brand" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <div className="font-medium tabular-nums">{account.number}</div>
              <div className="truncate text-xs text-muted-foreground">
                Plivo sub-account {account.auth_id} · checked {localTime(account.updated_at)}
              </div>
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => setEditing(true)}>Change</Button>
            <Button variant="ghost" size="sm" disabled={remove.isPending} onClick={() => {
              if (!window.confirm(`Disconnect ${account.number}? Charcha forgets the Plivo login and can't call customers until you connect a number again.`)) return
              remove.mutate(undefined, { onSuccess: () => toast.success('Number disconnected. Charcha no longer has the Plivo login.') })
            }}>Disconnect</Button>
          </div>
        </div>
      )}
      {data && (!account || editing) && (
        <>
          <SetupSteps />
          <PhoneForm key={account?.updated_at ?? 'new'} current={account} onDone={() => setEditing(false)} />
        </>
      )}
    </Panel>
  )
}

function SetupSteps() {
  return (
    <details className="mb-4 rounded-md border p-3 text-sm">
      <summary className="cursor-pointer font-medium">How to set up your number on Plivo</summary>
      <ol className="mt-3 list-decimal space-y-2 pl-5 text-muted-foreground">
        <li>Sign up at plivo.com. Your organisation must be in the <span className="text-foreground">India data region</span> to rent Indian numbers (Plivo console, organisation switcher).</li>
        <li>Finish KYC. A business needs its GSTIN, Udyam or CIN, the signatory's Aadhaar through DigiLocker, and a signed authority letter. An individual can rent up to 5 numbers.</li>
        <li>Rent a <span className="text-foreground">landline-style number</span> (e.g. 080 or 022). These are for service calls; the agent never sells anything on a feedback call.</li>
        <li>Under Account, Subaccounts, create one for Charcha and assign the number to it. Charcha then can't touch the rest of your Plivo account.</li>
        <li>Paste the sub-account's Auth ID and Auth Token below.</li>
      </ol>
    </details>
  )
}

function PhoneForm({ current, onDone }: { current: PhoneResponse['account']; onDone: () => void }) {
  const [f, setF] = useState<PhoneIn>({ auth_id: current?.auth_id ?? '', auth_token: '', number: current?.number ?? '' })
  const save = useApiMutation<PhoneIn, PhoneResponse>('PUT', () => '/api/phone', (b) => b)
  const keepsToken = !!current && f.auth_id.trim() === current.auth_id
  return (
    <form className="space-y-4" autoComplete="off" onSubmit={(e) => {
      e.preventDefault()
      save.mutate(f, { onSuccess: (r) => { toast.success(`${r.account?.number} connected. Plivo confirmed the login and the number.`); onDone() } })
    }}>
      {save.error && <Problems title="Not connected:" problems={problemsOf(save.error)} />}
      <div className="space-y-2"><Label htmlFor="ph-id">Sub-account Auth ID</Label>
        <Input id="ph-id" required value={f.auth_id} spellCheck={false} placeholder="SA…"
          onChange={(e) => setF({ ...f, auth_id: e.target.value })} /></div>
      <div className="space-y-2"><Label htmlFor="ph-token">Sub-account Auth Token</Label>
        <Input id="ph-token" type="password" required={!keepsToken} value={f.auth_token} autoComplete="new-password"
          placeholder={keepsToken ? 'Leave empty to keep the saved token' : ''}
          onChange={(e) => setF({ ...f, auth_token: e.target.value })} />
        <p className="text-xs text-muted-foreground">Stored encrypted and never shown again.</p></div>
      <div className="space-y-2"><Label htmlFor="ph-number">Your number</Label>
        <Input id="ph-number" required value={f.number} inputMode="tel" placeholder="+918012345678"
          onChange={(e) => setF({ ...f, number: e.target.value })} />
        <p className="text-xs text-muted-foreground">With the country code, as it appears in Plivo.</p></div>
      <div className="flex gap-2">
        <Button type="submit" disabled={save.isPending}>{save.isPending ? 'Checking with Plivo…' : 'Check and connect'}</Button>
        {current && <Button type="button" variant="ghost" onClick={onDone}>Cancel</Button>}
      </div>
    </form>
  )
}
