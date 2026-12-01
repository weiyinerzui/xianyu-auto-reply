import { useCallback, useEffect, useState } from 'react'
import { KeyRound, RefreshCw, ChevronLeft, ChevronRight } from 'lucide-react'
import { getLoginLogs, type LoginLog } from '@/api/admin'
import { useUIStore } from '@/store/uiStore'
import { useAuthStore } from '@/store/authStore'
import { PageLoading } from '@/components/common/Loading'
import { Select } from '@/components/common/Select'

const LOGIN_TYPE_LABELS: Record<string, string> = {
  password: '用户名密码',
  email_password: '邮箱密码',
  email_code: '邮箱验证码',
  register: '注册',
  send_code: '发送验证码',
}

const PAGE_SIZE = 50

export function LoginLogs() {
  const { addToast } = useUIStore()
  const { isAuthenticated, token, _hasHydrated } = useAuthStore()
  const [loading, setLoading] = useState(true)
  const [logs, setLogs] = useState<LoginLog[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [resultFilter, setResultFilter] = useState('')
  const [typeFilter, setTypeFilter] = useState('')

  const loadLogs = useCallback(async () => {
    if (!_hasHydrated || !isAuthenticated || !token) return
    try {
      setLoading(true)
      const result = await getLoginLogs({
        page,
        limit: PAGE_SIZE,
        success: resultFilter === '' ? undefined : resultFilter === 'success',
        login_type: typeFilter || undefined,
      })
      if (result.success) {
        setLogs(result.data || [])
        setTotal(result.total || 0)
      } else {
        addToast({ type: 'error', message: '加载登录日志失败' })
      }
    } catch {
      addToast({ type: 'error', message: '加载登录日志失败' })
    } finally {
      setLoading(false)
    }
  }, [_hasHydrated, isAuthenticated, token, page, resultFilter, typeFilter, addToast])

  useEffect(() => {
    void loadLogs()
  }, [loadLogs])

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  if (loading && logs.length === 0) {
    return <PageLoading />
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="page-title">登录日志</h1>
          <p className="page-description">登录、注册与验证码发送审计（不含密码与验证码明文）</p>
        </div>
        <button onClick={() => void loadLogs()} className="btn-ios-secondary ">
          <RefreshCw className="w-4 h-4" />
          刷新
        </button>
      </div>

      <div className="vben-card">
        <div className="vben-card-body">
          <div className="grid gap-4 sm:grid-cols-2 max-w-xl">
            <div className="input-group">
              <label className="input-label">结果</label>
              <Select
                value={resultFilter}
                onChange={(value) => {
                  setPage(1)
                  setResultFilter(value)
                }}
                options={[
                  { value: '', label: '全部' },
                  { value: 'success', label: '成功' },
                  { value: 'failed', label: '失败' },
                ]}
                placeholder="全部"
              />
            </div>
            <div className="input-group">
              <label className="input-label">方式</label>
              <Select
                value={typeFilter}
                onChange={(value) => {
                  setPage(1)
                  setTypeFilter(value)
                }}
                options={[
                  { value: '', label: '全部' },
                  ...Object.entries(LOGIN_TYPE_LABELS).map(([value, label]) => ({ value, label })),
                ]}
                placeholder="全部"
              />
            </div>
          </div>
        </div>
      </div>

      <div className="vben-card">
        <div className="vben-card-header">
          <h2 className="vben-card-title">
            <KeyRound className="w-4 h-4 text-blue-500" />
            登录记录
          </h2>
          <span className="badge-primary">{total} 条记录</span>
        </div>
        <div className="overflow-x-auto">
          <table className="table-ios">
            <thead>
              <tr>
                <th>时间</th>
                <th>账号</th>
                <th>邮箱</th>
                <th>IP</th>
                <th>方式</th>
                <th>结果</th>
                <th>原因</th>
              </tr>
            </thead>
            <tbody>
              {logs.length === 0 ? (
                <tr>
                  <td colSpan={7} className="text-center py-8 text-slate-500 dark:text-slate-400">
                    <div className="flex flex-col items-center gap-2">
                      <KeyRound className="w-12 h-12 text-slate-300 dark:text-slate-600" />
                      <p>暂无登录日志</p>
                    </div>
                  </td>
                </tr>
              ) : (
                logs.map((log) => (
                  <tr key={log.id}>
                    <td className="text-slate-500 dark:text-slate-400 text-sm whitespace-nowrap">
                      {log.created_at ? new Date(log.created_at.replace(' ', 'T') + 'Z').toLocaleString() : '-'}
                    </td>
                    <td className="font-medium">{log.username || '-'}</td>
                    <td className="text-slate-500 dark:text-slate-400">{log.email || '-'}</td>
                    <td className="text-slate-500 dark:text-slate-400">{log.client_ip || '-'}</td>
                    <td className="text-slate-500 dark:text-slate-400">
                      {LOGIN_TYPE_LABELS[log.login_type] || log.login_type || '-'}
                    </td>
                    <td>
                      <span className={`text-xs px-2 py-1 rounded ${
                        log.success
                          ? 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400'
                          : 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400'
                      }`}>
                        {log.success ? '成功' : '失败'}
                      </span>
                    </td>
                    <td className="max-w-[240px] text-slate-500 dark:text-slate-400">
                      <span className="block truncate cursor-help" title={log.reason || ''}>
                        {log.reason || '-'}
                      </span>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        <div className="flex items-center justify-between px-4 py-3 border-t border-slate-200 dark:border-slate-700">
          <span className="text-sm text-slate-500 dark:text-slate-400">
            第 {page} / {totalPages} 页
          </span>
          <div className="flex gap-2">
            <button
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1}
              className="btn-ios-secondary disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <ChevronLeft className="w-4 h-4" />
              上一页
            </button>
            <button
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              disabled={page >= totalPages}
              className="btn-ios-secondary disabled:opacity-50 disabled:cursor-not-allowed"
            >
              下一页
              <ChevronRight className="w-4 h-4" />
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

export default LoginLogs
