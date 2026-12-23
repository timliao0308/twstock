import { Fragment, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  api,
  InstitutionalSummary,
  MacroSnapshot,
  SignalsResponse,
  Thresholds,
  UniverseRow,
  WatchlistDashboardResponse,
  WatchlistRow,
} from '../api'
import { useWatchlistUndo, useThresholds } from '../state'
// import ConferencePanel from '../components/ConferencePanel'  // 2026-05-15: 暫時拿掉，使用者要重新思考設計
import MacroBand from '../components/MacroBand'
import ThresholdControls from '../components/ThresholdControls'
import UniverseSearch from '../components/UniverseSearch'
import MopsLink from '../components/MopsLink'
import { useIsMobile } from '../hooks/useIsMobile'

const SORT_KEY = 'watchlist.sort.v1'
const ADV_KEY = 'watchlist.advanced.v1'
const GROUP_KEY = 'watchlist.groupby.v1'
const COLLAPSE_KEY = 'watchlist.collapsed.v1'

type GroupBy = 'tag' | 'group' | 'status' | 'none'  // 子產業 / 大分類 / 持有狀態 / 平鋪

// 依當前排序模式取對應的薦股 tag（給群組「強勢數」統計）
function modeStrongTag(r: WatchlistRow, mode: SortMode): string | null {
  switch (mode) {
    case 'swing': return r.swing_tag
    case 'breakout': return r.breakout_tag
    case 'growth': case 'growth_asc': return r.core_growth_tag
    default: return r.core_tag  // core / core_asc / chg_20d / added
  }
}

// 群組標籤：primary 去掉 group_ 前綴（半導體_IC設計 → IC設計）
function tagLabel(primary: string | null | undefined, group: string | null | undefined): string {
  if (!primary) return '未分類'
  if (group && primary.startsWith(group + '_')) return primary.slice(group.length + 1)
  return primary
}

type SortMode =
  | 'swing'        // 波段回檔（高→低）
  | 'breakout'     // 強勢創高（高→低）
  | 'core'         // 核心價值（高→低）
  | 'core_asc'     // 核心價值（低→高）
  | 'growth'       // 核心成長（高→低）
  | 'growth_asc'   // 核心成長（低→高）
  | 'added'
  | 'chg_20d'

function fmtLots(n: number): string {
  const sign = n > 0 ? '+' : n < 0 ? '−' : ''
  const abs = Math.abs(n)
  if (abs >= 1000) return `${sign}${(abs / 1000).toFixed(1)}k`
  return `${sign}${abs}`
}

function instSign(n: number): '+' | '−' | '=' {
  if (n > 50) return '+'
  if (n < -50) return '−'
  return '='
}

// 台股慣例：+ 紅、- 綠（跟全站 .up/.down class 反過來，那是漲跌幅美股慣例
// 還沒翻過去）。此處用 inline color 只翻轉 watchlist 這頁的語意。
function twChangeColor(v: number, dead = 0): string {
  if (v > dead) return 'var(--bad)'   // 上漲 / 買超 → 紅
  if (v < -dead) return 'var(--good)' // 下跌 / 賣超 → 綠
  return '#8a93a4'                    // dead-zone → muted
}

// ROE：≥8% 算好（紅），<0 算差（綠）
function twRoeColor(v: number): string {
  if (v >= 8) return 'var(--bad)'   // 好 → 紅
  if (v < 0) return 'var(--good)'   // 差 → 綠
  return '#8a93a4'
}

function InstCell({ inst }: { inst: InstitutionalSummary | null }) {
  if (!inst || inst.days === 0) return <span className="flag-na">—</span>
  const hint = `近 ${inst.days} 日累計（張）：\n外資 ${fmtLots(inst.foreign_sum)}\n投信 ${fmtLots(inst.trust_sum)}\n自營 ${fmtLots(inst.dealer_sum)}\n合計 ${fmtLots(inst.total_sum)}`
  return (
    <span className="hint inst-cell" data-hint={hint}>
      <span style={{ color: twChangeColor(inst.foreign_sum, 50) }}>外{instSign(inst.foreign_sum)}</span>{' '}
      <span style={{ color: twChangeColor(inst.trust_sum, 50) }}>投{instSign(inst.trust_sum)}</span>{' '}
      <span style={{ color: twChangeColor(inst.dealer_sum, 50) }}>自{instSign(inst.dealer_sum)}</span>
    </span>
  )
}

function PctCell({ v, digits = 2 }: { v: number | null; digits?: number }) {
  if (v == null) return <span className="flag-na">—</span>
  return (
    <span style={{ color: twChangeColor(v, 0.05) }}>
      {v >= 0 ? '+' : ''}{v.toFixed(digits)}%
    </span>
  )
}

