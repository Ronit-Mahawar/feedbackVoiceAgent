// The customers in this workspace's campaigns (decision.md D53): add one, upload a CSV,
// and turn consent on or off. The agent only ever calls customers with consent (D9).
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { Empty, PageHeader, Panel } from '@/components/bits'
import { AccessProblem, Loading } from '@/components/layout'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useApiMutation, useApiQuery } from '@/lib/api'
import type { CustomerFull, CustomersResponse } from '@/lib/types'
import { Problems } from '@/pages/campaigns'

const SAMPLE_CSV = 'name,phone,product,consented,language\nPriya Sharma,+919812345678,Acme blender,yes,hinglish\n'

function problemsOf(e: { problems: string[]; message: string } | null) {
  return e ? (e.problems.length ? e.problems : [e.message]) : []
}

export function CustomersPage() {
  const { data, error, isPending } = useApiQuery<CustomersResponse>('/api/customers')
  const [params] = useSearchParams()
  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />
  const { customers, campaigns } = data
  const names = Object.fromEntries(campaigns.map((c) => [c.id, c.name]))

  if (!campaigns.length) {
    return (
      <Panel title="Customers" sub="Customers belong to a campaign, which sets what the agent asks them.">
        <Empty>
          Create a campaign first, then add its customers here.{' '}
          <Link className="text-brand underline" to="/campaigns">Go to Campaigns</Link>
        </Empty>
      </Panel>
    )
  }
  const preferred = campaigns.some((c) => c.id === params.get('campaign')) ? params.get('campaign')! : campaigns[0].id

  return (
    <>
    <PageHeader title="Customers" sub="The people your agent calls. Only customers who agreed to be called can be called." />
    <div className="grid gap-6 lg:grid-cols-12">
      <Panel className="lg:col-span-8" title="Customers"
        sub="Only customers who agreed to be called can be called. Consent is off until you turn it on.">
        {customers.length ? (
          <Table>
            <TableHeader><TableRow>
              <TableHead>Customer</TableHead><TableHead>Phone</TableHead><TableHead>Campaign</TableHead>
              <TableHead className="text-right">Agreed to calls</TableHead>
            </TableRow></TableHeader>
            <TableBody>{customers.map((c) => <CustomerRow key={c.id} c={c} campaign={names[c.campaign_id] ?? c.campaign_id} />)}</TableBody>
          </Table>
        ) : <Empty>No customers yet. Add one, or upload a CSV.</Empty>}
      </Panel>

      <div className="space-y-6 lg:col-span-4">
        <AddCustomer campaigns={campaigns} preferred={preferred} languages={data.limits.languages} products={data.products ?? []} />
        <ImportCsv campaigns={campaigns} preferred={preferred} maxRows={data.limits.csv_rows} />
      </div>
    </div>
    </>
  )
}

function CustomerRow({ c, campaign }: { c: CustomerFull; campaign: string }) {
  const save = useApiMutation<boolean, CustomerFull>('PATCH', () => `/api/customers/${c.id}`, (consented) => ({ consented }))
  return (
    <TableRow>
      <TableCell>{c.name}<div className="text-xs text-muted-foreground">{c.product ?? '-'}</div></TableCell>
      <TableCell className="tabular-nums text-muted-foreground">{c.phone}</TableCell>
      <TableCell><Link className="text-brand hover:underline" to={`/campaigns/${c.campaign_id}`}>{campaign}</Link></TableCell>
      <TableCell className="text-right">
        <label className="inline-flex cursor-pointer items-center gap-2 text-sm">
          <input type="checkbox" className="size-4 accent-brand" checked={c.consented} disabled={save.isPending}
            aria-label={`${c.name} agreed to be called`}
            onChange={(e) => save.mutate(e.target.checked, {
              onSuccess: (r) => toast.success(r.consented ? `${r.name} can be called` : `${r.name} won't be called`),
              onError: (err) => toast.error(err.message),
            })} />
          {c.consented ? 'Yes' : 'No'}
        </label>
      </TableCell>
    </TableRow>
  )
}

function CampaignPicker({ id, campaigns, value, onChange }: {
  id: string; campaigns: { id: string; name: string }[]; value: string; onChange: (v: string) => void
}) {
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>Campaign</Label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id={id} className="w-full"><SelectValue /></SelectTrigger>
        <SelectContent>{campaigns.map((c) => <SelectItem key={c.id} value={c.id}>{c.name}</SelectItem>)}</SelectContent>
      </Select>
    </div>
  )
}

interface NewCustomer { campaign_id: string; name: string; phone: string; product: string; consented: boolean; language_hint: string }

