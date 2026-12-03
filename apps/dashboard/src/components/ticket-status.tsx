// A ticket's status cell: Resolve / Invalid for open tickets, otherwise the status and, for an
// invalid ticket, the reason it was raised by mistake (decision.md D43, D48).
import { useState } from 'react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useApiMutation } from '@/lib/api'
import { label } from '@/lib/format'

interface Ticket { ticket: string; status: string; note: string | null }

const path = (ticket: string, action: string) => `/api/escalations/${encodeURIComponent(ticket)}/${action}`

export function TicketStatus({ t }: { t: Ticket }) {
  const [asking, setAsking] = useState(false)
  const [note, setNote] = useState('')
  const resolve = useApiMutation<string, { resolved: boolean }>('POST', (ticket) => path(ticket, 'resolve'))
  const invalid = useApiMutation<{ ticket: string; note: string }, { status: string }>(
    'POST', (b) => path(b.ticket, 'invalid'), (b) => ({ note: b.note }))

  if (t.status !== 'open') {
    return (
      <span className="text-muted-foreground">
        {label(t.status)}
        {t.note && <span className="block max-w-64 text-xs whitespace-normal">{t.note}</span>}
      </span>
    )
  }

  if (asking) {
    const save = () => invalid.mutate({ ticket: t.ticket, note }, {
      onSuccess: () => toast.success(`${t.ticket} marked invalid`),
      onError: (e) => toast.error(e.message),
    })
    return (
      <form className="flex min-w-64 items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); save() }}>
        <Input autoFocus aria-label={`Why ${t.ticket} is invalid`} placeholder="Why? e.g. misheard by STT"
          maxLength={300} value={note} onChange={(e) => setNote(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Escape') setAsking(false) }} />
        <Button type="submit" size="sm" disabled={!note.trim() || invalid.isPending}>Save</Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => setAsking(false)}>Cancel</Button>
      </form>
    )
  }

  return (
    <span className="inline-flex gap-1.5">
      <Button size="sm" variant="outline" disabled={resolve.isPending}
        onClick={() => resolve.mutate(t.ticket, {
          onSuccess: () => toast.success(`${t.ticket} resolved`),
          onError: (e) => toast.error(e.message),
        })}>
        Resolve
      </Button>
      <Button size="sm" variant="ghost" title="Raised by mistake, e.g. a mistranscription" onClick={() => setAsking(true)}>
        Invalid
      </Button>
    </span>
  )
}
