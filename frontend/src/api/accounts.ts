import { del, get, post, put } from '@/utils/request'
import type { Account, AccountDetail, ApiResponse } from '@/types'

// 获取账号列表（返回账号ID数组）
export const getAccounts = async (): Promise<Account[]> => {
  const ids: string[] = await get('/cookies')
  // 后端返回的是账号ID数组，转换为Account对象数组
  return ids.map(id => ({
    id,
    cookie: '',
    enabled: true,
    use_ai_reply: false,
    use_default_reply: false,
    auto_confirm: false,
  }))
}

// 获取账号详情列表
export const getAccountDetails = async (): Promise<AccountDetail[]> => {
  interface BackendAccountDetail {
    id: string
    value: string
    enabled: boolean
    auto_confirm: boolean
    remark?: string
    pause_duration?: number
    username?: string
    login_password?: string
    show_browser?: boolean
  }
  const data = await get<BackendAccountDetail[]>('/cookies/details')
  // 后端返回 value 字段，前端使用 cookie 字段
  return data.map((item) => ({
    id: item.id,
    cookie: item.value,
    enabled: item.enabled,
    auto_confirm: item.auto_confirm,
    note: item.remark,
    pause_duration: item.pause_duration,
    username: item.username,
    login_password: item.login_password,
    show_browser: item.show_browser,
    use_ai_reply: false,
    use_default_reply: false,
  }))
}

// 添加账号
export const addAccount = (data: { id: string; cookie: string }): Promise<ApiResponse> => {
  // 后端需要 id 和 value 字段
  return post('/cookies', { id: data.id, value: data.cookie })
}

// 更新账号 Cookie 值
export const updateAccountCookie = (id: string, value: string): Promise<ApiResponse> => {
  return put(`/cookies/${id}`, { id, value })
}

// 更新账号启用/禁用状态
export const updateAccountStatus = (id: string, enabled: boolean): Promise<ApiResponse> => {
  return put(`/cookies/${id}/status`, { enabled })
}

// 更新账号备注
export const updateAccountRemark = (id: string, remark: string): Promise<ApiResponse> => {
  return put(`/cookies/${id}/remark`, { remark })
}

// 更新账号自动确认设置
export const updateAccountAutoConfirm = (id: string, autoConfirm: boolean): Promise<ApiResponse> => {
  return put(`/cookies/${id}/auto-confirm`, { auto_confirm: autoConfirm })
}

// 更新账号暂停时间
export const updateAccountPauseDuration = (id: string, pauseDuration: number): Promise<ApiResponse> => {
  return put(`/cookies/${id}/pause-duration`, { pause_duration: pauseDuration })
}

// 更新账号登录信息（用户名、密码、是否显示浏览器）
export const updateAccountLoginInfo = (id: string, data: {
  username?: string
  login_password?: string
  show_browser?: boolean
}): Promise<ApiResponse> => {
  return put(`/cookies/${id}/login-info`, data)
}

// 删除账号
export const deleteAccount = (id: string): Promise<ApiResponse> => {
  return del(`/cookies/${id}`)
}

// 获取账号二维码登录
export const getQRCode = (accountId: string): Promise<{ success: boolean; qrcode_url?: string; token?: string }> => {
  return post('/qrcode/generate', { account_id: accountId })
}

// 检查二维码登录状态
export const checkQRCodeStatus = (token: string): Promise<{ success: boolean; status: string; cookie?: string }> => {
  return post('/qrcode/check', { token })
}

// 账号密码登录
export const passwordLogin = (data: { account_id: string; account: string; password: string; show_browser?: boolean }): Promise<ApiResponse> => {
  return post('/password-login', data)
}

// 生成扫码登录二维码
export const generateQRLogin = (): Promise<{ success: boolean; session_id?: string; qr_code_url?: string; message?: string }> => {
  return post('/qr-login/generate')
}

// 检查扫码登录状态
// 后端直接返回 { status: ..., message?: ..., account_info?: ... }，没有 success 字段
export const checkQRLoginStatus = async (sessionId: string): Promise<{
  success: boolean
  status: 'pending' | 'scanned' | 'success' | 'expired' | 'cancelled' | 'verification_required' | 'processing' | 'already_processed' | 'error'
  message?: string
  account_info?: {
    account_id: string
    is_new_account: boolean
  }
}> => {
  const result = await get<{
    status: string
    message?: string
    account_info?: { account_id: string; is_new_account: boolean }
  }>(`/qr-login/check/${sessionId}`)
  // 后端没有返回 success 字段，根据 status 判断
  return {
    success: result.status !== 'error',
    status: result.status as 'pending' | 'scanned' | 'success' | 'expired' | 'cancelled' | 'verification_required' | 'processing' | 'already_processed' | 'error',
    message: result.message,
    account_info: result.account_info,
  }
}

