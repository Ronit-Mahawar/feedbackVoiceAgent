import { useState } from 'react'
import { useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { Plus, Trash2 } from 'lucide-react'
import { Empty, PageHeader, Panel } from '@/components/bits'
import { AccessProblem, Loading } from '@/components/layout'
import { AgentFields, padProduct } from '@/components/setup-fields'
import { PhoneNumber } from '@/components/phone-number'
import { ProductFields } from '@/components/setup-fields'
import { Problems } from '@/pages/campaigns'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useApiMutation, useApiQuery, type ApiError } from '@/lib/api'
import type { CatalogueProduct, Company, CompanyResponse, Product } from '@/lib/types'

const DEFAULT_COMPANY: Company = {
  name: '', support_contact: '',
  agent: { name: 'Kabir', gender: 'male', voice: 'shubh', tone: 'warm', language: 'customer', length: 'standard' },
}

const problemsOf = (e: ApiError | null) => (e ? (e.problems.length ? e.problems : [e.message]) : [])
const hasFacts = (p: Product) =>
  !!(p.description || p.issues.length || p.faqs.length || p.never.length)

/** One company per account (D72): its name, a support contact, the agent's defaults, and the
 *  products customers buy. Campaigns use all of it; each call uses the facts of what that
 *  customer bought. */
export function CompanyPage() {
  const { data, error, isPending } = useApiQuery<CompanyResponse>('/api/company')
  const [params, setParams] = useSearchParams()
  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />
  const selected = data.products.find((p) => p.id === params.get('product')) ?? null
  const select = (id: string | null) => setParams(id ? { product: id } : {}, { replace: true })

  return (
    <>
      <PageHeader title="Company" sub="Set once. Every campaign and call uses these details." />
      <div className="grid gap-6 lg:grid-cols-12">
        <div className="space-y-6 lg:col-span-5">
          <CompanyForm key={JSON.stringify(data.company)} data={data} />
          <PhoneNumber />
        </div>
        <div className="space-y-6 lg:col-span-7">
          <Products data={data} selected={selected} select={select} />
          {selected && <ProductEditor key={`${selected.id}:${JSON.stringify(selected.facts)}:${selected.name}`}
            product={selected} data={data} close={() => select(null)} />}
        </div>
      </div>
    </>
  )
}

function CompanyForm({ data }: { data: CompanyResponse }) {
  const [draft, setDraft] = useState<Company>(() => ({ ...DEFAULT_COMPANY, ...data.company, support_contact: data.company?.support_contact ?? '' }))
  const save = useApiMutation<Company, Company>('PUT', () => '/api/company', (b) => b)
  const { limits } = data
  const { name: agentName, ...agent } = draft.agent
  return (
    <Panel title="Your company" sub="The agent introduces itself as calling from this company.">
      {save.error && <div className="mb-4"><Problems title="Not saved:" problems={problemsOf(save.error)} /></div>}
      <form className="space-y-4" onSubmit={(e) => {
        e.preventDefault()
        save.mutate(draft, { onSuccess: () => toast.success('Company saved. New calls use it.') })
      }}>
        <div className="space-y-2"><Label htmlFor="co-name">Company name</Label>
          <Input id="co-name" required maxLength={limits.name} value={draft.name} placeholder="e.g. Acme"
            onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></div>
        <div className="space-y-2"><Label htmlFor="co-support">Support contact <span className="font-normal text-muted-foreground">(optional)</span></Label>
          <Input id="co-support" maxLength={limits.support} value={draft.support_contact ?? ''}
            placeholder="e.g. 1800 123 4567 or help@acme.in, 10am to 7pm"
            onChange={(e) => setDraft({ ...draft, support_contact: e.target.value })} />
          <p className="text-xs text-muted-foreground">The agent gives this out if a customer asks how to reach you.</p></div>

        <div className="border-t pt-4">
          <p className="text-sm font-medium">The agent</p>
          <p className="mb-3 text-sm text-muted-foreground">Used by every campaign unless a campaign sets its own. The gender also sets the Hindi it uses for itself ("samajh gaya" or "samajh gayi"), so pick a name to match.</p>
          <div className="mb-3 space-y-1"><Label htmlFor="co-agent" className="text-xs">Agent name</Label>
            <Input id="co-agent" required maxLength={limits.name} value={agentName}
              onChange={(e) => setDraft({ ...draft, agent: { ...draft.agent, name: e.target.value } })} /></div>
          <AgentFields value={agent} opts={limits.agent} idPrefix="co"
            onChange={(a) => setDraft({ ...draft, agent: { ...a, name: agentName } })} />
        </div>
        <Button type="submit" disabled={save.isPending}>{save.isPending ? 'Saving…' : 'Save company'}</Button>
      </form>
    </Panel>
  )
}

