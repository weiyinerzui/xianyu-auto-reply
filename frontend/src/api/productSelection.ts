/**
 * 选品雷达 API（后端：product_selection_api.py，前缀 /api/product-selection）
 */
import { get, post, del } from '@/utils/request'

/** 单关键词指标（后端 metrics.compute_keyword_metrics，缺失值一律 null/0，绝不把缺失当 0） */
export interface KeywordMetrics {
  total_listings: number | null
  new_ratio_7d: number | null
  sample_count: number
  want_top10_avg: number | null
  want_median: number | null
  want_ge100_count: number
  want_ge10_count: number
  want_tag_ratio: number
  new_listing_ratio: number | null
  age_median_days: number | null
  price_p25: number | null
  price_p50: number | null
  price_p75: number | null
  price_dispersion: number | null
  price_drop_ratio: number
  free_ship_ratio: number
  pro_seller_ratio: number | null
  seller_good_rate_median: number | null
}

/** 榜单行：一个关键词的选品分与全量指标 */
export interface RankEntry {
  keyword: string
  overall: number
  demand: number
  opportunity: number
  price_score: number
  metrics: KeywordMetrics
  /** 按中性填充（缺少数据）的评分槽位名 */
  neutral_parts: string[]
}

/** Top 商品行（详情数据优先：want_count/browse_count 等取自详情时才有值） */
export interface ScanItemInfo {
  item_id: string | null
  title: string | null
  price: number | null
  want_count: number | null
  browse_count: number | null
  collect_count: number | null
  seller_nick: string | null
  seller_rating_count: number | null
  seller_good_rate: number | null
  seller_sold_total: number | null
  seller_item_count: number | null
  cat_id: string | null
  published_at: string | null
  tags: string[] | null
  detail_fetched: boolean
}

export interface SelectionScanResult {
  ranking: RankEntry[]
  top_items: Record<string, ScanItemInfo[]>
}

export type ScanStatus = 'running' | 'done' | 'failed' | 'aborted'

export interface SelectionScan {
  id: number
  user_id: number
  cookie_id: string
  status: ScanStatus
  keywords: string[]
  fetch_detail: boolean
  created_at: string | null
  finished_at: string | null
  error: string | null
  result: SelectionScanResult | null
}

export interface ScanProgress {
  state: ScanStatus
  done_keywords?: number
  total_keywords?: number
  requests_used?: number
  current_keyword?: string
}

export interface CreateScanInput {
  cookie_id: string
  keywords: string[]
  fetch_detail: boolean
}

const BASE = '/api/product-selection'

/** 发起扫描（立即返回 scan_id，不等扫描完成，axios 默认超时） */
export const createSelectionScan = (data: CreateScanInput): Promise<{ scan_id: number }> => {
  return post(`${BASE}/scans`, data)
}

export const getSelectionScanProgress = (scanId: number): Promise<ScanProgress> => {
  return get(`${BASE}/scans/${scanId}/progress`)
}

export const getSelectionScan = (scanId: number): Promise<SelectionScan> => {
  return get(`${BASE}/scans/${scanId}`)
}

export const getSelectionScans = async (limit = 20): Promise<SelectionScan[]> => {
  const data = await get<{ scans: SelectionScan[] }>(`${BASE}/scans?limit=${limit}`)
  return data?.scans || []
}

export const deleteSelectionScan = (scanId: number): Promise<{ success: boolean }> => {
  return del(`${BASE}/scans/${scanId}`)
}
