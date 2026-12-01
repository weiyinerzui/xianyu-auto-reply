/**
 * 商品上新/降价监控（最小版）
 *
 * 功能：
 * 1. 列表展示监控任务（关键词、类型、价格区间、排序、启停状态）
 * 2. 新增 / 编辑 / 启停 / 删除任务表单
 * 3. 采集执行频率由「系统设置 → 定时任务管理」的 listing_monitor 控制
 */
import { useState, useEffect } from 'react'
import type { FormEvent } from 'react'
import { motion } from 'framer-motion'
import { Radar, RefreshCw, Plus, Edit2, Trash2, Power, PowerOff, X, Loader2 } from 'lucide-react'
import {
  getListingMonitorTasks,
  createListingMonitorTask,
  updateListingMonitorTask,
  deleteListingMonitorTask,
  SORT_OPTIONS,
  type ListingMonitorTask,
} from '@/api/listingMonitor'
import { getAccounts } from '@/api/accounts'
import { useUIStore } from '@/store/uiStore'
import { useAuthStore } from '@/store/authStore'
import { PageLoading } from '@/components/common/Loading'
import { Select } from '@/components/common/Select'
import type { Account } from '@/types'

const MONITOR_TYPE_OPTIONS = [
  { value: 'new', label: '上新监控（报新出现商品）' },
  { value: 'price_drop', label: '降价监控（报价格下降）' },
]

const monitorTypeLabel = (type: string) =>
  type === 'new' ? '上新监控' : '降价监控'

const formatPrice = (price: number | null) =>
  price === null || price === undefined ? '不限' : `¥${price}`