function Products({ data, selected, select }: {
  data: CompanyResponse; selected: CatalogueProduct | null; select: (id: string | null) => void
}) {
  const [name, setName] = useState('')
  const add = useApiMutation<string, CatalogueProduct>('POST', () => '/api/products', (n) => ({ name: n }))
  return (
    <Panel title="Products" sub="What your customers buy. On each call the agent answers from the facts of that customer's product.">
      {data.products.length ? (
        <Table>
          <TableHeader><TableRow><TableHead>Product</TableHead><TableHead>Facts</TableHead>
            <TableHead className="text-right">Customers</TableHead></TableRow></TableHeader>
          <TableBody>{data.products.map((p) => (
            <TableRow key={p.id} className={`cursor-pointer ${selected?.id === p.id ? 'bg-muted/60' : ''}`} onClick={() => select(p.id)}>
              <TableCell><button type="button" className="text-left font-medium text-brand hover:underline">{p.name}</button></TableCell>
              <TableCell>{hasFacts(p.facts) ? <Badge variant="secondary">Added</Badge>
                : <span className="text-xs text-muted-foreground">None yet</span>}</TableCell>
              <TableCell className="text-right tabular-nums">{p.customers ?? 0}</TableCell>
            </TableRow>
          ))}</TableBody>
        </Table>
      ) : <Empty>No products yet. Add the first one below; products named in your customer list are added for you.</Empty>}
      {add.error && <div className="mt-3"><Problems title="Not added:" problems={problemsOf(add.error)} /></div>}
      <form className="mt-4 flex gap-2" onSubmit={(e) => {
        e.preventDefault()
        add.mutate(name, { onSuccess: (p) => { setName(''); select(p.id) } })
      }}>
        <Input aria-label="New product name" maxLength={data.limits.product_name} value={name} required
          placeholder="e.g. PowerBlend 600 blender" onChange={(e) => setName(e.target.value)} />
        <Button type="submit" variant="outline" disabled={add.isPending}><Plus className="size-4" />Add product</Button>
      </form>
    </Panel>
  )
}

function ProductEditor({ product, data, close }: { product: CatalogueProduct; data: CompanyResponse; close: () => void }) {
  const [name, setName] = useState(product.name)
  const [facts, setFacts] = useState<Product>(() => padProduct(product.facts, data.limits.product))
  const path = `/api/products/${encodeURIComponent(product.id)}`
  const save = useApiMutation<{ name: string; facts: Product }, CatalogueProduct>('PUT', () => path, (b) => b)
  const remove = useApiMutation<void, unknown>('DELETE', () => path)
  const used = product.customers ?? 0
  return (
    <Panel title={`Edit: ${product.name}`}
      sub="Facts the agent answers customers' questions from. It won't add to them: a question that isn't covered becomes a support ticket, and the call carries on.">
      {save.error && <div className="mb-4"><Problems title="Not saved:" problems={problemsOf(save.error)} /></div>}
      <form className="space-y-4" onSubmit={(e) => {
        e.preventDefault()
        save.mutate({ name, facts }, { onSuccess: () => toast.success(`${name} saved. New calls use it.`) })
      }}>
        <div className="space-y-1"><Label htmlFor="pname" className="text-xs">Product name</Label>
          <Input id="pname" required maxLength={data.limits.product_name} value={name} onChange={(e) => setName(e.target.value)} /></div>
        <ProductFields value={facts} onChange={setFacts} limits={data.limits.product} text={data.limits.text} />
        <div className="flex flex-wrap items-center gap-2 border-t pt-4">
          <Button type="submit" disabled={save.isPending}>{save.isPending ? 'Saving…' : 'Save product'}</Button>
          <Button type="button" variant="ghost" onClick={close}>Close</Button>
          <Button type="button" variant="ghost" className="ml-auto text-destructive" disabled={remove.isPending}
            onClick={() => {
              const note = used ? ` ${used} customer${used === 1 ? '' : 's'} bought it; their calls won't have product facts.` : ''
              if (window.confirm(`Delete ${product.name}?${note}`)) {
                remove.mutate(undefined, { onSuccess: () => { toast.success(`${product.name} deleted`); close() } })
              }
            }}><Trash2 className="size-4" />Delete</Button>
        </div>
      </form>
    </Panel>
  )
}
