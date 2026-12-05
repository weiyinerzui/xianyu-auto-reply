/**
 * 选品雷达 - 展开行：Top 商品列表（最多 20 条）+ 评分构成与两根原始机会条形
 */
import type { RankEntry, ScanItemInfo } from '@/api/productSelection'
import { TrendingUp } from 'lucide-react'

const pct = (value: number | null | undefined, digits = 0): string =>
  value === null || value === undefined
    ? '—'
    : `${(value * 100).toFixed(digits)}%`

const num = (value: number | null | undefined, digits = 1): string =>
  value === null || value === undefined ? '—' : value.toFixed(digits)

const daysAgo = (publishedAt: string | null): string => {
  if (!publishedAt) return '—'
  const published = new Date(publishedAt)
  if (Number.isNaN(published.getTime())) return '—'
  const days = (Date.now() - published.getTime()) / 86400000
  if (days < 1) return '今天'
  return `${Math.floor(days)} 天前`
}

/** 用 Tailwind 宽度百分比画的条形（不用图表库） */
function Bar({ label, value }: { label: string; value: number | null }) {
  const width = value === null ? 0 : Math.min(value * 100, 100)
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-xs text-slate-500 dark:text-slate-400">
        <span>{label}</span>
        <span>{value === null ? '无数据' : pct(value, 1)}</span>
      </div>
      <div className="h-2 rounded-full bg-slate-200 dark:bg-slate-700 overflow-hidden">
        <div className="h-full rounded-full bg-blue-500" style={{ width: `${width}%` }} />
      </div>
    </div>
  )
}

interface KeywordDetailProps {
  entry: RankEntry
  items: ScanItemInfo[]
}

export function KeywordDetail({ entry, items }: KeywordDetailProps) {
  return (
    <div className="space-y-4 rounded-lg bg-slate-50 dark:bg-slate-800/50 p-4">
      {/* 评分构成 */}
      <div className="space-y-3">
        <h4 className="text-sm font-semibold text-slate-700 dark:text-slate-200 flex items-center gap-1.5">
          <TrendingUp className="w-4 h-4" />
          评分构成（需求 45% · 机会 35% · 价格 20%）
        </h4>
        <Bar label="需求分" value={entry.demand} />
        <Bar label="机会分" value={entry.opportunity} />
        <Bar label="价格分" value={entry.price_score} />
        {/* 机会分的两个原始量法各画一根条形（任务书：不要只给一个笼统的机会分） */}
        <div className="pt-2 border-t border-slate-200 dark:border-slate-700 space-y-3">
          <p className="text-xs text-slate-500 dark:text-slate-400">
            机会分的两个原始量法（平台口径 / 曝光口径）：
          </p>
          <Bar label="7 天上新占比（平台在售口径 new_ratio_7d）" value={entry.metrics.new_ratio_7d} />
          <Bar label="样本里 7 天上新占比（曝光口径 new_listing_ratio）" value={entry.metrics.new_listing_ratio} />
        </div>
      </div>

      {/* Top 商品 */}
      <div>
        <h4 className="text-sm font-semibold text-slate-700 dark:text-slate-200 mb-2">
          Top 商品（按想要数，最多 20 条，共 {items.length} 条）
        </h4>
        <div className="overflow-x-auto">
          <table className="table-ios">
            <thead>
              <tr>
                <th>标题</th>
                <th>价格</th>
                <th>想要数</th>
                <th>浏览量</th>
                <th>发布距今</th>
                <th>卖家</th>
                <th>评价数</th>
                <th>好评率</th>
              </tr>
            </thead>
            <tbody>
              {items.length === 0 ? (
                <tr>
                  <td colSpan={8} className="text-center py-6 text-slate-500">无样本</td>
                </tr>
              ) : (
                items.map((item, index) => (
                  <tr key={item.item_id || index}>
                    <td className="max-w-[280px] truncate" title={item.title || ''}>
                      {item.title || '无标题'}
                    </td>
                    <td>{item.price === null ? '—' : `¥${item.price}`}</td>
                    <td>{item.want_count === null ? '—' : item.want_count}</td>
                    <td>{item.browse_count ?? '—'}</td>
                    <td>{daysAgo(item.published_at)}</td>
                    <td className="max-w-[120px] truncate" title={item.seller_nick || ''}>
                      {item.seller_nick || '—'}
                    </td>
                    <td>{item.seller_rating_count ?? '—'}</td>
                    <td>{item.seller_good_rate === null ? '—' : pct(item.seller_good_rate)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        <p className="text-xs text-slate-400 dark:text-slate-500 mt-1">
          浏览量 / 收藏数只有开启「取详情数据」的前几件才有；想要数以详情数据为准。
        </p>
      </div>
      <p className="text-xs text-slate-400 dark:text-slate-500">
        中位账龄 {num(entry.metrics.age_median_days)} 天 · 好评率中位数{' '}
        {pct(entry.metrics.seller_good_rate_median)} · 包邮率 {pct(entry.metrics.free_ship_ratio)}
      </p>
    </div>
  )
}

export { pct, num }
