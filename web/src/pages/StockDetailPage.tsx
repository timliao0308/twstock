import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { api, ChartResponse, CrossStockImpactsResponse, InstitutionalSummary, PeerMetricStats, PERiverMode, PERiverResponse, StockAnnouncementsResponse, StockDashboardResponse, StockDashboardRow, StockDetail, StockNewsResponse, StockPeerArenaDetail, StockScoreHistoryResponse } from '../api'
import ScoreHistoryChart from '../components/ScoreHistoryChart'
import { useWatchlistUndo, useThresholds } from '../state'
import PriceChart from '../components/PriceChart'
import InstitutionalChart from '../components/InstitutionalChart'
import StockDashboardChart from '../components/StockDashboardChart'
import CyclicalBadge from '../components/CyclicalBadge'
import NonOpBadge from '../components/NonOpBadge'
import NonOpBreakdown from '../components/NonOpBreakdown'
import AnnualizedPerLine from '../components/AnnualizedPerLine'
import OcfBadge from '../components/OcfBadge'
import RevenueBarChart from '../components/RevenueBarChart'
import QuarterlyFinancialsChart from '../components/QuarterlyFinancialsChart'
import PERiverChart from '../components/PERiverChart'
import EtfHoldingsPanel from '../components/EtfHoldingsPanel'
import { useIsMobile } from '../hooks/useIsMobile'

function fmtMoney(v: number | null, scale = 1e9, suffix = 'B') {
  if (v === null || v === undefined) return '—'
  return (v / scale).toFixed(2) + suffix
}

function fmtMarketCap(twd: number | null | undefined): string | null {
  if (twd == null) return null
  const yi = twd / 1e8
  if (yi >= 10000) return `${(yi / 10000).toFixed(2)}兆`
  return `${yi.toFixed(0)}億`
}

function marketLabel(m: string | null | undefined): string | null {
  if (!m) return null
  if (m === 'twse') return '上市'
  if (m === 'tpex') return '上櫃'
  if (m === 'emerging') return '興櫃'
  return m
}
function fmtPct(v: number | null, digits = 1) {
  if (v === null || v === undefined) return '—'
  return (v >= 0 ? '+' : '') + v.toFixed(digits) + '%'
}

function fmtLotsSigned(n: number): string {
  const sign = n > 0 ? '+' : n < 0 ? '−' : ''
  return `${sign}${Math.abs(n).toLocaleString()}`
}

// 台股慣例：法人買超（正值）= 紅，賣超（負值）= 綠
// 註：用 var(--bad)/var(--good) inline color 而非 .up/.down class —
// 後者全站定義為「漲綠跌紅」屬美股慣例，這裡只翻轉籌碼這個 widget 的語意，
// 不影響觀察清單儀表板的 1D/5D/20D % 顏色（那些目前還是美股慣例，要不要也
// 翻成台股紅綠請統一另開議題）。
function lotsColor(n: number): string {
  if (n > 50) return 'var(--bad)'   // 買超 → 紅
  if (n < -50) return 'var(--good)' // 賣超 → 綠
  return '#8a93a4'                  // 無方向 → muted
}

function PeerLine({
  industry,
  stats,
  digits,
  suffix = '',
  higherIsBetter,
}: {
  industry: string | undefined
  stats: PeerMetricStats | undefined
  digits: number
  suffix?: string
  higherIsBetter: boolean
}) {
  if (!industry || !stats) return null
  if (stats.median === null) {
    return (
      <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
        同業樣本太少（n={stats.n}）— 不顯示中位數
      </div>
    )
  }
  const vs = stats.self_vs_median_pct
  // higherIsBetter=true (殖利率)：高於中位數 = 好（綠）
  // higherIsBetter=false (PER/PBR)：低於中位數 = 好（綠）
  const cls = vs == null ? '' : (vs > 0) === higherIsBetter ? 'up' : 'down'
  const fmt = (v: number) => v.toFixed(digits) + suffix
  return (
    <div className="muted" style={{ fontSize: 12, marginTop: 2, lineHeight: 1.5 }}>
      同業（{industry}, n={stats.n}）中位數 {fmt(stats.median)}
      {stats.p25 != null && stats.p75 != null && (
        <> · 25/75 分位 {fmt(stats.p25)} ~ {fmt(stats.p75)}</>
      )}
      {vs != null && (
        <span className={cls} style={{ marginLeft: 8 }}>
          你 {vs > 0 ? '+' : ''}{vs.toFixed(1)}%
          {stats.self_rank != null && (
            // self_rank = 同業中數值比自己低的比例。PER/PBR 數值越高越貴，
            // 寫「高於」會被讀成「優於」，所以換成方向明確的「貴」。
            <>（{higherIsBetter ? '高於' : '比'} {Math.round(stats.self_rank * 100)}% 同業{higherIsBetter ? '' : '貴'}）</>
          )}
        </span>
      )}
    </div>
  )
}

function sentimentColor(s: string | null): string {
  if (s === '利多') return 'var(--good)'
  if (s === '利空') return 'var(--bad)'
  return 'var(--muted)'
}

