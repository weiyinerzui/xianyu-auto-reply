import { get, post, put } from '@/utils/request'

// ==================== 类型定义 ====================

export interface MemoryItem {
  item_id: string
  item_title: string
  item_price: string
  kb_version: string
  kb_updated_at?: string
  updated_at?: string
  has_knowledge_base: boolean
  kb_chars: number
  pending_count: number
  approved_count: number
  faq_count: number
  ask_count: number
}

export interface FaqRow {
  id: number
  item_id: string
  question: string
  suggested_answer?: string
  sales_stage: 'pre_sale' | 'post_sale' | 'refund' | 'unknown' | string
  ask_count: number
  first_asked_at?: string
  last_asked_at?: string
  status: string
  normalized_question?: string
}

export interface SuggestionRow {
  id: number
  item_id: string
  question: string
  suggested_answer?: string
  sales_stage?: string
  ask_count: number
  last_asked_at?: string
  created_at?: string
  status: string
}

export interface MemoryHealth {
  days: number
  items: number
  items_with_kb: number
  kb_coverage: number
  pending_suggestions: number
  approved_suggestions: number
  rejected_suggestions: number
  stale_pending: number
  faq_questions: number
  faq_asks: number
  faq_pre_sale: number
  faq_after_sale: number
  outcomes: Record<string, number>
  last_evolution_at?: string
}

export interface ConversationFunnel {
  days: number
  total: number
  converted: number
  refund: number
  no_deal: number
  unknown: number
  conversion_rate: number
  refund_rate: number
}

export interface AiCallStats {
  total: number
  success: number
  failure: number
  empty_responses: number
  empty_rate: number
  success_rate: number
  avg_latency_ms: number
  latency_p50_ms: number
  latency_p95_ms: number
  by_provider: Record<string, number>
  by_stage: Record<string, number>
  by_model: Record<string, number>
  top_failing_models: { model: string; failures: number }[]
  by_error: Record<string, number>
}

export interface StrategyRow {
  customer_type: string
  strategy_text: string
  success_count: number
  fail_count: number
  effectiveness_score: number
  is_active: boolean
  updated_at?: string
}

export interface CustomerProfileRow {
  customer_id: string
  item_id?: string
  customer_type?: string
  type_confidence?: number
  profile_summary?: string
  communication_strategy?: string
  conversation_count?: number
  last_interaction?: string
}

export interface KnowledgeBaseDraft {
  text: string
  version: string
  char_count: number
  faq_count: number
  sections: Record<string, number>
  sources: Record<string, unknown>
  item_title?: string
}

// ==================== API ====================

export const getMemoryItems = (cookieId: string): Promise<{ success: boolean; data: MemoryItem[] }> =>
  get(`/api/memory/items/${encodeURIComponent(cookieId)}`)

export const getFaqStats = (
  cookieId: string,
  params: { item_id?: string; sales_stage?: string; status?: string; limit?: number; offset?: number } = {},
): Promise<{ success: boolean; data: FaqRow[] }> =>
  get(`/api/memory/faq/${encodeURIComponent(cookieId)}`, { params })

export const rebuildFaqStats = (
  cookieId: string,
): Promise<{ success: boolean; inserted?: number; questions?: number }> =>
  post(`/api/memory/faq/rebuild/${encodeURIComponent(cookieId)}`)

export const getKnowledgeSuggestions = (
  cookieId: string,
  params: { status?: string; item_id?: string; sales_stage?: string; limit?: number; offset?: number } = {},
): Promise<{ success: boolean; data: SuggestionRow[] }> =>
  get(`/api/memory/knowledge-suggestions/${encodeURIComponent(cookieId)}`, { params })

export const approveSuggestion = (suggestionId: number): Promise<{ success: boolean; message?: string }> =>
  put(`/api/memory/knowledge-suggestions/${suggestionId}/approve`)

export const rejectSuggestion = (suggestionId: number): Promise<{ success: boolean; message?: string }> =>
  put(`/api/memory/knowledge-suggestions/${suggestionId}/reject`)

export const batchReviewSuggestions = (
  ids: number[],
  action: 'approve' | 'reject',
): Promise<{ success: boolean; updated?: number; rebuilt?: { item_id: string; version: string }[] }> =>
  post('/api/memory/knowledge-suggestions/batch-review', { ids, action })

export const previewItemKnowledgeBase = (
  cookieId: string,
  itemId: string,
  includePending = false,
): Promise<{ success: boolean } & KnowledgeBaseDraft> =>
  get(`/api/memory/kb-preview/${encodeURIComponent(cookieId)}/${encodeURIComponent(itemId)}`, {
    params: { include_pending: includePending },
  })

export const publishItemKnowledgeBase = (
  cookieId: string,
  itemId: string,
  payload: { include_pending?: boolean; text?: string } = {},
): Promise<{ success: boolean } & Partial<KnowledgeBaseDraft>> =>
  post(
    `/api/memory/kb-publish/${encodeURIComponent(cookieId)}/${encodeURIComponent(itemId)}`,
    payload,
  )

export const getMemoryHealth = (
  cookieId: string,
  days = 30,
): Promise<{ success: boolean; health: MemoryHealth; funnel: ConversationFunnel; ai: AiCallStats }> =>
  get(`/api/memory/health/${encodeURIComponent(cookieId)}`, { params: { days } })

export const getConversationFunnel = (
  cookieId: string,
  days = 30,
): Promise<{ success: boolean; data: ConversationFunnel }> =>
  get(`/api/memory/funnel/${encodeURIComponent(cookieId)}`, { params: { days } })

export const getStrategyLeaderboard = (
  cookieId: string,
): Promise<{ success: boolean; data: StrategyRow[] }> =>
  get(`/api/memory/strategy-leaderboard/${encodeURIComponent(cookieId)}`)

export const getCustomerProfiles = (
  cookieId: string,
): Promise<{ success: boolean; data: CustomerProfileRow[] }> =>
  get(`/api/memory/customer-profiles/${encodeURIComponent(cookieId)}`)
