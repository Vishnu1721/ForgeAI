/** Types mirroring the ForgeAI backend JSON contract. Money is integer USD cents. */

export type Role = "sales" | "manager" | "admin";

export type Me = { tenant: string; role: Role; user_id?: number | null; email?: string | null; name?: string | null; demo?: boolean; permissions?: string[] };

export type User = { id: number; email: string; name: string; role: Role; tenant: string; active: boolean; last_login_at?: string | null };

export type WaterfallStep = { step: string; label: string; unit_cents: number; delta_cents: number; detail?: string };

export type PricingDetail = {
  method: string;
  waterfall?: WaterfallStep[];
  discount_percent: number;
  target_margin: number;
  minimum_margin: number;
  approval_required: boolean;
  [key: string]: unknown;
};

export type QuoteLine = {
  sku: string;
  name: string;
  quantity: number;
  unit: string;
  cost?: number;
  total: number;
  unit_price?: number;
  margin?: number;
  pricing?: PricingDetail;
};

export type ExtractedLine = {
  description: string;
  quantity: number;
  unit: string;
  evidence?: string;
  confidence?: number;
  original_quantity?: string | null;
  original_unit?: string | null;
  specifications?: Record<string, string>;
};

export type MatchSignals = { sku: boolean; exact_name: boolean; keyword: number; fuzzy: number; semantic: number; semantic_rank?: number | null };
export type MatchCandidate = { sku: string; name: string; score: number; method: string; signals: MatchSignals; verified: boolean; explanation: string[] };
export type Rejection = { sku: string; name: string; score: number; reason: string };
export type LineMatch = {
  description: string;
  unit: string;
  decision: "selected" | "clarify";
  reason: string;
  selected: string | null;
  confidence: number;
  semantic: string;
  corrections: Record<string, string>;
  requested_specs: Record<string, string>;
  candidates: MatchCandidate[];
  rejected: Rejection[];
};
export type Alternative = { sku: string; name: string; stock: number; differences: string[]; requires_approval: boolean; note: string };

export type Intelligence = {
  matching?: LineMatch[];
  alternatives?: Record<string, Alternative[]>;
  questions?: string[];
  warnings?: string[];
  delivery?: { date?: string | null; location?: string | null; incoterm?: string | null; urgent?: boolean; evidence?: string[] } | null;
  customer_identification?: { code?: string; name?: string; method?: string; confidence?: number; evidence?: string | null; ambiguous?: unknown[] } | null;
  injection_flags?: string[];
  confidence?: number;
  duplicate_of?: { rfq_id: string; quote_number?: string | null; status?: string | null; received_at: string } | null;
  llm?: { model?: string; latency_ms?: number; prompt_tokens?: number; completion_tokens?: number } | null;
};

export type TraceStep =
  | string
  | {
      node: string;
      status?: string;
      started_at?: number | string;
      duration_ms?: number;
      summary?: string;
      tool_calls?: { tool: string; status?: string; duration_ms?: number }[];
    };

export type QuoteStatus =
  | "clarification"
  | "review"
  | "approval"
  | "approved"
  | "sent"
  | "ordered"
  | "rejected"
  | string;

export type Quote = {
  id: string;
  number?: string;
  customer: string;
  text: string;
  items: QuoteLine[];
  issues: string[];
  extraction_mode?: string;
  extracted_lines?: ExtractedLine[];
  total: number;
  cost?: number;
  status: QuoteStatus;
  agent_trace?: TraceStep[];
  created_at?: number | string;
  updated_at?: number | string;
  valid_until?: string;
  version?: number;
  parent_quote_id?: string | null;
  pricing_policy_version?: number | null;
  workflow?: { status?: string; attempts?: number; mode?: string } | null;
  intelligence?: Intelligence;
  sender_email?: string | null;
  customer_name?: string;
};

export type Product = {
  id: string;
  name: string;
  unit: string;
  cost?: number;
  stock: number;
  category?: string;
  description?: string;
  specs?: Record<string, unknown>;
};

export type Customer = {
  id: string;
  name: string;
  discount: number;
  contract?: Record<string, number>;
  email?: string;
  segment?: string;
};

export type Order = {
  id: string;
  quote_id: string;
  total: number;
  status: string;
  created_at?: number | string;
  number?: string;
  customer?: string;
  shipped_at?: string | null;
  delivered_at?: string | null;
  cancelled_at?: string | null;
  external_ref?: string | null;
};