// 检查密码登录状态
export const checkPasswordLoginStatus = (sessionId: string): Promise<{
  success: boolean
  status: 'pending' | 'processing' | 'success' | 'failed' | 'verification_required'
  message?: string
  account_id?: string
}> => {
  return get(`/password-login/status/${sessionId}`)
}

// AI 回复设置接口 - 与后端 AIReplySettings 模型对应
export interface AIReplySettings {
  ai_enabled: boolean
  model_name?: string
  api_key?: string
  base_url?: string
  max_discount_percent?: number
  max_discount_amount?: number
  max_bargain_rounds?: number
  custom_prompts?: string
  // 视觉模型配置（账号级）
  vision_model_name?: string
  vision_api_key?: string
  vision_base_url?: string
  // 高可用与兼容配置（账号级）
  backup_model_name?: string
  backup_api_key?: string
  backup_base_url?: string
  extra_body_json?: string
  fallback_reply?: string
  banned_words?: string
  reasoning_model?: boolean
  request_timeout?: number
  max_reply_tokens?: number
  temperature?: number
  config_sources?: Record<string, string>
  // 人工接管：开启后卖家手动回复只暂停该买家该商品的 AI，关键词/默认回复继续生效
  manual_reply_ai_pause_enabled?: boolean
  manual_reply_ai_pause_minutes?: number
  // 已下单用户禁止 AI 回复（命中后落默认回复）
  ai_reply_block_ordered_users?: boolean
  // 兼容旧字段（前端内部使用）
  enabled?: boolean
}

// 获取AI回复设置
export const getAIReplySettings = (cookieId: string): Promise<AIReplySettings> => {
  return get(`/ai-reply-settings/${cookieId}`)
}

// 更新AI回复设置
export const updateAIReplySettings = (cookieId: string, settings: Partial<AIReplySettings>): Promise<ApiResponse> => {
  // 只发送明确提供的字段，避免用默认值覆盖数据库中的NULL（NULL表示使用系统设置）
  const payload: Record<string, unknown> = {
    ai_enabled: settings.ai_enabled ?? settings.enabled ?? false,
    max_discount_percent: settings.max_discount_percent ?? 10,
    max_discount_amount: settings.max_discount_amount ?? 100,
    max_bargain_rounds: settings.max_bargain_rounds ?? 3,
    custom_prompts: settings.custom_prompts ?? '',
  }

  // 只有当这些字段被明确设置时才包含在请求中（undefined 表示使用系统设置）
  if (settings.model_name !== undefined) {
    payload.model_name = settings.model_name
  }
  if (settings.api_key !== undefined) {
    payload.api_key = settings.api_key
  }
  if (settings.base_url !== undefined) {
    payload.base_url = settings.base_url
  }
  // 视觉模型配置
  if (settings.vision_model_name !== undefined) {
    payload.vision_model_name = settings.vision_model_name
  }
  if (settings.vision_api_key !== undefined) {
    payload.vision_api_key = settings.vision_api_key
  }
  if (settings.vision_base_url !== undefined) {
    payload.vision_base_url = settings.vision_base_url
  }
  // 高可用与兼容配置
  if (settings.backup_model_name !== undefined) {
    payload.backup_model_name = settings.backup_model_name
  }
  if (settings.backup_api_key !== undefined) {
    payload.backup_api_key = settings.backup_api_key
  }
  if (settings.backup_base_url !== undefined) {
    payload.backup_base_url = settings.backup_base_url
  }
  if (settings.extra_body_json !== undefined) {
    payload.extra_body_json = settings.extra_body_json
  }
  if (settings.fallback_reply !== undefined) {
    payload.fallback_reply = settings.fallback_reply
  }
  // 人工接管后只暂停 AI
  if (settings.manual_reply_ai_pause_enabled !== undefined) {
    payload.manual_reply_ai_pause_enabled = settings.manual_reply_ai_pause_enabled
  }
  if (settings.manual_reply_ai_pause_minutes !== undefined) {
    payload.manual_reply_ai_pause_minutes = settings.manual_reply_ai_pause_minutes
  }
  // 已下单用户禁止 AI 回复
  if (settings.ai_reply_block_ordered_users !== undefined) {
    payload.ai_reply_block_ordered_users = settings.ai_reply_block_ordered_users
  }
  // Phase 3/4：输出护栏与模型参数
  if (settings.banned_words !== undefined) {
    payload.banned_words = settings.banned_words
  }
  if (settings.reasoning_model !== undefined) {
    payload.reasoning_model = settings.reasoning_model
  }
  if (settings.request_timeout !== undefined) {
    payload.request_timeout = settings.request_timeout
  }
  if (settings.max_reply_tokens !== undefined) {
    payload.max_reply_tokens = settings.max_reply_tokens
  }
  if (settings.temperature !== undefined) {
    payload.temperature = settings.temperature
  }

  return put(`/ai-reply-settings/${cookieId}`, payload)
}

// 获取所有账号的AI回复设置
export const getAllAIReplySettings = (): Promise<Record<string, AIReplySettings>> => {
  return get('/ai-reply-settings')
}
