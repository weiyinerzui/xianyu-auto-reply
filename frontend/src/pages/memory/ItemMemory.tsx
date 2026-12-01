import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  BookOpen,
  Brain,
  Check,
  Database,
  Loader2,
  RefreshCw,
  TrendingUp,
  Users,
  X,
} from 'lucide-react'
import { getAccountDetails } from '@/api/accounts'
import type { AccountDetail } from '@/types'
import {
  type AiCallStats,
  batchReviewSuggestions,
  type ConversationFunnel,
  type CustomerProfileRow,
  type FaqRow,
  getCustomerProfiles,
  getFaqStats,
  getKnowledgeSuggestions,
  getMemoryHealth,
  getMemoryItems,
  getStrategyLeaderboard,
  type KnowledgeBaseDraft,
  type MemoryHealth,
  type MemoryItem,
  previewItemKnowledgeBase,
  publishItemKnowledgeBase,
  rebuildFaqStats,
  type StrategyRow,
  type SuggestionRow,
} from '@/api/memory'
import { useUIStore } from '@/store/uiStore'
import { cn } from '@/utils/cn'

type TabKey = 'health' | 'pre_sale' | 'post_sale' | 'refund' | 'pending' | 'strategy' | 'profiles'

const TABS: { key: TabKey; label: string }[] = [
  { key: 'health', label: '健康度' },
  { key: 'pre_sale', label: '售前 FAQ' },
  { key: 'post_sale', label: '售后 FAQ' },
  { key: 'refund', label: '退款 FAQ' },
  { key: 'pending', label: '待审核' },
  { key: 'strategy', label: '策略效果' },
  { key: 'profiles', label: '客户画像' },
]

const STAGE_LABELS: Record<string, string> = {
  pre_sale: '售前',
  post_sale: '售后',
  refund: '退款',
  unknown: '未知',
}

function formatPercent(value?: number): string {
  return `${Math.round((value || 0) * 1000) / 10}%`
}