function ScoreTag({ score, tag }: { score: number | null; tag: string | null }) {
  if (score == null) return <span className="flag-na">—</span>
  const color = tag === 'strong' ? 'var(--good, #2ecc71)' : tag === 'watch' ? '#f0b429' : '#8a93a4'
  const label = tag === 'strong' ? '🟢' : tag === 'watch' ? '🟡' : '⚪️'
  return (
    <span style={{ whiteSpace: 'nowrap' }}>
      <span style={{ fontWeight: 700, marginRight: 4 }}>{score.toFixed(0)}</span>
      <span style={{ color, fontSize: 11 }}>{label}</span>
    </span>
  )
}

// 4 種薦股模式各一顆 pill（波/創/值/成）。tag 決定底色，null score → 虛框空 pill。
// in_universe=false 不額外淡化（評分還是有效，只是不在 picks listing 內），但 tooltip 註記。
function ModePill({
  label,
  longLabel,
  score,
  tag,
  tagBase,
  chipsBonus,
  peerBonus,
  inUniverse,
}: {
  label: string
  longLabel: string
  score: number | null
  tag: 'strong' | 'watch' | 'ref' | null
  /** Core-Growth 專屬：veto cap 前的原始 tag。tagBase != tag 時表示籌碼 veto 觸發。 */
  tagBase?: 'strong' | 'watch' | 'ref' | null
  /** Core-Value 專屬：ETF 護體 bonus（+20）；不算進 tag 判定 */
  chipsBonus?: number | null
  /** Core-Value / Core-Growth：同 tag 同儕 bonus（+5~+20）；不算進 tag 判定 */
  peerBonus?: number | null
  inUniverse: boolean | null  // null = 沒這個概念（核心系列用自身過濾）
}) {
  let bg = 'transparent'
  let fg = '#5a5e68'
  let border = '1px dashed #3a3f4a'
  let hint: string
  const vetoTriggered = tagBase != null && tag != null && tagBase !== tag
  const totalBonus = (chipsBonus ?? 0) + (peerBonus ?? 0)
  const hasBonus = totalBonus > 0

  if (score == null || tag == null) {
    hint = `${longLabel}：無分數`
  } else {
    const scoreStr = score.toFixed(0)
    const uniNote = inUniverse === false ? '（不在 picks universe，分數僅供參考）' : ''
    const vetoNote = vetoTriggered
      ? ` ⚠️ 籌碼 veto：原本 ${tagBase}，因外資連 5 日賣 + 4 週淨賣超 < -0.5% 流通量被降為 ${tag}`
      : ''
    // bonus 不算進 tag 判定（設計上的安全機制：避免估值不及格但靠 ETF/同儕 bonus
    // 拉到 100 的票被誤推 strong）。如果同時 hasBonus 且 tag != strong，特別提醒。
    const bonusParts: string[] = []
    if (chipsBonus) bonusParts.push(`🛡️ ETF +${chipsBonus}`)
    if (peerBonus) bonusParts.push(`🏅 同儕 +${peerBonus}`)
    const bonusNote = hasBonus
      ? ` · 含 ${bonusParts.join(' / ')}（不入 tag 判定）`
      : ''
    if (tag === 'strong') {
      bg = 'var(--good, #2ecc71)'
      fg = '#0a0d12'
      border = '1px solid var(--good, #2ecc71)'
      hint = `${longLabel} ${scoreStr} 分 · strong 🟢${bonusNote}${uniNote}${vetoNote}`
    } else if (tag === 'watch') {
      bg = '#f0b429'
      fg = '#0a0d12'
      border = '1px solid #f0b429'
      hint = `${longLabel} ${scoreStr} 分 · watch 🟡${bonusNote}${uniNote}${vetoNote}`
    } else {
      bg = 'transparent'
      fg = '#8a93a4'
      border = '1px solid #3a3f4a'
      hint = `${longLabel} ${scoreStr} 分 · ref ⚪️${bonusNote}${uniNote}${vetoNote}`
    }
  }

  return (
    <span
      className="hint"
      data-hint={hint}
      style={{
        position: 'relative',
        display: 'inline-block',
        minWidth: 22,
        padding: '0 4px',
        height: 18,
        lineHeight: '17px',
        textAlign: 'center',
        fontSize: 11,
        fontWeight: 700,
        background: bg,
        color: fg,
        border,
        borderRadius: 3,
      }}
    >
      {label}
      {vetoTriggered && (
        <span
          style={{
            position: 'absolute',
            top: -3,
            right: -3,
            width: 7,
            height: 7,
            borderRadius: '50%',
            background: 'var(--bad, #ff5c5c)',
            border: '1px solid var(--bg, #0f1115)',
            pointerEvents: 'none',
          }}
        />
      )}
    </span>
  )
}