function AddCustomer({ campaigns, preferred, languages, products }: {
  campaigns: { id: string; name: string }[]; preferred: string; languages: string[]; products: { id: string; name: string }[]
}) {
  const empty = { name: '', phone: '', product: '', consented: false, language_hint: '' }
  const [campaign, setCampaign] = useState(preferred)
  const [f, setF] = useState(empty)
  const add = useApiMutation<NewCustomer, CustomerFull>('POST', () => '/api/customers', (b) => b)
  return (
    <Panel title="Add a customer">
      <form className="space-y-4" onSubmit={(e) => {
        e.preventDefault()
        add.mutate({ ...f, campaign_id: campaign }, {
          onSuccess: (r) => { toast.success(`Added ${r.name}`); setF(empty) },
        })
      }}>
        {add.error && <Problems title="Couldn't add them" problems={problemsOf(add.error)} />}
        <CampaignPicker id="add-campaign" campaigns={campaigns} value={campaign} onChange={setCampaign} />
        <div className="space-y-2">
          <Label htmlFor="c-name">Name</Label>
          <Input id="c-name" required maxLength={80} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        </div>
        <div className="space-y-2">
          <Label htmlFor="c-phone">Phone</Label>
          <Input id="c-phone" required inputMode="tel" placeholder="+919812345678" value={f.phone}
            onChange={(e) => setF({ ...f, phone: e.target.value })} />
          <p className="text-xs text-muted-foreground">With the country code. Browser calls don't use it, phone calls will.</p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="c-product">Product they bought</Label>
          {/* A name from the catalogue, or a new one, which the API adds to it (D72). */}
          <Input id="c-product" list="c-products" maxLength={80} placeholder={products[0] ? `e.g. ${products[0].name}` : 'e.g. Acme blender'}
            value={f.product} onChange={(e) => setF({ ...f, product: e.target.value })} />
          <datalist id="c-products">{products.map((p) => <option key={p.id} value={p.name} />)}</datalist>
          <p className="text-xs text-muted-foreground">Pick one of your products, or type a new one: it's added to the{' '}
            <Link className="text-brand hover:underline" to="/company">Company page</Link>, where you can describe it.</p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="c-lang">Language</Label>
          <Select value={f.language_hint || 'any'} onValueChange={(v) => setF({ ...f, language_hint: v === 'any' ? '' : v })}>
            <SelectTrigger id="c-lang" className="w-full"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="any">Let the agent pick</SelectItem>
              {languages.map((l) => <SelectItem key={l} value={l}>{l[0].toUpperCase() + l.slice(1)}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-0.5 size-4 accent-brand" checked={f.consented}
            onChange={(e) => setF({ ...f, consented: e.target.checked })} />
          <span>They agreed to be called by an AI agent, and to the call being recorded.</span>
        </label>
        <Button type="submit" disabled={add.isPending}>Add customer</Button>
      </form>
    </Panel>
  )
}

function ImportCsv({ campaigns, preferred, maxRows }: { campaigns: { id: string; name: string }[]; preferred: string; maxRows: number }) {
  const [campaign, setCampaign] = useState(preferred)
  const [file, setFile] = useState<File | null>(null)
  const [inputKey, setInputKey] = useState(0)
  const upload = useApiMutation<{ campaign_id: string; csv: string }, { added: number; without_consent: number }>(
    'POST', () => '/api/customers/import', (b) => b)
  return (
    <Panel title="Upload a CSV" sub={`Up to ${maxRows} customers. If any row has a problem, nothing is added.`}>
      <form className="space-y-4" onSubmit={async (e) => {
        e.preventDefault()
        if (!file) return
        upload.mutate({ campaign_id: campaign, csv: await file.text() }, {
          onSuccess: (r) => {
            toast.success(`Added ${r.added} customer${r.added === 1 ? '' : 's'}`
              + (r.without_consent ? `; ${r.without_consent} without consent won't be called` : ''))
            setFile(null)
            setInputKey((k) => k + 1)
          },
        })
      }}>
        {upload.error && <Problems title="Nothing was added" problems={problemsOf(upload.error)} />}
        <CampaignPicker id="csv-campaign" campaigns={campaigns} value={campaign} onChange={setCampaign} />
        <div className="space-y-2">
          <Label htmlFor="csv-file">CSV file</Label>
          <Input key={inputKey} id="csv-file" type="file" accept=".csv,text/csv" required
            onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <p className="text-xs text-muted-foreground">
            Columns: name, phone (required); product (matched to your products, or added), consented (yes/no), language (optional).{' '}
            <a className="text-brand underline" download="customers-example.csv"
              href={`data:text/csv;charset=utf-8,${encodeURIComponent(SAMPLE_CSV)}`}>Example file</a>
          </p>
        </div>
        <Button type="submit" variant="outline" disabled={!file || upload.isPending}>Upload</Button>
      </form>
    </Panel>
  )
}