export function ItemMemory() {
  const { addToast } = useUIStore()
  const [accounts, setAccounts] = useState<AccountDetail[]>([])
  const [cookieId, setCookieId] = useState('')
  const [items, setItems] = useState<MemoryItem[]>([])
  const [itemId, setItemId] = useState('')
  const [tab, setTab] = useState<TabKey>('health')
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)

  const [faqRows, setFaqRows] = useState<FaqRow[]>([])
  const [suggestions, setSuggestions] = useState<SuggestionRow[]>([])
  const [selectedSuggestions, setSelectedSuggestions] = useState<number[]>([])
  const [health, setHealth] = useState<MemoryHealth | null>(null)
  const [funnel, setFunnel] = useState<ConversationFunnel | null>(null)
  const [aiStats, setAiStats] = useState<AiCallStats | null>(null)
  const [strategies, setStrategies] = useState<StrategyRow[]>([])
  const [profiles, setProfiles] = useState<CustomerProfileRow[]>([])

  const [kbPreview, setKbPreview] = useState<KnowledgeBaseDraft | null>(null)
  const [kbDraftText, setKbDraftText] = useState('')
  const [kbIncludePending, setKbIncludePending] = useState(false)

  useEffect(() => {
    getAccountDetails()
      .then((data) => {
        setAccounts(data)
        if (data.length > 0) setCookieId(data[0].id)
      })
      .catch(() => addToast({ type: 'error', message: '加载账号列表失败' }))
  }, [addToast])

  const loadItems = useCallback(async () => {
    if (!cookieId) return
    try {
      const result = await getMemoryItems(cookieId)
      setItems(result.data || [])
      if (!itemId && (result.data || []).length > 0) setItemId(result.data[0].item_id)
    } catch {
      addToast({ type: 'error', message: '加载商品记忆库失败' })
    }
  }, [cookieId, itemId, addToast])

  const loadTab = useCallback(async () => {
    if (!cookieId) return
    setLoading(true)
    try {
      if (tab === 'health') {
        const result = await getMemoryHealth(cookieId)
        setHealth(result.health)
        setFunnel(result.funnel)
        setAiStats(result.ai)
      } else if (tab === 'pre_sale' || tab === 'post_sale' || tab === 'refund') {
        const result = await getFaqStats(cookieId, {
          item_id: itemId || undefined,
          sales_stage: tab,
          limit: 200,
        })
        setFaqRows(result.data || [])
      } else if (tab === 'pending') {
        const result = await getKnowledgeSuggestions(cookieId, {
          status: 'pending',
          item_id: itemId || undefined,
          limit: 100,
        })
        setSuggestions(result.data || [])
        setSelectedSuggestions([])
      } else if (tab === 'strategy') {
        const result = await getStrategyLeaderboard(cookieId)
        setStrategies(result.data || [])
      } else if (tab === 'profiles') {
        const result = await getCustomerProfiles(cookieId)
        setProfiles(result.data || [])
      }
    } catch {
      addToast({ type: 'error', message: '加载记忆库数据失败' })
    } finally {
      setLoading(false)
    }
  }, [cookieId, itemId, tab, addToast])

  useEffect(() => {
    loadItems()
  }, [cookieId]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    loadTab()
  }, [loadTab])

  const handleRebuildFaq = async () => {
    if (!cookieId) return
    setBusy(true)
    try {
      const result = await rebuildFaqStats(cookieId)
      addToast({
        type: 'success',
        message: `FAQ 重建完成：${result.questions ?? 0} 个问题`,
      })
      await loadItems()
      await loadTab()
    } catch {
      addToast({ type: 'error', message: 'FAQ 重建失败' })
    } finally {
      setBusy(false)
    }
  }

  const handleReview = async (id: number, action: 'approve' | 'reject') => {
    setBusy(true)
    try {
      const result = action === 'approve'
        ? await batchReviewSuggestions([id], 'approve')
        : await batchReviewSuggestions([id], 'reject')
      if (!result.success) throw new Error('failed')
      addToast({
        type: 'success',
        message: action === 'approve' ? '已通过并重建知识库' : '已拒绝',
      })
      await loadTab()
      await loadItems()
    } catch {
      addToast({ type: 'error', message: '审核失败' })
    } finally {
      setBusy(false)
    }
  }

  const handleBatchReview = async (action: 'approve' | 'reject') => {
    if (selectedSuggestions.length === 0) {
      addToast({ type: 'warning', message: '请先选择建议' })
      return
    }
    setBusy(true)
    try {
      const result = await batchReviewSuggestions(selectedSuggestions, action)
      addToast({
        type: 'success',
        message: `已处理 ${result.updated ?? 0} 条建议`,
      })
      setSelectedSuggestions([])
      await loadTab()
      await loadItems()
    } catch {
      addToast({ type: 'error', message: '批量审核失败' })
    } finally {
      setBusy(false)
    }
  }

  const handlePreviewKb = async () => {
    if (!cookieId || !itemId) {
      addToast({ type: 'warning', message: '请先选择商品' })
      return
    }
    setBusy(true)
    try {
      const result = await previewItemKnowledgeBase(cookieId, itemId, kbIncludePending)
      setKbPreview(result)
      setKbDraftText(result.text || '')
    } catch {
      addToast({ type: 'error', message: '知识库预览失败' })
    } finally {
      setBusy(false)
    }
  }

  const handlePublishKb = async () => {
    if (!cookieId || !itemId) return
    setBusy(true)
    try {
      const result = await publishItemKnowledgeBase(cookieId, itemId, {
        include_pending: kbIncludePending,
        text: kbDraftText || undefined,
      })
      addToast({
        type: 'success',
        message: `知识库已发布${result.version ? `（版本 ${result.version}）` : ''}`,
      })
      setKbPreview(null)
      await loadItems()
    } catch {
      addToast({ type: 'error', message: '知识库发布失败' })
    } finally {
      setBusy(false)
    }
  }

  const currentItem = useMemo(
    () => items.find((item) => item.item_id === itemId),
    [items, itemId],
  )

  return (
    <div className="space-y-4">
      <div className="page-header flex-between">
        <div>
          <h1 className="page-title flex items-center gap-2">
            <Brain className="w-5 h-5 text-purple-500" />
            商品记忆库
          </h1>
          <p className="page-description">沉淀同款商品问答，区分售前/售后，持续优化话术与转化</p>
        </div>
        <button onClick={() => { loadItems(); loadTab() }} className="btn-ios-secondary">
          <RefreshCw className="w-4 h-4" />
          刷新
        </button>
      </div>

      <div className="vben-card p-4">
        <div className="grid gap-3 md:grid-cols-3">
          <div className="input-group">
            <label className="input-label text-xs">账号</label>
            <select
              value={cookieId}
              onChange={(e) => { setCookieId(e.target.value); setItemId(''); setKbPreview(null) }}
              className="input-ios"
            >
              {accounts.map((account) => (
                <option key={account.id} value={account.id}>{account.id}</option>
              ))}
            </select>
          </div>
          <div className="input-group">
            <label className="input-label text-xs">商品</label>
            <select
              value={itemId}
              onChange={(e) => { setItemId(e.target.value); setKbPreview(null) }}
              className="input-ios"
            >
              <option value="">全部商品</option>
              {items.map((item) => (
                <option key={item.item_id} value={item.item_id}>
                  {item.item_title || item.item_id}（待审 {item.pending_count}）
                </option>
              ))}
            </select>
          </div>
          <div className="flex items-end">
            <button
              onClick={handleRebuildFaq}
              className="btn-ios-secondary w-full"
              disabled={busy || !cookieId}
            >
              {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Database className="w-4 h-4" />}
              重建 FAQ 统计
            </button>
          </div>
        </div>
        {currentItem && (
          <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
            {currentItem.item_title || currentItem.item_id} · FAQ {currentItem.faq_count} 个 / 提问 {currentItem.ask_count} 次 ·
            知识库 {currentItem.has_knowledge_base ? `${currentItem.kb_chars} 字（${currentItem.kb_version || '未版本化'}）` : '未发布'}
          </p>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        {TABS.map((item) => (
          <button
            key={item.key}
            onClick={() => setTab(item.key)}
            className={cn(
              'px-3 py-1.5 rounded-md text-sm transition-colors',
              tab === item.key
                ? 'bg-blue-600 text-white'
                : 'bg-white dark:bg-slate-800 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700',
            )}
          >
            {item.label}
          </button>
        ))}
      </div>

      {loading ? (
        <div className="vben-card p-10 flex items-center justify-center">
          <Loader2 className="w-6 h-6 animate-spin text-blue-500" />
        </div>
      ) : (
        <>
          {tab === 'health' && (
            <div className="space-y-4">
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <StatCard icon={BookOpen} label="知识库覆盖" value={formatPercent(health?.kb_coverage)} sub={`${health?.items_with_kb ?? 0}/${health?.items ?? 0} 个商品`} />
                <StatCard icon={AlertTriangle} label="待审核建议" value={String(health?.pending_suggestions ?? 0)} sub={`积压超 14 天 ${health?.stale_pending ?? 0} 条`} />
                <StatCard icon={TrendingUp} label="订单转化率" value={formatPercent(funnel?.conversion_rate)} sub={`成交 ${funnel?.converted ?? 0} / 归因订单 ${funnel?.total ?? 0}`} />
                <StatCard icon={Users} label="退款率" value={formatPercent(funnel?.refund_rate)} sub={`退款 ${funnel?.refund ?? 0} 单`} />
              </div>
              <div className="grid gap-4 lg:grid-cols-2">
                <div className="vben-card p-4">
                  <h3 className="text-sm font-medium mb-3">FAQ 结构</h3>
                  <div className="space-y-2 text-sm">
                    <Row label="问题总数" value={health?.faq_questions ?? 0} />
                    <Row label="累计提问" value={health?.faq_asks ?? 0} />
                    <Row label="售前问题" value={health?.faq_pre_sale ?? 0} />
                    <Row label="售后/退款问题" value={health?.faq_after_sale ?? 0} />
                    <Row label="最近进化" value={health?.last_evolution_at || '尚未运行'} />
                  </div>
                </div>
                <div className="vben-card p-4">
                  <h3 className="text-sm font-medium mb-3">AI 调用健康度（{aiStats?.total ?? 0} 次）</h3>
                  <div className="space-y-2 text-sm">
                    <Row label="成功率" value={formatPercent(aiStats?.success_rate)} />
                    <Row label="空回复率" value={formatPercent(aiStats?.empty_rate)} />
                    <Row label="P50 延迟" value={`${aiStats?.latency_p50_ms ?? 0} ms`} />
                    <Row label="P95 延迟" value={`${aiStats?.latency_p95_ms ?? 0} ms`} />
                    <Row label="失败模型" value={(aiStats?.top_failing_models || []).map((m) => `${m.model}(${m.failures})`).join('、') || '无'} />
                  </div>
                </div>
              </div>
            </div>
          )}

          {(tab === 'pre_sale' || tab === 'post_sale' || tab === 'refund') && (
            <div className="vben-card overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="table-header">
                    <th className="table-cell text-left">问题</th>
                    <th className="table-cell text-left">建议回答</th>
                    <th className="table-cell text-right">提问次数</th>
                    <th className="table-cell text-center">状态</th>
                    <th className="table-cell text-left">最近提问</th>
                  </tr>
                </thead>
                <tbody>
                  {faqRows.length === 0 ? (
                    <EmptyRow colSpan={5} text="暂无 FAQ，先运行记忆进化或重建统计" />
                  ) : faqRows.map((row) => (
                    <tr key={row.id} className="table-row">
                      <td className="table-cell max-w-xs">
                        <div className="font-medium text-slate-800 dark:text-slate-100">{row.question}</div>
                        {row.item_id && <div className="text-xs text-slate-400">商品 {row.item_id}</div>}
                      </td>
                      <td className="table-cell max-w-md text-slate-600 dark:text-slate-300">{row.suggested_answer || '-'}</td>
                      <td className="table-cell text-right font-mono">{row.ask_count}</td>
                      <td className="table-cell text-center"><StatusBadge status={row.status} /></td>
                      <td className="table-cell text-xs text-slate-500">{row.last_asked_at || '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {tab === 'pending' && (
            <div className="space-y-4">
              <div className="vben-card p-4 flex flex-wrap items-center gap-2">
                <button
                  className="btn-ios-primary text-xs"
                  disabled={busy || selectedSuggestions.length === 0}
                  onClick={() => handleBatchReview('approve')}
                >
                  <Check className="w-4 h-4" />
                  批量通过（{selectedSuggestions.length}）
                </button>
                <button
                  className="btn-ios-secondary text-xs"
                  disabled={busy || selectedSuggestions.length === 0}
                  onClick={() => handleBatchReview('reject')}
                >
                  <X className="w-4 h-4" />
                  批量拒绝
                </button>
                <span className="text-xs text-slate-500">通过后自动按去重/限长规则重建商品知识库</span>
              </div>

              <div className="vben-card overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="table-header">
                      <th className="table-cell w-10">
                        <input
                          type="checkbox"
                          checked={suggestions.length > 0 && selectedSuggestions.length === suggestions.length}
                          onChange={(e) => setSelectedSuggestions(e.target.checked ? suggestions.map((s) => s.id) : [])}
                        />
                      </th>
                      <th className="table-cell text-left">问题</th>
                      <th className="table-cell text-left">建议回答</th>
                      <th className="table-cell text-center">阶段</th>
                      <th className="table-cell text-right">次数</th>
                      <th className="table-cell text-center">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {suggestions.length === 0 ? (
                      <EmptyRow colSpan={6} text="暂无待审核建议" />
                    ) : suggestions.map((row) => (
                      <tr key={row.id} className="table-row">
                        <td className="table-cell">
                          <input
                            type="checkbox"
                            checked={selectedSuggestions.includes(row.id)}
                            onChange={(e) => setSelectedSuggestions((prev) =>
                              e.target.checked ? [...prev, row.id] : prev.filter((id) => id !== row.id))}
                          />
                        </td>
                        <td className="table-cell max-w-xs">
                          <div className="font-medium text-slate-800 dark:text-slate-100">{row.question}</div>
                          <div className="text-xs text-slate-400">商品 {row.item_id}</div>
                        </td>
                        <td className="table-cell max-w-md text-slate-600 dark:text-slate-300">{row.suggested_answer || '-'}</td>
                        <td className="table-cell text-center text-xs">{STAGE_LABELS[row.sales_stage || 'unknown'] || row.sales_stage}</td>
                        <td className="table-cell text-right font-mono">{row.ask_count}</td>
                        <td className="table-cell text-center whitespace-nowrap">
                          <button className="text-green-600 hover:underline text-xs mr-2" disabled={busy} onClick={() => handleReview(row.id, 'approve')}>通过</button>
                          <button className="text-red-500 hover:underline text-xs" disabled={busy} onClick={() => handleReview(row.id, 'reject')}>拒绝</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="vben-card p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-medium">知识库预览与发布</h3>
                  <label className="flex items-center gap-2 text-xs text-slate-500">
                    <input type="checkbox" checked={kbIncludePending} onChange={(e) => setKbIncludePending(e.target.checked)} />
                    包含待审核问题
                  </label>
                </div>
                <div className="flex gap-2">
                  <button className="btn-ios-secondary text-xs" disabled={busy || !itemId} onClick={handlePreviewKb}>
                    <BookOpen className="w-4 h-4" />
                    预览
                  </button>
                  <button className="btn-ios-primary text-xs" disabled={busy || !itemId || !kbDraftText} onClick={handlePublishKb}>
                    发布到商品知识库
                  </button>
                </div>
                {kbPreview && (
                  <div className="space-y-2">
                    <div className="text-xs text-slate-500">
                      版本 {kbPreview.version} · {kbPreview.char_count} 字 · FAQ {kbPreview.faq_count} 条
                    </div>
                    <textarea
                      value={kbDraftText}
                      onChange={(e) => setKbDraftText(e.target.value)}
                      rows={12}
                      className="input-ios font-mono text-xs w-full resize-y"
                    />
                  </div>
                )}
              </div>
            </div>
          )}

          {tab === 'strategy' && (
            <div className="vben-card overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="table-header">
                    <th className="table-cell text-left">客户类型</th>
                    <th className="table-cell text-left">策略</th>
                    <th className="table-cell text-right">成交</th>
                    <th className="table-cell text-right">失败</th>
                    <th className="table-cell text-right">有效分</th>
                    <th className="table-cell text-center">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {strategies.length === 0 ? (
                    <EmptyRow colSpan={6} text="暂无策略模板" />
                  ) : strategies.map((row, index) => (
                    <tr key={`${row.customer_type}-${index}`} className="table-row">
                      <td className="table-cell font-mono text-xs">{row.customer_type}</td>
                      <td className="table-cell max-w-xl text-slate-600 dark:text-slate-300">{row.strategy_text}</td>
                      <td className="table-cell text-right">{row.success_count}</td>
                      <td className="table-cell text-right">{row.fail_count}</td>
                      <td className="table-cell text-right font-mono">{row.effectiveness_score?.toFixed(2)}</td>
                      <td className="table-cell text-center">
                        <span className={cn('text-xs', row.is_active ? 'text-green-600' : 'text-slate-400')}>
                          {row.is_active ? '启用' : '停用'}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {tab === 'profiles' && (
            <div className="vben-card overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="table-header">
                    <th className="table-cell text-left">客户</th>
                    <th className="table-cell text-left">商品</th>
                    <th className="table-cell text-left">类型</th>
                    <th className="table-cell text-left">画像</th>
                    <th className="table-cell text-right">对话数</th>
                  </tr>
                </thead>
                <tbody>
                  {profiles.length === 0 ? (
                    <EmptyRow colSpan={5} text="暂无客户画像" />
                  ) : profiles.map((row) => (
                    <tr key={`${row.customer_id}-${row.item_id || ''}`} className="table-row">
                      <td className="table-cell font-mono text-xs">{row.customer_id}</td>
                      <td className="table-cell text-xs">{row.item_id || '-'}</td>
                      <td className="table-cell text-xs">{row.customer_type || '-'}</td>
                      <td className="table-cell max-w-lg text-slate-600 dark:text-slate-300">{row.profile_summary || '-'}</td>
                      <td className="table-cell text-right">{row.conversation_count ?? 0}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  )
}

function StatCard({ icon: Icon, label, value, sub }: {
  icon: React.ElementType
  label: string
  value: string
  sub?: string
}) {
  return (
    <div className="vben-card p-4">
      <div className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
        <Icon className="w-4 h-4" />
        {label}
      </div>
      <div className="mt-2 text-2xl font-semibold text-slate-800 dark:text-slate-100">{value}</div>
      {sub && <div className="mt-1 text-xs text-slate-400">{sub}</div>}
    </div>
  )
}

function Row({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-slate-500 dark:text-slate-400">{label}</span>
      <span className="text-slate-800 dark:text-slate-100 text-right">{value}</span>
    </div>
  )
}

function StatusBadge({ status }: { status: string }) {
  const styles: Record<string, string> = {
    approved: 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400',
    pending: 'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-400',
    rejected: 'bg-slate-100 text-slate-500 dark:bg-slate-700 dark:text-slate-400',
  }
  const labels: Record<string, string> = { approved: '已审核', pending: '待审核', rejected: '已拒绝' }
  return (
    <span className={cn('px-2 py-0.5 rounded text-xs', styles[status] || styles.pending)}>
      {labels[status] || status}
    </span>
  )
}

function EmptyRow({ colSpan, text }: { colSpan: number; text: string }) {
  return (
    <tr>
      <td colSpan={colSpan} className="table-cell text-center text-slate-400 py-8">{text}</td>
    </tr>
  )
}