function SelfAnnouncementsPanel({ data }: { data: StockAnnouncementsResponse }) {
  const sentColor = (s: string | null) =>
    s === '利多' ? 'var(--good)' : s === '利空' ? 'var(--bad)' : 'var(--muted)'
  return (
    <div className="panel">
      <h2>
        本檔近期公告（{data.days_back} 天）
        <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
          {data.rows.length} 則 ・ MOPS 重大訊息 + LLM 一句話判讀
        </span>
      </h2>
      {data.rows.length === 0 ? (
        <div className="muted" style={{ fontSize: 13 }}>
          近 {data.days_back} 天本檔沒有 MOPS 重大訊息。
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {data.rows.map((row, i) => {
            const sentiment = row.self_sentiment
            const statusBadge =
              sentiment ? (
                <span
                  style={{
                    color: sentColor(sentiment),
                    fontSize: 12,
                    fontWeight: 700,
                    minWidth: 28,
                    display: 'inline-block',
                  }}
                >
                  {sentiment}
                </span>
              ) : !row.has_content ? (
                // fetch_failed 且已超過 routine 重試窗（3 天）= 結構性抓不到（已下架 / MOPS 異常），
                // 顯示「抓取失敗」並引導點 MOPS 原文；3 天內的失敗仍會被排程自動重試，續顯示「待抓」。
                row.fetch_failed &&
                (Date.now() - new Date(row.announce_date).getTime()) / 86400000 > 3 ? (
                  <span
                    style={{ color: '#f0a85a', fontSize: 11, fontWeight: 600, minWidth: 28, display: 'inline-block' }}
                    title="ETL 多次抓不到 MOPS 內文（公告可能已下架或版型異常）；可點標題右側 MOPS 連結看原文"
                  >
                    抓取失敗
                  </span>
                ) : (
                  <span
                    className="muted"
                    style={{ fontSize: 11, fontStyle: 'italic', minWidth: 28, display: 'inline-block' }}
                    title="ETL 尚未抓內文，今晚 18:30 排程會自動補"
                  >
                    待抓
                  </span>
                )
              ) : (
                <span
                  className="muted"
                  style={{ fontSize: 11, fontStyle: 'italic', minWidth: 28, display: 'inline-block' }}
                  title="ETL 已抓內文但尚未跑 LLM，今晚會補"
                >
                  分析中
                </span>
              )
            return (
              <div
                key={i}
                style={{
                  borderLeft: `3px solid ${sentColor(sentiment)}`,
                  paddingLeft: 10,
                }}
              >
                <div
                  style={{
                    display: 'flex',
                    gap: 8,
                    alignItems: 'baseline',
                    flexWrap: 'wrap',
                    fontSize: 11,
                  }}
                >
                  {statusBadge}
                  <span className="muted">
                    {row.announce_date} {row.announce_time}
                  </span>
                  {row.mops_url ? (
                    <a
                      href={row.mops_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      style={{ fontSize: 11, color: 'var(--muted)' }}
                      title="點此打開 MOPS detail"
                    >
                      MOPS ↗
                    </a>
                  ) : (
                    <a
                      href={`https://mops.twse.com.tw/mops/web/t05st01?step=0&kind=A&TYPEK=&co_id=${data.code}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      style={{ fontSize: 11, color: 'var(--muted)' }}
                      title="尚未 cache deep link，連到搜尋頁"
                    >
                      MOPS ↗
                    </a>
                  )}
                </div>
                <div style={{ fontSize: 13, marginTop: 3 }}>{row.subject}</div>
                {row.self_summary && (
                  <div
                    className="muted"
                    style={{ fontSize: 12, marginTop: 3, lineHeight: 1.4 }}
                  >
                    💡 {row.self_summary}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

function CrossImpactsPanel({
  data,
  onToggleLow,
}: {
  data: CrossStockImpactsResponse
  onToggleLow: () => void
}) {
  const dirColor = (d: string) =>
    d === '利多' ? 'var(--good)' : d === '利空' ? 'var(--bad)' : 'var(--muted)'
  return (
    <div className="panel">
      <h2>
        相關公告影響（{data.days_back} 天）
        <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
          {data.impacts.length} 筆 ・ 別檔的 MOPS 公告對本檔的潛在影響
        </span>
        <button
          type="button"
          onClick={onToggleLow}
          className="muted"
          style={{
            marginLeft: 10,
            fontSize: 11,
            fontWeight: 400,
            background: 'transparent',
            border: '1px solid var(--border)',
            padding: '2px 8px',
            borderRadius: 4,
            cursor: 'pointer',
          }}
        >
          {data.high_quality_only ? '顯示中性 / 低 confidence' : '只顯示高品質'}
        </button>
      </h2>
      {data.impacts.length === 0 ? (
        <div className="muted" style={{ fontSize: 13 }}>
          {data.high_quality_only
            ? '近 30 天沒有其他公司的公告明確點到本檔（利多/利空，高 confidence）。'
            : '近 30 天完全沒收到任何相關公告。'}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {data.impacts.map((imp, i) => (
            <div
              key={i}
              style={{
                borderLeft: `3px solid ${dirColor(imp.direction)}`,
                paddingLeft: 10,
              }}
            >
              <div
                style={{
                  display: 'flex',
                  gap: 6,
                  alignItems: 'baseline',
                  flexWrap: 'wrap',
                  fontSize: 11,
                }}
              >
                <span
                  style={{
                    color: dirColor(imp.direction),
                    fontSize: 12,
                    fontWeight: 700,
                  }}
                >
                  {imp.direction}
                </span>
                <span className="tag" style={{ marginLeft: 0, fontSize: 10 }}>
                  {imp.relationship_type}
                </span>
                <span className="muted">
                  來自{' '}
                  <Link
                    to={`/stock/${imp.src_stock_id}`}
                    style={{ color: 'inherit', textDecoration: 'underline' }}
                  >
                    {imp.src_stock_id} {imp.src_company_name || ''}
                  </Link>{' '}
                  於 {imp.src_announce_date}
                </span>
                <span className="muted">信心 {imp.confidence}</span>
              </div>
              <div style={{ fontSize: 13, marginTop: 3 }}>{imp.src_subject}</div>
              {imp.summary && (
                <div
                  className="muted"
                  style={{ fontSize: 12, marginTop: 3, lineHeight: 1.4 }}
                >
                  💡 {imp.summary}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function NewsPanel({ data }: { data: StockNewsResponse }) {
  if (!data.articles.length && !data.guidance_groups.length) {
    return (
      <div className="panel">
        <h2>公司近期動向（{data.days_back} 天）</h2>
        <div className="muted" style={{ fontSize: 13 }}>
          目前沒抓到新聞或 forward guidance。每日 ETL 跑完後會自動補上。
        </div>
      </div>
    )
  }
  return (
    <div className="panel">
      <h2>
        公司近期動向（{data.days_back} 天）
        <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
          {data.articles.length} 則新聞 ・ {data.guidance_groups.length} 項 guidance
        </span>
      </h2>

      {/* Guidance：公司給的未來預估，按 (period, metric) 分組 */}
      {data.guidance_groups.length > 0 && (
        <div style={{ marginBottom: 16 }}>
          <h3 style={{ fontSize: 13, fontWeight: 600, color: 'var(--muted)', margin: '0 0 8px' }}>
            📊 Forward Guidance（公司給的未來預估）
          </h3>
          <div className="table-scroll">
            <table style={{ fontSize: 12 }}>
              <thead>
                <tr>
                  <th style={{ textAlign: 'left' }}>期間</th>
                  <th style={{ textAlign: 'left' }}>指標</th>
                  <th>方向</th>
                  <th style={{ textAlign: 'left' }}>數值</th>
                  <th>信心</th>
                  <th>變化</th>
                  <th style={{ textAlign: 'left' }}>更新時間</th>
                </tr>
              </thead>
              <tbody>
                {data.guidance_groups.map((g, i) => {
                  const dirColor =
                    g.latest.direction === '增加'
                      ? 'var(--good)'
                      : g.latest.direction === '減少'
                      ? 'var(--bad)'
                      : 'var(--muted)'
                  const alertChip =
                    g.change_alert === 'reversed' ? (
                      <span
                        className="tag"
                        style={{ background: '#5a2820', color: '#ffb0b0', marginLeft: 0 }}
                        title={`先前 direction=${g.history[1]?.direction}，最新翻轉成 ${g.latest.direction}`}
                      >
                        ⚠️ 翻轉
                      </span>
                    ) : g.change_alert === 'revised' ? (
                      <span
                        className="tag"
                        style={{ background: '#3a3520', color: '#f0d480', marginLeft: 0 }}
                        title={`先前 value=${g.history[1]?.value ?? '—'}，最新改為 ${g.latest.value ?? '—'}`}
                      >
                        ✏️ 修正
                      </span>
                    ) : g.history.length > 1 ? (
                      <span className="muted" style={{ fontSize: 11 }}>同 ×{g.history.length}</span>
                    ) : (
                      <span className="muted" style={{ fontSize: 11 }}>—</span>
                    )
                  return (
                    <tr key={i}>
                      <td style={{ textAlign: 'left' }}>{g.period}</td>
                      <td style={{ textAlign: 'left' }}>{g.metric}</td>
                      <td style={{ color: dirColor, fontWeight: 600 }}>{g.latest.direction}</td>
                      <td style={{ textAlign: 'left', fontVariantNumeric: 'tabular-nums' }}>
                        {g.latest.value || '—'}
                      </td>
                      <td className="muted" style={{ fontSize: 11 }}>{g.latest.confidence}</td>
                      <td>{alertChip}</td>
                      <td className="muted" style={{ fontSize: 11, textAlign: 'left' }}>
                        {g.latest.extracted_at.slice(5, 10)}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* 近期新聞 list */}
      {data.articles.length > 0 && (
        <div>
          <h3 style={{ fontSize: 13, fontWeight: 600, color: 'var(--muted)', margin: '0 0 8px' }}>
            📰 近期新聞
          </h3>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {data.articles.map((a) => (
              <div key={a.id} style={{ borderLeft: '2px solid var(--border)', paddingLeft: 10 }}>
                <div style={{ display: 'flex', gap: 6, alignItems: 'baseline', flexWrap: 'wrap' }}>
                  {a.category && (
                    <span className="tag" style={{ marginLeft: 0, fontSize: 10 }}>
                      {a.category}
                    </span>
                  )}
                  {a.sentiment && (
                    <span
                      style={{
                        color: sentimentColor(a.sentiment),
                        fontSize: 11,
                        fontWeight: 600,
                      }}
                    >
                      {a.sentiment}
                    </span>
                  )}
                  <span className="muted" style={{ fontSize: 11 }}>
                    {a.published_at.slice(0, 16)} · {a.source}
                  </span>
                </div>
                <a
                  href={a.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{ fontSize: 13, fontWeight: 500 }}
                >
                  {a.title}
                </a>
                {a.summary && (
                  <div className="muted" style={{ fontSize: 12, marginTop: 3, lineHeight: 1.4 }}>
                    {a.summary}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

type MaKey = 'ma5' | 'ma20' | 'ma60' | 'ma240'

// 顏色要跟 PriceChart 的 MA_COLORS 一致，否則開關顏色跟線對不起來
const MA_OPTIONS: { key: MaKey; label: string; color: string }[] = [
  { key: 'ma5', label: 'MA5 週', color: '#ff9eb1' },
  { key: 'ma20', label: 'MA20 月', color: '#f0b429' },
  { key: 'ma60', label: 'MA60 季', color: '#5aa9ff' },
  { key: 'ma240', label: 'MA240 年', color: '#a78bfa' },
]

/** 沒有手動調整時的預設：6M 顯示週/月/季、1Y 月/季、2Y 月/季/年。
 *  手機再把 MA5 關掉 —— 實測 6M 視圖裡它跟收盤幾乎重疊，在窄圖上只是噪音。 */
function defaultMaFlags(months: number, isMobile: boolean): Record<MaKey, boolean> {
  return {
    ma5: months <= 6 && !isMobile,
    ma20: true,
    ma60: true,
    ma240: months >= 24,
  }
}

export default function StockDetailPage() {
  const { code = '' } = useParams()
  const { thresholds } = useThresholds()
  const watchlist = useWatchlistUndo()
  const navigate = useNavigate()
  const location = useLocation()
  // location.key === 'default' 代表使用者直接打開這個 URL（沒有 history），其餘 case 都是站內跳轉
  const goBack = () => {
    if (location.key !== 'default') navigate(-1)
    else navigate('/')
  }
  const [detail, setDetail] = useState<StockDetail | null>(null)
  const [chart, setChart] = useState<ChartResponse | null>(null)
  const [peerArena, setPeerArena] = useState<StockPeerArenaDetail | null>(null)
  const [news, setNews] = useState<StockNewsResponse | null>(null)
  const [crossImpacts, setCrossImpacts] = useState<CrossStockImpactsResponse | null>(null)
  const [crossImpactsIncludeLow, setCrossImpactsIncludeLow] = useState(false)
  const [selfAnn, setSelfAnn] = useState<StockAnnouncementsResponse | null>(null)
  const [scoreHistory, setScoreHistory] = useState<StockScoreHistoryResponse | null>(null)
  const [peRiver, setPeRiver] = useState<PERiverResponse | null>(null)
  const [peRiverMode, setPeRiverMode] = useState<PERiverMode>('net')
  // 自動切換 mode（虧損股 / 循環股 net PE 不可用 → 自動跳 PBR）的狀態。
  // autoSwitchedFrom 非 null 表示「目前模式是自動跳過來的」，UI 會顯示資訊 banner
  // 並提供一鍵切回。userTouchedModeRef 用來判斷使用者是否已手動干預過 ——
  // 一旦手動切換就不再自動跳，避免無限迴圈以及覆蓋使用者意圖。
  const [autoSwitchedFrom, setAutoSwitchedFrom] = useState<PERiverMode | null>(null)
  const [autoSwitchedReason, setAutoSwitchedReason] = useState<string | null>(null)
  const userTouchedModeRef = useRef(false)
  const [error, setError] = useState<string | null>(null)
  // 圖表時間範圍跟 signal lookback 解耦，預設沿用 thresholds.lookback_months
  const [chartMonths, setChartMonths] = useState<number>(thresholds.lookback_months)
  // 均線開關。null = 還沒手動調過，沿用「按 timeframe + 裝置」的預設；使用者點過任一顆
  // 之後就完全交給他，不再被 timeframe 切換覆寫。
  const [maOverride, setMaOverride] = useState<Record<MaKey, boolean> | null>(null)
  const chartIsMobile = useIsMobile()
  const maFlags = maOverride ?? defaultMaFlags(chartMonths, chartIsMobile)
  // 戰情看板三層圖（取代舊的「營收 YoY × 股價」2 層圖）：拉 Max 一次、前端 filter
  const [dashboard, setDashboard] = useState<StockDashboardResponse | null>(null)
  const [dashRange, setDashRange] = useState<number>(() => {
    const v = Number(localStorage.getItem('stock_detail.dash_range.v1'))
    return [6, 12, 24, 36, 60].includes(v) ? v : 24
  })

  // 換股票時把 mode + 自動切換狀態整組重置，避免上一檔的狀態污染下一檔。
  useEffect(() => {
    setPeRiverMode('net')
    setAutoSwitchedFrom(null)
    setAutoSwitchedReason(null)
    userTouchedModeRef.current = false
  }, [code])

  // 使用者主動切換模式（pills / 一鍵切換按鈕）一律走這個 helper：
  // 1) 標記 userTouchedMode，禁用後續自動切換
  // 2) 清掉「自動切換 banner」狀態
  // 3) 套用新 mode
  const onUserSwitchMode = (m: PERiverMode) => {
    userTouchedModeRef.current = true
    setAutoSwitchedFrom(null)
    setAutoSwitchedReason(null)
    setPeRiverMode(m)
  }

  useEffect(() => {
    setDetail(null)
    setPeerArena(null)
    setError(null)
    api.getStock(code, thresholds.lookback_months, thresholds.trend_window)
      .then(setDetail)
      .catch((e) => setError(String(e)))
  }, [code, thresholds.lookback_months, thresholds.trend_window])

  useEffect(() => {
    setChart(null)
    api.getChart(code, chartMonths, thresholds.trend_window)
      .then(setChart)
      .catch((e) => setError(String(e)))
  }, [code, chartMonths, thresholds.trend_window])

  useEffect(() => {
    setDashboard(null)
    api.getStockDashboard(code, 60)
      .then(setDashboard)
      .catch(() => {})  // 三層圖失敗不擋整頁
  }, [code])

  useEffect(() => {
    try { localStorage.setItem('stock_detail.dash_range.v1', String(dashRange)) } catch { /* */ }
  }, [dashRange])

  useEffect(() => {
    setPeRiver(null)
    api.getPERiver(code, peRiverMode)
      .then(setPeRiver)
      .catch(() => setPeRiver(null))
  }, [code, peRiverMode])

  useEffect(() => {
    setNews(null)
    api.getStockNews(code, 90, 30)
      .then(setNews)
      .catch(() => setNews(null))
  }, [code])

  useEffect(() => {
    setCrossImpacts(null)
    api
      .getStockCrossImpacts(code, 30, crossImpactsIncludeLow)
      .then(setCrossImpacts)
      .catch(() => setCrossImpacts(null))
  }, [code, crossImpactsIncludeLow])

  useEffect(() => {
    setSelfAnn(null)
    api
      .getStockAnnouncements(code, 30, 20)
      .then(setSelfAnn)
      .catch(() => setSelfAnn(null))
  }, [code])

  useEffect(() => {
    setScoreHistory(null)
    api
      .getStockScoreHistory(code, 60)
      .then(setScoreHistory)
      .catch(() => setScoreHistory(null))
  }, [code])

  // 自動切換：偵測到 available=false + suggested_mode 且使用者沒手動干預過 → 跳到建議模式。
  // 終止條件：(1) 切到後若仍 available=false，suggested_mode 為 null（後端只在「目前不是 pbr」時建議 pbr），跳出；
  //          (2) 使用者點過任何 pill 後 userTouchedMode=true，跳出。
  useEffect(() => {
    if (!peRiver) return
    if (peRiver.available) return
    if (userTouchedModeRef.current) return
    if (!peRiver.suggested_mode || peRiver.suggested_mode === peRiverMode) return
    setAutoSwitchedFrom(peRiverMode)
    setAutoSwitchedReason(peRiver.reason)
    setPeRiverMode(peRiver.suggested_mode)
  }, [peRiver, peRiverMode])

  useEffect(() => {
    setPeerArena(null)
    api
      .getStockPeerArenaDetail(code)
      .then(setPeerArena)
      .catch(() => setPeerArena(null))
  }, [code])

  return (
    <>
      <div style={{ marginBottom: 12, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <a
          href="#"
          onClick={(e) => {
            e.preventDefault()
            goBack()
          }}
        >← 返回</a>
        <Link
          to={`/stock/${code}/dashboard`}
          style={{
            padding: '4px 12px', fontSize: 13,
            background: 'var(--card, #11141a)',
            border: '1px solid #5aa9ff',
            borderRadius: 4, color: '#5aa9ff',
            textDecoration: 'none',
          }}
        >📊 戰情看板 →</Link>
      </div>
      {error && <div className="banner-warn">錯誤：{error}</div>}

      {detail && (
        <div
          className="panel"
          style={{
            position: 'sticky',
            top: 0,
            zIndex: 20,
            background: 'var(--card, #11141a)',
            // 配合 sticky 偏移有些瀏覽器底邊會被裁，加 boxShadow 視覺分層
            boxShadow: '0 1px 0 var(--border, #2a2f3a), 0 4px 12px rgba(0,0,0,0.25)',
          }}
        >
          <h2>
            <button
              className="ghost"
              style={{ padding: '2px 8px', marginRight: 6, fontSize: 18, verticalAlign: 'middle' }}
              onClick={() => watchlist.toggleWithUndo(detail.code, detail.info?.name)}
              title={watchlist.has(detail.code) ? '從關注清單移除' : '加入關注清單'}
            >
              {watchlist.has(detail.code) ? '★' : '☆'}
            </button>
            {watchlist.meta[detail.code]?.held && (
              <span
                className="wl-held-badge"
                style={{ marginRight: 6, fontSize: 16, verticalAlign: 'middle' }}
                title="持有中（依實際持股自動判定）"
              >
                💼
              </span>
            )}
            {detail.code} {detail.info?.name ?? ''}
            {watchlist.has(detail.code) && watchlist.meta[detail.code]?.held && (
              <input
                key={detail.code}
                className="wl-note-input"
                defaultValue={watchlist.meta[detail.code]?.note ?? ''}
                placeholder="備註：成本 / 目標價…"
                title="持有備註（Enter 或離開輸入框時儲存）"
                onClick={(e) => e.stopPropagation()}
                onBlur={(e) => watchlist.setNote(detail.code, e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') (e.target as HTMLInputElement).blur()
                }}
              />
            )}
            {detail.tags?.primary && (
              <span
                className="tag tag-primary"
                title={
                  detail.tags.primary_group
                    ? `子產業（${detail.tags.primary_group} 群）` +
                      (detail.tags.source === 'manual' ? ' • 人工校正' : ' • LLM 分類') +
                      (detail.tags.low_conf ? ' • 低信心待覆核' : '')
                    : ''
                }
              >
                {detail.tags.primary}
                {detail.tags.low_conf && ' ⚠'}
              </span>
            )}
            {detail.info?.industry && (
              <span className="tag" style={{ opacity: 0.6 }} title="FinMind 粗產業（保留參考）">
                {detail.info.industry}
              </span>
            )}
            {marketLabel(detail.info?.market) && (
              <span className={`tag market-${detail.info?.market}`}>{marketLabel(detail.info?.market)}</span>
            )}
            {fmtMarketCap(detail.info?.market_cap) && (
              <span
                className="tag"
                title={detail.info?.market_cap_date ? `市值快照：${detail.info.market_cap_date}` : ''}
              >
                市值 {fmtMarketCap(detail.info?.market_cap)}
              </span>
            )}
            {detail.cyclical?.is_cyclical && (
              <span style={{ marginLeft: 4, verticalAlign: 'middle' }}>
                <CyclicalBadge cyclical={detail.cyclical} />
              </span>
            )}
            {detail.nonop?.flagged && (
              <span style={{ marginLeft: 4, verticalAlign: 'middle' }}>
                <NonOpBadge nonop={detail.nonop} />
              </span>
            )}
            {detail.ocf?.flagged && (
              <span style={{ marginLeft: 4, verticalAlign: 'middle' }}>
                <OcfBadge ocf={detail.ocf} />
              </span>
            )}
          </h2>
          {detail.tags?.level3 && detail.tags.level3.length > 0 && (
            <div style={{ marginTop: 4, marginBottom: 8 }}>
              <span className="muted" style={{ fontSize: 12, marginRight: 6 }}>概念：</span>
              {detail.tags.level3.map((t) => (
                <span key={t} className="tag tag-concept" style={{ marginRight: 4 }}>
                  {t}
                </span>
              ))}
            </div>
          )}
          {detail.price && (
            <dl className="kv">
              <dt>最後收盤</dt>
              <dd>
                {detail.price.last_close.toFixed(2)} <span className="muted">({detail.price.last_date})</span>
              </dd>
              <dt>{thresholds.lookback_months}M 支撐</dt>
              <dd>
                {detail.price.support.toFixed(2)}{' '}
                <span className={detail.price.support_distance_pct >= 0 ? 'up' : 'down'}>
                  ({fmtPct(detail.price.support_distance_pct, 2)})
                </span>
              </dd>
              <dt>{thresholds.lookback_months}M 高點</dt>
              <dd>
                {detail.price.high_6m.toFixed(2)}{' '}
                <span className={detail.price.high_distance_pct >= 0 ? 'up' : 'down'}>
                  ({fmtPct(detail.price.high_distance_pct, 2)})
                </span>
              </dd>
            </dl>
          )}
        </div>
      )}

      {/* ETF 專屬：持股明細 (PCF)。ETF 沒有財報/基本面，成分才是主角，故排在價格走勢前 */}
      {detail?.info?.category && detail.info.category !== 'common' && (
        <EtfHoldingsPanel code={code} />
      )}

      {chart && (
        <div className="panel">
          <h2 style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            價格走勢
            <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
              MA + 支撐 / 壓力 + ±{thresholds.near_support_pct}% 區間
            </span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
              {[
                { label: '6M', months: 6 },
                { label: '1Y', months: 12 },
                { label: '2Y', months: 24 },
              ].map((opt) => (
                <button
                  key={opt.months}
                  className={chartMonths === opt.months ? '' : 'ghost'}
                  onClick={() => setChartMonths(opt.months)}
                  style={{ padding: '3px 10px', fontSize: 12 }}
                >
                  {opt.label}
                </button>
              ))}
            </span>
          </h2>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
            <span className="muted" style={{ fontSize: 11 }}>均線：</span>
            {MA_OPTIONS.map((o) => {
              const on = maFlags[o.key]
              return (
                <button
                  key={o.key}
                  onClick={() => setMaOverride({ ...maFlags, [o.key]: !on })}
                  className="ghost"
                  style={{
                    padding: '2px 8px', fontSize: 11, borderRadius: 4,
                    borderColor: on ? o.color : 'var(--border)',
                    color: on ? o.color : 'var(--muted)',
                    opacity: on ? 1 : 0.6,
                  }}
                  title={on ? `隱藏 ${o.label}` : `顯示 ${o.label}`}
                >
                  {o.label}
                </button>
              )
            })}
            {maOverride && (
              <button className="ghost" onClick={() => setMaOverride(null)}
                      style={{ padding: '2px 8px', fontSize: 11 }} title="回到依時間範圍自動判斷">
                重設
              </button>
            )}
          </div>
          <PriceChart
            chart={chart}
            nearSupportPct={thresholds.near_support_pct}
            showMAs={maFlags}
          />
        </div>
      )}

      {detail?.institutional && (
        <div className="panel">
          <h2>
            籌碼面 — 三大法人每日淨買賣超（張）
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              最新資料：{detail.institutional.last_date}
            </span>
          </h2>
          <InstitutionalChart days={detail.institutional.days} />
          <dl className="kv" style={{ marginTop: 12 }}>
            <dt>近 {detail.institutional.summary_5d.window} 日累計</dt>
            <dd>
              <span style={{ marginRight: 14, color: lotsColor(detail.institutional.summary_5d.foreign) }}>
                外資 {fmtLotsSigned(detail.institutional.summary_5d.foreign)}
              </span>
              <span style={{ marginRight: 14, color: lotsColor(detail.institutional.summary_5d.trust) }}>
                投信 {fmtLotsSigned(detail.institutional.summary_5d.trust)}
              </span>
              <span style={{ marginRight: 14, color: lotsColor(detail.institutional.summary_5d.dealer) }}>
                自營 {fmtLotsSigned(detail.institutional.summary_5d.dealer)}
              </span>
              <span style={{ color: lotsColor(detail.institutional.summary_5d.total) }}>
                合計 {fmtLotsSigned(detail.institutional.summary_5d.total)}
              </span>
            </dd>
          </dl>
        </div>
      )}

      {detail?.foreign_holding && detail.foreign_holding.latest_ratio != null && (() => {
        const fh = detail.foreign_holding!
        const vals = fh.days.map((d) => d.ratio)
        const mn = Math.min(...vals), mx = Math.max(...vals)
        const span = mx - mn || 1
        const W = 320, H = 44
        const pts = fh.days.map((d, i) => {
          const x = fh.days.length > 1 ? (i / (fh.days.length - 1)) * W : 0
          const y = H - ((d.ratio - mn) / span) * (H - 4) - 2
          return `${x.toFixed(1)},${y.toFixed(1)}`
        }).join(' ')
        const chg = fh.change_20d
        const chgColor = chg == null ? '#8a93a4' : chg > 0 ? 'var(--bad)' : chg < 0 ? 'var(--good)' : '#8a93a4'
        return (
          <div className="panel">
            <h2>
              籌碼面 — 外資持股比率
              <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
                最新：{fh.latest_date}
              </span>
            </h2>
            <div style={{ display: 'flex', alignItems: 'center', gap: 24, flexWrap: 'wrap' }}>
              <div>
                <span style={{ fontSize: 30, fontWeight: 700 }}>{fh.latest_ratio!.toFixed(2)}%</span>
                {chg != null && (
                  <span style={{ marginLeft: 10, fontSize: 14, color: chgColor }}>
                    近20日 {chg > 0 ? '+' : ''}{chg.toFixed(2)}pp
                  </span>
                )}
              </div>
              <svg width={W} height={H} style={{ overflow: 'visible' }}>
                <polyline points={pts} fill="none" stroke="#ff7043" strokeWidth={1.8} />
              </svg>
            </div>
            <dl className="kv" style={{ marginTop: 10 }}>
              <dt>區間（{fh.days.length} 日）</dt>
              <dd>{mn.toFixed(2)}% ~ {mx.toFixed(2)}%
                {fh.upper_limit_ratio != null && <span className="muted">投資上限 {fh.upper_limit_ratio.toFixed(0)}%</span>}
              </dd>
            </dl>
          </div>
        )
      })()}

      {dashboard && dashboard.rows.length > 0 && (() => {
        const RANGES: { label: string; months: number }[] = [
          { label: '6M', months: 6 }, { label: '1Y', months: 12 },
          { label: '2Y', months: 24 }, { label: '3Y', months: 36 }, { label: 'Max', months: 60 },
        ]
        const rows: StockDashboardRow[] = dashboard.rows.slice(-dashRange)
        return (
          <div className="panel">
            <h2 style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              股價 × 營收 × 體質（三層聯動）
              <span style={{ fontSize: 13, fontWeight: 400, color: '#c7ccd6' }}>
                Hover 任一層看統一 tooltip（股價/營收/三率/估值）
              </span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 4, fontSize: 12, fontWeight: 400 }}>
                {RANGES.map((r) => (
                  <button
                    key={r.label}
                    className={dashRange === r.months ? '' : 'ghost'}
                    onClick={() => setDashRange(r.months)}
                    style={{ padding: '3px 10px', fontSize: 12 }}
                  >{r.label}</button>
                ))}
                <Link to={`/stock/${code}/dashboard`} className="ghost"
                  style={{ padding: '3px 10px', fontSize: 12 }}>全螢幕 →</Link>
              </span>
            </h2>
            <StockDashboardChart rows={rows} isFinancial={dashboard.is_financial} />
          </div>
        )
      })()}

      {peRiver && (() => {
        const guide: Record<PERiverMode, string> = {
          net: '淨利｜含業外的標準 PE；獲利穩定的公司用這個',
          operating: '本業｜剝掉一次性業外，純看營業利益；業外占比大時切過來對照',
          pbr: '淨值｜股價 ÷ 每股淨值；循環股 / 重資產股 / 虧損股的標準工具（PE 失準時用）',
        }
        const titleText = peRiverMode === 'pbr' ? '股價淨值比河流圖' : '本益比河流圖'
        const modeLabel = (m: PERiverMode) => m === 'pbr' ? '淨值 PBR' : m === 'operating' ? '本業' : '淨利'
        return (
        <div className="panel">
          <h2 style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span>{titleText}</span>
            <span style={{ display: 'inline-flex', gap: 4 }}>
              <button
                className={peRiverMode === 'net' ? '' : 'ghost'}
                onClick={() => onUserSwitchMode('net')}
                style={{ padding: '2px 10px', fontSize: 12 }}
                title="用 FinMind TTM 淨利 PER（含業外）"
              >淨利</button>
              <button
                className={peRiverMode === 'operating' ? '' : 'ghost'}
                onClick={() => onUserSwitchMode('operating')}
                style={{ padding: '2px 10px', fontSize: 12 }}
                title="用本業 TTM 營業利益反推，剝掉業外與一次性損益"
              >本業</button>
              <button
                className={peRiverMode === 'pbr' ? '' : 'ghost'}
                onClick={() => onUserSwitchMode('pbr')}
                style={{ padding: '2px 10px', fontSize: 12 }}
                title="股價淨值比（P/B）河流：循環股 / 重資產股 / 虧損股用"
              >淨值 PBR</button>
            </span>
            {peRiver.available && (
              <span style={{ fontSize: 13, fontWeight: 400, color: '#c7ccd6' }}>
                近 {peRiver.history_years} 年（{peRiver.sample_count} 個交易日
                {peRiver.filtered_out_count > 0 && `，已剔除 ${peRiver.filtered_out_count} 天極端值`}）
              </span>
            )}
          </h2>
          <div className="muted" style={{ fontSize: 11, marginTop: -4, marginBottom: 8 }}>
            {guide[peRiverMode]}
          </div>
          {peRiver.available && peRiver.warning && (
            <div
              style={{
                fontSize: 12,
                marginBottom: 10,
                padding: '8px 12px',
                background: '#2a1e11',
                borderLeft: '3px solid var(--warn, #f0b429)',
                borderRadius: 4,
                lineHeight: 1.6,
              }}
            >
              ⚠️ {peRiver.warning.reason}
              {peRiver.warning.suggested_mode && (
                <button
                  onClick={() => onUserSwitchMode(peRiver.warning!.suggested_mode!)}
                  className="ghost"
                  style={{ marginLeft: 10, padding: '2px 10px', fontSize: 12 }}
                >
                  一鍵切換到 {modeLabel(peRiver.warning.suggested_mode)} →
                </button>
              )}
            </div>
          )}
          {peRiver.available && autoSwitchedFrom && (
            <div
              style={{
                fontSize: 12,
                marginBottom: 10,
                padding: '8px 12px',
                background: '#11253d',
                borderLeft: '3px solid var(--accent)',
                borderRadius: 4,
                lineHeight: 1.6,
              }}
            >
              💡 已自動切換到 <b>{modeLabel(peRiverMode)}</b> 模式
              {autoSwitchedReason && (
                <span className="muted" style={{ marginLeft: 6 }}>
                  （{autoSwitchedReason}）
                </span>
              )}
              <button
                onClick={() => onUserSwitchMode(autoSwitchedFrom)}
                className="ghost"
                style={{ marginLeft: 10, padding: '2px 10px', fontSize: 12 }}
              >
                切回 {modeLabel(autoSwitchedFrom)} →
              </button>
            </div>
          )}
          {peRiver.available ? (
            <PERiverChart
              multipliers={peRiver.multipliers}
              days={peRiver.days}
              cliffs={peRiver.cliffs}
              mode={peRiverMode}
            />
          ) : (
            <div className="muted" style={{ fontSize: 13, padding: '12px 4px' }}>
              {peRiver.reason}
              {peRiver.suggested_mode && (
                <button
                  onClick={() => onUserSwitchMode(peRiver.suggested_mode!)}
                  className="ghost"
                  style={{ marginLeft: 10, padding: '2px 10px', fontSize: 12 }}
                >
                  切到 {modeLabel(peRiver.suggested_mode)} 模式 →
                </button>
              )}
            </div>
          )}
        </div>
        )
      })()}

      {scoreHistory && (
        <div className="panel">
          <h2>
            歷史評分趨勢（{scoreHistory.days} 天）
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              4 模式 total + 維度分解；tab 切換模式；hover 看當天 breakdown + tag
            </span>
          </h2>
          <ScoreHistoryChart data={scoreHistory} />
        </div>
      )}
      {selfAnn && <SelfAnnouncementsPanel data={selfAnn} />}
      {crossImpacts && (
        <CrossImpactsPanel
          data={crossImpacts}
          onToggleLow={() => setCrossImpactsIncludeLow((v) => !v)}
        />
      )}
      {news && <NewsPanel data={news} />}

      {detail?.valuation && (
        <div className="panel">
          <h2>
            估值
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              最新：{detail.valuation.latest.date}
            </span>
          </h2>
          <dl className="kv">
            <dt>本益比 (PER)</dt>
            <dd>
              {detail.valuation.latest.per?.toFixed(2) ?? '—'}{' '}
              <span className="muted" style={{ fontSize: 12 }}>
                ({thresholds.lookback_months}M 區間 {detail.valuation.range.per_min?.toFixed(1) ?? '—'} ~ {detail.valuation.range.per_max?.toFixed(1) ?? '—'})
              </span>
              <PeerLine industry={detail.valuation.peer?.industry} stats={detail.valuation.peer?.per} digits={1} higherIsBetter={false} />
            </dd>
            <AnnualizedPerLine data={detail.valuation.annualized} />
            <dt>股價淨值比 (PBR)</dt>
            <dd>
              {detail.valuation.latest.pbr?.toFixed(2) ?? '—'}{' '}
              <span className="muted" style={{ fontSize: 12 }}>
                ({thresholds.lookback_months}M 區間 {detail.valuation.range.pbr_min?.toFixed(2) ?? '—'} ~ {detail.valuation.range.pbr_max?.toFixed(2) ?? '—'})
              </span>
              <PeerLine industry={detail.valuation.peer?.industry} stats={detail.valuation.peer?.pbr} digits={2} higherIsBetter={false} />
            </dd>
            <dt>殖利率</dt>
            <dd>
              {detail.valuation.latest.dividend_yield !== null
                ? `${detail.valuation.latest.dividend_yield.toFixed(2)}%`
                : '—'}{' '}
              <span className="muted" style={{ fontSize: 12 }}>
                ({thresholds.lookback_months}M 區間 {detail.valuation.range.yield_min?.toFixed(2) ?? '—'}% ~ {detail.valuation.range.yield_max?.toFixed(2) ?? '—'}%)
              </span>
              <PeerLine industry={detail.valuation.peer?.industry} stats={detail.valuation.peer?.dividend_yield} digits={2} suffix="%" higherIsBetter={true} />
            </dd>
          </dl>
        </div>
      )}

      {detail?.health && (
        <div className="panel">
          <h2>
            體質
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              {detail.health.quarter_end}
              {detail.health.ttm_quarters && '（ROE/ROA 取近 4 季 TTM）'}
            </span>
          </h2>
          <dl className="kv">
            <dt>ROE</dt>
            <dd>
              {detail.health.roe !== null ? (
                <span className={detail.health.roe >= 8 ? 'up' : detail.health.roe >= 0 ? '' : 'down'}>
                  {detail.health.roe.toFixed(1)}%
                </span>
              ) : '—'}
            </dd>
            <dt>ROA</dt>
            <dd>
              {detail.health.roa !== null ? `${detail.health.roa.toFixed(1)}%` : '—'}
            </dd>
            <dt>負債比</dt>
            <dd>
              {detail.health.debt_ratio !== null ? (
                <span className={detail.health.debt_ratio < 60 ? '' : 'down'}>
                  {detail.health.debt_ratio.toFixed(1)}%
                </span>
              ) : detail.health.is_financial ? (
                <span className="muted">—（金融業負債率本來就高，不可比）</span>
              ) : '—'}
            </dd>
            <dt>自由現金流（{detail.health.fcf_period}）</dt>
            <dd>
              {detail.health.fcf !== null ? (
                <span className={detail.health.fcf >= 0 ? 'up' : 'down'}>
                  {fmtMoney(detail.health.fcf)}
                </span>
              ) : '—'}
              {detail.health.operating_cf !== null && detail.health.capex !== null && (
                <span className="muted" style={{ fontSize: 12, marginLeft: 8 }}>
                  (營業 {fmtMoney(detail.health.operating_cf)} − CapEx {fmtMoney(Math.abs(detail.health.capex))})
                </span>
              )}
            </dd>
          </dl>
          <NonOpBreakdown nonop={detail.nonop} />
        </div>
      )}

      {peerArena && <PeerArenaMiniPanel data={peerArena} />}

      {/* 月營收 / 季財報：戰情看板已涵蓋整合資訊，這裡保留原圖供深入查看，預設摺疊放最下面 */}
      {detail && detail.revenue.length > 0 && (
        <details className="panel">
          <summary style={{ cursor: 'pointer', listStyle: 'revert' }}>
            <span style={{ fontSize: 18, fontWeight: 600 }}>月營收（近 12 月）</span>
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              柱高為實際金額，下方為當月 YoY；hover 看 MoM
            </span>
          </summary>
          <div style={{ marginTop: 12 }}>
            <RevenueBarChart data={detail.revenue} />
          </div>
        </details>
      )}

      {detail && detail.financials.quarters.length > 0 && (
        <details className="panel">
          <summary style={{ cursor: 'pointer', listStyle: 'revert' }}>
            <span style={{ fontSize: 18, fontWeight: 600 }}>季財報（近 {detail.financials.quarters.length} 季）</span>
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              {detail.financials.is_financial
                ? '金融業損益結構不同：無毛利／營業利益概念，僅淨利率與營收有值'
                : '柱為單季營收，三條線為毛利／營業利益／淨利率；hover 看各項金額與 EPS'}
            </span>
          </summary>
          <div style={{ marginTop: 12 }}>
          {detail.q_report_preview && (() => {
            const p = detail.q_report_preview
            const yi = (v: number | null) => v == null ? '—' : v.toLocaleString('en', { maximumFractionDigits: 0 }) + '億'
            const pct = (v: number | null) => v == null ? '—' : v.toFixed(2) + '%'
            return (
              <div
                style={{
                  padding: '10px 12px',
                  marginBottom: 12,
                  background: 'rgba(90, 169, 255, 0.08)',
                  borderLeft: '3px solid #5aa9ff',
                  borderRadius: 4,
                  fontSize: 12,
                  lineHeight: 1.6,
                }}
              >
                <div style={{ fontWeight: 600, marginBottom: 4 }}>
                  📋 {p.period_end.slice(0, 4)} {p.q_label} 法定公告快照
                  <span className="muted" style={{ fontWeight: 400, marginLeft: 8, fontSize: 11 }}>
                    公告日 {p.announce_date} ・ FinMind 尚未入庫，先看
                    {!p.is_single_q && '；數字為 YTD 累計、非單季'}
                  </span>
                </div>
                <div style={{ fontVariantNumeric: 'tabular-nums' }}>
                  營收 <strong>{yi(p.revenue_yi)}</strong>
                  {p.gross_profit_yi != null && (
                    <>
                      {' ・ '}毛利 <strong>{yi(p.gross_profit_yi)}</strong>
                      <span className="muted">（GM {pct(p.gm_pct)}）</span>
                    </>
                  )}
                  {p.op_income_yi != null && (
                    <>
                      {' ・ '}營業利益 <strong>{yi(p.op_income_yi)}</strong>
                      <span className="muted">（OM {pct(p.om_pct)}）</span>
                    </>
                  )}
                  {' ・ '}淨利 <strong>{yi(p.net_income_yi)}</strong>
                  <span className="muted">（NPM {pct(p.npm_pct)}）</span>
                  {p.eps != null && (
                    <>
                      {' ・ '}EPS <strong>{p.eps}</strong>
                    </>
                  )}
                </div>
              </div>
            )
          })()}
          <QuarterlyFinancialsChart
            quarters={detail.financials.quarters}
            metrics={detail.financials.metrics}
            margins={detail.financials.margins}
          />
          <details style={{ marginTop: 12 }}>
            <summary className="muted" style={{ cursor: 'pointer', fontSize: 13 }}>
              展開原始數字表
            </summary>
            <div style={{ marginTop: 10 }}>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>項目</th>
                  {detail.financials.quarters.map((q) => (
                    <th key={q}>{q.slice(0, 7)}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {detail.financials.metrics.map((m) => (
                  <tr key={m.key}>
                    <td>{m.label}</td>
                    {m.values.map((v, i) => (
                      <td key={i}>{m.key === 'EPS' ? (v === null ? '—' : v.toFixed(2)) : fmtMoney(v)}</td>
                    ))}
                  </tr>
                ))}
                {detail.financials.margins.map((m) => {
                  const naForFinancial =
                    detail.financials.is_financial &&
                    (m.key === 'GrossProfit' || m.key === 'OperatingIncome')
                  return (
                    <tr key={m.key}>
                      <td>{m.label}</td>
                      {m.values.map((v, i) => (
                        <td key={i}>
                          {naForFinancial
                            ? <span className="muted" style={{ fontSize: 11 }}>不適用</span>
                            : v === null ? '—' : v.toFixed(1) + '%'}
                        </td>
                      ))}
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
            </div>
          </details>
          </div>
        </details>
      )}
    </>
  )
}

function PeerArenaMiniPanel({ data }: { data: StockPeerArenaDetail }) {
  const r = data.row
  const m = data.medians
  const ranks = data.ranks
  const n = data.n_in_tag

  const fmt = (v: number | null, d = 2, suffix = '') =>
    v == null ? '—' : v.toFixed(d) + suffix
  const fmtSigned = (v: number | null, d = 1) =>
    v == null ? '—' : (v > 0 ? '+' : '') + v.toFixed(d)
  const fmtLots = (v: number | null) =>
    v == null ? '—' : ((v > 0 ? '+' : '') + (v / 1000).toFixed(0) + 'K')

  /** 根據排名計算 percentile color (1 最好 → 綠) */
  const rankColor = (rk: number | null): string => {
    if (rk == null) return 'var(--muted)'
    const pct = rk / n
    if (pct <= 0.17) return 'var(--good)'
    if (pct <= 0.50) return 'inherit'
    if (pct <= 0.75) return 'var(--muted)'
    return 'var(--bad)'
  }

  const rows: { label: string; value: string; median: string; rank: number | null }[] = [
    { label: 'PER',     value: fmt(r.per, 1),           median: fmt(m.per, 1),           rank: ranks.per },
    { label: 'PBR',     value: fmt(r.pbr, 2),           median: fmt(m.pbr, 2),           rank: ranks.pbr },
    { label: '殖利率',   value: fmt(r.dy, 2, '%'),       median: fmt(m.dy, 2, '%'),       rank: ranks.dy },
    { label: 'GM%',     value: fmt(r.gm_pct, 1),        median: fmt(m.gm_pct, 1),        rank: ranks.gm_pct },
    { label: 'ROE%',    value: fmt(r.roe_pct, 1),       median: fmt(m.roe_pct, 1),       rank: ranks.roe_pct },
    { label: '3M YoY',  value: fmtSigned(r.rev_yoy_3m) + '%', median: fmtSigned(m.rev_yoy_3m) + '%', rank: ranks.rev_yoy_3m },
    { label: '4w 動能', value: fmtSigned(r.momentum_4w_pct) + '%', median: fmtSigned(m.momentum_4w_pct) + '%', rank: ranks.momentum_4w_pct },
    { label: '外資 4w', value: fmtLots(r.foreign_4w),   median: fmtLots(m.foreign_4w),   rank: ranks.foreign_4w },
  ]

  return (
    <div className="panel">
      <h2>
        🏆 同業擂台
        <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
          <Link to={`/peer-arena?tag=${encodeURIComponent(data.tag)}`}>{data.tag}</Link>（{n} 檔），本檔各指標位階
        </span>
      </h2>
      <div className="table-scroll">
        <table style={{ fontSize: 12 }}>
          <thead>
            <tr>
              <th style={{ textAlign: 'left' }}>指標</th>
              <th>本檔</th>
              <th>族群中位</th>
              <th>排名</th>
              <th style={{ textAlign: 'left' }}></th>
            </tr>
          </thead>
          <tbody>
            {rows.map(rr => (
              <tr key={rr.label}>
                <td style={{ textAlign: 'left' }}>{rr.label}</td>
                <td style={{ color: rankColor(rr.rank), fontWeight: 600 }}>{rr.value}</td>
                <td className="muted">{rr.median}</td>
                <td style={{ color: rankColor(rr.rank) }}>
                  {rr.rank ? `${rr.rank} / ${n}` : '—'}
                </td>
                <td style={{ textAlign: 'left' }}>
                  {rr.rank && rr.rank <= Math.max(1, Math.round(n * 0.17)) && '🟢 族群前段'}
                  {rr.rank && rr.rank > n * 0.75 && '🔴 族群後段'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {r.bonus_flags.length > 0 && (
        <div style={{ marginTop: 10, fontSize: 12 }}>
          <strong>★ Bonus flags：</strong>{' '}
          {r.bonus_flags.map(f => (
            <span key={f} className="tag" style={{ marginLeft: 4, color: 'var(--good)' }}>{f}</span>
          ))}
        </div>
      )}
    </div>
  )
}
