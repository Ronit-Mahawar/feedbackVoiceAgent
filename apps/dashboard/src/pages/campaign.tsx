import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { Empty, PageHeader, Panel, SectionTitle } from '@/components/bits'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { BarChart3, Mic } from 'lucide-react'
import { label, localTime } from '@/lib/format'
import { AccessProblem, Loading } from '@/components/layout'
import { Problems } from '@/pages/campaigns'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Textarea } from '@/components/ui/textarea'
import { useApiMutation, useApiQuery } from '@/lib/api'
import type { AgentSettings, CampaignDetail, Faq, Issue, Product, Topic, Trigger } from '@/lib/types'

interface Draft {
  company: string; agent_name: string; topics: Topic[]; triggers: Trigger[]; product: Product; agent: AgentSettings
}

/** Fixed slots like the Jinja form: empty rows are dropped by the API (campaigns.validate). */
function toDraft(c: CampaignDetail): Draft {
  const pad = <T,>(xs: T[], n: number, blank: () => T) => [...xs, ...Array.from({ length: Math.max(0, n - xs.length) }, blank)]
  const p = c.current.product ?? { description: '', issues: [], faqs: [], never: [] }
  return {
    company: c.current.company,
    agent_name: c.current.agent_name,
    topics: pad(c.current.topics, c.limits.topics, () => ({ id: '', name: '', learn: '' })),
    triggers: pad(c.current.triggers, c.limits.triggers, () => ({ id: '', when: '', severity: 'normal' })),
    product: {
      description: p.description,
      issues: pad(p.issues, c.limits.product.issues, () => ({ issue: '', reply: '' })),
      faqs: pad(p.faqs, c.limits.product.faqs, () => ({ q: '', a: '' })),
      never: pad(p.never, c.limits.product.never, () => ''),
    },
    agent: c.current.agent ?? { gender: 'male', voice: 'shubh', tone: 'warm', language: 'customer', length: 'standard' },
  }
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

export function CampaignPage() {
  const { id = '' } = useParams()
  const [params] = useSearchParams()
  const { data, error, isPending } = useApiQuery<CampaignDetail>(`/api/campaigns/${encodeURIComponent(id)}`)
  // Lives here, not in the editor: saving a version remounts the editor but the message should stay.
  const [notice, setNotice] = useState<string | null>(params.get('created') ? 'Campaign created with the default topics and triggers. Edit them below.' : null)
  if (isPending) return <Loading />
  if (error) return <AccessProblem error={error} />
  // Remount the editor when a new version arrives, so its draft starts from what was saved.
  return <CampaignEditor key={`${data.campaign_id}:${data.current.version}`} data={data} notice={notice} setNotice={setNotice} />
}

function CampaignEditor({ data, notice, setNotice }: {
  data: CampaignDetail; notice: string | null; setNotice: (n: string | null) => void
}) {
  const path = `/api/campaigns/${encodeURIComponent(data.campaign_id)}`
  const [draft, setDraft] = useState<Draft>(() => toDraft(data))
  const save = useApiMutation<Draft, { version: number; changed: boolean }>('PUT', () => path, (b) => b)
  const move = useApiMutation<string, unknown>('POST', () => `${path}/customers`, (customer_id) => ({ customer_id }))
  const [mover, setMover] = useState('')
  const { current, limits } = data

  const setTopic = (i: number, k: 'name' | 'learn', v: string) =>
    setDraft({ ...draft, topics: draft.topics.map((t, j) => (j === i ? { ...t, [k]: v } : t)) })
  const setMust = (i: number, must: boolean) =>
    setDraft({ ...draft, topics: draft.topics.map((t, j) => (j === i ? { ...t, must } : t)) })
  const mustMax = limits.agent.must_max[draft.agent.length] ?? limits.topics
  const musts = draft.topics.filter((t) => t.must && t.name.trim()).length
  const setTrigger = (i: number, k: keyof Trigger, v: string) =>
    setDraft({ ...draft, triggers: draft.triggers.map((t, j) => (j === i ? { ...t, [k]: v } : t)) })
  const setProduct = (p: Partial<Product>) => setDraft({ ...draft, product: { ...draft.product, ...p } })
  const setIssue = (i: number, k: keyof Issue, v: string) =>
    setProduct({ issues: draft.product.issues.map((x, j) => (j === i ? { ...x, [k]: v } : x)) })
  const setFaq = (i: number, k: keyof Faq, v: string) =>
    setProduct({ faqs: draft.product.faqs.map((x, j) => (j === i ? { ...x, [k]: v } : x)) })
  const setNever = (i: number, v: string) =>
    setProduct({ never: draft.product.never.map((x, j) => (j === i ? v : x)) })
  // A new gender starts on that gender's first (recommended) voice.
  const setAgent = (a: Partial<AgentSettings>) => setDraft({
    ...draft,
    agent: { ...draft.agent, ...a, ...(a.gender && a.gender !== draft.agent.gender ? { voice: limits.agent.voices[a.gender][0] } : {}) },
  })
  const opts = limits.agent
  const choice = (id: string, label: string, value: string, options: [string, string][], onChange: (v: string) => void) => (
    <div className="space-y-1"><Label htmlFor={id} className="text-xs">{label}</Label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id={id} className="w-full"><SelectValue /></SelectTrigger>
        <SelectContent>{options.map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}</SelectContent>
      </Select></div>
  )

  return (
    <>
      <PageHeader
        back={<Link to="/campaigns" className="text-sm text-brand hover:underline">← All campaigns</Link>}
        title={current.name}
        sub={`Version ${current.version} · saved ${localTime(current.created_at)} · ${data.members.length} customer${data.members.length === 1 ? '' : 's'}`}
        actions={<>
          <Button asChild variant="outline"><Link to={`/?campaign=${data.campaign_id}`}><BarChart3 className="size-4" />See results</Link></Button>
          {/* Try the saved version as one of this campaign's customers (D70). */}
          {data.members[0]
            ? <Button asChild><Link to={`/talk?customer=${encodeURIComponent(data.members[0].id)}`}><Mic className="size-4" />Test call</Link></Button>
            : <Button disabled title="Add a customer to this campaign first"><Mic className="size-4" />Test call</Button>}
        </>}
      />

      {save.error && <Problems title="Not saved. Fix these and save again:" problems={save.error.problems.length ? save.error.problems : [save.error.message]} />}
      {!save.error && notice && <Alert><AlertDescription>{notice}</AlertDescription></Alert>}

      <div className="grid gap-6 lg:grid-cols-12">
        <Panel className="self-start lg:col-span-8" title="Campaign setup"
          sub="Saving creates a new version. Calls already made keep the version they used.">
          <form className="space-y-4" onSubmit={(e) => {
            e.preventDefault()
            save.mutate(draft, {
              onSuccess: (r) => setNotice(r.changed
                ? `Saved as version ${r.version}. New calls use it; earlier calls keep the version they were asked with.`
                : 'Nothing changed, so no new version was saved.'),
            })
          }}>
            <Tabs defaultValue="agent">
              <TabsList className="flex-wrap">
                <TabsTrigger value="agent">Agent</TabsTrigger>
                <TabsTrigger value="product">Product</TabsTrigger>
                <TabsTrigger value="goals">Goals</TabsTrigger>
                <TabsTrigger value="escalation">Escalation</TabsTrigger>
              </TabsList>
              <TabsContent value="agent" className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2"><Label htmlFor="company">Company name</Label>
                <Input id="company" required maxLength={limits.name} value={draft.company}
                  onChange={(e) => setDraft({ ...draft, company: e.target.value })} /></div>
              <div className="space-y-2"><Label htmlFor="agent_name">Agent name</Label>
                <Input id="agent_name" required maxLength={limits.name} value={draft.agent_name}
                  onChange={(e) => setDraft({ ...draft, agent_name: e.target.value })} /></div>
            </div>

            <p className="text-sm text-muted-foreground">How the agent sounds on the call. The gender also sets the Hindi it uses for itself ("samajh gaya" or "samajh gayi"), so pick an agent name to match. Voices are Sarvam's; another voice provider keeps its own voice.</p>
            <div className="grid gap-3 sm:grid-cols-2">
              {choice('ag', 'Voice', draft.agent.gender, opts.genders.map((g) => [g, `${cap(g)} voice`]), (v) => setAgent({ gender: v }))}
              {choice('av', 'Which voice', draft.agent.voice,
                opts.voices[draft.agent.gender].map((v, i) => [v, i === 0 ? `${cap(v)} (recommended)` : cap(v)]), (v) => setAgent({ voice: v }))}
              {choice('at', 'Tone', draft.agent.tone, Object.entries(opts.tones), (v) => setAgent({ tone: v }))}
              {choice('al', 'Starting language', draft.agent.language, Object.entries(opts.languages), (v) => setAgent({ language: v }))}
              {choice('alen', 'Call length', draft.agent.length, Object.entries(opts.lengths), (v) => setAgent({ length: v }))}
            </div>

              </TabsContent>
              <TabsContent value="product" className="space-y-4">
            <p className="text-sm text-muted-foreground">Facts the agent answers customers' questions from. It won't add to them: a question that isn't covered here becomes a support ticket, and the call carries on. All optional; leave a row empty to remove it.</p>
            <div className="space-y-1"><Label htmlFor="pdesc" className="text-xs">What it is and its main features</Label>
              <Textarea id="pdesc" rows={3} maxLength={limits.product.description} value={draft.product.description}
                placeholder="e.g. PowerBlend 600: a 600 W blender with 3 jars and a 2-year warranty, made for Indian kitchens."
                onChange={(e) => setProduct({ description: e.target.value })} /></div>

            <p className="pt-1 text-xs font-medium">Known issues, and what the agent should say (up to {limits.product.issues})</p>
            {draft.product.issues.map((x, i) => (
              <div key={`issue${i}`} className="grid gap-3 rounded-lg border p-3 sm:grid-cols-2">
                <div className="space-y-1"><Label htmlFor={`pi${i}`} className="text-xs">Issue {i + 1}</Label>
                  <Input id={`pi${i}`} maxLength={limits.text} value={x.issue} placeholder="e.g. The jar lid leaks when overfilled"
                    onChange={(e) => setIssue(i, 'issue', e.target.value)} /></div>
                <div className="space-y-1"><Label htmlFor={`pr${i}`} className="text-xs">What to say</Label>
                  <Input id={`pr${i}`} maxLength={limits.text} value={x.reply} placeholder="e.g. Fill only to the MAX line; a new seal ships free if it still leaks"
                    onChange={(e) => setIssue(i, 'reply', e.target.value)} /></div>
              </div>
            ))}

            <p className="pt-1 text-xs font-medium">Questions customers ask (up to {limits.product.faqs})</p>
            {draft.product.faqs.map((x, i) => (
              <div key={`faq${i}`} className="grid gap-3 rounded-lg border p-3 sm:grid-cols-2">
                <div className="space-y-1"><Label htmlFor={`pq${i}`} className="text-xs">Question {i + 1}</Label>
                  <Input id={`pq${i}`} maxLength={limits.text} value={x.q} placeholder="e.g. Do you make the blenders yourselves?"
                    onChange={(e) => setFaq(i, 'q', e.target.value)} /></div>
                <div className="space-y-1"><Label htmlFor={`pa${i}`} className="text-xs">Answer</Label>
                  <Input id={`pa${i}`} maxLength={limits.text} value={x.a} placeholder="e.g. Designed by us, made by our partner factory in Pune"
                    onChange={(e) => setFaq(i, 'a', e.target.value)} /></div>
              </div>
            ))}

            <p className="pt-1 text-xs font-medium">Never promise or claim (up to {limits.product.never})</p>
            <div className="grid gap-2 sm:grid-cols-2">
              {draft.product.never.map((x, i) => (
                <Input key={`never${i}`} aria-label={`Never promise ${i + 1}`} maxLength={limits.text} value={x}
                  placeholder={i === 0 ? 'e.g. A refund or replacement: support decides' : ''}
                  onChange={(e) => setNever(i, e.target.value)} />
              ))}
            </div>

              </TabsContent>
              <TabsContent value="goals" className="space-y-4">
            <SectionTitle>Topics to learn about (up to {limits.topics})</SectionTitle>
            <p className="text-sm text-muted-foreground">The agent brings these up as the conversation allows, following the customer's lead. Tick <strong>Must ask</strong> for the ones it has to cover before saying goodbye; after each call, any it missed is flagged on the call's page. Leave a row empty to remove it.</p>
            {musts > mustMax && (
              <p className="text-sm text-destructive">This call length wraps up after about {mustMax} answers, so at most {mustMax} topics can be must-ask.</p>
            )}
            {draft.topics.map((t, i) => (
              <div key={i} className="grid gap-3 rounded-lg border p-3 sm:grid-cols-[4.5rem_12rem_1fr]">
                <div className="space-y-2 pt-2">
                  <span className="block font-mono text-xs text-muted-foreground">Topic {i + 1}</span>
                  <label className="flex items-center gap-1.5 text-xs">
                    <input type="checkbox" className="accent-brand" checked={!!t.must} onChange={(e) => setMust(i, e.target.checked)} />
                    Must ask
                  </label>
                </div>
                <div className="space-y-1"><Label htmlFor={`tn${i}`} className="text-xs">Name</Label>
                  <Input id={`tn${i}`} maxLength={limits.name} value={t.name} placeholder="e.g. Noise" onChange={(e) => setTopic(i, 'name', e.target.value)} /></div>
                <div className="space-y-1"><Label htmlFor={`tl${i}`} className="text-xs">What to learn</Label>
                  <Textarea id={`tl${i}`} rows={2} maxLength={limits.text} value={t.learn}
                    placeholder="e.g. How loud it is, and whether that bothers them" onChange={(e) => setTopic(i, 'learn', e.target.value)} /></div>
              </div>
            ))}

              </TabsContent>
              <TabsContent value="escalation" className="space-y-4">
            <SectionTitle>Escalate when (up to {limits.triggers})</SectionTitle>
            <p className="text-sm text-muted-foreground">When the customer says something that matches, the agent opens a support ticket and reads the number out. After the call, a check opens a ticket for any trigger the agent missed.</p>
            <div className="rounded-lg border border-brand/40 bg-brand/5 p-3 text-sm"><strong>Always escalated, urgent:</strong> {limits.safety}. This can't be turned off.</div>
            {draft.triggers.map((t, i) => (
              <div key={i} className="grid gap-3 rounded-lg border p-3 sm:grid-cols-[4.5rem_1fr_9rem]">
                <span className="pt-2 font-mono text-xs text-muted-foreground">Trigger {i + 1}</span>
                <div className="space-y-1"><Label htmlFor={`tw${i}`} className="text-xs">When the customer…{t.id && <code className="ml-2 text-muted-foreground">{t.id}</code>}</Label>
                  <Input id={`tw${i}`} maxLength={limits.text} value={t.when} placeholder="e.g. Says the delivery person was rude"
                    onChange={(e) => setTrigger(i, 'when', e.target.value)} /></div>
                <div className="space-y-1"><Label className="text-xs">Severity</Label>
                  <Select value={t.severity} onValueChange={(v) => setTrigger(i, 'severity', v)}>
                    <SelectTrigger aria-label={`Trigger ${i + 1} severity`} className="w-full"><SelectValue /></SelectTrigger>
                    <SelectContent>{limits.severities.map((s) => <SelectItem key={s} value={s}>{label(s)}</SelectItem>)}</SelectContent>
                  </Select></div>
              </div>
            ))}

              </TabsContent>
            </Tabs>

            {/* One save for every tab: the draft keeps edits made on the others. */}
            <div className="sticky bottom-0 -mx-6 flex flex-wrap items-center gap-4 border-t bg-card px-6 py-3">
              <Button type="submit" disabled={save.isPending}>{save.isPending ? 'Saving…' : 'Save as new version'}</Button>
              <span className="text-xs text-muted-foreground">Text is kept to one line and {limits.text} characters, because it goes into the agent's instructions.</span>
            </div>
          </form>
        </Panel>

        <div className="space-y-6 lg:col-span-4">
          <Panel title="Customers" sub="Calls to these customers use this campaign's latest version">
            {data.members.length ? (
              <Table><TableBody>{data.members.map((c) => (
                <TableRow key={c.id}><TableCell>{c.name}<div className="text-xs text-muted-foreground">{c.product}</div></TableCell>
                  <TableCell className="text-right text-muted-foreground">{c.id}</TableCell></TableRow>
              ))}</TableBody></Table>
            ) : <Empty>No customers yet.</Empty>}
            <Link className="mt-3 inline-block text-sm text-brand hover:underline" to={`/customers?campaign=${data.campaign_id}`}>
              Add customers to this campaign
            </Link>
            {data.others.length > 0 && (
              <div className="mt-4 flex items-center gap-2">
                <Select value={mover} onValueChange={setMover}>
                  <SelectTrigger className="flex-1" aria-label="Customer to move here"><SelectValue placeholder="Move a customer here" /></SelectTrigger>
                  <SelectContent>{data.others.map((c) => <SelectItem key={c.id} value={c.id}>{c.name} ({c.campaign_id})</SelectItem>)}</SelectContent>
                </Select>
                <Button size="sm" variant="outline" disabled={!mover || move.isPending}
                  onClick={() => move.mutate(mover, { onSuccess: () => setMover('') })}>Move</Button>
              </div>
            )}
          </Panel>

          <Panel title="Version history">
            <Table>
              <TableHeader><TableRow><TableHead>Version</TableHead><TableHead>Saved</TableHead><TableHead className="text-right">Calls</TableHead></TableRow></TableHeader>
              <TableBody>{data.versions.map((v) => (
                <TableRow key={v.version}>
                  <TableCell>v{v.version}</TableCell>
                  <TableCell className="text-muted-foreground">{localTime(v.created_at)}</TableCell>
                  <TableCell className="text-right tabular-nums">{v.calls
                    ? <Link className="text-brand hover:underline" to={`/?campaign=${data.campaign_id}&version=${v.version}`}>{v.calls}</Link> : 0}</TableCell>
                </TableRow>
              ))}</TableBody>
            </Table>
          </Panel>
        </div>
      </div>
    </>
  )
}
