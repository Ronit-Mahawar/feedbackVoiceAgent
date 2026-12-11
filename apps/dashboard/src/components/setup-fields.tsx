/** Form pieces shared by the Company page and the campaign editor (D72). */
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import type { AgentOptions, AgentSettings, Faq, Issue, Product } from '@/lib/types'

export const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

export interface ProductLimits { description: number; issues: number; faqs: number; never: number }

export const emptyProduct = (): Product => ({ description: '', issues: [], faqs: [], never: [] })

/** Fixed slots: empty rows are dropped by the API (campaigns.validate_product). */
export function padProduct(p: Product | null | undefined, l: ProductLimits): Product {
  const pad = <T,>(xs: T[], n: number, blank: () => T) => [...xs, ...Array.from({ length: Math.max(0, n - xs.length) }, blank)]
  const q = p ?? emptyProduct()
  return {
    description: q.description,
    issues: pad(q.issues, l.issues, () => ({ issue: '', reply: '' })),
    faqs: pad(q.faqs, l.faqs, () => ({ q: '', a: '' })),
    never: pad(q.never, l.never, () => ''),
  }
}

function Choice({ id, label, value, options, onChange }: {
  id: string; label: string; value: string; options: [string, string][]; onChange: (v: string) => void
}) {
  return (
    <div className="space-y-1"><Label htmlFor={id} className="text-xs">{label}</Label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id={id} className="w-full"><SelectValue /></SelectTrigger>
        <SelectContent>{options.map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}</SelectContent>
      </Select></div>
  )
}

/** Voice, tone, starting language and call length (D68). A new gender starts on its recommended voice. */
export function AgentFields({ value, onChange, opts, idPrefix = 'a' }: {
  value: AgentSettings; onChange: (a: AgentSettings) => void; opts: AgentOptions; idPrefix?: string
}) {
  const set = (a: Partial<AgentSettings>) => onChange({
    ...value, ...a, ...(a.gender && a.gender !== value.gender ? { voice: opts.voices[a.gender][0] } : {}),
  })
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <Choice id={`${idPrefix}g`} label="Voice" value={value.gender} options={opts.genders.map((g) => [g, `${cap(g)} voice`])}
        onChange={(v) => set({ gender: v })} />
      <Choice id={`${idPrefix}v`} label="Which voice" value={value.voice}
        options={opts.voices[value.gender].map((v, i) => [v, i === 0 ? `${cap(v)} (recommended)` : cap(v)])} onChange={(v) => set({ voice: v })} />
      <Choice id={`${idPrefix}t`} label="Tone" value={value.tone} options={Object.entries(opts.tones)} onChange={(v) => set({ tone: v })} />
      <Choice id={`${idPrefix}l`} label="Starting language" value={value.language} options={Object.entries(opts.languages)}
        onChange={(v) => set({ language: v })} />
      <Choice id={`${idPrefix}n`} label="Call length" value={value.length} options={Object.entries(opts.lengths)}
        onChange={(v) => set({ length: v })} />
    </div>
  )
}

/** A product's facts (D67): what the agent may answer from. */
export function ProductFields({ value, onChange, limits, text }: {
  value: Product; onChange: (p: Product) => void; limits: ProductLimits; text: number
}) {
  const set = (p: Partial<Product>) => onChange({ ...value, ...p })
  const setIssue = (i: number, k: keyof Issue, v: string) => set({ issues: value.issues.map((x, j) => (j === i ? { ...x, [k]: v } : x)) })
  const setFaq = (i: number, k: keyof Faq, v: string) => set({ faqs: value.faqs.map((x, j) => (j === i ? { ...x, [k]: v } : x)) })
  const setNever = (i: number, v: string) => set({ never: value.never.map((x, j) => (j === i ? v : x)) })
  return (
    <div className="space-y-4">
      <div className="space-y-1"><Label htmlFor="pdesc" className="text-xs">What it is and its main features</Label>
        <Textarea id="pdesc" rows={3} maxLength={limits.description} value={value.description}
          placeholder="e.g. PowerBlend 600: a 600 W blender with 3 jars and a 2-year warranty, made for Indian kitchens."
          onChange={(e) => set({ description: e.target.value })} /></div>

      <p className="pt-1 text-xs font-medium">Known issues, and what the agent should say (up to {limits.issues})</p>
      {value.issues.map((x, i) => (
        <div key={`issue${i}`} className="grid gap-3 rounded-lg border p-3 sm:grid-cols-2">
          <div className="space-y-1"><Label htmlFor={`pi${i}`} className="text-xs">Issue {i + 1}</Label>
            <Input id={`pi${i}`} maxLength={text} value={x.issue} placeholder="e.g. The jar lid leaks when overfilled"
              onChange={(e) => setIssue(i, 'issue', e.target.value)} /></div>
          <div className="space-y-1"><Label htmlFor={`pr${i}`} className="text-xs">What to say</Label>
            <Input id={`pr${i}`} maxLength={text} value={x.reply} placeholder="e.g. Fill only to the MAX line; a new seal ships free if it still leaks"
              onChange={(e) => setIssue(i, 'reply', e.target.value)} /></div>
        </div>
      ))}

      <p className="pt-1 text-xs font-medium">Questions customers ask (up to {limits.faqs})</p>
      {value.faqs.map((x, i) => (
        <div key={`faq${i}`} className="grid gap-3 rounded-lg border p-3 sm:grid-cols-2">
          <div className="space-y-1"><Label htmlFor={`pq${i}`} className="text-xs">Question {i + 1}</Label>
            <Input id={`pq${i}`} maxLength={text} value={x.q} placeholder="e.g. Do you make the blenders yourselves?"
              onChange={(e) => setFaq(i, 'q', e.target.value)} /></div>
          <div className="space-y-1"><Label htmlFor={`pa${i}`} className="text-xs">Answer</Label>
            <Input id={`pa${i}`} maxLength={text} value={x.a} placeholder="e.g. Designed by us, made by our partner factory in Pune"
              onChange={(e) => setFaq(i, 'a', e.target.value)} /></div>
        </div>
      ))}

      <p className="pt-1 text-xs font-medium">Never promise or claim (up to {limits.never})</p>
      <div className="grid gap-2 sm:grid-cols-2">
        {value.never.map((x, i) => (
          <Input key={`never${i}`} aria-label={`Never promise ${i + 1}`} maxLength={text} value={x}
            placeholder={i === 0 ? 'e.g. A refund or replacement: support decides' : ''}
            onChange={(e) => setNever(i, e.target.value)} />
        ))}
      </div>
    </div>
  )
}
