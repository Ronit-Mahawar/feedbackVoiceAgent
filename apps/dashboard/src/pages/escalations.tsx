import { Link } from 'react-router'
import { toast } from 'sonner'
import { Empty, Panel, SeverityMark } from '@/components/bits'
import { label } from '@/lib/format'
import { AccessProblem, Loading } from '@/components/layout'
import { ScopeFilter, useScopeQuery } from '@/components/scope-filter'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useApiMutation, useApiQuery } from '@/lib/api'
import type { Escalation, Scope } from '@/lib/types'

export function ResolveButton({ ticket }: { ticket: string }) {
  const resolve = useApiMutation<string, { resolved: boolean }>('POST', (t) => `/api/escalations/${encodeURIComponent(t)}/resolve`)
  return (
    <Button size="sm" variant="outline" disabled={resolve.isPending}
      onClick={() => resolve.mutate(ticket, {
        onSuccess: () => toast.success(`${ticket} resolved`),
        onError: (e) => toast.error(e.message),
      })}>
      Resolve
    </Button>
  )
}

export function EscalationsPage() {
  const qs = useScopeQuery(false)
  const { data, error, isPending } = useApiQuery<{ escalations: Escalation[]; scope: Scope }>(`/api/escalations${qs}`)
  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />

  return (
    <Panel title="Escalations"
      sub={<>Tickets for the support team, open and urgent first. <Badge variant="outline">Live</Badge> = the agent raised it on the call;{' '}
        <Badge variant="outline">Post-call</Badge> = the agent missed a trigger and the check after the call raised it.</>}>
      <div className="mb-4"><ScopeFilter scope={data.scope} withVersion={false} /></div>
      {data.escalations.length ? (
        <Table>
          <TableHeader><TableRow>
            <TableHead>Ticket</TableHead><TableHead>Severity</TableHead><TableHead>Raised by</TableHead><TableHead>Issue</TableHead>
            <TableHead>Customer</TableHead><TableHead>Phone</TableHead><TableHead>Raised</TableHead><TableHead>Status</TableHead>
          </TableRow></TableHeader>
          <TableBody>{data.escalations.map((e) => (
            <TableRow key={e.ticket}>
              <TableCell><Link className="text-brand hover:underline" to={`/calls/${e.call_id}`}>{e.ticket}</Link></TableCell>
              <TableCell><SeverityMark level={e.severity} /></TableCell>
              <TableCell><Badge variant="outline">{e.source === 'post_call' ? 'Post-call' : 'Live'}</Badge>
                {e.trigger && <div className="text-xs text-muted-foreground">{e.trigger}</div>}</TableCell>
              <TableCell className="whitespace-normal">{e.issue}</TableCell>
              <TableCell>{e.name}<div className="text-xs text-muted-foreground">{e.product}</div></TableCell>
              <TableCell className="text-muted-foreground">{e.phone}</TableCell>
              <TableCell>{e.created_at.slice(0, 16)}</TableCell>
              <TableCell>{e.status === 'open' ? <ResolveButton ticket={e.ticket} /> : <span className="text-muted-foreground">{label(e.status)}</span>}</TableCell>
            </TableRow>
          ))}</TableBody>
        </Table>
      ) : <Empty>No escalations.</Empty>}
    </Panel>
  )
}
