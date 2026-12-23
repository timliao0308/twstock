import { NonOpInfo } from '../api'
import Tooltip from './Tooltip'

// 業外/一次性獲利提示 badge（2026-06，純提示不影響評分）。
// pure  = 近 4 季本業(營業利益)為負、但稅後淨利為正 → 獲利全來自業外，最不可持續
// high  = 本業獲利 < 稅後淨利一半 → 業外占比高（控股/轉投資公司屬正常，否則留意一次性）
// spike = 近 4 季看不出來，但最近一季業外佔稅前 > 30% → 單季一次性損益（2026-10）

// 後端 ttm_*_b 是「十億」，tooltip 用億顯示
const yi = (b: number | undefined) => (b == null ? '?' : (b * 10).toFixed(1))

export default function NonOpBadge({ nonop }: { nonop?: NonOpInfo | null }) {
  if (!nonop || !nonop.flagged) return null
  const { level, op_to_net, ttm_op_b, ttm_net_b } = nonop

  let label = ''
  let bg = ''
  let fg = ''
  let tip = ''
  if (level === 'pure') {
    label = '⚠️ 業外撐獲利（本業虧損）'
    bg = '#5a2d2d'
    fg = '#ffb3b3'
    tip =
      `近 4 季營業利益為負（本業 ${yi(ttm_op_b)} 億），但稅後淨利為正（${yi(ttm_net_b)} 億）` +
      `→ 帳面獲利全來自業外（處分資產 / 轉投資 / 匯兌）。EPS / ROE / 低 PER 由非本業撐起，` +
      `不可持續，別當便宜成長買。`
  } else if (level === 'spike') {
    const q = nonop.quarters?.[nonop.quarters.length - 1]
    const share = nonop.latest_nonop_share
    label = '🟠 本季業外偏高'
    bg = '#5a4820'
    fg = '#f0d28a'
    tip =
      `最近一季（${q?.quarter_end ?? '?'}）稅前淨利 ${q?.pretax_yi ?? '?'} 億裡，` +
      (share != null && share > 1
        ? `本業虧損（營業利益 ${q?.op_yi ?? '?'} 億），獲利全靠業外 ${q?.nonop_yi ?? '?'} 億。`
        : `有 ${q?.nonop_yi ?? '?'} 億（${share != null ? Math.round(share * 100) : '?'}%）來自業外。`) +
      `該季 EPS 跳升可能是處分 / 轉投資 / 匯兌等一次性收益，不代表本業變強；` +
      `用近 1 季年化的 PER 會被放大 4 倍。`
  } else {
    label = '🟠 業外占比高'
    bg = '#5a4820'
    fg = '#f0d28a'
    tip =
      `近 4 季本業（營業利益 ${yi(ttm_op_b)} 億）僅占稅後淨利（${yi(ttm_net_b)} 億）的 ` +
      `${op_to_net != null ? Math.round(op_to_net * 100) : '?'}%，業外占比高。若為控股 / 轉投資公司屬正常；` +
      `否則留意是否一次性處分利益灌 EPS → 低 PER 可能失真。`
  }

  return (
    <Tooltip text={tip}>
      <span
        style={{
          display: 'inline-flex', alignItems: 'center', gap: 4,
          background: bg, color: fg,
          padding: '2px 8px', borderRadius: 4, fontSize: 12, fontWeight: 600,
          cursor: 'help', whiteSpace: 'nowrap',
        }}
      >
        {label}
      </span>
    </Tooltip>
  )
}
