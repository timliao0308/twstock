import { CyclicalInfo } from '../api'
import Tooltip from './Tooltip'

// 景氣循環提示 badge（2026-06，純提示不影響評分）。
// peak  = 毛利率近 ~4 年高檔 → 低 PER 可能是循環陷阱（南亞科/創見）
// trough= 毛利率近 ~4 年低檔 → 可能逆勢佈局區（如海運運價低點）
// mid/null = 循環股但位置中性 / 資料不足
export default function CyclicalBadge({ cyclical }: { cyclical?: CyclicalInfo | null }) {
  if (!cyclical || !cyclical.is_cyclical) return null
  const { position, gm_now, n_quarters } = cyclical

  let bg = '#2a2f3a'
  let fg = '#c7ccd6'
  let icon = '🔄'
  let label = '景氣循環股'
  let tip = '此族群獲利由產品報價決定（price-taker），毛利率隨產業供需循環大起大落。'

  if (position === 'peak') {
    bg = '#5a2d2d'; fg = '#ffb3b3'; icon = '⚠️'
    label = `循環峰值${gm_now != null ? `（毛利 ${gm_now}%）` : ''}`
    tip = `景氣循環股，毛利率目前處近 ${n_quarters ?? '~'} 季高檔。峰值獲利會讓本益比看似便宜，` +
      `但這是循環陷阱：報價反轉時毛利與 EPS 會大幅回落。低 PER 在此 = 危險訊號，別當便宜成長買。`
  } else if (position === 'trough') {
    bg = '#1f3d2a'; fg = '#86e0a3'; icon = '🟢'
    label = `循環低檔${gm_now != null ? `（毛利 ${gm_now}%）` : ''}`
    tip = `景氣循環股，毛利率目前處近 ${n_quarters ?? '~'} 季低檔。循環股的買點通常在此（虧損/低毛利、` +
      `本益比看似偏高或為負時），而非峰值。觀察報價是否落底回升。`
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
        {icon} {label}
      </span>
    </Tooltip>
  )
}