type Quantiles = { n: number; median_hours: number | null; p90_hours: number | null };
type RevenueRow = { period: string; booked: number; booked_count: number; cancelled: number; recognized: number; recognized_count: number; backlog_start: number; backlog_end: number; recognized_gross_profit?: number };
export type AnalyticsOverview = {
  revenue: {
    series: RevenueRow[];
    totals: Omit<RevenueRow, "period"> & { net_booked: number; backlog_now: number; recognized_gross_margin_percent?: number | null };
  };
  funnel: { stage: string; count: number; conversion_percent: number | null }[];
  win_rate_percent: number | null;
  decided: Record<string, number>;
  cycle_times: Record<string, Quantiles>;
  pipeline: { open_value: number; open_count: number; weighted_value: number };
  top_customers: { customer: string; name: string; booked: number; recognized: number }[];
  top_products: { sku: string; name: string; booked: number }[];
  definitions: Record<string, string>;
};

export type AssistantCard = { type: string; [key: string]: unknown };
export type AssistantReply = {
  conversation_id: string;
  reply: string;
  plan: { intent: string; source: string };
  tool_calls: { tool: string; ok: boolean; duration_ms?: number; error?: string | null }[];
  cards: AssistantCard[];
  suggestions: string[];
  proposals: string[];
  context: { customer?: string | null; sku?: string | null };
};
export type ConversationMessage = { id: number; role: "user" | "assistant"; content: string; data: Partial<AssistantReply> & { confirmed?: string } };

export type OutboxMessage = {
  id: string;
  customer: string;
  delivery: string;
  status?: string;
  created_at?: number | string;
  sent_at?: number | string | null;
  kind?: string | null;
  attempts?: number;
  last_error?: string | null;
  document_id?: string | null;
  message: { subject: string; body: string; body_html?: string | null; to?: string };
  quote?: Quote;
};

export type AuditEntry = { id: string; action: string; record: string; actor?: string | null; created_at?: number | string; details?: unknown };

export type InboxEntry = { id: string; customer: string; text: string; source_id: string; created_at?: number | string; status?: string };

export type WorkflowRow = { id: string; kind?: string; engine?: string; status?: string; attempts: number; mode?: string | null; customer?: string; items?: number };

export type AnalyticsSummary = {
  quotes: number;
  status_counts: Record<string, number>;
  booked_order_value: number;
  gross_profit: number;
  gross_margin_percent: number | null;
  closed_quote_conversion_percent: number | null;
  open_pipeline: number;
  clarification_count: number;
  [key: string]: unknown;
};

export type PricingPolicy = {
  target_margin: number;
  minimum_margin: number;
  volume_threshold: number;
  volume_discount: number;
  approval_total: number;
  [key: string]: unknown;
};

export type CatalogMatch = { product: Product; score: number; method: string; semantic_score?: number; explanation?: unknown };

export type Recommendation = {
  sku: string;
  name: string;
  score: number;
  available: boolean;
  stock: number;
  estimate: QuoteLine;
  requires_specification_review: boolean;
  method?: string;
  verified?: boolean;
  explanation?: string[];
};

export type IntegrationRun = {
  id: string;
  system: string;
  job: string;
  status: string;
  stats?: Record<string, unknown>;
  error?: string | null;
  started_at?: string;
  finished_at?: string | null;
};

export type IntegrationStatus = Record<
  string,
  {
    provider: string;
    mode: string;
    configured?: boolean;
    healthy?: boolean;
    label?: string;
    note?: string;
    endpoint?: string;
    tenant?: string;
    latency_ms?: number;
    circuit?: { state: string; retry_in_seconds: number; consecutive_failures: number };
    recent_runs?: IntegrationRun[];
    [k: string]: unknown;
  }
>;

export const QUOTE_STATUSES = ["clarification", "review", "approval", "approved", "sent", "ordered", "rejected", "superseded", "expired"];

export type WorkflowDetail = WorkflowRow & {
  last_error?: string | null;
  steps?: (TraceStep & { attempt: number; seq: number; started_at?: string })[];
  pending?: { type: string; quote_id: string; required_role: string; reasons: string[]; status: string } | null;
  checkpoints?: { checkpoint_id: string; step: number; source: string; next: string[]; created_at: string; status?: string | null }[];
};
