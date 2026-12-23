import { OcfInfo } from '../api'
import Tooltip from './Tooltip'

// 現金品質提示 badge（2026-06）。賺帳面不賺現金 = 淨利漂亮但營業現金流跟不上
// （應收暴增/塞貨/積極認列）。severe 會在各 picks 模式觸發 strong→watch veto。
export default function OcfBadge({ ocf }: { ocf?: OcfInfo | null }) {
  if (!ocf || !ocf.flagged) return null
  const { level, ocf_to_net, ocf_ttm_b, net_ttm_b } = ocf
  // 後端 *_ttm_b 是「十億」，tooltip 用億顯示
  const yi = (b: number | undefined) => (b == null ? '?' : (b * 10).toFixed(1))
  const pct = ocf_to_net != null ? Math.round(ocf_to_net * 100) : null

  let label = ''
  let bg = ''
  let fg = ''
  let tip = ''
  if (level === 'severe') {
    label = '⚠️ 賺帳面不賺現金'
    bg = '#5a2d2d'
    fg = '#ffb3b3'
    tip =
      `近 4 季稅後淨利為正（${yi(net_ttm_b)} 億），但營業現金流為負（${yi(ocf_ttm_b)} 億）` +
      `→ 賺帳面、不賺現金。獲利沒變成真現金（應收暴增/塞貨/積極認列?），品質可疑。` +
      `各 picks 模式的 strong 已自動降為 watch。`
  } else {
    label = '🟠 現金轉換偏弱'
    bg = '#5a4820'
    fg = '#f0d28a'
    tip =
      `近 4 季營業現金流（${yi(ocf_ttm_b)} 億）僅稅後淨利（${yi(net_ttm_b)} 億）的 ` +
      `${pct ?? '?'}% → 現金轉換偏弱。可能是真實成長期的營運資金堆積（應收/存貨），` +
      `也可能是獲利品質下滑，留意應收與存貨趨勢。`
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
