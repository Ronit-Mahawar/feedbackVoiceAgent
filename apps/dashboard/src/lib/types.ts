// Shapes of the JSON API responses (web/app.py, web/queries.py).

export type Sentiment = 'positive' | 'negative' | 'neutral' | 'mixed' | 'unknown' | null

export interface Me {
  id: string; email: string; is_demo: boolean; has_campaigns: boolean
  /** What the workspace has set up, for the getting-started steps (D70). */
  setup: { campaigns: number; product_info: boolean; customers: number; calls: number }
}

export interface CampaignVersionSummary { version: number; created_at: string; calls: number }

export interface Scope {
  campaign: string | null
  version: number | null
  campaigns: { id: string; name: string }[]
  versions: CampaignVersionSummary[]
  name?: string
}

export interface Overview {
  calls: number
  with_feedback: number
  feedback_rate: number
  rating_avg: number | null
  rating_n: number
  sentiment: Record<string, number>
  recommend_yes_pct: number | null
  recommend_asked: number
  open_escalations: number
  pending_callbacks: number
  extraction: Record<string, number>
  is_demo: boolean
}

export interface CallRow {
  id: string
  created_at: string
  channel: string
  duration_s: number | null
  outcome: string | null
  outcome_label: string
  callback_time: string | null
  extraction_status: string
  name: string
  product: string
  overall_sentiment: Sentiment
  overall_rating: number | null
  summary: string | null
  extraction_error?: string | null
  phone?: string
  campaign_id?: string | null
  campaign_version?: number | null
  follow_up_needed?: boolean | null
  missed_must_ask?: string[]
}

/** The Calls page (D70). */
export interface CallsResponse {
  calls: CallRow[]
  total: number
  page: number
  per_page: number
  scope: Scope
  outcomes: Record<string, string>
}

export interface CallEvent { t: number; kind: string; [key: string]: unknown }
export interface CallEvents {
  events: CallEvent[]
  audio_starts_at: number | null
  latency: { t: number; total_ms: number; parts_ms?: Record<string, number> }[]
}

export interface OverviewResponse {
  overview: Overview
  scope: Scope
  sentiment_parts: { key: 'positive' | 'middle' | 'negative'; label: string; n: number; pct: number }[]
  topics: {
    label: string; negative: number; positive: number; middle: number; mixed: number; neutral: number
    w_neg: number; w_mid: number; w_pos: number
  }[]
  issue_categories: { label: string; open: number; high: number; total: number }[]
  outcomes: { label: string; n: number }[]
  open_issues: {
    call_id: string; name: string; product: string; created_at: string
    description: string; category_label: string; severity: string
  }[]
  calls: CallRow[]
  callbacks: { call_id: string; created_at: string; callback_time: string; name: string; phone: string }[]
  per_day: { day: string; calls: number; feedback: number }[]
}

export interface Escalation {
  ticket: string
  call_id: string
  severity: string
  source: string
  trigger: string | null
  issue: string
  status: string
  note: string | null
  created_at: string
  name: string
  phone: string
  product: string
}

export interface Topic { id: string; name: string; learn: string; must?: boolean }
export interface Trigger { id: string; when: string; severity: string }
export interface Issue { issue: string; reply: string }
export interface Faq { q: string; a: string }
/** About the product (D67): facts the agent answers questions from. */
export interface Product { description: string; issues: Issue[]; faqs: Faq[]; never: string[] }
/** How the agent comes across (D68). Fixed choices; the labels come from the API. */
export interface AgentSettings { gender: string; voice: string; tone: string; language: string; length: string }
export interface AgentOptions {
  genders: string[]
  voices: Record<string, string[]>
  tones: Record<string, string>
  languages: Record<string, string>
  lengths: Record<string, string>
  must_max: Record<string, number>
}

