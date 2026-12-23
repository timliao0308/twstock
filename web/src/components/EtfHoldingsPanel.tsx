import { useEffect, useState } from 'react'
import { api, EtfHoldingsResponse } from '../api'
import { useIsMobile } from '../hooks/useIsMobile'

/**
 * ETF 每日持股 (PCF) panel。只在個股頁遇到 ETF 代號時掛載。
 *
 * 資料來自各投信官網的申購買回清單（主動式 ETF 依法每日揭露完整持股）。
 * 尚未實作 adapter 的投信會 404 → 這裡顯示一句說明而不是報錯，因為那是預期狀態
 * （見 etl/etf_adapters/__init__.py 的涵蓋表）。
 *
 * 手機版：表格換成精簡列表（權重長條 + 代號名稱 + 權重），避免四欄表格橫向溢出。
 */
export default function EtfHoldingsPanel({ code }: { code: string }) {
  const isMobile = useIsMobile()
  const [data, setData] = useState<EtfHoldingsResponse | null>(null)
  const [state, setState] = useState<'loading' | 'ok' | 'none' | 'error'>('loading')
  const [showAll, setShowAll] = useState(false)

  useEffect(() => {
    let alive = true
    setState('loading')
    api
      .getEtfHoldings(code)
      .then((d) => { if (alive) { setData(d); setState('ok') } })
      .catch((e) => {
        if (!alive) return
        // 404 = 這家投信的 adapter 還沒做，是預期狀態不是錯誤
        setState(String(e?.message ?? e).includes('404') ? 'none' : 'error')
      })
    return () => { alive = false }
  }, [code])

  if (state === 'loading') {
    return (
      <div className="panel">
        <h2>持股明細 (PCF)</h2>
        <div className="muted" style={{ fontSize: 12 }}>載入中…</div>
      </div>
    )
  }
  if (state === 'none' || !data) {
    return (
      <div className="panel">
        <h2>持股明細 (PCF)</h2>
        <div className="muted" style={{ fontSize: 12, lineHeight: 1.7 }}>
          這檔 ETF 的投信還沒接上。ETF 成分沒有統一來源（FinMind / 證交所 OpenAPI 都沒有），
          必須逐家投信官網抓，目前只完成群益。
        </div>
      </div>
    )
  }
  if (state === 'error') {
    return (
      <div className="panel">
        <h2>持股明細 (PCF)</h2>
        <div className="muted" style={{ fontSize: 12 }}>載入失敗</div>
      </div>
    )
  }

  const rows = showAll ? data.holdings : data.holdings.slice(0, 15)
  const maxW = data.holdings[0]?.weight ?? 1
  const fmtShares = (n: number | null) => (n == null ? '—' : n.toLocaleString('en-US'))
  const ch = data.changes

  // 現金比重對主動式 ETF 是攻守態度的直接讀數，>8% 標色提示
  const cashHigh = (data.cash_pct ?? 0) >= 8

  return (
    <div className="panel">
      <h2 style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        持股明細 (PCF)
        <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
          {data.date} · {data.stock_count} 檔 · 股票 {data.stock_weight_pct?.toFixed(1)}%
          {data.cash_pct != null && (
            <>
              {' · 現金 '}
              <span style={{ color: cashHigh ? '#e8a93b' : undefined, fontWeight: cashHigh ? 600 : 400 }}>
                {data.cash_pct.toFixed(1)}%
              </span>
            </>
          )}
          {data.nav != null && ` · 規模 ${(data.nav / 1e8).toFixed(1)} 億`}
        </span>
      </h2>

      {cashHigh && (
        <div className="muted" style={{ fontSize: 11, marginBottom: 10, lineHeight: 1.6 }}>
          現金部位 {data.cash_pct?.toFixed(1)}%，經理人目前偏保守 —— 這是主動式 ETF
          才看得到的訊息（淨值走勢看不出手上留多少現金）。
        </div>
      )}

      {ch && (ch.added.length > 0 || ch.removed.length > 0 || ch.adjusted.length > 0) && (
        <div style={{ marginBottom: 12, fontSize: 12, lineHeight: 1.8 }}>
          <span className="muted">vs {ch.prev_date}：</span>
          {ch.added.map((x) => (
            <span key={`a${x.stock_no}`} className="tag" style={{ marginLeft: 4, color: '#4ade80' }}>
              ＋{x.stock_no} {x.stock_name}
            </span>
          ))}
          {ch.removed.map((x) => (
            <span key={`r${x.stock_no}`} className="tag" style={{ marginLeft: 4, color: '#ff5c5c' }}>
              －{x.stock_no} {x.stock_name}
            </span>
          ))}
          {ch.adjusted.slice(0, 8).map((x) => (
            <span key={`c${x.stock_no}`} className="tag" style={{ marginLeft: 4 }}>
              {x.stock_no} {x.share_change > 0 ? '加' : '減'}
              {x.share_change_pct != null ? ` ${Math.abs(x.share_change_pct).toFixed(0)}%` : ''}
            </span>
          ))}
        </div>
      )}

      {isMobile ? (
        <div className="mobile-cards">
          {rows.map((h, i) => (
            <div key={h.stock_no} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, padding: '3px 0' }}>
              <span className="muted" style={{ width: 20, fontSize: 11, flexShrink: 0 }}>{i + 1}</span>
              <a href={`/stock/${h.stock_no}`} style={{ flexShrink: 0 }}>{h.stock_no}</a>
              <span className="muted" style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {h.stock_name}
              </span>
              <span style={{ width: 46, textAlign: 'right', fontVariantNumeric: 'tabular-nums', flexShrink: 0 }}>
                {h.weight?.toFixed(2)}%
              </span>
              <span style={{ width: 44, height: 5, background: '#22262f', borderRadius: 3, flexShrink: 0 }}>
                <span style={{ display: 'block', height: '100%', borderRadius: 3, background: '#5aa9ff',
                               width: `${Math.max(2, ((h.weight ?? 0) / maxW) * 100)}%` }} />
              </span>
            </div>
          ))}
        </div>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th style={{ width: 30 }}>#</th>
                <th>代號</th>
                <th style={{ textAlign: 'left' }}>名稱</th>
                <th>權重</th>
                <th>累計</th>
                <th>股數</th>
                <th style={{ width: 90 }}></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((h, i) => (
                <tr key={h.stock_no} style={{ cursor: 'pointer' }}
                    onClick={() => (window.location.href = `/stock/${h.stock_no}`)}>
                  <td className="muted">{i + 1}</td>
                  <td><a href={`/stock/${h.stock_no}`} onClick={(e) => e.stopPropagation()}>{h.stock_no}</a></td>
                  <td style={{ textAlign: 'left' }}>{h.stock_name}</td>
                  <td>{h.weight?.toFixed(2)}%</td>
                  <td className="muted">{h.cum_weight.toFixed(1)}%</td>
                  <td className="muted">{fmtShares(h.shares)}</td>
                  <td>
                    <span style={{ display: 'block', height: 6, background: '#22262f', borderRadius: 3 }}>
                      <span style={{ display: 'block', height: '100%', borderRadius: 3, background: '#5aa9ff',
                                     width: `${Math.max(2, ((h.weight ?? 0) / maxW) * 100)}%` }} />
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data.holdings.length > 15 && (
        <button className="ghost" onClick={() => setShowAll(!showAll)}
                style={{ marginTop: 10, padding: '3px 10px', fontSize: 12 }}>
          {showAll ? '收合' : `展開全部 ${data.holdings.length} 檔`}
        </button>
      )}

      <div className="muted" style={{ fontSize: 11, marginTop: 10, lineHeight: 1.6 }}>
        資料為投信公告之申購買回清單（PCF）。{data.date} 生效
        {data.nav_date && `，淨值基準日 ${data.nav_date}`}。主動式 ETF 依規定每日揭露完整持股。
      </div>
    </div>
  )
}