function PicksStrip({ r }: { r: WatchlistRow }) {
  return (
    <span style={{ display: 'inline-flex', gap: 3 }}>
      <ModePill label="波" longLabel="波段回檔" score={r.swing_score} tag={r.swing_tag} inUniverse={r.swing_in_universe} />
      <ModePill label="創" longLabel="強勢創高" score={r.breakout_score} tag={r.breakout_tag} inUniverse={r.breakout_in_universe} />
      <ModePill label="值" longLabel="核心價值" score={r.core_score} tag={r.core_tag} chipsBonus={r.core_chips_bonus} peerBonus={r.core_peer_bonus} inUniverse={null} />
      <ModePill label="成" longLabel="核心成長" score={r.core_growth_score} tag={r.core_growth_tag} tagBase={r.core_growth_tag_base} peerBonus={r.core_growth_peer_bonus} inUniverse={null} />
    </span>
  )
}

function PerCell({ per, peerRank }: { per: number | null; peerRank: number | null }) {
  if (per == null || per <= 0) return <span className="flag-na">—</span>
  const subtitle = peerRank == null
    ? null
    : peerRank > 0.75
      ? <span className="down" style={{ fontSize: 10 }}>同業前 {Math.round(peerRank * 100)}%</span>
      : peerRank < 0.25
        ? <span className="up" style={{ fontSize: 10 }}>同業底 {Math.round(peerRank * 100)}%</span>
        : <span className="muted" style={{ fontSize: 10 }}>同業 {Math.round(peerRank * 100)}%</span>
  return (
    <div style={{ lineHeight: 1.1 }}>
      <div>{per.toFixed(1)}</div>
      {subtitle && <div>{subtitle}</div>}
    </div>
  )
}

function YieldCell({ dy, peerRank }: { dy: number | null; peerRank: number | null }) {
  if (dy == null) return <span className="flag-na">—</span>
  const subtitle = peerRank == null
    ? null
    : peerRank > 0.75
      ? <span className="up" style={{ fontSize: 10 }}>同業前 {Math.round(peerRank * 100)}%</span>
      : peerRank < 0.25
        ? <span className="down" style={{ fontSize: 10 }}>同業底 {Math.round(peerRank * 100)}%</span>
        : <span className="muted" style={{ fontSize: 10 }}>同業 {Math.round(peerRank * 100)}%</span>
  return (
    <div style={{ lineHeight: 1.1 }}>
      <div>{dy.toFixed(2)}%</div>
      {subtitle && <div>{subtitle}</div>}
    </div>
  )
}

function DashboardRow({ r, newsDate, watched, onRemove, onAdd, held, note }: {
  r: WatchlistRow
  newsDate: string | null
  watched: boolean
  onRemove: (code: string, name?: string | null) => void
  onAdd: (code: string) => void
  held: boolean
  note: string | null
}) {
  return (
    <tr
      className={r.news_today > 0 ? 'has-news' : ''}
      onClick={() => (window.location.href = `/stock/${r.code}`)}
      style={{ cursor: 'pointer' }}
    >
      <td>
        <Link to={`/stock/${r.code}`} onClick={(e) => e.stopPropagation()}>{r.code}</Link>
      </td>
      <td style={{ textAlign: 'left' }}>
        {r.name ?? '—'}
        {held && (
          note
            ? <span className="hint wl-held-badge" data-hint={`💼 持有備註：${note}`}>💼</span>
            : <span className="wl-held-badge" title="持有中">💼</span>
        )}
      </td>
      <td style={{ textAlign: 'left' }}>
        {r.industry ? <span className="tag" style={{ fontSize: 11 }}>{r.industry}</span> : <span className="flag-na">—</span>}
      </td>
      <td>{r.last_close.toFixed(2)}</td>
      <td><PctCell v={r.chg_1d_pct} /></td>
      <td><PctCell v={r.chg_5d_pct} /></td>
      <td><PctCell v={r.chg_20d_pct} /></td>
      <td className="muted" style={{ fontSize: 11 }}>
        低 +{r.from_low_6m_pct?.toFixed(0) ?? '—'}%<br />
        高 {r.from_high_12m_pct == null ? '—' : (r.from_high_12m_pct >= 0 ? '+' : '') + r.from_high_12m_pct.toFixed(0) + '%'}
      </td>
      <td><PicksStrip r={r} /></td>
      <td><PerCell per={r.per} peerRank={r.peer_per_rank} /></td>
      <td><YieldCell dy={r.dividend_yield} peerRank={r.peer_dy_rank} /></td>
      <td>{r.roe == null ? <span className="flag-na">—</span> : (
        <span style={{ color: twRoeColor(r.roe) }}>{r.roe.toFixed(1)}%</span>
      )}</td>
      <td><InstCell inst={r.institutional} /></td>
      <td>
        {r.news_today > 0 && r.latest_serial != null && newsDate ? (
          (() => {
            const hint = r.latest_news_subject
              ? `${r.latest_news_time ?? ''}  ${r.latest_news_subject}${r.news_today > 1 ? `（共 ${r.news_today} 則，點圖示打開最新一篇）` : '（點圖示打開該篇 MOPS）'}`
              : `${newsDate} 共 ${r.news_today} 則重大訊息（點此打開最新一篇）`
            return (
              <span className="hint" data-hint={hint}>
                <MopsLink
                  code={r.code}
                  date={newsDate}
                  serial={r.latest_serial}
                  cachedUrl={r.latest_mops_url}
                  className="tag news-tag"
                >
                  📢 {r.news_today}
                </MopsLink>
              </span>
            )
          })()
        ) : (
          <span className="muted">—</span>
        )}
      </td>
      <td style={{ whiteSpace: 'nowrap' }}>
        {watched ? (
          <button
            className="wl-star"
            onClick={(e) => { e.stopPropagation(); onRemove(r.code, r.name) }}
            title={`從關注清單移除 ${r.name ?? r.code}`}
            style={{ fontSize: 16 }}
          >
            ★
          </button>
        ) : (
          <button
            className="wl-star"
            onClick={(e) => { e.stopPropagation(); onAdd(r.code) }}
            title={`目前因持有而顯示；點此加入關注清單 ${r.name ?? r.code}`}
            style={{ fontSize: 16, opacity: 0.45 }}
          >
            ☆
          </button>
        )}
      </td>
    </tr>
  )
}

