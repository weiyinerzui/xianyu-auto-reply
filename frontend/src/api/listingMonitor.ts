/**
 * 商品上新/降价监控 API
 */
import { get, post, put, del } from '@/utils/request'
import type { ApiResponse } from '@/types'

export interface ListingMonitorTask {
  id: number
  cookie_id: string
  keyword: string
  monitor_type: 'new' | 'price_drop'
  price_min: number | null
  price_max: number | null
  sort_str: string
  enabled: boolean
  created_at?: string
}

export interface ListingMonitorTaskInput {
  cookie_id?: string
  keyword?: string
  monitor_type?: 'new' | 'price_drop'
  price_min?: number | null
  price_max?: number | null
  sort_str?: string
  enabled?: boolean
}

// 排序选项（与后端 utils/listing_monitor.py 的 SORT_PRESETS 对应）
export const SORT_OPTIONS: { value: string; label: string }[] = [
  { value: '', label: '默认（按监控类型）' },
  { value: 'create', label: '最新发布' },
  { value: 'reduce', label: '降价优先' },
  { value: 'price', label: '价格从低到高' },
]

// 获取监控任务列表
export const getListingMonitorTasks = async (): Promise<ListingMonitorTask[]> => {
  const result = await get<{ tasks: ListingMonitorTask[] }>('/listing-monitor/tasks')
  return result?.tasks || []
}

// 创建监控任务
export const createListingMonitorTask = (data: ListingMonitorTaskInput): Promise<ApiResponse> => {
  return post('/listing-monitor/tasks', data)
}

// 更新监控任务（含启停）
export const updateListingMonitorTask = (
  taskId: number,
  data: ListingMonitorTaskInput,
): Promise<ApiResponse> => {
  return put(`/listing-monitor/tasks/${taskId}`, data)
}

// 删除监控任务（连带价格快照）
export const deleteListingMonitorTask = (taskId: number): Promise<ApiResponse> => {
  return del(`/listing-monitor/tasks/${taskId}`)
}
