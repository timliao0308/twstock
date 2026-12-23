import { Fragment, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, PortfolioGroup, PortfolioHolding, PortfolioResponse } from '../api'
import OcfBadge from '../components/OcfBadge'
import NonOpBadge from '../components/NonOpBadge'
import CyclicalBadge from '../components/CyclicalBadge'
import { useIsMobile } from '../hooks/useIsMobile'
import LookthroughPanel from '../components/LookthroughPanel'

import EtfHoldingsInline from '../components/EtfHoldingsInline'

const MODES: { key: keyof PortfolioHolding['modes']; label: string }[] = [
  { key: 'momentum', label: '波段' },
  { key: 'core_value', label: '價值' },
  { key: 'core_growth', label: '成長' },
  { key: 'breakout', label: '創高' },
  { key: 'emerging', label: '初升' },
]

const TAG_STYLE: Record<string, { bg: string; fg: string; label: string }> = {
  strong: { bg: '#16331f', fg: '#4ade80', label: 'S' },
  watch: { bg: '#33300f', fg: '#f0d35a', label: 'W' },
  ref: { bg: '#2a2f38', fg: '#8a93a4', label: 'r' },
}

function fmtNum(n: number | null | undefined, dp = 0): string {
  if (n == null) return '—'
  return n.toLocaleString('en-US', { minimumFractionDigits: dp, maximumFractionDigits: dp })
}

function pnlColor(n: number | null | undefined): string {
  if (n == null) return '#8a93a4'
  return n > 0 ? '#ff5c5c' : n < 0 ? '#4ade80' : '#c7ccd6' // 台股慣例：紅漲綠跌
}

function TagPill({ tag, inUniverse }: { tag: string | null; inUniverse: boolean | null }) {
  if (!tag) return <span style={{ color: '#555' }}>·</span>
  const s = TAG_STYLE[tag] ?? TAG_STYLE.ref
  return (
    <span
      title={`${tag}${inUniverse === false ? '（不在該模式 universe）' : ''}`}
      style={{
        display: 'inline-block',
        minWidth: 18,
        textAlign: 'center',
        padding: '1px 5px',
        borderRadius: 4,
        fontSize: 11,
        fontWeight: 700,
        background: s.bg,
        color: s.fg,
        opacity: inUniverse === false ? 0.45 : 1,
      }}
    >
      {s.label}
    </span>
  )
}

// 手機版：損益是這頁的重點，所以卡片第一行就把「報酬% + 損益金額」放大在右側，
// 股數/成本/現價/市值降級到 metrics grid。桌面表格維持原樣。
function HoldingsCards({ rows, showAnalysis }: { rows: PortfolioHolding[]; showAnalysis: boolean }) {
  return (
    <div className="mobile-cards">
      {rows.map((h) => (
        <div className="mcard" key={h.code}>
          <div className="mcard-head">
            <span className="mcard-code">
              <Link to={`/stock/${h.code}`}>{h.code}</Link>
            </span>
            <span className="mcard-name">{h.name}</span>
            <span className="mcard-price">
              <span className="val" style={{ color: pnlColor(h.pnl_pct) }}>
                {h.pnl_pct != null ? `${h.pnl_pct > 0 ? '+' : ''}${h.pnl_pct.toFixed(1)}%` : '—'}
              </span>
              <span className="chg" style={{ color: pnlColor(h.pnl) }}>
                {h.pnl != null ? `${h.pnl > 0 ? '+' : ''}${fmtNum(h.pnl)}` : ''}
              </span>
            </span>
          </div>

          <div className="mcard-metrics">
            <span className="mcard-metric"><span className="k">股數</span><span className="v">{fmtNum(h.shares)}</span></span>
            <span className="mcard-metric"><span className="k">成本</span><span className="v">{h.avg_cost != null ? fmtNum(h.avg_cost, 2) : '—'}</span></span>
            <span className="mcard-metric"><span className="k">現價</span><span className="v">{fmtNum(h.cur_price, 2)}</span></span>
            <span className="mcard-metric"><span className="k">市值</span><span className="v">{fmtNum(h.market_value)}</span></span>
          </div>

          {!showAnalysis && <EtfHoldingsInline code={h.code} />}

          {showAnalysis && (
            <div className="mcard-tags">
              {h.has_analysis ? (
                MODES.map((m) => (
                  <TagPill key={m.key} tag={h.modes[m.key]?.tag ?? null} inUniverse={h.modes[m.key]?.in_universe ?? null} />
                ))
              ) : (
                <span className="muted" style={{ fontSize: 11 }}>無基本面</span>
              )}
              <span style={{ display: 'inline-flex', gap: 4, alignItems: 'center', marginLeft: 'auto' }}>
                <OcfBadge ocf={h.ocf} />
                <NonOpBadge nonop={h.nonop} />
                <CyclicalBadge cyclical={h.cyclical} />
              </span>
            </div>
          )}
        </div>
      ))}
    </div>
  )
}