// 手機版卡片：跟 DashboardRow 同一份 props / 同一批 cell helper，只是換排版。
// 桌面 15 欄在 393px 螢幕上要橫滑 2.7 個畫面；這裡挑手機上真的會看的欄位放在
// 第一屏（代號名稱 / 收盤 / 1D / 薦股位階），其餘擠進 metrics grid。
function DashboardCard({ r, newsDate, watched, onRemove, onAdd, held, note }: {
  r: WatchlistRow
  newsDate: string | null
  watched: boolean
  onRemove: (code: string, name?: string | null) => void
  onAdd: (code: string) => void
  held: boolean
  note: string | null
}) {
  const nav = (e: React.MouseEvent) => {
    // 卡片內的連結/按鈕自己 stopPropagation，這裡只處理空白區點擊
    if ((e.target as HTMLElement).closest('a,button')) return
    window.location.href = `/stock/${r.code}`
  }
  return (
    <div className={`mcard${r.news_today > 0 ? ' is-signal' : ''}`} onClick={nav} style={{ cursor: 'pointer' }}>
      <div className="mcard-head">
        <span className="mcard-code">
          <Link to={`/stock/${r.code}`} onClick={(e) => e.stopPropagation()}>{r.code}</Link>
        </span>
        <span className="mcard-name">
          {r.name ?? '—'}
          {held && (note
            ? <span className="wl-held-badge" title={`💼 持有備註：${note}`}>💼</span>
            : <span className="wl-held-badge" title="持有中">💼</span>)}
        </span>
        <span className="mcard-price">
          <span className="val">{r.last_close.toFixed(2)}</span>
          <span className="chg"><PctCell v={r.chg_1d_pct} /></span>
        </span>
      </div>

      <div className="mcard-tags">
        <PicksStrip r={r} />
        {r.industry && <span className="tag" style={{ fontSize: 10 }}>{r.industry}</span>}
        {r.news_today > 0 && r.latest_serial != null && newsDate && (
          <MopsLink
            code={r.code}
            date={newsDate}
            serial={r.latest_serial}
            cachedUrl={r.latest_mops_url}
            className="tag news-tag"
          >
            📢 {r.news_today}
          </MopsLink>
        )}
        <span style={{ marginLeft: 'auto' }}>
          {watched ? (
            <button
              className="wl-star"
              onClick={(e) => { e.stopPropagation(); onRemove(r.code, r.name) }}
              title={`從關注清單移除 ${r.name ?? r.code}`}
              style={{ fontSize: 16 }}
            >★</button>
          ) : (
            <button
              className="wl-star off"
              onClick={(e) => { e.stopPropagation(); onAdd(r.code) }}
              title="加入關注清單"
              style={{ fontSize: 16 }}
            >☆</button>
          )}
        </span>
      </div>

      <div className="mcard-metrics">
        <span className="mcard-metric"><span className="k">5D</span><span className="v"><PctCell v={r.chg_5d_pct} /></span></span>
        <span className="mcard-metric"><span className="k">20D</span><span className="v"><PctCell v={r.chg_20d_pct} /></span></span>
        <span className="mcard-metric">
          <span className="k">距高</span>
          <span className="v">{r.from_high_12m_pct == null ? '—' : (r.from_high_12m_pct >= 0 ? '+' : '') + r.from_high_12m_pct.toFixed(0) + '%'}</span>
        </span>
        <span className="mcard-metric"><span className="k">PER</span><span className="v"><PerCell per={r.per} peerRank={r.peer_per_rank} /></span></span>
        <span className="mcard-metric"><span className="k">殖利率</span><span className="v"><YieldCell dy={r.dividend_yield} peerRank={r.peer_dy_rank} /></span></span>
        <span className="mcard-metric">
          <span className="k">ROE</span>
          <span className="v">{r.roe == null ? <span className="flag-na">—</span> : <span style={{ color: twRoeColor(r.roe) }}>{r.roe.toFixed(1)}%</span>}</span>
        </span>
        <span className="mcard-metric"><span className="k">法人5d</span><span className="v"><InstCell inst={r.institutional} /></span></span>
      </div>
    </div>
  )
}

