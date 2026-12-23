import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, EtfHoldingsResponse } from '../api'

/**
 * 持股頁用的精簡 ETF 成分（前 N 大 + 現金比重）。
 *
 * 跟個股頁的 `EtfHoldingsPanel` 的差別：那支是「研究這檔 ETF」的完整面板（全部持股、
 * 每日異動、說明），這支是「我持有它，順手看一眼裡面裝什麼」，所以只給前 8 大 + 現金，
 * 想看全部就點進個股頁。共用同一個 API。
 *
 * 沒有 adapter 的投信會 404 —— 那是預期狀態（見 etl/etf_adapters/__init__.py 的涵蓋表），
 * 這裡靜靜顯示一行說明而不是報錯。
 */
export default function EtfHoldingsInline({ code }: { code: string }) {
  const [data, setData] = useState<EtfHoldingsResponse | null>(null)
  const [state, setState] = useState<'loading' | 'ok' | 'none'>('loading')

  useEffect(() => {
    let alive = true
    api.getEtfHoldings(code, 8)
      .then((d) => { if (alive) { setData(d); setState('ok') } })
      .catch(() => { if (alive) setState('none') })
    return () => { alive = false }
  }, [code])

  if (state === 'loading') {
    return <div className="muted" style={{ fontSize: 11, padding: '6px 0' }}>載入成分中…</div>
  }
  if (state === 'none' || !data) {
    return (
      <div className="muted" style={{ fontSize: 11, padding: '6px 0' }}>
        這檔的投信還沒接上（ETF 成分沒有統一來源，需逐家投信抓）
      </div>
    )
  }

  const cashHigh = (data.cash_pct ?? 0) >= 8
  return (
    <div style={{ padding: '6px 0 2px' }}>
      <div className="muted" style={{ fontSize: 11, marginBottom: 5 }}>
        {data.date} · {data.stock_count} 檔 · 股票 {data.stock_weight_pct?.toFixed(1)}%
        {data.cash_pct != null && (
          <>
            {' · 現金 '}
            <span style={{ color: cashHigh ? '#e8a93b' : undefined, fontWeight: cashHigh ? 600 : 400 }}>
              {data.cash_pct.toFixed(1)}%
            </span>
          </>
        )}
        {data.truncated && <>　（前 8 大，<Link to={`/stock/${code}`}>看全部</Link>）</>}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 10px', fontSize: 12 }}>
        {data.holdings.map((h) => (
          <span key={h.stock_no} style={{ whiteSpace: 'nowrap' }}>
            <Link to={`/stock/${h.stock_no}`}>{h.stock_no}</Link>
            <span className="muted">{' '}{h.stock_name}{' '}</span>
            <span style={{ fontVariantNumeric: 'tabular-nums' }}>{h.weight?.toFixed(1)}%</span>
          </span>
        ))}
      </div>
    </div>
  )
}
