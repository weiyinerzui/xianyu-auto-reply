/**
 * 选品雷达 - 榜单表：全关键词排名，点击行展开 Top 商品与评分构成
 */
import { Fragment, useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import type { RankEntry, SelectionScanResult } from '@/api/productSelection'
import { KeywordDetail } from './KeywordDetail'

const NEUTRAL_SLOT_LABELS: Record<string, string> = {
  want_top10_avg: '想要数 Top10 均值',
  want_ge100_count: '想要数 ≥100 件数',
  new_ratio_7d: '7 天上新占比（平台口径）',
  new_listing_ratio: '样本 7 天上新占比',
  price_dispersion: '价格离散度',
}

const fmtInt = (value: number | null): string =>
  value === null ? '—' : String(value)

const fmtRatio = (value: number | null): string =>
  value === null ? '—' : `${(value * 100).toFixed(1)}%`

const fmtPriceBand = (p25: number | null, p75: number | null): string =>
  p25 === null || p75 === null ? '—' : `¥${p25} ~ ¥${p75}`

interface RankTableProps {
  result: SelectionScanResult
}

export function RankTable({ result }: RankTableProps) {
  const [expanded, setExpanded] = useState<string | null>(null)
  const ranking = result.ranking || []
  const topItems = result.top_items || {}

  return (
    <div className="vben-card">
      <div className="vben-card-header">
        <h2 className="vben-card-title">选品榜单</h2>
        <span className="badge-primary">{ranking.length} 个关键词</span>
      </div>
      <div className="overflow-x-auto">
        <table className="table-ios">
          <thead>
            <tr>
              <th className="w-8"></th>
              <th>关键词</th>
              <th>选品分</th>
              <th>样本</th>
              <th>平台在售</th>
              <th>想要数 Top10 均值</th>
              <th>想要数中位数</th>
              <th>7 天上新占比</th>
              <th>价格带 P25–P75</th>
              <th>降价占比</th>
              <th>职业卖家占比</th>
            </tr>
          </thead>
          <tbody>
            {ranking.map((entry: RankEntry) => {
              const isOpen = expanded === entry.keyword
              return (
                <Fragment key={entry.keyword}>
                  <tr
                    className="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/60"
                    onClick={() => setExpanded(isOpen ? null : entry.keyword)}
                  >
                    <td className="text-center text-slate-400">
                      {isOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                    </td>
                    <td className="font-medium text-blue-600 dark:text-blue-400">
                      <span className="inline-flex items-center gap-1.5">
                        {entry.keyword}
                        {entry.neutral_parts.length > 0 && (
                          <span
                            className="inline-block w-4 h-4 leading-4 text-center rounded-full bg-amber-100 text-amber-600 text-[10px] font-bold cursor-help dark:bg-amber-900/40 dark:text-amber-400"
                            title={`部分指标缺数据，按中性分处理：${entry.neutral_parts
                              .map((slot) => NEUTRAL_SLOT_LABELS[slot] || slot)
                              .join('、')}`}
                          >
                            ?
                          </span>
                        )}
                      </span>
                    </td>
                    <td className="font-bold">{entry.overall.toFixed(1)}</td>
                    <td>{entry.metrics.sample_count}</td>
                    <td title="平台估算值（第 1 页 numFound）">{fmtInt(entry.metrics.total_listings)}</td>
                    <td>{fmtInt(entry.metrics.want_top10_avg)}</td>
                    <td>{fmtInt(entry.metrics.want_median)}</td>
                    <td>{fmtRatio(entry.metrics.new_ratio_7d)}</td>
                    <td>{fmtPriceBand(entry.metrics.price_p25, entry.metrics.price_p75)}</td>
                    <td>{fmtRatio(entry.metrics.price_drop_ratio)}</td>
                    <td>{fmtRatio(entry.metrics.pro_seller_ratio)}</td>
                  </tr>
                  {isOpen && (
                    <tr>
                      <td colSpan={11} className="p-0">
                        <KeywordDetail entry={entry} items={topItems[entry.keyword] || []} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              )
            })}
            {ranking.length === 0 && (
              <tr>
                <td colSpan={11} className="text-center py-8 text-slate-500">
                  没有可用数据（扫描可能被中止或关键词都失败了）
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-slate-400 dark:text-slate-500 mt-2 px-2">
        平台在售是搜索接口的平台估算值；样本只覆盖每个关键词的前几页。
      </p>
    </div>
  )
}
