import { del, get, post, put } from '@/utils/request'
import type { ApiResponse, MessageNotification, NotificationChannel } from '@/types'

// ========== 通知渠道 ==========

// 后端返回的通知渠道格式
interface BackendChannel {
  id: number
  name: string
  type: string
  config: string
  enabled: boolean
  created_at?: string
  updated_at?: string
}

// 将前端的 config 对象/字符串序列化为后端需要的字符串格式
const serializeChannelConfig = (config: NotificationChannel['config'] | unknown): string => {
  if (typeof config === 'string') {
    return config
  }
  if (config && typeof config === 'object') {
    try {
      return JSON.stringify(config)
    } catch {
      return '{}'
    }
  }
  return '{}'
}

// 通知模板相关常量（与后端 utils/notification_template.py 一致）
export const TEMPLATE_TYPES = [
  {
    type: 'chat' as const,
    label: '聊天消息模板',
    configKey: 'chat_template',
    variables: 'account / buyer_nick / buyer_id / message / item_id / chat_id / time',
  },
  {
    type: 'delivery' as const,
    label: '自动发货模板',
    configKey: 'delivery_template',
    variables: 'account / buyer_nick / buyer_id / item_id / chat_id / result / time',
  },
  {
    type: 'account' as const,
    label: '账号异常模板',
    configKey: 'account_template',
    variables: 'account / title / detail / chat_id / verification_url / time',
  },
]

// 获取通知渠道列表
export const getNotificationChannels = async (): Promise<{ success: boolean; data?: NotificationChannel[] }> => {
  const result = await get<BackendChannel[]>('/notification-channels')
  // 后端直接返回数组，需要转换格式
  const channels: NotificationChannel[] = (result || []).map((item) => {
    let parsedConfig: Record<string, unknown> | undefined

    if (item.config) {
      if (typeof item.config === 'string') {
        try {
          parsedConfig = JSON.parse(item.config)
        } catch {
          // 兼容旧数据或非法 JSON，避免单条配置导致整个列表加载失败
          parsedConfig = undefined
        }
      } else if (typeof item.config === 'object') {
        parsedConfig = item.config as unknown as Record<string, unknown>
      }
    }

    return {
      id: String(item.id),
      name: item.name,
      type: item.type as NotificationChannel['type'],
      config: parsedConfig,
      enabled: item.enabled,
      created_at: item.created_at,
      updated_at: item.updated_at,
    }
  })
  return { success: true, data: channels }
}

// 添加通知渠道
export const addNotificationChannel = (data: Partial<NotificationChannel>): Promise<ApiResponse> => {
  const payload = {
    ...data,
    // 后端期望 config 为字符串
    config: serializeChannelConfig(data.config),
  }
  return post('/notification-channels', payload)
}

// 更新通知渠道
export const updateNotificationChannel = (channelId: string, data: Partial<NotificationChannel>): Promise<ApiResponse> => {
  const payload: Record<string, unknown> = {
    ...data,
  }

  if ('config' in data) {
    payload.config = serializeChannelConfig(data.config)
  }

  return put(`/notification-channels/${channelId}`, payload)
}

// 删除通知渠道
export const deleteNotificationChannel = (channelId: string): Promise<ApiResponse> => {
  return del(`/notification-channels/${channelId}`)
}

// 测试通知渠道 - 后端暂未实现此接口
export const testNotificationChannel = async (_channelId: string): Promise<ApiResponse> => {
  // TODO: 后端暂未实现 POST /notification-channels/{id}/test 接口
  return { success: false, message: '通知渠道测试功能暂未实现' }
}

// ========== 消息通知 ==========

// 后端返回格式: { cookie_id: [ { id, channel_id, enabled, notify_types, channel_name, channel_type, channel_config } ] }
interface BackendNotification {
  id: number
  channel_id: number
  enabled: boolean
  notify_types?: string
  channel_name?: string
  channel_type?: string
  channel_config?: string
}

// 通知事件类型选项（与后端 utils/notification_types.py 一致，不含 monitor）
export const NOTIFICATION_TYPE_OPTIONS = [
  { value: 'chat', label: '聊天消息' },
  { value: 'delivery', label: '自动发货' },
  { value: 'account', label: '账号异常' },
] as const

// 解析后端返回的订阅文本为选中数组（缺省/脏数据回退全类型）
export const parseNotifyTypes = (raw?: string): string[] => {
  const fallback: string[] = NOTIFICATION_TYPE_OPTIONS.map((opt) => opt.value)
  if (!raw || !raw.trim()) return [...fallback]
  const selected = raw
    .split(',')
    .map((item) => item.trim())
    .filter((item) => fallback.includes(item))
  return selected.length > 0 ? selected : [...fallback]
}

// 通知事件类型中文标签
export const notifyTypeLabel = (type: string): string =>
  NOTIFICATION_TYPE_OPTIONS.find((opt) => opt.value === type)?.label || type

// 获取所有消息通知配置
export const getMessageNotifications = async (): Promise<{ success: boolean; data?: MessageNotification[] }> => {
  const result = await get<Record<string, BackendNotification[]>>('/message-notifications')
  // 将嵌套对象转换为数组
  const notifications: MessageNotification[] = []
  for (const [cookieId, channelList] of Object.entries(result || {})) {
    if (Array.isArray(channelList)) {
      for (const item of channelList) {
        notifications.push({
          cookie_id: cookieId,
          channel_id: item.channel_id,
          channel_name: item.channel_name,
          enabled: item.enabled,
          notify_types: item.notify_types,
        })
      }
    }
  }
  return { success: true, data: notifications }
}

// 设置消息通知 - 后端接口需要 cookie_id 作为路径参数；notifyTypes 为空时后端保留原订阅
export const setMessageNotification = (
  cookieId: string,
  channelId: number,
  enabled: boolean,
  notifyTypes?: string,
): Promise<ApiResponse> => {
  return post(`/message-notifications/${cookieId}`, {
    channel_id: channelId,
    enabled,
    notify_types: notifyTypes,
  })
}

// 校验通知模板（保存前调用）
export const validateNotificationTemplate = async (
  type: 'chat' | 'delivery' | 'account',
  template: string,
): Promise<{ valid: boolean; error: string }> => {
  const result = await post<{ valid: boolean; error: string }>('/notification-templates/validate', {
    type,
    template,
  })
  return { valid: !!result?.valid, error: result?.error || '' }
}

// 删除消息通知
export const deleteMessageNotification = (notificationId: string): Promise<ApiResponse> => {
  return del(`/message-notifications/${notificationId}`)
}

// 删除账号的所有消息通知
export const deleteAccountNotifications = (cookieId: string): Promise<ApiResponse> => {
  return del(`/message-notifications/account/${cookieId}`)
}