export function ListingMonitor() {
  const { addToast } = useUIStore()
  const { isAuthenticated, token, _hasHydrated } = useAuthStore()
  const [loading, setLoading] = useState(true)
  const [tasks, setTasks] = useState<ListingMonitorTask[]>([])
  const [accounts, setAccounts] = useState<Account[]>([])
  const [isModalOpen, setIsModalOpen] = useState(false)
  const [editingTask, setEditingTask] = useState<ListingMonitorTask | null>(null)
  const [saving, setSaving] = useState(false)
  // 表单状态
  const [formAccountId, setFormAccountId] = useState('')
  const [formKeyword, setFormKeyword] = useState('')
  const [formMonitorType, setFormMonitorType] = useState('new')
  const [formPriceMin, setFormPriceMin] = useState('')
  const [formPriceMax, setFormPriceMax] = useState('')
  const [formSort, setFormSort] = useState('')
  const [formEnabled, setFormEnabled] = useState(true)

  const loadTasks = async () => {
    if (!_hasHydrated || !isAuthenticated || !token) return
    try {
      setLoading(true)
      setTasks(await getListingMonitorTasks())
    } catch {
      addToast({ type: 'error', message: '加载商品监控任务失败' })
    } finally {
      setLoading(false)
    }
  }

  const loadAccounts = async () => {
    if (!_hasHydrated || !isAuthenticated || !token) return
    try {
      setAccounts(await getAccounts())
    } catch {
      // ignore
    }
  }

  useEffect(() => {
    if (!_hasHydrated || !isAuthenticated || !token) return
    loadTasks()
    loadAccounts()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [_hasHydrated, isAuthenticated, token])

  const handleToggleEnabled = async (task: ListingMonitorTask) => {
    try {
      await updateListingMonitorTask(task.id, { enabled: !task.enabled })
      addToast({ type: 'success', message: task.enabled ? '任务已暂停' : '任务已启用' })
      loadTasks()
    } catch {
      addToast({ type: 'error', message: '操作失败' })
    }
  }

  const handleDelete = async (task: ListingMonitorTask) => {
    if (!confirm(`确定要删除关键词「${task.keyword}」的监控任务吗？（价格快照会一并删除）`)) return
    try {
      await deleteListingMonitorTask(task.id)
      addToast({ type: 'success', message: '监控任务已删除' })
      loadTasks()
    } catch {
      addToast({ type: 'error', message: '删除失败' })
    }
  }

  const openAddModal = () => {
    setEditingTask(null)
    setFormAccountId('')
    setFormKeyword('')
    setFormMonitorType('new')
    setFormPriceMin('')
    setFormPriceMax('')
    setFormSort('')
    setFormEnabled(true)
    setIsModalOpen(true)
  }

  const openEditModal = (task: ListingMonitorTask) => {
    setEditingTask(task)
    setFormAccountId(task.cookie_id)
    setFormKeyword(task.keyword)
    setFormMonitorType(task.monitor_type)
    setFormPriceMin(task.price_min === null ? '' : String(task.price_min))
    setFormPriceMax(task.price_max === null ? '' : String(task.price_max))
    setFormSort(task.sort_str || '')
    setFormEnabled(task.enabled)
    setIsModalOpen(true)
  }

  const closeModal = () => {
    setIsModalOpen(false)
    setEditingTask(null)
  }

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    const keyword = formKeyword.trim()
    if (!editingTask && !formAccountId) {
      addToast({ type: 'warning', message: '请选择采集账号' })
      return
    }
    if (!keyword) {
      addToast({ type: 'warning', message: '请输入监控关键词' })
      return
    }
    const priceMin = formPriceMin.trim() === '' ? null : Number(formPriceMin)
    const priceMax = formPriceMax.trim() === '' ? null : Number(formPriceMax)
    if (priceMin !== null && (Number.isNaN(priceMin) || priceMin < 0)) {
      addToast({ type: 'warning', message: '最低价格无效' })
      return
    }
    if (priceMax !== null && (Number.isNaN(priceMax) || priceMax < 0)) {
      addToast({ type: 'warning', message: '最高价格无效' })
      return
    }
    if (priceMin !== null && priceMax !== null && priceMin > priceMax) {
      addToast({ type: 'warning', message: '最低价不能高于最高价' })
      return
    }

    setSaving(true)
    try {
      const payload = {
        keyword,
        monitor_type: formMonitorType as 'new' | 'price_drop',
        price_min: priceMin,
        price_max: priceMax,
        sort_str: formSort,
        enabled: formEnabled,
      }
      if (editingTask) {
        await updateListingMonitorTask(editingTask.id, payload)
        addToast({ type: 'success', message: '监控任务已更新' })
      } else {
        await createListingMonitorTask({ ...payload, cookie_id: formAccountId })
        addToast({ type: 'success', message: '监控任务已创建' })
      }
      closeModal()
      loadTasks()
    } catch {
      addToast({ type: 'error', message: '保存失败' })
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return <PageLoading />
  }

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="page-title">商品监控</h1>
          <p className="page-description">
            按关键词监控闲鱼商品上新与降价，命中后通过该账号的消息通知渠道推送
          </p>
        </div>
        <div className="flex gap-3">
          <button onClick={openAddModal} className="btn-ios-primary">
            <Plus className="w-4 h-4" />
            新建监控
          </button>
          <button onClick={loadTasks} className="btn-ios-secondary">
            <RefreshCw className="w-4 h-4" />
            刷新
          </button>
        </div>
      </div>

      {/* 任务列表 */}
      <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} className="vben-card">
        <div className="vben-card-header flex items-center justify-between">
          <h2 className="vben-card-title">
            <Radar className="w-4 h-4" />
            监控任务
          </h2>
          <span className="badge-primary">{tasks.length} 个任务</span>
        </div>
        <div className="overflow-x-auto">
          <table className="table-ios">
            <thead>
              <tr>
                <th>采集账号</th>
                <th>关键词</th>
                <th>类型</th>
                <th>价格区间</th>
                <th>排序</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {tasks.length === 0 ? (
                <tr>
                  <td colSpan={7} className="text-center py-8 text-gray-500">
                    <div className="flex flex-col items-center gap-2">
                      <Radar className="w-12 h-12 text-gray-300" />
                      <p>暂无监控任务，点击「新建监控」创建</p>
                    </div>
                  </td>
                </tr>
              ) : (
                tasks.map((task) => (
                  <tr key={task.id}>
                    <td className="font-medium text-blue-600 dark:text-blue-400">{task.cookie_id}</td>
                    <td className="text-sm">{task.keyword}</td>
                    <td>
                      <span className={task.monitor_type === 'new' ? 'badge-primary' : 'badge-success'}>
                        {monitorTypeLabel(task.monitor_type)}
                      </span>
                    </td>
                    <td className="text-sm">
                      {formatPrice(task.price_min)} ~ {formatPrice(task.price_max)}
                    </td>
                    <td className="text-sm">
                      {SORT_OPTIONS.find((opt) => opt.value === (task.sort_str || ''))?.label || '默认'}
                    </td>
                    <td>
                      {task.enabled ? (
                        <span className="badge-success">启用</span>
                      ) : (
                        <span className="badge-danger">暂停</span>
                      )}
                    </td>
                    <td>
                      <div className="flex gap-1">
                        <button
                          onClick={() => handleToggleEnabled(task)}
                          className="p-2 rounded-lg hover:bg-gray-100 dark:hover:bg-slate-700 transition-colors"
                          title={task.enabled ? '暂停' : '启用'}
                        >
                          {task.enabled ? (
                            <PowerOff className="w-4 h-4 text-amber-500" />
                          ) : (
                            <Power className="w-4 h-4 text-emerald-500" />
                          )}
                        </button>
                        <button
                          onClick={() => openEditModal(task)}
                          className="p-2 rounded-lg hover:bg-gray-100 dark:hover:bg-slate-700 transition-colors"
                          title="编辑"
                        >
                          <Edit2 className="w-4 h-4 text-blue-500" />
                        </button>
                        <button
                          onClick={() => handleDelete(task)}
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
      </motion.div>

      {/* 新增 / 编辑弹窗 */}
      {isModalOpen && (
        <div className="modal-overlay">
          <div className="modal-content max-w-md">
            <div className="modal-header flex items-center justify-between">
              <h2 className="text-lg font-semibold">{editingTask ? '编辑监控任务' : '新建监控任务'}</h2>
              <button onClick={closeModal} className="p-1 hover:bg-gray-100 dark:hover:bg-slate-700 rounded-lg">
                <X className="w-4 h-4 text-gray-500" />
              </button>
            </div>
            <form onSubmit={handleSubmit}>
              <div className="modal-body space-y-4">
                <div className="input-group">
                  <label className="input-label">采集账号 *</label>
                  <Select
                    value={formAccountId}
                    onChange={setFormAccountId}
                    disabled={!!editingTask}
                    options={[
                      { value: '', label: editingTask ? formAccountId : '请选择账号' },
                      ...accounts.map((account) => ({ value: account.id, label: account.id })),
                    ]}
                    placeholder="请选择账号"
                  />
                  <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
                    使用该账号的 Cookie 调用闲鱼搜索接口，通知也走该账号的消息通知配置
                  </p>
                </div>
                <div className="input-group">
                  <label className="input-label">监控关键词 *</label>
                  <input
                    type="text"
                    value={formKeyword}
                    onChange={(e) => setFormKeyword(e.target.value)}
                    className="input-ios"
                    placeholder="如：switch oled"
                  />
                </div>
                <div className="input-group">
                  <label className="input-label">监控类型 *</label>
                  <Select
                    value={formMonitorType}
                    onChange={setFormMonitorType}
                    options={MONITOR_TYPE_OPTIONS}
                  />
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div className="input-group">
                    <label className="input-label">最低价格</label>
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      value={formPriceMin}
                      onChange={(e) => setFormPriceMin(e.target.value)}
                      className="input-ios"
                      placeholder="不限"
                    />
                  </div>
                  <div className="input-group">
                    <label className="input-label">最高价格</label>
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      value={formPriceMax}
                      onChange={(e) => setFormPriceMax(e.target.value)}
                      className="input-ios"
                      placeholder="不限"
                    />
                  </div>
                </div>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  降价监控命中条件：价格低于上次快照且落在价格区间内；上新监控仅上报新出现的商品
                </p>
                <div className="input-group">
                  <label className="input-label">搜索排序</label>
                  <Select value={formSort} onChange={setFormSort} options={SORT_OPTIONS} />
                </div>
                <div className="flex items-center justify-between pt-2">
                  <span className="text-sm font-medium text-slate-700 dark:text-slate-200">启用此任务</span>
                  <button
                    type="button"
                    onClick={() => setFormEnabled(!formEnabled)}
                    className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
                      formEnabled ? 'bg-blue-600' : 'bg-slate-300 dark:bg-slate-600'
                    }`}
                  >
                    <span
                      className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                        formEnabled ? 'translate-x-6' : 'translate-x-1'
                      }`}
                    />
                  </button>
                </div>
              </div>
              <div className="modal-footer">
                <button type="button" onClick={closeModal} className="btn-ios-secondary" disabled={saving}>
                  取消
                </button>
                <button type="submit" className="btn-ios-primary" disabled={saving}>
                  {saving ? (
                    <span className="flex items-center gap-2">
                      <Loader2 className="w-4 h-4 animate-spin" />
                      保存中...
                    </span>
                  ) : (
                    '保存'
                  )}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  )
}
