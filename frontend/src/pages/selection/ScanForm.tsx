/**
 * 选品雷达 - 扫描表单：多行关键词、采集账号下拉、详情开关、开始按钮
 */
import { useState } from 'react'
import type { FormEvent } from 'react'
import { Loader2, Play } from 'lucide-react'
import { Select } from '@/components/common/Select'
import { useUIStore } from '@/store/uiStore'
import type { Account } from '@/types'
import type { CreateScanInput } from '@/api/productSelection'

const MAX_KEYWORDS = 10
const MAX_KEYWORD_LENGTH = 30

interface ScanFormProps {
  accounts: Account[]
  running: boolean
  onStart: (input: CreateScanInput) => void
  starting: boolean
}

export function ScanForm({ accounts, running, onStart, starting }: ScanFormProps) {
  const { addToast } = useUIStore()
  const [accountId, setAccountId] = useState('')
  const [keywordsText, setKeywordsText] = useState('')
  const [fetchDetail, setFetchDetail] = useState(false)

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!accountId) {
      addToast({ type: 'warning', message: '请选择采集账号' })
      return
    }
    const keywords = keywordsText
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
      .filter((keyword, index, all) => all.indexOf(keyword) === index)
    if (keywords.length === 0) {
      addToast({ type: 'warning', message: '请至少输入 1 个关键词（每行一个）' })
      return
    }
    if (keywords.length > MAX_KEYWORDS) {
      addToast({ type: 'warning', message: `关键词最多 ${MAX_KEYWORDS} 个` })
      return
    }
    const tooLong = keywords.find((keyword) => keyword.length > MAX_KEYWORD_LENGTH)
    if (tooLong) {
      addToast({ type: 'warning', message: `单个关键词不能超过 ${MAX_KEYWORD_LENGTH} 字` })
      return
    }
    onStart({ cookie_id: accountId, keywords, fetch_detail: fetchDetail })
  }

  return (
    <form onSubmit={handleSubmit} className="vben-card">
      <div className="vben-card-header">
        <h2 className="vben-card-title">发起扫描</h2>
        <span className="text-xs text-slate-500 dark:text-slate-400">
          每个关键词采样前 3 页搜索结果，外加 1 页 7 天上新数据
        </span>
      </div>
      <div className="space-y-4">
        <div className="input-group">
          <label className="input-label">采集账号 *</label>
          <Select
            value={accountId}
            onChange={setAccountId}
            disabled={running}
            options={[
              { value: '', label: '请选择账号' },
              ...accounts.map((account) => ({ value: account.id, label: account.id })),
            ]}
            placeholder="请选择账号"
          />
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
            使用该账号的 Cookie 调用闲鱼搜索接口（只读，不会发送任何消息或下单）
          </p>
        </div>
        <div className="input-group">
          <label className="input-label">关键词 *（每行一个，最多 {MAX_KEYWORDS} 个）</label>
          <textarea
            value={keywordsText}
            onChange={(e) => setKeywordsText(e.target.value)}
            disabled={running}
            className="input-ios min-h-[96px] resize-y font-mono text-sm"
            placeholder={'例：\n机械键盘\n露营椅'}
          />
        </div>
        <div className="flex items-center justify-between">
          <div className="flex flex-col gap-0.5">
            <span className="text-sm font-medium text-slate-700 dark:text-slate-200">
              取详情数据
            </span>
            <span className="text-xs text-amber-600 dark:text-amber-400">
              会额外请求商品详情，请谨慎开启
            </span>
          </div>
          <button
            type="button"
            onClick={() => setFetchDetail(!fetchDetail)}
            disabled={running}
            aria-label="切换取详情数据"
            className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
              fetchDetail ? 'bg-blue-600' : 'bg-slate-300 dark:bg-slate-600'
            }`}
          >
            <span
              className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                fetchDetail ? 'translate-x-6' : 'translate-x-1'
              }`}
            />
          </button>
        </div>
        <div className="flex justify-end">
          <button type="submit" className="btn-ios-primary" disabled={running || starting}>
            {starting ? (
              <span className="flex items-center gap-2">
                <Loader2 className="w-4 h-4 animate-spin" />
                提交中...
              </span>
            ) : (
              <span className="flex items-center gap-2">
                <Play className="w-4 h-4" />
                开始扫描
              </span>
            )}
          </button>
        </div>
      </div>
    </form>
  )
}