export interface CampaignVersion {
  campaign_id: string
  version: number
  name: string
  created_at: string
  company: string
  agent_name: string
  topics: Topic[]
  triggers: Trigger[]
  product: Product
  /** null: the company's agent settings (D72) */
  agent: AgentSettings | null
  calls?: number
}

/** The workspace's company (D72): set once, used by every campaign. */
export interface Company {
  name: string
  support_contact: string | null
  agent: AgentSettings & { name: string }
}
export interface CatalogueProduct { id: string; name: string; facts: Product; customers?: number }
export interface CompanyResponse {
  company: Company | null
  products: CatalogueProduct[]
  limits: {
    name: number; support: number; product_name: number; text: number
    product: { description: number; issues: number; faqs: number; never: number }
    agent: AgentOptions
  }
}
/** What the agent was told about the company and product on one call (D72). */
export interface CallContext {
  company: string | null; support_contact: string; agent_name: string | null; agent: AgentSettings
  product_id: string | null; product_name: string | null; product: Product
}

export interface CallDetail extends CallRow {
  phone: string
  turns: { speaker: 'agent' | 'customer' | 'system'; text: string }[]
  extraction_error: string | null
  campaign_id: string | null
  campaign_version: number | null
  cv: CampaignVersion | null
  latency: { n: number; median: number; p90: number; max: number } | null
  context?: CallContext | null
  /** Must-ask topics this call's extracted feedback says nothing about (D69). */
  missed_must_ask?: string[]
  /** Saved on this machine (D63, D66); calls made on Pipecat Cloud have neither. */
  has_audio?: boolean
  has_events?: boolean
  feedback: null | {
    model: string
    extracted_at: string
    dropped_quotes: number
    summary: string
    overall_sentiment: Sentiment
    overall_rating: number | null
    would_recommend: string | null
    feedback_depth: string | null
    languages: string[]
    follow_up_needed: number
    follow_up_reason: string | null
    topics: { topic: string; label: string; sentiment: Sentiment; summary: string; quote: string | null }[]
    issues: { description: string; severity: string; resolved: boolean | number }[]
    triggers_hit: { trigger: string; summary: string; quote: string }[]
    suggestions: string[]
  }
  escalations: { ticket: string; source: string; severity: string; issue: string; status: string; note: string | null }[]
}

export interface CampaignListItem {
  id: string; name: string; created_at: string; version: number; customers: number; calls: number
}

export interface Customer { id: string; name: string; product: string; campaign_id: string }

export interface CustomerFull {
  id: string; name: string; phone: string; product: string | null; product_id?: string | null; consented: boolean
  language_hint: string | null; campaign_id: string
}

export interface CustomersResponse {
  customers: CustomerFull[]
  campaigns: { id: string; name: string }[]
  products: { id: string; name: string }[]
  limits: { csv_rows: number; languages: string[] }
  phone: { connected: boolean; number: string | null }  // the business's Plivo number (D74)
  dials: Record<string, DialAttempt>                   // each customer's last call from the dashboard
}

/** A call placed from the dashboard through the business's Plivo sub-account (D74). */
export interface DialAttempt {
  id: string; customer_id: string
  status: 'dialing' | 'ringing' | 'answered' | 'ended' | 'failed' | 'unknown'
  reason: string | null; created_at: string; updated_at: string
}

export interface PhoneAccount { auth_id: string; number: string; updated_at: string }
/** `missing`: what the server still needs (PHONE_SECRETS_KEY, PHONE_PUBLIC_HOST) before calls work. */
export interface PhoneResponse { missing: string[]; account: PhoneAccount | null }

export interface CampaignDetail {
  campaign_id: string
  versions: CampaignVersion[]
  current: CampaignVersion
  members: Customer[]
  others: Customer[]
  company: Company | null
  limits: {
    topics: number; triggers: number; name: number; text: number; safety: string; severities: string[]
    product: { description: number; issues: number; faqs: number; never: number }
    agent: AgentOptions
  }
}
