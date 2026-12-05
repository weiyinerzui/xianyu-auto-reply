/**
 * 选品雷达 - 主页面：布局 + 状态管理（业务逻辑在各子组件与 api 层）
 *
 * 流程：ScanForm 发起 → 每 2 秒轮询 /progress → 完成后拉取完整榜单 → RankTable 展示。
 * 历史扫描列表可查看旧结果 / 删除。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle, History, Loader2, RefreshCw, Trash2 } from 'lucide-react'
import {
  createSelectionScan,
  deleteSelectionScan,
  getSelectionScan,
  getSelectionScanProgress,
  getSelectionScans,
  type CreateScanInput,
  type ScanProgress,
  type SelectionScan,
} from '@/api/productSelection'
import { getAccounts } from '@/api/accounts'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import type { Account } from '@/types'
import { ScanForm } from './ScanForm'
import { RankTable } from './RankTable'

const POLL_INTERVAL_MS = 2000

const STATUS_BADGE: Record<string, string> = {
  running: 'badge-primary',
  done: 'badge-success',
  failed: 'badge-danger',
  aborted: 'badge-danger',
}
const STATUS_LABEL: Record<string, string> = {
  running: '进行中',
  done: '已完成',
  failed: '失败',
  aborted: '已中止',
}

export function ProductSelection() {
  const { addToast } = useUIStore()
  const { isAuthenticated, token, _hasHydrated } = useAuthStore()
  const [accounts, setAccounts] = useState<Account[]>([])
  const [history, setHistory] = useState<SelectionScan[]>([])
  const [scanId, setScanId] = useState<number | null>(null)
  const [progress, setProgress] = useState<ScanProgress | null>(null)
  const [current, setCurrent] = useState<SelectionScan | null>(null)
  const [starting, setStarting] = useState(false)
  const pollTimer = useRef<ReturnType<typeof setInterval> | null>(null)

  const stopPolling = useCallback(() => {
    if (pollTimer.current) {
      clearInterval(pollTimer.current)
      pollTimer.current = null
    }
  }, [])

  const loadHistory = useCallback(async () => {
    try {
      setHistory(await getSelectionScans())
    } catch {
      // 历史加载失败不打断主流程
    }
  }, [])

  const loadAccounts = useCallback(async () => {
    try {
      setAccounts(await getAccounts())
    } catch {
      // ignore
    }
  }, [])

  const pollProgress = useCallback(
    async (targetScanId: number) => {
      try {
        const p = await getSelectionScanProgress(targetScanId)
        setProgress(p)
        if (p.state === 'running') return
        stopPolling()
        const scan = await getSelectionScan(targetScanId)
        setCurrent(scan)
        if (scan.status === 'done') {
          addToast({ type: 'success', message: '扫描完成' })
        } else {
          addToast({
            type: 'error',
            message: scan.error || `扫描${STATUS_LABEL[scan.status] || '未完成'}`,
          })
        }
        await loadHistory()
      } catch {
        // 单次轮询失败不打断（下一轮再试）
      }
    },
    [addToast, loadHistory, stopPolling],
  )

  const startPolling = useCallback(
    (targetScanId: number) => {
      stopPolling()
      pollTimer.current = setInterval(() => pollProgress(targetScanId), POLL_INTERVAL_MS)
    },
    [pollProgress, stopPolling],
  )

  useEffect(() => {
    if (!_hasHydrated || !isAuthenticated || !token) return
    loadAccounts()
    loadHistory()
  }, [_hasHydrated, isAuthenticated, token, loadAccounts, loadHistory])

  useEffect(() => stopPolling, [stopPolling])

  const handleStart = async (input: CreateScanInput) => {
    setStarting(true)
    try {
      const { scan_id: newScanId } = await createSelectionScan(input)
      setScanId(newScanId)
      setCurrent(null)
      setProgress({ state: 'running', done_keywords: 0, total_keywords: input.keywords.length, requests_used: 0 })
      startPolling(newScanId)
      addToast({ type: 'success', message: '扫描已开始' })
      await loadHistory()
    } catch (error: unknown) {
      const detail =
        (error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
        '发起扫描失败'
      addToast({ type: 'error', message: detail })
    } finally {
      setStarting(false)
    }
  }

  const handleLoadScan = async (target: SelectionScan) => {
    try {
      const scan = await getSelectionScan(target.id)
      setCurrent(scan)
      setScanId(target.id)
      setProgress(
        scan.status === 'running'
          ? { state: 'running' }
          : { state: scan.status },
      )
      if (scan.status === 'running') startPolling(target.id)
    } catch {
      addToast({ type: 'error', message: '读取扫描结果失败' })
    }
  }

  const handleDelete = async (target: SelectionScan) => {
    if (!confirm(`确定删除关键词「${target.keywords.join('、')}」的扫描记录吗？`)) return
    try {
      await deleteSelectionScan(target.id)
      if (scanId === target.id) {
        setScanId(null)
        setCurrent(null)
        setProgress(null)
      }
      await loadHistory()
      addToast({ type: 'success', message: '已删除' })
    } catch (error: unknown) {
      const detail =
        (error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
        '删除失败'
      addToast({ type: 'error', message: detail })
    }
  }

  const isRunning = progress?.state === 'running'
  const runningText =
    isRunning && progress
      ? `${progress.done_keywords ?? 0}/${progress.total_keywords ?? '?'} 个关键词 · 已用请求 ${progress.requests_used ?? 0}`
      : ''

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="page-title">选品雷达</h1>
          <p className="page-description">按关键词采样闲鱼搜索结果，横向比较需求与上新机会</p>
        </div>
        <button onClick={loadHistory} className="btn-ios-secondary">
          <RefreshCw className="w-4 h-4" />
          刷新历史
        </button>
      </div>

      {/* 固定三句免责说明 */}
      <div className="vben-card flex items-start gap-2 text-sm text-slate-600 dark:text-slate-300">
        <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-amber-500" />
        <p>想要数不是销量。样本只覆盖每个关键词的前几页。浏览量是单件商品的，不是品类的。</p>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <div className="lg:col-span-1">
          <ScanForm
            accounts={accounts}
            running={isRunning || false}
            onStart={handleStart}
            starting={starting}
          />
        </div>
        <div className="lg:col-span-2 space-y-4">
          {/* 进行中 */}
          {isRunning && (
            <div className="vben-card">
              <div className="flex items-center gap-3">
                <Loader2 className="w-5 h-5 animate-spin text-blue-500" />
                <div className="flex-1">
                  <p className="text-sm font-medium">{runningText}</p>
                  <p className="text-xs text-slate-500 dark:text-slate-400">
                    正在采样{progress?.current_keyword ? `：${progress.current_keyword}` : ''}（每 2 秒刷新一次）
                  </p>
                  <div className="h-2 mt-2 rounded-full bg-slate-200 dark:bg-slate-700 overflow-hidden">
                    <div
                      className="h-full rounded-full bg-blue-500 transition-all"
                      style={{
                        width: `${
                          progress?.total_keywords
                            ? Math.min(
                                ((progress.done_keywords ?? 0) / progress.total_keywords) * 100,
                                100,
                              )
                            : 0
                        }%`,
                      }}
                    />
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* 当前结果 */}
          {current && (
            <>
              {current.error && (
                <div className="vben-card text-sm text-red-600 dark:text-red-400">
                  扫描{STATUS_LABEL[current.status] || '异常'}：{current.error}
                </div>
              )}
              {current.result && <RankTable result={current.result} />}
            </>
          )}

          {!current && !isRunning && (
            <div className="vben-card text-center py-10 text-slate-500">
              发起扫描后，榜单会显示在这里
            </div>
          )}
        </div>
      </div>

      {/* 历史扫描 */}
      <div className="vben-card">
        <div className="vben-card-header">
          <h2 className="vben-card-title flex items-center gap-1.5">
            <History className="w-4 h-4" />
            历史扫描
          </h2>
          <span className="badge-primary">{history.length} 条</span>
        </div>
        <div className="overflow-x-auto">
          <table className="table-ios">
            <thead>
              <tr>
                <th>ID</th>
                <th>关键词</th>
                <th>状态</th>
                <th>创建时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {history.length === 0 ? (
                <tr>
                  <td colSpan={5} className="text-center py-6 text-slate-500">暂无扫描记录</td>
                </tr>
              ) : (
                history.map((scan) => (
                  <tr key={scan.id}>
                    <td className="text-slate-400">#{scan.id}</td>
                    <td className="max-w-[320px] truncate" title={scan.keywords.join('、')}>
                      {scan.keywords.join('、')}
                    </td>
                    <td>
                      <span className={STATUS_BADGE[scan.status] || 'badge-primary'}>
                        {STATUS_LABEL[scan.status] || scan.status}
                      </span>
                    </td>
                    <td className="text-sm">{scan.created_at || '—'}</td>
                    <td>
                      <div className="flex gap-1">
                        <button
                          onClick={() => handleLoadScan(scan)}
                          className="p-2 rounded-lg hover:bg-gray-100 dark:hover:bg-slate-700 transition-colors text-blue-500"
                          title="查看结果"
                        >
                          <RefreshCw className="w-4 h-4" />
                        </button>
                        <button
                          onClick={() => handleDelete(scan)}
                          className="p-2 rounded-lg hover:bg-red-50 dark:hover:bg-red-900/20 transition-colors"
                          title="删除"
                        >
                          <Trash2 className="w-4 h-4 text-red-500" />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
