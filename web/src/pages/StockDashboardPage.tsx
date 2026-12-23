import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, StockDashboardResponse, StockDashboardRow } from '../api'
import StockDashboardChart from '../components/StockDashboardChart'

type TimeRange = '6M' | '1Y' | '2Y' | '3Y' | 'Max'
const RANGE_MONTHS: Record<TimeRange, number> = {
  '6M': 6, '1Y': 12, '2Y': 24, '3Y': 36, 'Max': 60,
}
const RANGE_PERSIST_KEY = 'stock_dashboard.range.v1'

export default function StockDashboardPage() {
  const { code = '' } = useParams()
  const [range, setRange] = useState<TimeRange>(() => {
    try {
      const v = localStorage.getItem(RANGE_PERSIST_KEY) as TimeRange | null
      return v && v in RANGE_MONTHS ? v : '2Y'
    } catch { return '2Y' }
  })
  const [data, setData] = useState<StockDashboardResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  // 永遠拉 Max (36-60 個月) 一次，前端 client-side filter
  useEffect(() => {
    setData(null); setError(null)
    api.getStockDashboard(code, RANGE_MONTHS.Max)
      .then(setData)
      .catch(e => setError(String(e)))
  }, [code])

  useEffect(() => {
    try { localStorage.setItem(RANGE_PERSIST_KEY, range) } catch { /* */ }
  }, [range])

  const visibleRows: StockDashboardRow[] = useMemo(() => {
    if (!data) return []
    return data.rows.slice(-RANGE_MONTHS[range])
  }, [data, range])

  if (error) return <div className="panel"><div className="banner-warn">錯誤：{error}</div></div>
  if (!data) return <div className="panel"><div className="muted">載入中…</div></div>
  if (visibleRows.length === 0) {
    return <div className="panel"><div className="muted">本檔無資料</div></div>
  }

  return (
    <>
      <div className="panel" style={{
        position: 'sticky', top: 0, zIndex: 20,
        background: 'var(--card, #11141a)',
        boxShadow: '0 1px 0 var(--border, #2a2f3a), 0 4px 12px rgba(0,0,0,0.25)',
      }}>
        <h2 style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
          <Link to={`/stock/${code}`} style={{ color: 'var(--muted)', fontWeight: 400, fontSize: 14 }}>← 個股頁</Link>
          <span>📊 戰情看板</span>
          <span>{data.code} {data.name ?? ''}</span>
          {data.industry && <span className="tag">{data.industry}</span>}
          {data.is_financial && <span className="tag" style={{ background: '#5a4820' }}>金融業</span>}
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 4, fontSize: 12, fontWeight: 400 }}>
            {(Object.keys(RANGE_MONTHS) as TimeRange[]).map(r => (
              <button
                key={r}
                className={range === r ? '' : 'ghost'}
                onClick={() => setRange(r)}
                style={{ padding: '3px 10px', fontSize: 12 }}
              >{r}</button>
            ))}
          </span>
        </h2>
        <div className="muted" style={{ fontSize: 12 }}>
          股價 vs 月營收 vs 季財報三層聯動。Hover 任一層看統一 tooltip。
          {' '}{visibleRows.length} 個月、as of {data.as_of}
        </div>
      </div>

      <div className="panel">
        <StockDashboardChart rows={visibleRows} isFinancial={data.is_financial} />
      </div>
    </>
  )
}