function AdvancedSignalsPanel({
  thresholds,
  setThresholds,
  data,
  loading,
  open,
  onToggle,
}: {
  thresholds: Thresholds
  setThresholds: (t: Thresholds) => void
  data: SignalsResponse | null
  loading: boolean
  open: boolean
  onToggle: (open: boolean) => void
}) {
  return (
    <div className="panel">
      <details open={open} onToggle={(e) => onToggle((e.target as HTMLDetailsElement).open)}>
        <summary style={{ cursor: 'pointer', fontSize: 14, fontWeight: 600 }}>
          進階訊號條件（near support / bouncing / 量增）
          <span className="muted" style={{ fontSize: 11, marginLeft: 8, fontWeight: 400 }}>
            支撐+反彈+基本面的傳統訊號規則（這頁原本是這樣判斷的，現收進進階）
            {data && data.hits > 0 && <strong style={{ color: 'var(--good, #2ecc71)', marginLeft: 8 }}>· {data.hits} 檔命中</strong>}
          </span>
        </summary>
        <div style={{ marginTop: 12 }}>
          <ThresholdControls value={thresholds} onChange={setThresholds} />
          {loading && <div className="muted" style={{ marginTop: 8 }}>計算中…</div>}
          {data && data.rows.length > 0 && (
            <div className="table-scroll">
              <table style={{ marginTop: 12 }}>
                <thead>
                  <tr>
                    <th>代號</th>
                    <th style={{ textAlign: 'left' }}>名稱</th>
                    <th>支撐</th>
                    <th>距離</th>
                    <th>近 N 月 YoY</th>
                    <th>近支撐</th>
                    <th>反彈</th>
                    <th>基本面</th>
                    <th>訊號</th>
                    <th>量增</th>
                  </tr>
                </thead>
                <tbody>
                  {data.rows.map((r) => (
                    <tr key={r.code} className={r.signal ? 'signal-row' : ''}>
                      <td><Link to={`/stock/${r.code}`}>{r.code}</Link></td>
                      <td style={{ textAlign: 'left' }}>{r.name ?? '—'}</td>
                      <td>{r.support.toFixed(2)}</td>
                      <td>{r.distance_pct.toFixed(2)}%</td>
                      <td>{r.rev_yoy == null ? '—' : r.rev_yoy.toFixed(1) + '%'}</td>
                      <td>{r.near_support ? 'Y' : 'N'}</td>
                      <td>{r.bouncing ? 'Y' : 'N'}</td>
                      <td>{r.fundamentals_ok ? 'Y' : 'N'}</td>
                      <td>{r.signal ? <span className="tag signal-tag">⚠️ 訊號</span> : ''}</td>
                      <td>{r.volume_confirms == null ? '—' : (r.volume_confirms ? 'Y' : 'N')}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </details>
    </div>
  )
}

export default function SignalsPage() {
  const isMobile = useIsMobile()
  const { thresholds, setThresholds } = useThresholds()
  const watchlist = useWatchlistUndo()
  const [data, setData] = useState<WatchlistDashboardResponse | null>(null)
  const [legacyData, setLegacyData] = useState<SignalsResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [legacyLoading, setLegacyLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [universe, setUniverse] = useState<UniverseRow[]>([])
  const [macro, setMacro] = useState<MacroSnapshot | null>(null)
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(() => {
    try { return localStorage.getItem(ADV_KEY) === '1' } catch { return false }
  })
  const [sortMode, setSortMode] = useState<SortMode>(() => {
    try { return (localStorage.getItem(SORT_KEY) as SortMode) || 'core' } catch { return 'core' }
  })
  const [groupBy, setGroupBy] = useState<GroupBy>(() => {
    try { return (localStorage.getItem(GROUP_KEY) as GroupBy) || 'tag' } catch { return 'tag' }
  })
  const [collapsed, setCollapsed] = useState<Set<string>>(() => {
    try { return new Set(JSON.parse(localStorage.getItem(COLLAPSE_KEY) || '[]')) } catch { return new Set() }
  })
  const persistCollapsed = (next: Set<string>) => {
    try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify([...next])) } catch { /* ignore */ }
    return next
  }
  const toggleGroup = (key: string) => setCollapsed((prev) => {
    const next = new Set(prev)
    next.has(key) ? next.delete(key) : next.add(key)
    return persistCollapsed(next)
  })

  useEffect(() => {
    try { localStorage.setItem(SORT_KEY, sortMode) } catch { /* ignore */ }
  }, [sortMode])
  useEffect(() => {
    try { localStorage.setItem(GROUP_KEY, groupBy) } catch { /* ignore */ }
  }, [groupBy])
  useEffect(() => {
    try { localStorage.setItem(ADV_KEY, advancedOpen ? '1' : '0') } catch { /* ignore */ }
  }, [advancedOpen])

  useEffect(() => {
    api.getUniverse().then((d) => setUniverse(d.rows)).catch(() => {})
    api.getMacroSnapshot().then(setMacro).catch(() => {})
  }, [])

  // 排除已顯示的（關注 ∪ 持股），避免把已在清單上的股票再列為可新增
  const watchlistCodeSet = useMemo(() => new Set(watchlist.displayCodes), [watchlist.displayCodes])

  // Dashboard load — 取「關注 ∪ 實際持股」的聯集，持股即使沒手動關注也會顯示
  useEffect(() => {
    if (watchlist.displayCodes.length === 0) {
      setData(null)
      return
    }
    setLoading(true)
    setError(null)
    api
      .getWatchlistDashboard(watchlist.displayCodes)
      .then(setData)
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }, [watchlist.displayCodes])

  // Legacy signals — only load when advanced is open (lazy)
  useEffect(() => {
    if (!advancedOpen || watchlist.displayCodes.length === 0) return
    setLegacyLoading(true)
    api
      .getSignals(watchlist.displayCodes, thresholds)
      .then(setLegacyData)
      .catch(() => { /* swallow; legacy panel is optional */ })
      .finally(() => setLegacyLoading(false))
  }, [advancedOpen, watchlist.displayCodes, thresholds])

  const sortedRows = useMemo(() => {
    if (!data) return []
    const rows = [...data.rows]
    const orderIdx = new Map(watchlist.displayCodes.map((c, i) => [c, i]))
    rows.sort((a, b) => {
      switch (sortMode) {
        case 'swing':
          return (b.swing_score ?? -1) - (a.swing_score ?? -1)
        case 'breakout':
          return (b.breakout_score ?? -1) - (a.breakout_score ?? -1)
        case 'core':
          return (b.core_score ?? -1) - (a.core_score ?? -1)
        case 'core_asc':
          return (a.core_score ?? 999) - (b.core_score ?? 999)
        case 'growth':
          return (b.core_growth_score ?? -1) - (a.core_growth_score ?? -1)
        case 'growth_asc':
          return (a.core_growth_score ?? 999) - (b.core_growth_score ?? 999)
        case 'chg_20d':
          return (b.chg_20d_pct ?? -999) - (a.chg_20d_pct ?? -999)
        case 'added':
          return (orderIdx.get(a.code) ?? 0) - (orderIdx.get(b.code) ?? 0)
      }
    })
    return rows
  }, [data, sortMode, watchlist.displayCodes])

  // 依 tag / 持有狀態 分組（保留 sortedRows 的順序 → 群組依「組內最佳」自然排序，未分類墊底）
  const groups = useMemo(() => {
    if (groupBy === 'none') return null
    if (groupBy === 'status') {
      // 持有狀態分組：💼 持有置頂、⭐ 關注在下（key 用 __ 前綴避免跟 tag 名撞 collapse key）
      const held = sortedRows.filter((r) => watchlist.meta[r.code]?.held)
      const watch = sortedRows.filter((r) => !watchlist.meta[r.code]?.held)
      const out: { key: string; label: string; rows: WatchlistRow[] }[] = []
      if (held.length) out.push({ key: '__held__', label: '💼 持有', rows: held })
      if (watch.length) out.push({ key: '__watch__', label: '⭐ 關注', rows: watch })
      return out
    }
    const map = new Map<string, { key: string; label: string; rows: WatchlistRow[] }>()
    for (const r of sortedRows) {
      // ETF 本來就不打產業 tag，獨立一組；「未分類」只留給還沒標到的個股，
      // 那才是真的該去 /tag-review 處理的東西。
      if (r.is_etf) {
        if (!map.has('__etf__')) map.set('__etf__', { key: '__etf__', label: '📦 ETF', rows: [] })
        map.get('__etf__')!.rows.push(r)
        continue
      }
      const primary = r.tags?.primary ?? null
      const grp = r.tags?.primary_group ?? null
      const key = groupBy === 'group' ? (grp ?? '__none__') : (primary ?? '__none__')
      const label = key === '__none__' ? '未分類' : (groupBy === 'group' ? key : tagLabel(primary, grp))
      if (!map.has(key)) map.set(key, { key, label, rows: [] })
      map.get(key)!.rows.push(r)
    }
    // 墊底順序：ETF → 未分類（個股分組在前）
    const arr = [...map.values()]
    const tail = ['__etf__', '__none__']
    return [
      ...arr.filter((g) => !tail.includes(g.key)),
      ...tail.flatMap((k) => arr.filter((g) => g.key === k)),
    ]
  }, [sortedRows, groupBy, watchlist.meta])

  return (
    <>
      {macro && <MacroBand macro={macro} />}
      <div className="panel" style={{ padding: '10px 14px' }}>
        <UniverseSearch
          universe={universe}
          onSelect={(r) => watchlist.add(r.stock_id)}
          placeholder={
            watchlist.displayCodes.length === 0
              ? `🔍 在這裡輸入代號或名稱新增第一檔（${universe.length || '…'} 檔可查）`
              : `🔍 加入觀察清單（顯示 ${watchlist.displayCodes.length} 檔；${universe.length || '…'} 檔可查）`
          }
          excludedCodes={watchlistCodeSet}
        />
      </div>

      {error && <div className="banner-warn">錯誤：{error}</div>}

      {/* 2026-05-15: 法說會 panel 暫時拿掉，使用者要重新思考設計
          <ConferencePanel codes={watchlist.codes} /> */}

      {watchlist.displayCodes.length > 0 && (
        <div className="panel">
          <h2 style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            觀察清單儀表板
            <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
              {data?.as_of && `as of ${data.as_of}`}
              {loading && <span style={{ marginLeft: 8 }}>載入中…</span>}
            </span>
            <span style={{ marginLeft: 'auto', fontSize: 12, fontWeight: 400 }}>
              <span className="filter-group" style={{ marginRight: 12 }}>
                <span className="muted">分組：</span>
                <select
                  className="select"
                  value={groupBy}
                  onChange={(e) => setGroupBy(e.target.value as GroupBy)}
                >
                  <option value="tag">子產業</option>
                  <option value="group">大分類</option>
                  <option value="status">持有狀態</option>
                  <option value="none">平鋪</option>
                </select>
              </span>
              {groups && groups.length > 0 && (() => {
                const allCollapsed = groups.every((g) => collapsed.has(g.key))
                return (
                  <button
                    className="ghost"
                    style={{ padding: '2px 10px', fontSize: 12, marginRight: 12 }}
                    onClick={() => setCollapsed(persistCollapsed(
                      allCollapsed ? new Set() : new Set(groups.map((g) => g.key))
                    ))}
                  >
                    {allCollapsed ? '全部展開' : '全部收合'}
                  </button>
                )
              })()}
              <span className="filter-group">
              <span className="muted">排序：</span>
              <select
                className="select"
                value={sortMode}
                onChange={(e) => setSortMode(e.target.value as SortMode)}
              >
                <option value="swing">波段回檔（高→低）</option>
                <option value="breakout">強勢創高（高→低）</option>
                <option value="core">核心價值（高→低）</option>
                <option value="core_asc">核心價值（低→高）</option>
                <option value="growth">核心成長（高→低）</option>
                <option value="growth_asc">核心成長（低→高）</option>
                <option value="chg_20d">20D 漲幅</option>
                <option value="added">加入順序</option>
              </select>
              </span>
            </span>
          </h2>
          {data && data.rows.length > 0 && isMobile && (
            <div className="mobile-cards">
              {groups === null
                ? sortedRows.map((r) => (
                    <DashboardCard key={r.code} r={r} newsDate={data?.news_date ?? null} watched={watchlist.has(r.code)} onRemove={watchlist.removeWithUndo} onAdd={watchlist.add} held={!!watchlist.meta[r.code]?.held} note={watchlist.meta[r.code]?.note ?? null} />
                  ))
                : groups.map((g) => {
                    const isCollapsed = collapsed.has(g.key)
                    const strongN = g.rows.filter((r) => modeStrongTag(r, sortMode) === 'strong').length
                    return (
                      <Fragment key={g.key}>
                        <div
                          className="wl-group-header"
                          onClick={() => toggleGroup(g.key)}
                          style={{ cursor: 'pointer', background: '#161a22', border: '1px solid #2a2e38', borderRadius: 6, padding: '7px 10px', fontWeight: 600, fontSize: 13 }}
                        >
                          <span style={{ color: '#7a8290', marginRight: 6 }}>{isCollapsed ? '▸' : '▼'}</span>
                          {g.label}
                          <span className="muted" style={{ fontWeight: 400, marginLeft: 8 }}>{g.rows.length} 檔</span>
                          {strongN > 0 && <span style={{ color: '#4ade80', fontWeight: 400, marginLeft: 8 }}>強 {strongN}</span>}
                        </div>
                        {!isCollapsed && g.rows.map((r) => (
                          <DashboardCard key={r.code} r={r} newsDate={data?.news_date ?? null} watched={watchlist.has(r.code)} onRemove={watchlist.removeWithUndo} onAdd={watchlist.add} held={!!watchlist.meta[r.code]?.held} note={watchlist.meta[r.code]?.note ?? null} />
                        ))}
                      </Fragment>
                    )
                  })}
            </div>
          )}
          {data && data.rows.length > 0 && !isMobile && (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>代號</th>
                    <th style={{ textAlign: 'left' }}>名稱</th>
                    <th style={{ textAlign: 'left' }}>產業</th>
                    <th>收盤</th>
                    <th>1D</th>
                    <th>5D</th>
                    <th>20D</th>
                    <th>位階</th>
                    <th>
                      <span
                        className="hint"
                        data-hint="四種薦股模式即時位階：波=波段回檔、創=強勢創高、值=核心價值、成=核心成長。綠=strong / 黃=watch / 灰=ref / 虛框=無分。hover 看分數。"
                      >薦股</span>
                    </th>
                    <th>PER</th>
                    <th>殖利率</th>
                    <th>ROE</th>
                    <th>
                      <span className="hint" data-hint="近 5 日累計三大法人淨買超（張）">法人 5d</span>
                    </th>
                    <th>
                      <span
                        className="hint"
                        data-hint={`最新公告日的重大訊息（${data?.news_date ?? '—'}）。點圖示打開 MOPS。`}
                      >📢 {data?.news_date ? data.news_date.slice(5) : ''}</span>
                    </th>
                    <th title="從關注清單移除"></th>
                  </tr>
                </thead>
                <tbody>
                  {groups === null
                    ? sortedRows.map((r) => <DashboardRow key={r.code} r={r} newsDate={data?.news_date ?? null} watched={watchlist.has(r.code)} onRemove={watchlist.removeWithUndo} onAdd={watchlist.add} held={!!watchlist.meta[r.code]?.held} note={watchlist.meta[r.code]?.note ?? null} />)
                    : groups.map((g) => {
                        const isCollapsed = collapsed.has(g.key)
                        const strongN = g.rows.filter((r) => modeStrongTag(r, sortMode) === 'strong').length
                        const chgs = g.rows.map((r) => r.chg_20d_pct).filter((v): v is number => v != null)
                        const avg20 = chgs.length ? chgs.reduce((a, b) => a + b, 0) / chgs.length : null
                        return (
                          <Fragment key={g.key}>
                            <tr className="wl-group-header" onClick={() => toggleGroup(g.key)} style={{ cursor: 'pointer' }}>
                              <td colSpan={15} style={{ background: '#161a22', borderTop: '2px solid #2a2e38', padding: '6px 10px', fontWeight: 600 }}>
                                <span style={{ color: '#7a8290', marginRight: 6 }}>{isCollapsed ? '▸' : '▼'}</span>
                                {g.label}
                                <span className="muted" style={{ fontWeight: 400, marginLeft: 8 }}>{g.rows.length} 檔</span>
                                {strongN > 0 && <span style={{ color: '#4ade80', fontWeight: 400, marginLeft: 8 }}>強 {strongN}</span>}
                                {avg20 != null && (
                                  <span style={{ color: avg20 >= 0 ? '#ff6b6b' : '#4caf50', fontWeight: 400, marginLeft: 8 }}>
                                    均20D {avg20 >= 0 ? '+' : ''}{avg20.toFixed(1)}%
                                  </span>
                                )}
                              </td>
                            </tr>
                            {!isCollapsed && g.rows.map((r) => (
                              <DashboardRow key={r.code} r={r} newsDate={data?.news_date ?? null} watched={watchlist.has(r.code)} onRemove={watchlist.removeWithUndo} onAdd={watchlist.add} held={!!watchlist.meta[r.code]?.held} note={watchlist.meta[r.code]?.note ?? null} />
                            ))}
                          </Fragment>
                        )
                      })}
                </tbody>
              </table>
            </div>
          )}
          {data && data.skipped.length > 0 && (
            <div className="muted" style={{ marginTop: 10, fontSize: 12 }}>
              跳過 {data.skipped.length} 檔：{data.skipped.map((s) => `${s.code}(${s.reason})`).join('、')}
            </div>
          )}
          <div className="muted" style={{ fontSize: 11, marginTop: 12, lineHeight: 1.7 }}>
            <strong>位階</strong>：「低 +X%」= 距 6M 低點漲幅；「高 X%」= 距 12M 高點。
            <strong style={{ marginLeft: 12 }}>核心</strong>：核心評分（基本面 + 估值 + 技術，0-100），同薦股清單核心模式。
            <strong style={{ marginLeft: 12 }}>PER / 殖利率</strong>：括號內為同產業排位（PER 低位 = 便宜；殖利率高位 = 配息好）。
          </div>
        </div>
      )}

      {watchlist.displayCodes.length > 0 && (
        <AdvancedSignalsPanel
          thresholds={thresholds}
          setThresholds={setThresholds}
          data={legacyData}
          loading={legacyLoading}
          open={advancedOpen}
          onToggle={setAdvancedOpen}
        />
      )}
    </>
  )
}