function HoldingsTable({ rows, showAnalysis }: { rows: PortfolioHolding[]; showAnalysis: boolean }) {
  const isMobile = useIsMobile()
  if (isMobile) return <HoldingsCards rows={rows} showAnalysis={showAnalysis} />
  return (
    <div style={{ overflowX: 'auto' }}>
      <table style={{ minWidth: showAnalysis ? 880 : 560 }}>
        <thead>
          <tr>
            <th style={{ textAlign: 'left' }}>標的</th>
            <th style={{ textAlign: 'right' }}>股數</th>
            <th style={{ textAlign: 'right' }}>成本均價</th>
            <th style={{ textAlign: 'right' }}>現價</th>
            <th style={{ textAlign: 'right' }}>市值</th>
            <th style={{ textAlign: 'right' }}>損益</th>
            <th style={{ textAlign: 'right' }}>報酬</th>
            {showAnalysis && (
              <>
                <th style={{ textAlign: 'center' }} title="波段 / 價值 / 成長 / 創高 / 初升（S=strong W=watch r=ref，淡=不在universe）">
                  五模式
                </th>
                <th style={{ textAlign: 'left' }}>風險提示</th>
              </>
            )}
          </tr>
        </thead>
        <tbody>
          {rows.map((h) => (
            <Fragment key={h.code}>
            <tr>
              <td style={{ textAlign: 'left' }}>
                <Link to={`/stock/${h.code}`} style={{ fontWeight: 600 }}>
                  {h.code}
                </Link>{' '}
                <span className="muted">{h.name}</span>
              </td>
              <td style={{ textAlign: 'right' }}>{fmtNum(h.shares)}</td>
              <td style={{ textAlign: 'right' }}>{h.avg_cost != null ? fmtNum(h.avg_cost, 2) : '—'}</td>
              <td style={{ textAlign: 'right' }}>{fmtNum(h.cur_price, 2)}</td>
              <td style={{ textAlign: 'right' }}>{fmtNum(h.market_value)}</td>
              <td style={{ textAlign: 'right', color: pnlColor(h.pnl), fontWeight: 600 }}>
                {h.pnl != null ? `${h.pnl > 0 ? '+' : ''}${fmtNum(h.pnl)}` : '—'}
              </td>
              <td style={{ textAlign: 'right', color: pnlColor(h.pnl_pct), fontWeight: 600 }}>
                {h.pnl_pct != null ? `${h.pnl_pct > 0 ? '+' : ''}${h.pnl_pct.toFixed(1)}%` : '—'}
              </td>
              {showAnalysis && (
                <>
                  <td style={{ textAlign: 'center', whiteSpace: 'nowrap' }}>
                    {h.has_analysis ? (
                      <span style={{ display: 'inline-flex', gap: 3 }}>
                        {MODES.map((m) => (
                          <TagPill key={m.key} tag={h.modes[m.key]?.tag ?? null} inUniverse={h.modes[m.key]?.in_universe ?? null} />
                        ))}
                      </span>
                    ) : (
                      <span className="muted" style={{ fontSize: 11 }}>無基本面</span>
                    )}
                  </td>
                  <td style={{ textAlign: 'left', whiteSpace: 'nowrap' }}>
                    <span style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
                      <OcfBadge ocf={h.ocf} />
                      <NonOpBadge nonop={h.nonop} />
                      <CyclicalBadge cyclical={h.cyclical} />
                    </span>
                  </td>
                </>
              )}
            </tr>
            {!showAnalysis && (
              <tr>
                {/* ETF 列下方展開成分。colSpan 用固定 7（ETF 表不顯示分析欄，見 header） */}
                <td colSpan={7} style={{ paddingTop: 0, paddingBottom: 8 }}>
                  <EtfHoldingsInline code={h.code} />
                </td>
              </tr>
            )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Stat({ label, value, sub, color }: { label: string; value: string; sub?: string; color?: string }) {
  return (
    <div>
      <div className="muted" style={{ fontSize: 12 }}>
        {label}
        {sub && <span style={{ fontSize: 10 }}> {sub}</span>}
      </div>
      <div style={{ fontSize: 20, fontWeight: 700, color: color ?? '#e8ebf0' }}>{value}</div>
    </div>
  )
}

function GroupSection({ group }: { group: PortfolioGroup }) {
  const t = group.totals
  return (
    <section style={{ marginBottom: 30 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>{group.label}</h2>
        <span className="muted" style={{ fontSize: 12 }}>
          快照 {group.as_of} · {t.count} 檔（個股 {group.stocks.length} / ETF {group.etfs.length}）
        </span>
      </div>

      <div
        style={{
          display: 'flex',
          gap: 24,
          flexWrap: 'wrap',
          margin: '12px 0 16px',
          padding: '12px 18px',
          background: '#161a22',
          border: '1px solid #232a36',
          borderRadius: 10,
        }}
      >
        <Stat label="總市值" value={`$${fmtNum(t.market_value)}`} />
        <Stat label="已知成本" value={`$${fmtNum(t.cost_known)}`} sub="（不含成本未知檔）" />
        <Stat
          label="總損益"
          value={`${t.pnl != null && t.pnl > 0 ? '+' : ''}$${fmtNum(t.pnl)}`}
          color={pnlColor(t.pnl)}
        />
        <Stat
          label="報酬率"
          value={t.pnl_pct != null ? `${t.pnl_pct > 0 ? '+' : ''}${t.pnl_pct.toFixed(2)}%` : '—'}
          color={pnlColor(t.pnl_pct)}
        />
      </div>

      {group.stocks.length > 0 && (
        <>
          <div className="muted" style={{ fontSize: 12, margin: '0 0 4px' }}>個股</div>
          <HoldingsTable rows={group.stocks} showAnalysis />
        </>
      )}

      {group.etfs.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <div className="muted" style={{ fontSize: 12, margin: '0 0 4px' }}>
            ETF / 被動部位（無個股基本面）
          </div>
          <HoldingsTable rows={group.etfs} showAnalysis={false} />
        </div>
      )}

      {/* 把 ETF 拆開看真實個股集中度。只在該持有人有 ETF 時才有意義 */}
      {group.etfs.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <LookthroughPanel owner={group.owner} label={group.label ?? group.owner} />
        </div>
      )}
    </section>
  )
}

export default function PortfolioPage() {
  const [data, setData] = useState<PortfolioResponse | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [activeOwner, setActiveOwner] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    setLoading(true)
    api
      .getPortfolio()
      .then((d) => {
        if (!alive) return
        setData(d)
        setActiveOwner((prev) => prev ?? d.groups[0]?.owner ?? null)
      })
      .catch((e) => alive && setErr(String(e?.message ?? e)))
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
  }, [])

  if (loading) return <div className="panel"><p className="muted">載入持股中…</p></div>
  if (err) return <div className="panel"><p style={{ color: '#ff5c5c' }}>讀取失敗：{err}</p></div>
  if (!data || !data.groups.length)
    return (
      <div className="panel">
        <h1>我的持股</h1>
        <p className="muted">
          尚無持股資料。請先跑 <code>python -m etl.sync_portfolio</code>（每日由 morning sync 自動同步）。
        </p>
      </div>
    )

  const active = data.groups.find((g) => g.owner === activeOwner) ?? data.groups[0]

  return (
    <div className="panel">
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, flexWrap: 'wrap', marginBottom: 14 }}>
        <h1 style={{ marginBottom: 0 }}>我的持股</h1>
        <span className="muted" style={{ fontSize: 12 }}>
          同步於 {data.synced_at?.replace('T', ' ')}
        </span>
      </div>

      {/* 持有人分頁切換（單人時不顯示） */}
      {data.groups.length > 1 && (
        <div style={{ display: 'flex', gap: 6, marginBottom: 18, borderBottom: '1px solid #232a36' }}>
          {data.groups.map((g) => {
            const on = g.owner === active.owner
            const pnl = g.totals.pnl
            return (
              <button
                key={g.owner}
                onClick={() => setActiveOwner(g.owner)}
                style={{
                  padding: '8px 18px',
                  fontSize: 14,
                  fontWeight: on ? 700 : 500,
                  background: 'transparent',
                  border: 'none',
                  borderBottom: on ? '2px solid #5aa9ff' : '2px solid transparent',
                  color: on ? '#e8ebf0' : '#8a93a4',
                  cursor: 'pointer',
                  marginBottom: -1,
                }}
              >
                {g.label}
                <span style={{ fontSize: 11, marginLeft: 6, color: pnlColor(pnl) }}>
                  {pnl != null ? `${pnl > 0 ? '+' : ''}${fmtNum(pnl)}` : ''}
                </span>
              </button>
            )
          })}
        </div>
      )}

      <GroupSection key={active.owner} group={active} />

      <p className="muted" style={{ fontSize: 11, marginTop: 4 }}>
        持股來自 ExpenseTracker 每日集保庫存快照（自動同步、依持有人分頁、ETF 置底）。
        損益按快照收盤價計、未計手續費/稅；台股慣例紅漲綠跌。五模式燈點進個股頁看完整評分與理由。
      </p>
    </div>
  )
}
