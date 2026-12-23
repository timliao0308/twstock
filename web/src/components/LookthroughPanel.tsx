import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, LookthroughResponse } from '../api'
import { useIsMobile } from '../hooks/useIsMobile'

/**
 * 穿透式曝險 panel：把 ETF 拆開，顯示「這些錢實際上壓在哪幾檔股票」。
 *
 * 這是券商 App 給不了的視角 —— 帳面上是 N 檔 ETF + M 檔個股，實際上資金常高度集中
 * 在少數幾檔標的。
 *
 * **涵蓋率一定要顯示**：沒做 adapter 的投信與槓桿型 ETF 會被略過，不到 100% 時這只是
 * 部分視圖。把它藏起來會讓人誤以為看到全貌，比不做還糟。
 */
export default function LookthroughPanel({ owner, label }: { owner: string; label: string }) {
  const isMobile = useIsMobile()
  const [data, setData] = useState<LookthroughResponse | null>(null)
  const [err, setErr] = useState(false)
  const [showAll, setShowAll] = useState(false)

  useEffect(() => {
    let alive = true
    api.getPortfolioLookthrough(owner, 60)
      .then((d) => { if (alive) setData(d) })
      .catch(() => { if (alive) setErr(true) })
    return () => { alive = false }
  }, [owner])

  if (err) return null
  if (!data) {
    return (
      <div className="panel">
        <h2>穿透式曝險 — {label}</h2>
        <div className="muted" style={{ fontSize: 12 }}>載入中…</div>
      </div>
    )
  }
  if (!data.rows.length) return null

  const cov = data.coverage
  const rows = showAll ? data.rows : data.rows.slice(0, 12)
  const maxV = data.rows[0]?.value ?? 1
  const fmt = (n: number) => n.toLocaleString('en-US')

  return (
    <div className="panel">
      <h2 style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        穿透式曝險 — {label}
        <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
          ETF 拆開後的真實個股集中度 · {data.row_count} 個標的
        </span>
      </h2>

      {cov && cov.pct != null && cov.pct < 100 && (
        <div style={{
          marginBottom: 12, padding: '8px 12px', borderRadius: 4,
          background: '#11141a', borderLeft: '3px solid #e8a93b',
          fontSize: 12, lineHeight: 1.7,
        }}>
          <span style={{ color: '#e8a93b', fontWeight: 600 }}>
            涵蓋率 {cov.pct}%
          </span>
          <span className="muted">
            {' '}— ETF 市值 {fmt(cov.etf_total)} 中有 {fmt(cov.etf_covered)} 拆得開。
            下列數字是<strong>部分視圖</strong>，未納入的部分會讓真實集中度被低估。
          </span>
          {cov.skipped.length > 0 && (
            <div className="muted" style={{ fontSize: 11, marginTop: 5 }}>
              {cov.skipped.map((s) => (
                <div key={s.etf_code}>
                  · {s.etf_code} {s.name}（{fmt(s.market_value)}）— {s.reason}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {isMobile ? (
        <div className="mobile-cards">
          {rows.map((r) => (
            <div className="mcard" key={r.stock_no}>
              <div className="mcard-head">
                <span className="mcard-code">
                  {r.is_tw ? <Link to={`/stock/${r.stock_no}`}>{r.stock_no}</Link> : r.stock_no}
                </span>
                <span className="mcard-name">{r.name}</span>
                <span className="mcard-price">
                  <span className="val">{r.pct_of_total?.toFixed(1)}%</span>
                  <span className="chg muted">{fmt(r.value)}</span>
                </span>
              </div>
              <div style={{ height: 5, background: '#22262f', borderRadius: 3, marginTop: 6 }}>
                <span style={{ display: 'block', height: '100%', borderRadius: 3, background: '#5aa9ff',
                               width: `${Math.max(2, (r.value / maxV) * 100)}%` }} />
              </div>
              <div className="muted" style={{ fontSize: 11, marginTop: 5 }}>
                {r.direct > 0 && <>直接 {fmt(r.direct)}　</>}
                {Object.entries(r.via).map(([k, v]) => `${k} ${fmt(v)}`).join('　')}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>代號</th>
                <th style={{ textAlign: 'left' }}>名稱</th>
                <th>總曝險</th>
                <th>佔比</th>
                <th>直接</th>
                <th style={{ textAlign: 'left' }}>透過 ETF</th>
                <th style={{ width: 110 }}></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.stock_no}>
                  <td>{r.is_tw ? <Link to={`/stock/${r.stock_no}`}>{r.stock_no}</Link> : r.stock_no}</td>
                  <td style={{ textAlign: 'left' }}>{r.name}</td>
                  <td style={{ fontWeight: 600 }}>{fmt(r.value)}</td>
                  <td>{r.pct_of_total?.toFixed(1)}%</td>
                  <td className="muted">{r.direct > 0 ? fmt(r.direct) : '—'}</td>
                  <td style={{ textAlign: 'left', fontSize: 11 }} className="muted">
                    {Object.entries(r.via).map(([k, v]) => `${k} ${fmt(v)}`).join('、') || '—'}
                  </td>
                  <td>
                    <span style={{ display: 'block', height: 6, background: '#22262f', borderRadius: 3 }}>
                      <span style={{ display: 'block', height: '100%', borderRadius: 3, background: '#5aa9ff',
                                     width: `${Math.max(2, (r.value / maxV) * 100)}%` }} />
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data.rows.length > 12 && (
        <button className="ghost" onClick={() => setShowAll(!showAll)}
                style={{ marginTop: 10, padding: '3px 10px', fontSize: 12 }}>
          {showAll ? '收合' : `展開全部 ${data.rows.length} 個標的`}
        </button>
      )}
    </div>
  )
}
