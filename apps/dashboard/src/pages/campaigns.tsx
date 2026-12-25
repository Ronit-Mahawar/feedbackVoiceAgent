import { useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { Empty, PageHeader, Panel } from '@/components/bits'
import { AccessProblem, Loading } from '@/components/layout'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useApiMutation, useApiQuery } from '@/lib/api'
import type { CampaignListItem, CompanyResponse } from '@/lib/types'

export function Problems({ title, problems }: { title: string; problems: string[] }) {
  return (
    <Alert variant="destructive">
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription><ul className="list-disc pl-5">{problems.map((p) => <li key={p}>{p}</li>)}</ul></AlertDescription>
    </Alert>
  )
}

export function CampaignsPage() {
  const { data, error, isPending } = useApiQuery<CampaignListItem[]>('/api/campaigns')
  // The company is set once (D72); only the very first campaign asks for its name.
  const company = useApiQuery<CompanyResponse>('/api/company').data?.company
  const [name, setName] = useState('')
  const [companyName, setCompanyName] = useState('')
  const navigate = useNavigate()
  const create = useApiMutation<{ name: string; company: string }, { id: string }>('POST', () => '/api/campaigns', (b) => b)

  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />

  return (
    <>
    <PageHeader title="Campaigns" sub="What your agent asks about and escalates. Every save is a new version." />
    <div className="grid gap-6 lg:grid-cols-12">
      <Panel className="lg:col-span-8" title="Campaigns"
        sub="Each campaign says what the agent should learn about and when it should escalate. Every customer belongs to one campaign.">
        {data.length ? (
          <Table>
            <TableHeader><TableRow>
              <TableHead>Campaign</TableHead><TableHead className="text-right">Version</TableHead>
              <TableHead className="text-right">Customers</TableHead><TableHead className="text-right">Calls</TableHead><TableHead />
            </TableRow></TableHeader>
            <TableBody>{data.map((c) => (
              <TableRow key={c.id}>
                <TableCell><Link className="text-brand hover:underline" to={`/campaigns/${c.id}`}>{c.name}</Link>
                  <div className="text-xs text-muted-foreground">{c.id}</div></TableCell>
                <TableCell className="text-right tabular-nums">v{c.version}</TableCell>
                <TableCell className="text-right tabular-nums">{c.customers}</TableCell>
                <TableCell className="text-right tabular-nums">{c.calls}</TableCell>
                <TableCell><Link className="text-brand hover:underline" to={`/?campaign=${c.id}`}>Results</Link></TableCell>
              </TableRow>
            ))}</TableBody>
          </Table>
        ) : <Empty>No campaigns yet.</Empty>}
      </Panel>

      <Panel className="lg:col-span-4" title="New campaign" sub="Starts with the default topics and triggers, which you then edit.">
        <form className="space-y-4" onSubmit={(e) => {
          e.preventDefault()
          create.mutate({ name, company: company?.name ?? companyName }, { onSuccess: (r) => navigate(`/campaigns/${r.id}?created=1`) })
        }}>
          {create.error && <Problems title="Couldn't create it" problems={create.error.problems.length ? create.error.problems : [create.error.message]} />}
          <div className="space-y-2">
            <Label htmlFor="name">Campaign name</Label>
            <Input id="name" maxLength={80} required value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Air purifier follow-up" />
          </div>
          {company ? (
            <p className="text-xs text-muted-foreground">Calls for <strong>{company.name}</strong> with {company.agent.name}, and the facts of
              each customer's product. <Link className="text-brand hover:underline" to="/company">Edit on the Company page</Link></p>
          ) : (
            <div className="space-y-2">
              <Label htmlFor="company">Company name</Label>
              <Input id="company" maxLength={40} required value={companyName} onChange={(e) => setCompanyName(e.target.value)} placeholder="e.g. Acme" />
              <p className="text-xs text-muted-foreground">Spoken by the agent: "This is Kabir, Acme's AI assistant". Set once; it's then on the Company page.</p>
            </div>
          )}
          <Button type="submit" disabled={create.isPending}>Create campaign</Button>
        </form>
      </Panel>
    </div>
    </>
  )
}
