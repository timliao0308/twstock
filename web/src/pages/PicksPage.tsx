import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  api,
  BreakoutPicksResponse,
  CorePickRow,
  CorePicksResponse,
  EmergingPicksResponse,
  GrowthPicksResponse,
  PickRow,
  PicksResponse,
  StockScoreResponse,
  TagVocabularyItem,
  UniverseRow,
} from '../api'
import UniverseSearch from '../components/UniverseSearch'
import CyclicalBadge from '../components/CyclicalBadge'
import NonOpBadge from '../components/NonOpBadge'
import OcfBadge from '../components/OcfBadge'
import { useIsMobile } from '../hooks/useIsMobile'

const PICKS_TAG_GROUP_KEY = 'picks.tagGroup.v1'
const PICKS_TAG_L3_KEY = 'picks.tagL3.v1'
const PICKS_MODE_KEY = 'picks.mode.v1'
const VALID_MODES: Mode[] = ['momentum', 'core', 'growth', 'breakout', 'emerging']

type Mode = 'momentum' | 'core' | 'growth' | 'breakout' | 'emerging'

const TAG_INFO: Record<PickRow['tag'], { label: string; color: string }> = {
  strong: { label: '🟢 強推', color: '#4ade80' },
  watch:  { label: '🟡 觀察', color: '#f0b429' },
  ref:    { label: '⚪️ 參考', color: '#8a93a4' },
}

/** 分類顯示：優先顯示 stock_tags primary（細到「ABF載板」「散熱」）+
 *  同 tag 排名（例：#1/22），fallback 到 FinMind 粗 industry。🔥 標熱類別。 */
function IndustryCell({
  row,
  isHot,
}: {
  row: {
    industry: string | null
    tags?: { primary: string | null; low_conf?: boolean }
    peer_rank_in_tag?: { rank: number; total: number; peer_tag: string | null }
  }
  isHot?: boolean
}) {
  const tag = row.tags?.primary
  const rank = row.peer_rank_in_tag
  // 同 tag 排名 highlight：#1 / #2 / #3 是 leader；#1-#3 of N≥10 才強調
  const rankBadge = rank && rank.peer_tag === tag && rank.total >= 5 ? (
    <span
      className="muted"
      style={{
        fontSize: 10,
        marginLeft: 4,
        color: rank.rank <= 3 ? 'var(--good)' : undefined,
        fontWeight: rank.rank <= 3 ? 600 : undefined,
      }}
      title={`在「${tag}」${rank.total} 檔同類股中總分第 ${rank.rank} 名（picks scoring universe）`}
    >
      #{rank.rank}/{rank.total}
    </span>
  ) : null

  if (tag) {
    return (
      <>
        <span
          className="tag tag-primary"
          title={
            (row.industry ? `FinMind 粗產業：${row.industry}` : '') +
            (row.tags?.low_conf ? '（低信心待覆核）' : '')
          }
        >
          {isHot && <span style={{ marginRight: 2 }}>🔥</span>}
          {tag}
          {row.tags?.low_conf && ' ⚠'}
        </span>
        {rankBadge}
      </>
    )
  }
  if (row.industry) {
    return (
      <span className="tag" title={isHot ? '熱類別' : ''}>
        {isHot && <span style={{ marginRight: 2 }}>🔥</span>}
        {row.industry}
      </span>
    )
  }
  return <span className="flag-na">—</span>
}

function ScoreBar({ value, color }: { value: number; color: string }) {
  return (
    <div
      style={{
        width: 60,
        height: 6,
        background: '#2a2f3a',
        borderRadius: 3,
        position: 'relative',
        display: 'inline-block',
        verticalAlign: 'middle',
        marginLeft: 6,
      }}
    >
      <div
        style={{
          width: `${value}%`,
          height: '100%',
          background: color,
          borderRadius: 3,
        }}
      />
    </div>
  )
}

function ScoreCell({ value, color }: { value: number; color: string }) {
  return (
    <td style={{ whiteSpace: 'nowrap' }}>
      <span style={{ color, fontWeight: 600 }}>{value}</span>
      <ScoreBar value={value} color={color} />
    </td>
  )
}

function ReasonsRow({
  colSpan,
  sections,
}: {
  colSpan: number
  sections: Array<{ label: string; color: string; reasons: string[] }>
}) {
  return (
    <tr>
      <td colSpan={colSpan} style={{ background: '#11141a', padding: '12px 14px' }}>
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(3, 1fr)',
            gap: 16,
            fontSize: 13,
          }}
        >
          {sections.map((s) => (
            <div key={s.label}>
              <div style={{ color: s.color, fontWeight: 600, marginBottom: 6 }}>
                {s.label}
              </div>
              {s.reasons.length === 0 ? (
                <div className="muted" style={{ fontSize: 12 }}>—（沒有命中的子項）</div>
              ) : (
                <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.7 }}>
                  {s.reasons.map((r, i) => (
                    <li key={i}>{r}</li>
                  ))}
                </ul>
              )}
            </div>
          ))}
        </div>
      </td>
    </tr>
  )
}

function applyTagFilter<T extends { tags?: { primary_group?: string | null; level3?: string[] } | {} }>(
  rows: T[],
  tagGroup: string,
  tagL3: string,
): T[] {
  if (!tagGroup && !tagL3) return rows
  return rows.filter((r) => {
    const t = (r.tags as any) || {}
    if (tagGroup && t.primary_group !== tagGroup) return false
    if (tagL3 && !(t.level3 || []).includes(tagL3)) return false
    return true
  })
}

function MomentumTable({
  data,
  variant = 'momentum',
  tagGroup,
  tagL3,
}: {
  data: PicksResponse | BreakoutPicksResponse
  variant?: 'momentum' | 'breakout'
  tagGroup: string
  tagL3: string
}) {
  const isMobile = useIsMobile()
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const filteredRows = useMemo(() => applyTagFilter(data.rows, tagGroup, tagL3), [data.rows, tagGroup, tagL3])
  const isFiltered = tagGroup || tagL3
  const toggle = (code: string) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(code)) next.delete(code)
      else next.add(code)
      return next
    })

  return (
    <div className="panel">
      {data.hot_industries.length > 0 && (
        <div style={{ marginBottom: 8, fontSize: 13 }}>
          <span className="muted">🔥 本週熱類別（cap={data.hot_cap}）：</span>
          {data.hot_industries.map((ind) => (
            <span key={ind} className="tag" style={{ marginRight: 4 }}>
              {ind}
            </span>
          ))}
        </div>
      )}
      {isFiltered && (
        <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
          套用 tag filter：顯示 {filteredRows.length} / {data.rows.length} 檔
        </div>
      )}
      {isMobile ? (
        <PickCards
          rows={filteredRows}
          hotIndustries={data.hot_industries}
          expanded={expanded}
          onToggle={toggle}
          dims={(r) => [
            { label: '基本面', color: '#5aa9ff', value: r.scores.fundamental, reasons: r.reasons.fundamental },
            { label: '技術面', color: '#a78bfa', value: r.scores.technical, reasons: r.reasons.technical },
            { label: '籌碼面', color: '#f0b429', value: r.scores.chips, reasons: r.reasons.chips },
          ]}
        />
      ) : (
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th></th>
              <th>#</th>
              <th>代號</th>
              <th style={{ textAlign: 'left' }}>名稱</th>
              <th style={{ textAlign: 'left' }}>產業</th>
              <th>收盤</th>
              <th>基本面</th>
              <th>技術面</th>
              <th>籌碼面</th>
              <th>總分 / 強度</th>
            </tr>
          </thead>
          <tbody>
            {filteredRows.map((r, i) => {
              const tag = TAG_INFO[r.tag]
              const open = expanded.has(r.code)
              const isHot = r.industry && data.hot_industries.includes(r.industry)
              return [
                <tr
                  key={r.code}
                  onClick={() => toggle(r.code)}
                  style={{ cursor: 'pointer', background: open ? '#181c25' : undefined }}
                >
                  <td className="muted" style={{ width: 18 }}>{open ? '▼' : '▶'}</td>
                  <td className="muted">{i + 1}</td>
                  <td>
                    <Link to={`/stock/${r.code}`} onClick={(e) => e.stopPropagation()}>
                      {r.code}
                    </Link>
                  </td>
                  <td style={{ textAlign: 'left' }}>{r.name ?? '—'}</td>
                  <td style={{ textAlign: 'left' }}>
                    <IndustryCell row={r} isHot={!!isHot} />
                  </td>
                  <td>{r.last_close.toFixed(2)}</td>
                  <ScoreCell value={r.scores.fundamental} color="#5aa9ff" />
                  <ScoreCell value={r.scores.technical} color="#a78bfa" />
                  <ScoreCell value={r.scores.chips} color="#f0b429" />
                  <td style={{ whiteSpace: 'nowrap' }}>
                    <span style={{ fontWeight: 700, fontSize: 14, marginRight: 6 }}>
                      {r.scores.total}
                    </span>
                    <span style={{ color: tag.color, fontWeight: 600, fontSize: 12 }}>
                      {tag.label}
                    </span>
                  </td>
                </tr>,
                open ? (
                  <ReasonsRow
                    key={`${r.code}-r`}
                    colSpan={10}
                    sections={[
                      { label: '基本面', color: '#5aa9ff', reasons: r.reasons.fundamental },
                      { label: '技術面', color: '#a78bfa', reasons: r.reasons.technical },
                      { label: '籌碼面', color: '#f0b429', reasons: r.reasons.chips },
                    ]}
                  />
                ) : null,
              ]
            })}
          </tbody>
        </table>
      </div>
      )}
    </div>
  )
}

// 手機版薦股卡片。三張表（波段/創高用 基本+技術+籌碼；價值/成長/初升用 基本+估值+技術；
// 補榜同後者）只差在顯示哪三個維度，所以參數化成一個共用元件而不是複製三份。
type PickDim = { label: string; color: string; value: number | null | undefined; reasons?: string[] }

// 結構型別而非綁 PickRow：五個模式的 row type 各自不同（波段/創高沒有 market_cap_yi、
// 價值/成長/初升有），共通的只有這幾個欄位。跟 IndustryCell 的做法一致。
type PickCardRow = {
  code: string
  name: string | null
  industry: string | null
  last_close: number
  tag: 'strong' | 'watch' | 'ref'
  scores: { total: number }
  market_cap_yi?: number | null
  tags?: { primary: string | null; low_conf?: boolean }
  peer_rank_in_tag?: { rank: number; total: number; peer_tag: string | null }
}

function PickCards<R extends PickCardRow>({
  rows,
  hotIndustries,
  expanded,
  onToggle,
  dims,
  showCap,
  startIndex = 1,
  dimmed,
}: {
  rows: R[]
  hotIndustries: string[]
  expanded: Set<string>
  onToggle: (code: string) => void
  dims: (r: R) => PickDim[]
  showCap?: boolean
  startIndex?: number
  dimmed?: boolean
}) {
  return (
    <div className="mobile-cards">
      {rows.map((r, i) => {
        const tag = TAG_INFO[r.tag]
        const open = expanded.has(r.code)
        const isHot = !!(r.industry && hotIndustries.includes(r.industry))
        const ds = dims(r)
        return (
          <div
            className="mcard"
            key={r.code}
            onClick={(e) => {
              if ((e.target as HTMLElement).closest('a,button')) return
              onToggle(r.code)
            }}
            style={{ cursor: 'pointer', opacity: dimmed ? 0.85 : 1, background: open ? '#181c25' : undefined }}
          >
            <div className="mcard-head">
              <span className="muted" style={{ fontSize: 11 }}>{startIndex + i}</span>
              <span className="mcard-code">
                <Link to={`/stock/${r.code}`} onClick={(e) => e.stopPropagation()}>{r.code}</Link>
              </span>
              <span className="mcard-name">{r.name ?? '—'}</span>
              <span className="mcard-price">
                <span className="val">{r.scores.total}</span>
                <span className="chg" style={{ color: tag.color, fontWeight: 600 }}>{tag.label}</span>
              </span>
            </div>

            <div className="mcard-tags">
              <IndustryCell row={r} isHot={isHot} />
              {showCap && <span className="muted" style={{ fontSize: 11 }}>{fmtCap(r.market_cap_yi ?? null)}</span>}
              <span className="muted" style={{ fontSize: 11, marginLeft: 'auto' }}>
                收 {r.last_close.toFixed(2)}
              </span>
            </div>

            <div className="mcard-metrics">
              {ds.map((d) => (
                <span className="mcard-metric" key={d.label}>
                  <span className="k">{d.label}</span>
                  <span className="v" style={{ color: d.color, fontWeight: 600 }}>{d.value ?? '—'}</span>
                </span>
              ))}
            </div>

            <div className="mcard-more">
              <button
                className="mcard-more-toggle"
                onClick={(e) => { e.stopPropagation(); onToggle(r.code) }}
              >
                {open ? '收合理由 ▲' : '展開理由 ▼'}
              </button>
              {open && (
                <div style={{ marginTop: 8 }}>
                  {ds.filter((d) => d.reasons && d.reasons.length > 0).map((d) => (
                    <div key={d.label} style={{ marginBottom: 8 }}>
                      <div style={{ color: d.color, fontSize: 11, fontWeight: 600, marginBottom: 2 }}>{d.label}</div>
                      <ul style={{ margin: 0, paddingLeft: 16, fontSize: 12, lineHeight: 1.6 }}>
                        {d.reasons!.map((x, k) => <li key={k}>{x}</li>)}
                      </ul>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )
      })}
    </div>
  )
}

function fmtCap(yi: number | null): string {
  if (yi == null) return '—'
  if (yi >= 10000) return `${(yi / 10000).toFixed(2)}兆`
  return `${yi.toFixed(0)}億`
}

function CoreTable({
  data,
  variant = 'value',
  tagGroup,
  tagL3,
}: {
  data: CorePicksResponse | GrowthPicksResponse | EmergingPicksResponse
  variant?: 'value' | 'growth'
  tagGroup: string
  tagL3: string
}) {
  const isMobile = useIsMobile()
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const filteredRows = useMemo(() => applyTagFilter(data.rows, tagGroup, tagL3), [data.rows, tagGroup, tagL3])
  const filteredOverflow = useMemo<typeof data.overflow>(
    () => applyTagFilter(data.overflow, tagGroup, tagL3) as typeof data.overflow,
    [data.overflow, tagGroup, tagL3],
  )
  const isFiltered = tagGroup || tagL3
  const toggle = (code: string) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(code)) next.delete(code)
      else next.add(code)
      return next
    })

  return (
    <div className="panel">
      {data.hot_industries.length > 0 && (
        <div style={{ marginBottom: 8, fontSize: 13 }}>
          <span className="muted">🔥 本週熱類別（cap={data.hot_cap}，依基本面 + 估值面）：</span>
          {data.hot_industries.map((ind) => (
            <span key={ind} className="tag" style={{ marginRight: 4 }}>
              {ind}
            </span>
          ))}
        </div>
      )}
      {isFiltered && (
        <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
          套用 tag filter：顯示 {filteredRows.length} / {data.rows.length} 檔
          {data.overflow.length > 0 && `（補榜 ${filteredOverflow.length} / ${data.overflow.length}）`}
        </div>
      )}
      {isMobile ? (
        <PickCards
          rows={filteredRows}
          hotIndustries={data.hot_industries}
          expanded={expanded}
          onToggle={toggle}
          showCap
          dims={(r) => [
            { label: '基本面', color: '#5aa9ff', value: r.scores.fundamental, reasons: r.reasons.fundamental },
            { label: '估值面', color: '#14b8a6', value: r.scores.valuation, reasons: r.reasons.valuation },
            { label: '技術面', color: '#a78bfa', value: r.scores.technical, reasons: r.reasons.technical },
          ]}
        />
      ) : (
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th></th>
              <th>#</th>
              <th>代號</th>
              <th style={{ textAlign: 'left' }}>名稱</th>
              <th style={{ textAlign: 'left' }}>產業</th>
              <th>市值</th>
              <th>收盤</th>
              <th>基本面</th>
              <th>估值面</th>
              <th>技術面</th>
              <th>總分 / 強度</th>
            </tr>
          </thead>
          <tbody>
            {filteredRows.map((r, i) => {
              const tag = TAG_INFO[r.tag]
              const open = expanded.has(r.code)
              const isHot = r.industry && data.hot_industries.includes(r.industry)
              return [
                <tr
                  key={r.code}
                  onClick={() => toggle(r.code)}
                  style={{ cursor: 'pointer', background: open ? '#181c25' : undefined }}
                >
                  <td className="muted" style={{ width: 18 }}>{open ? '▼' : '▶'}</td>
                  <td className="muted">{i + 1}</td>
                  <td>
                    <Link to={`/stock/${r.code}`} onClick={(e) => e.stopPropagation()}>
                      {r.code}
                    </Link>
                  </td>
                  <td style={{ textAlign: 'left' }}>{r.name ?? '—'}</td>
                  <td style={{ textAlign: 'left' }}>
                    <IndustryCell row={r} isHot={!!isHot} />
                  </td>
                  <td className="muted">{fmtCap(r.market_cap_yi)}</td>
                  <td>{r.last_close.toFixed(2)}</td>
                  <ScoreCell value={r.scores.fundamental} color="#5aa9ff" />
                  <ScoreCell value={r.scores.valuation} color="#14b8a6" />
                  <ScoreCell value={r.scores.technical} color="#a78bfa" />
                  <td style={{ whiteSpace: 'nowrap' }}>
                    <span style={{ fontWeight: 700, fontSize: 14, marginRight: 6 }}>
                      {r.scores.total}
                    </span>
                    {(r.scores.chips_bonus ?? 0) > 0 && (
                      <span
                        title="高股息 + 投信買盤 → ETF 護體 +20"
                        style={{ color: '#f0b429', fontSize: 11, marginRight: 4 }}
                      >
                        🛡️+{r.scores.chips_bonus}
                      </span>
                    )}
                    {(r.scores.peer_bonus ?? 0) > 0 && (
                      <span
                        title={
                          variant === 'growth'
                            ? '同 Level 2 tag 同儕領先（族群動能王 / 毛利擴張 leader / ROE 領先 / 估值錯置）'
                            : '同 Level 2 tag 同儕領先（ROE 族群領先 / 品質-估值雙擊）'
                        }
                        style={{ color: '#5aa9ff', fontSize: 11, marginRight: 4 }}
                      >
                        🏅+{r.scores.peer_bonus}
                      </span>
                    )}
                    {r.tag_base && r.tag_base !== r.tag && (
                      <span
                        title={
                          `原本 ${TAG_INFO[r.tag_base].label}，因外資連 5 日賣超 + ` +
                          `4 週淨賣超 < -0.5% 流通量被籌碼 veto 降為 ${TAG_INFO[r.tag].label}` +
                          '。意思：絕對分數雖高，但籌碼面短期不挺，買進前再思考一下。'
                        }
                        style={{
                          background: '#5a2820',
                          color: '#ffb0b0',
                          fontSize: 10,
                          padding: '1px 5px',
                          borderRadius: 3,
                          marginRight: 4,
                        }}
                      >
                        ⚠️ veto
                      </span>
                    )}
                    <span style={{ color: tag.color, fontWeight: 600, fontSize: 12 }}>
                      {tag.label}
                    </span>
                  </td>
                </tr>,
                open ? (
                  <ReasonsRow
                    key={`${r.code}-r`}
                    colSpan={11}
                    sections={[
                      { label: '基本面', color: '#5aa9ff', reasons: r.reasons.fundamental },
                      { label: '估值面', color: '#14b8a6', reasons: r.reasons.valuation },
                      { label: '技術面', color: '#a78bfa', reasons: r.reasons.technical },
                      ...(r.reasons.chips_bonus && r.reasons.chips_bonus.length > 0
                        ? [{ label: '🛡️ ETF Bonus', color: '#f0b429', reasons: r.reasons.chips_bonus }]
                        : []),
                      ...(r.reasons.peer_bonus && r.reasons.peer_bonus.length > 0
                        ? [{ label: '🏅 同儕 Bonus', color: '#5aa9ff', reasons: r.reasons.peer_bonus }]
                        : []),
                    ]}
                  />
                ) : null,
              ]
            })}
          </tbody>
        </table>
      </div>
      )}

      {filteredOverflow.length > 0 && (
        <div style={{ marginTop: 18 }}>
          <div style={{ fontSize: 13, marginBottom: 6 }}>
            <strong>補榜（{filteredOverflow.length}）</strong>
            <span className="muted" style={{ marginLeft: 8, fontSize: 11 }}>
              分數夠進主榜但被「同類別 cap」擋掉的高分股。每類別最多 4 檔。
            </span>
          </div>
          {isMobile ? (
            <PickCards
              rows={filteredOverflow}
              hotIndustries={data.hot_industries}
              expanded={expanded}
              onToggle={toggle}
              showCap
              dimmed
              dims={(r) => [
                { label: '基本面', color: '#5aa9ff', value: r.scores.fundamental, reasons: r.reasons.fundamental },
                { label: '估值面', color: '#14b8a6', value: r.scores.valuation, reasons: r.reasons.valuation },
                { label: '技術面', color: '#a78bfa', value: r.scores.technical, reasons: r.reasons.technical },
              ]}
            />
          ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>代號</th>
                  <th style={{ textAlign: 'left' }}>名稱</th>
                  <th style={{ textAlign: 'left' }}>產業</th>
                  <th>市值</th>
                  <th>收盤</th>
                  <th>基本面</th>
                  <th>估值面</th>
                  <th>技術面</th>
                  <th>總分 / 強度</th>
                </tr>
              </thead>
              <tbody>
                {filteredOverflow.map((r) => {
                  const tag = TAG_INFO[r.tag]
                  return (
                    <tr key={r.code} style={{ cursor: 'pointer', opacity: 0.85 }}
                        onClick={() => (window.location.href = `/stock/${r.code}`)}>
                      <td><Link to={`/stock/${r.code}`} onClick={(e) => e.stopPropagation()}>{r.code}</Link></td>
                      <td style={{ textAlign: 'left' }}>{r.name ?? '—'}</td>
                      <td style={{ textAlign: 'left' }}>
                        <IndustryCell row={r} />
                      </td>
                      <td className="muted">{fmtCap(r.market_cap_yi)}</td>
                      <td>{r.last_close.toFixed(2)}</td>
                      <ScoreCell value={r.scores.fundamental} color="#5aa9ff" />
                      <ScoreCell value={r.scores.valuation} color="#14b8a6" />
                      <ScoreCell value={r.scores.technical} color="#a78bfa" />
                      <td style={{ whiteSpace: 'nowrap' }}>
                        <span style={{ fontWeight: 700, fontSize: 14, marginRight: 6 }}>{r.scores.total}</span>
                        <span style={{ color: tag.color, fontWeight: 600, fontSize: 12 }}>{tag.label}</span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          )}
        </div>
      )}

      {variant === 'growth' && 'momentum_top25_threshold_pct' in data && data.momentum_top25_threshold_pct != null && (
        <div className="muted" style={{ fontSize: 11, marginTop: 10 }}>
          動能前 25% 門檻（universe 內 4 週漲幅 75 百分位）：≥ {data.momentum_top25_threshold_pct.toFixed(1)}%
        </div>
      )}
    </div>
  )
}

// ─────────────────────────────────────────────────────────────────────
// 策略說明卡 — 完整描述當前 mode 的哲學 / universe / 評分公式 / 特殊規則
// 跟 services.py 的 _score_swing/core/growth/breakout_* 函數 1:1 對應
// 替代原本散落在「tab 下方簡短說明」+「table 底部詳細說明」兩處的重複
// ─────────────────────────────────────────────────────────────────────

type Dim = {
  label: string
  weight: string
  color: string
  items: string[]
}

type Strategy = {
  title: string
  philosophy: string
  universe: string
  dims: Dim[]
  bonus?: { title: string; color: string; items: string[] }
  specialRules: { title: string; tone: 'warn' | 'good' | 'info'; body: string }[]
  strengthTag: string
}

const STRATEGIES: Record<Mode, Strategy> = {
  momentum: {
    title: '波段回檔 (Swing / Pullback)',
    philosophy:
      '「多頭趨勢中的健康回檔」— 原本是飆股或強勢股，最近被大盤拖累回測重要支撐，且籌碼沒有渙散，準備走第二波。左側交易、買量縮支撐處（買黑不買紅）。',
    universe:
      '市值 ≥ 100 億 + 排除 ETF / REIT。產業 cap 預設 2 檔、熱產業 4 檔（熱 = median(技術+籌碼) 產業前 1/4）。',
    dims: [
      {
        label: '基本面',
        weight: '40%',
        color: '#5aa9ff',
        items: [
          'ROE ≥ 8% +40（獲利底線）',
          '3M 營收 YoY > 0 +30（基礎動能）',
          '最新單月 YoY > 0 +30（短線催化）',
        ],
      },
      {
        label: '技術面',
        weight: '30%',
        color: '#a78bfa',
        items: [
          'MA20 > MA60 或 收 > MA240 +30（大趨勢保護）',
          '距 12M 高 ∈ [10%, 25%] +30（健康回檔；< 10% 強勢留給 Breakout、> 25% 深跌不接刀）',
          '支撐區 +20（bouncing / near_support / 收在 MA60 ±3%）',
          '量縮 +20（今日量 < 前 20 日均量；前 20 日不含今日）',
        ],
      },
      {
        label: '籌碼面',
        weight: '30%',
        color: '#f0b429',
        items: [
          '外資+投信 4w 合計 > 0 +40（中線安定）',
          '投信 4w 買超 或 連買 ≥ 3 日 +30（投信護體）',
          '外資未連賣 ≥ 5 日 +30（賣壓不重；streak > −5）',
        ],
      },
    ],
    specialRules: [],
    strengthTag: '🟢 強推 = 總分 ≥ 75 且各維 ≥ 60　🟡 觀察 = 總分 ≥ 60　⚪ 參考 = 其他',
  },
  core: {
    title: '核心價值 (Core-Value)',
    philosophy:
      '「買千億市值、業績未衰退的便宜巨獸，左側佈局 + ETF 資金護底」。',
    universe:
      '市值 ≥ 1000 億 + 排除 ETF / REIT。產業 cap 預設 2 / 熱 4（熱 = median(基本+估值) 前 1/4）。有補榜（被同產業 cap 擋掉但分數 ≥ 主榜最低分的高分股；每產業最多 4 檔、全榜最多 10 檔）。',
    dims: [
      {
        label: '基本面（雙引擎）',
        weight: '50%',
        color: '#5aa9ff',
        items: [
          '工業股: ROE ≥ 8% +20、3M YoY > 0 +20、負債比 < 60% +20、FCF > 0 +20、TTM 淨利 > 0 +20',
          '金融股: ROE ≥ 10% +40、ROA > 0.5% +30、3M YoY > 0 +15、TTM 淨利 > 0 +15（FCF/負債比對銀行業無意義）',
          '透過 _is_financial(industry) 自動分流',
        ],
      },
      {
        label: '估值面',
        weight: '30%',
        color: '#14b8a6',
        items: [
          '自身歷史 (max 90)：殖利率 ≥ 4% +25 / ≥ 5% 再 +10、PER 24M 下 1/4 +30 或下半 +15、PBR 24M 下半 +25',
          '同業相對 bonus (max 39)：PER < P25 +15 / 中位 +8、PBR < P25 +12 / 中位 +6、殖利率 > P75 +12 / 中位 +6',
          '自身 + 同業合起來 cap 在 100',
        ],
      },
      {
        label: '技術面',
        weight: '20%',
        color: '#a78bfa',
        items: [
          '健康回檔: 距 12M 高 < 25% +30',
          '均線打底: 收 > MA20 且 MA20[今] ≥ MA20[5天前] +30',
          '長線支撐: 距 12M 低 > 10% +20',
          '短線動能: 4 週 momentum > 0 +20',
        ],
      },
    ],
    bonus: {
      title: '🛡️ ETF 護體 Bonus +20（外掛裝甲，cap total 100，不污染 3 維度）',
      color: '#f0b429',
      items: [
        '觸發：殖利率 ≥ 4% 且（投信 2 週淨買超 > 0 或 投信連買 ≥ 3 日）',
        '直加在加權後 total 上 (total = min(0.5f + 0.3v + 0.2t + 20, 100))，row 顯示「🛡️+20」badge',
        '設計動機：tag 要求每維 ≥ 60；bonus 塞進 valuation 會掩蓋估值不及格而誤發 strong tag',
      ],
    },
    specialRules: [
      {
        title: '⚠️ Value-Trap Veto（價值陷阱斬斷機制）',
        tone: 'warn',
        body:
          '當 yoy_3m < 0 且 yoy_1m < 0（本業雙重衰退）→ 殖利率 + PER + PBR 三項自身歷史分數全強制歸 0。防航運/塑化等景氣循環股在主跌段「分子未更新算出殖利率飆破 8-10% / PER 看似便宜」的高息陷阱。peer rank 不受影響。',
      },
    ],
    strengthTag: '🟢 強推 = 總分 ≥ 75 且各維 ≥ 60　🟡 觀察 = 總分 ≥ 60　⚪ 參考 = 其他',
  },
  growth: {
    title: '核心成長 (Core-Growth)',
    philosophy:
      '「不便宜但獲利成長極強」的巨獸（台積電 / 聯發科 / 半導體 / AI 伺服器 / IC 設計）；PEG 校正估值、容忍 re-rating、右側順勢交易。',
    universe:
      '市值 ≥ 500 億 + 排除 ETF / REIT。刻意不套產業 cap，直接按總分取前 15 — 想觀察哪些產業會自然霸榜。有補榜機制。',
    dims: [
      {
        label: '基本面',
        weight: '40%',
        color: '#5aa9ff',
        items: [
          '營收動能 (35)：3M YoY > 10% +20、3M > 12M YoY 加速 +15',
          '毛利率擴張 (30)：當季毛利 > 去年同季 +20、連兩季 YoY 擴張 +10',
          'ROE ≥ 15% +20（比 Core-Value 嚴）',
          'OCF 品質 (15)：TTM OCF > 0 且 > TTM 淨利「賺真錢」+15',
        ],
      },
      {
        label: '估值與成長',
        weight: '40%',
        color: '#14b8a6',
        items: [
          'PEG (40)：< 1.0 +40 或 < 1.5 +25',
          'PER ≤ 3 年均 +1SD +30（不要求下半部，容忍 re-rating）',
          'Capex TTM YoY > 0 +30（4 季 TTM 平滑塊狀現金流；處分資產正值期視為 0）',
        ],
      },
      {
        label: '技術面',
        weight: '20%',
        color: '#a78bfa',
        items: [
          '多頭排列: 收 > MA20 > MA60 +40',
          '動能強度: 4 週動能居 universe 前 25% +30',
          '抗跌: 距 12M 高 < 15% +30',
        ],
      },
    ],
    bonus: {
      title: '📈 Divergence Bonus +20（技術面 cap 100，洗盤結束訊號）',
      color: '#a78bfa',
      items: [
        '觸發：距 12M 高 ∈ [15%, 25%) **且** 收盤在 MA60 ±3% **且** 外資+投信 2 週合計淨買 > 0',
        '語意：散戶恐慌殺盤、大戶低檔承接 — 標準右側洗盤結束點。實測 220 檔 universe 通常觸發 0–5 檔（罕見訊號）。',
      ],
    },
    specialRules: [
      {
        title: '🛡️ PEG 三道防呆',
        tone: 'info',
        body:
          '(1) 數學防呆：最終成長率 ≤ 0（衰退期）→ PEG 0 分；(2) 商業防呆：EPS fallback 失敗 + fallback 2 OpInc YoY < 0 → PEG 0 分（避免「降價搶單假成長」代工廠）；(3) 超低基期防呆：成長率 cap @100% 才算 PEG，避免 EPS 0.05 → 2.00（+3900% YoY）轉機股無腦拿滿 40 分。',
      },
      {
        title: '⚠️ 籌碼一票否決 (Veto) — 跨維度 tag 覆寫',
        tone: 'warn',
        body:
          '當外資連賣 ≥ 5 日 且 4 週外資累計淨賣超 < 流通量 −0.5% → tag 上限降為 watch；同時跌破 MA60 → 降為 ref。response 帶 tag_base 給前端對照、reasons 開頭 prepend 警告。語意：成長股一旦被外資當提款機，基本面再好都會無量下跌。',
      },
    ],
    strengthTag: '🟢 強推 = 總分 ≥ 75 且各維 ≥ 60　🟡 觀察 = 總分 ≥ 60　⚪ 參考 = 其他',
  },
  breakout: {
    title: '強勢創高 (Breakout / High-making Momentum)',
    philosophy:
      '業績爆發 + 股價創新高 + 帶量上攻 + 法人急買；右側交易、不買破底、買貴賣更貴。',
    universe:
      '市值 ≥ 100 億 + 排除 ETF / REIT（防高息 ETF 因成分股大漲洗榜）。產業 cap 預設 2 / 熱 4（熱 = median(技術+籌碼) 前 1/4，避免單一族群霸榜）。',
    dims: [
      {
        label: '基本面',
        weight: '40%',
        color: '#5aa9ff',
        items: [
          '獲利底線: ROE ≥ 8% +20（防雷網：不買純炒夢想股）',
          '基礎成長: 3M YoY > 10% +30',
          '動能加速: 3M YoY > 12M YoY +20（成長斜率變陡）',
          '極短線催化: 最新單月 YoY > 3M YoY +30（最新一月把平均往上拉）',
        ],
      },
      {
        label: '技術面',
        weight: '30%',
        color: '#a78bfa',
        items: [
          '位階絕對強勢: 距 12M 高 < 5%（含創新高）+40 或 5-10% +20',
          '短線爆發: 4 週 momentum > 10% +20',
          '趨勢多頭: 收 > MA20 > MA60 +20',
          '量能表態: 5 日均量 > 20 日均量 ×1.5 +20',
        ],
      },
      {
        label: '籌碼面',
        weight: '30%',
        color: '#f0b429',
        items: [
          '基礎參與: 外資+投信 4 週合計 > 0 +20（**剔除自營商**避免權證避險買盤雜訊）',
          '短線點火: 外資+投信 5 日合計 > 0 +30',
          '急買集中度: 5 日合計 > 4 週合計 ×50% 且 5 日須淨買 +30',
          '連續性: 外資 OR 投信連買 ≥ 3 日 +20',
        ],
      },
    ],
    specialRules: [
      {
        title: '💡 跟波段回檔的對比',
        tone: 'info',
        body:
          '兩者都是 100 億 universe + 0.4/0.3/0.3 加權，但位階要求完全相反：Swing 抓 [10%, 25%] 健康回檔 + 量縮、Breakout 抓 < 5% 創高 + 5 日均量 > 20 日 ×1.5 爆量。Swing 看 4 週中線安定、Breakout 看 5 日急買集中度。',
      },
    ],
    strengthTag:
      '🟢 強推 = 總分 ≥ 85 且各維 ≥ 70　🟡 觀察 = 總分 ≥ 70　⚪ 參考 = 其他（高風險策略，門檻嚴格）',
  },
  emerging: {
    title: '初升成長 (Emerging Growth)',
    philosophy:
      '小中型成長股「初升段」：基本面剛轉強加速 + 估值還沒 re-rate + 股價剛起漲未過熱。刻意跟前四模式相反，抓「變大、變貴之前」的早期成長，補市值門檻 + 估值紀律看不到的缺口。',
    universe:
      '50 億 ≤ 市值 < 500 億 + 排除 ETF / REIT + **排除金融股**（保險/銀行波動獲利會讓 PEG 失真）。產業 cap 預設 2 / 熱 4（熱 = median(基本面+估值) 前 1/4）。',
    dims: [
      {
        label: '基本面',
        weight: '40%',
        color: '#5aa9ff',
        items: [
          '營收加速: 3M YoY > 15% +20、3M YoY > 12M YoY +20',
          '獲利轉強: 最新季毛利率 YoY 擴張 +15、最新季 EPS YoY > 0 +15',
          '體質防雷: ROE > 8% +15、TTM 淨利 > 0 且 負債比 < 60% +15（排除 6182 型空殼）',
        ],
      },
      {
        label: '估值面',
        weight: '35%',
        color: '#14b8a6',
        items: [
          'PEG: < 0.75 +50 / < 1.0 +30 / < 1.5 +15（成長率 cap 100% 防低基期；被 cap 時最高只給 +30）',
          'PER 絕對水位: ≤ 20 +30 / ≤ 30 +15（還沒被炒）',
          'PBR: ≤ 2 +20 / ≤ 3 +10',
        ],
      },
      {
        label: '技術面',
        weight: '25%',
        color: '#a78bfa',
        items: [
          '趨勢確立: 收 > MA60 且 MA20 > MA60 +40（中期多頭剛成形）',
          '未過熱位階: 距 12M 高 ∈ [10%, 40%] +30（還沒衝到高點、有空間）',
          '動能溫和: 4 週漲幅 ∈ (0%, 30%] +30（剛起漲、未爆衝）',
        ],
      },
    ],
    specialRules: [
      {
        title: '🛡️ 籌碼 bonus +15',
        tone: 'info',
        body:
          '外資 + 投信近 4 週淨買 > 0 → +15 加在加權後總分（cap 100，不污染三維度）。小型股有早期法人承接是強訊號。',
      },
      {
        title: '💡 跟核心成長的對比',
        tone: 'info',
        body:
          '核心成長要 ≥ 500 億 + 已是漂亮財報的成熟成長股；初升成長抓 50-500 億、基本面「剛開始」加速、且股價還沒噴（4 週漲幅 ≤ 30%、距高 10-40%）。同一檔長大、變貴後會從初升成長畢業、進核心成長。',
      },
    ],
    strengthTag:
      '🟢 強推 = 總分 ≥ 80 且各維 ≥ 60　🟡 觀察 = 總分 ≥ 55　⚪ 參考 = 其他（總分門檻比其他模式高一點，補償 emerging 多吃的 +15 chips bonus）',
  },
}

const STRATEGY_OPEN_KEY = 'picks.strategyDescription.open.v1'

function StrategyDescription({ mode }: { mode: Mode }) {
  const s = STRATEGIES[mode]
  const [open, setOpen] = useState<boolean>(() => {
    try { return localStorage.getItem(STRATEGY_OPEN_KEY) === '1' } catch { return false }
  })
  useEffect(() => {
    try { localStorage.setItem(STRATEGY_OPEN_KEY, open ? '1' : '0') } catch { /* ignore */ }
  }, [open])

  return (
    <div className="panel">
      <details open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
        <summary style={{ cursor: 'pointer', listStyle: 'none' }}>
          <strong style={{ fontSize: 15, color: '#e6e8eb' }}>
            {open ? '▼ ' : '▶ '}{s.title}
          </strong>
          {!open && (
            <span className="muted" style={{ fontSize: 12, marginLeft: 8, fontWeight: 400 }}>
              點開看評分公式 / 特殊規則 / 強度門檻
            </span>
          )}
        </summary>

        <div style={{ marginTop: 12 }}>
          <div className="muted" style={{ fontSize: 13, lineHeight: 1.7 }}>
            {s.philosophy}
          </div>
          <div className="muted" style={{ fontSize: 12, lineHeight: 1.6, marginTop: 6 }}>
            <strong>Universe</strong>：{s.universe}
          </div>
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))',
            gap: 12,
            marginTop: 12,
            marginBottom: 12,
          }}
        >
          {s.dims.map((d) => (
            <div
              key={d.label}
              style={{
                background: '#11141a',
                padding: '10px 12px',
                borderRadius: 6,
                border: `1px solid ${d.color}33`,
                borderTop: `2px solid ${d.color}`,
              }}
            >
              <div style={{ fontSize: 12, marginBottom: 6 }}>
                <span style={{ color: d.color, fontWeight: 700 }}>{d.label}</span>
                <span className="muted" style={{ marginLeft: 6 }}>權重 {d.weight}・max 100</span>
              </div>
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, lineHeight: 1.65, color: '#c7ccd6' }}>
                {d.items.map((item, i) => (
                  <li key={i}>{item}</li>
                ))}
              </ul>
            </div>
          ))}
        </div>

        {s.bonus && (
          <div
            style={{
              background: '#1a1610',
              padding: '10px 12px',
              borderRadius: 6,
              border: `1px solid ${s.bonus.color}66`,
              marginBottom: 12,
            }}
          >
            <div style={{ fontSize: 12, fontWeight: 700, color: s.bonus.color, marginBottom: 4 }}>
              {s.bonus.title}
            </div>
            <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, lineHeight: 1.65, color: '#c7ccd6' }}>
              {s.bonus.items.map((item, i) => (
                <li key={i}>{item}</li>
              ))}
            </ul>
          </div>
        )}

        {s.specialRules.length > 0 && (
          <div style={{ marginBottom: 12 }}>
            {s.specialRules.map((rule, i) => {
              const borderColor =
                rule.tone === 'warn' ? '#ff5c5c' : rule.tone === 'good' ? '#2ecc71' : '#5aa9ff'
              return (
                <div
                  key={i}
                  style={{
                    background: '#11141a',
                    padding: '8px 12px',
                    borderRadius: 6,
                    borderLeft: `3px solid ${borderColor}`,
                    marginBottom: 6,
                    fontSize: 12,
                    lineHeight: 1.65,
                  }}
                >
                  <div style={{ color: borderColor, fontWeight: 600, marginBottom: 2 }}>{rule.title}</div>
                  <div className="muted">{rule.body}</div>
                </div>
              )
            })}
          </div>
        )}

        <div className="muted" style={{ fontSize: 11, lineHeight: 1.6, borderTop: '1px solid #2a2f3a', paddingTop: 8 }}>
          <strong>強度標籤</strong>：{s.strengthTag}
        </div>
      </details>
    </div>
  )
}


function StockScoreCard({
  title,
  total,
  tag,
  dims,
  reasons,
  inUniverse,
  universeNote,
}: {
  title: string
  total: number
  tag: PickRow['tag']
  dims: Array<{ label: string; value: number; color: string }>
  reasons: Record<string, string[]>
  inUniverse: boolean
  universeNote: string
}) {
  const tagInfo = TAG_INFO[tag]
  return (
    <div
      style={{
        background: '#11141a',
        padding: '12px 14px',
        borderRadius: 6,
        border: '1px solid #2a2f3a',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'baseline', marginBottom: 10 }}>
        <strong style={{ fontSize: 14, color: '#e6e8eb' }}>{title}</strong>
        <span style={{ marginLeft: 'auto', fontWeight: 700, fontSize: 20 }}>
          {total}
        </span>
        <span style={{ marginLeft: 8, color: tagInfo.color, fontSize: 12, fontWeight: 600 }}>
          {tagInfo.label}
        </span>
      </div>
      {!inUniverse && (
        <div className="muted" style={{ fontSize: 11, marginBottom: 8 }}>
          ⚠️ 市值未達 {universeNote} 門檻 → 不會在排行榜上，但分數有效。
        </div>
      )}
      {dims.map((d) => (
        <div
          key={d.label}
          style={{ display: 'flex', alignItems: 'center', marginBottom: 4 }}
        >
          <span style={{ fontSize: 12, width: 56, color: d.color }}>{d.label}</span>
          <span style={{ color: d.color, fontWeight: 600, width: 30, textAlign: 'right' }}>
            {d.value}
          </span>
          <ScoreBar value={d.value} color={d.color} />
        </div>
      ))}
      <div style={{ marginTop: 10 }}>
        {Object.entries(reasons).map(([k, items]) => {
          const list = items as string[]
          if (!list || list.length === 0) return null
          // chips_bonus 是 Core-Value 獨有的「外掛裝甲」，不對應 3 維度但仍顯示
          const labelMap: Record<string, string> = {
            fundamental: '基本面',
            technical: '技術面',
            chips: '籌碼面',
            valuation: '估值面',
            chips_bonus: '🛡️ ETF',
          }
          const dim = dims.find((d) => d.label === labelMap[k])
          const fallbackColor = k === 'chips_bonus' ? '#f0b429' : '#8a93a4'
          const labelText = dim?.label ?? labelMap[k] ?? k
          return (
            <div key={k} style={{ marginBottom: 4, fontSize: 12, lineHeight: 1.6 }}>
              <span
                style={{
                  color: dim?.color ?? fallbackColor,
                  marginRight: 6,
                  fontSize: 11,
                  fontWeight: 600,
                }}
              >
                {labelText}
              </span>
              <span className="muted">{list.join(' · ')}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}

function LookupCard({ universe }: { universe: UniverseRow[] }) {
  const [data, setData] = useState<StockScoreResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const lookup = (code: string) => {
    setLoading(true)
    setError(null)
    setData(null)
    api
      .getStockScore(code)
      .then(setData)
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }

  return (
    <div className="panel">
      <details open={data !== null || loading}>
        <summary style={{ cursor: 'pointer', fontSize: 16, fontWeight: 700, listStyle: 'revert' }}>
          個股查分
          {data && (
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              {data.code} {data.name ?? ''}
            </span>
          )}
        </summary>
        <div style={{ marginTop: 12 }}>
          <div className="muted" style={{ fontSize: 13, marginBottom: 10 }}>
            想知道某檔在系統評分多少？輸入代號或名稱搜尋（不限 universe，小型股也能查）。
          </div>
          <UniverseSearch
            universe={universe}
            onSelect={(r) => lookup(r.stock_id)}
            placeholder={`🔍 輸入代號或名稱（如 2330 或 台積電）${
              universe.length ? `，${universe.length} 檔可查` : ''
            }`}
          />
          {loading && <div className="muted" style={{ marginTop: 10 }}>計算中…</div>}
      {error && <div className="banner-warn" style={{ marginTop: 10 }}>{error}</div>}
      {data && (
        <div style={{ marginTop: 16 }}>
          <div style={{ marginBottom: 12, fontSize: 14 }}>
            <Link to={`/stock/${data.code}`} style={{ fontWeight: 700, fontSize: 16 }}>
              {data.code}
            </Link>
            <span style={{ marginLeft: 6, fontWeight: 600 }}>{data.name ?? '—'}</span>
            {data.industry && (
              <span className="tag" style={{ marginLeft: 6 }}>
                {data.industry}
              </span>
            )}
            <span className="muted" style={{ marginLeft: 10, fontSize: 13 }}>
              市值{' '}
              {data.market_cap_yi
                ? data.market_cap_yi >= 10000
                  ? `${(data.market_cap_yi / 10000).toFixed(2)}兆`
                  : `${data.market_cap_yi.toFixed(0)}億`
                : '—'}
              　|　收盤 {data.last_close.toFixed(2)}
            </span>
            {data.cyclical?.is_cyclical && (
              <span style={{ marginLeft: 8 }}>
                <CyclicalBadge cyclical={data.cyclical} />
              </span>
            )}
            {data.nonop?.flagged && (
              <span style={{ marginLeft: 8 }}>
                <NonOpBadge nonop={data.nonop} />
              </span>
            )}
            {data.ocf?.flagged && (
              <span style={{ marginLeft: 8 }}>
                <OcfBadge ocf={data.ocf} />
              </span>
            )}
          </div>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(2, 1fr)',
              gap: 12,
            }}
          >
            <StockScoreCard
              title="波段回檔"
              total={data.momentum.scores.total}
              tag={data.momentum.tag}
              dims={[
                { label: '基本面', value: data.momentum.scores.fundamental, color: '#5aa9ff' },
                { label: '技術面', value: data.momentum.scores.technical, color: '#a78bfa' },
                { label: '籌碼面', value: data.momentum.scores.chips, color: '#f0b429' },
              ]}
              reasons={data.momentum.reasons}
              inUniverse={data.momentum.in_universe}
              universeNote="100 億"
            />
            <StockScoreCard
              title="核心價值"
              total={data.core_value.scores.total}
              tag={data.core_value.tag}
              dims={[
                { label: '基本面', value: data.core_value.scores.fundamental, color: '#5aa9ff' },
                { label: '估值面', value: data.core_value.scores.valuation, color: '#14b8a6' },
                { label: '技術面', value: data.core_value.scores.technical, color: '#a78bfa' },
              ]}
              reasons={data.core_value.reasons}
              inUniverse={data.core_value.in_universe}
              universeNote="1000 億"
            />
            {data.core_growth ? (
              <StockScoreCard
                title="核心成長"
                total={data.core_growth.scores.total}
                tag={data.core_growth.tag}
                dims={[
                  { label: '基本面', value: data.core_growth.scores.fundamental, color: '#5aa9ff' },
                  { label: '估值面', value: data.core_growth.scores.valuation, color: '#14b8a6' },
                  { label: '技術面', value: data.core_growth.scores.technical, color: '#a78bfa' },
                ]}
                reasons={data.core_growth.reasons}
                inUniverse={data.core_growth.in_universe}
                universeNote="500 億"
              />
            ) : (
              <div className="muted" style={{
                background: '#11141a',
                padding: '12px 14px',
                borderRadius: 6,
                border: '1px solid #2a2f3a',
                fontSize: 12,
              }}>
                核心成長：資料不足（需要 ≥ 60 個交易日）。
              </div>
            )}
            {data.breakout ? (
              <StockScoreCard
                title="強勢創高"
                total={data.breakout.scores.total}
                tag={data.breakout.tag}
                dims={[
                  { label: '基本面', value: data.breakout.scores.fundamental, color: '#5aa9ff' },
                  { label: '技術面', value: data.breakout.scores.technical, color: '#a78bfa' },
                  { label: '籌碼面', value: data.breakout.scores.chips, color: '#f0b429' },
                ]}
                reasons={data.breakout.reasons}
                inUniverse={data.breakout.in_universe}
                universeNote="100 億"
              />
            ) : (
              <div className="muted" style={{
                background: '#11141a',
                padding: '12px 14px',
                borderRadius: 6,
                border: '1px solid #2a2f3a',
                fontSize: 12,
              }}>
                強勢創高：資料不足（需要 ≥ 60 個交易日）。
              </div>
            )}
            {data.emerging ? (
              <StockScoreCard
                title="初升成長"
                total={data.emerging.scores.total}
                tag={data.emerging.tag}
                dims={[
                  { label: '基本面', value: data.emerging.scores.fundamental, color: '#5aa9ff' },
                  { label: '估值面', value: data.emerging.scores.valuation, color: '#14b8a6' },
                  { label: '技術面', value: data.emerging.scores.technical, color: '#a78bfa' },
                ]}
                reasons={data.emerging.reasons}
                inUniverse={data.emerging.in_universe}
                universeNote="50–500 億"
              />
            ) : (
              <div className="muted" style={{
                background: '#11141a',
                padding: '12px 14px',
                borderRadius: 6,
                border: '1px solid #2a2f3a',
                fontSize: 12,
              }}>
                初升成長：資料不足（需要 ≥ 60 個交易日）。
              </div>
            )}
          </div>
        </div>
      )}
        </div>
      </details>
    </div>
  )
}

export default function PicksPage() {
  // 從 localStorage 還原上次選的 tab，這樣從個股頁返回時會回到原本那個模式
  // （而非每次重新掛載都跳回預設 momentum）
  const [mode, setMode] = useState<Mode>(() => {
    try {
      const v = localStorage.getItem(PICKS_MODE_KEY) as Mode | null
      return v && VALID_MODES.includes(v) ? v : 'momentum'
    } catch { return 'momentum' }
  })
  useEffect(() => {
    try { localStorage.setItem(PICKS_MODE_KEY, mode) } catch { /* */ }
  }, [mode])
  const [momentum, setMomentum] = useState<PicksResponse | null>(null)
  const [core, setCore] = useState<CorePicksResponse | null>(null)
  const [growth, setGrowth] = useState<GrowthPicksResponse | null>(null)
  const [breakout, setBreakout] = useState<BreakoutPicksResponse | null>(null)
  const [emerging, setEmerging] = useState<EmergingPicksResponse | null>(null)
  const [loading, setLoading] = useState<{ momentum: boolean; core: boolean; growth: boolean; breakout: boolean; emerging: boolean }>({
    momentum: false,
    core: false,
    growth: false,
    breakout: false,
    emerging: false,
  })
  const [error, setError] = useState<string | null>(null)
  const [universe, setUniverse] = useState<UniverseRow[]>([])
  // Tag filter (client-side, 共用 4 個 tab；切換 tab 不會 reset)
  const [tagGroup, setTagGroup] = useState<string>(() => {
    try { return localStorage.getItem(PICKS_TAG_GROUP_KEY) ?? '' } catch { return '' }
  })
  const [tagL3, setTagL3] = useState<string>(() => {
    try { return localStorage.getItem(PICKS_TAG_L3_KEY) ?? '' } catch { return '' }
  })
  const [tagVocabL2, setTagVocabL2] = useState<TagVocabularyItem[]>([])
  const [tagVocabL3, setTagVocabL3] = useState<TagVocabularyItem[]>([])

  // 進入此頁前 App.tsx 已用 <ProtectedRoute role="friend"> 包好，所以
  // 到達這裡保證已登入。fetch 失敗就直接顯示錯誤訊息，不再特別判 401。
  useEffect(() => {
    api.getUniverse().then((d) => setUniverse(d.rows)).catch(() => {})
    api.getTagVocabulary()
      .then((v) => { setTagVocabL2(v.level2); setTagVocabL3(v.level3) })
      .catch(() => {})
  }, [])

  useEffect(() => {
    try { localStorage.setItem(PICKS_TAG_GROUP_KEY, tagGroup) } catch { /* */ }
  }, [tagGroup])
  useEffect(() => {
    try { localStorage.setItem(PICKS_TAG_L3_KEY, tagL3) } catch { /* */ }
  }, [tagL3])

  const groupOptions = useMemo(() => {
    const m = new Map<string, number>()
    for (const t of tagVocabL2) {
      if (!t.group_name) continue
      m.set(t.group_name, (m.get(t.group_name) ?? 0) + (t.count || 0))
    }
    return Array.from(m.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  }, [tagVocabL2])

  const handleErr = (e: unknown) => {
    setError(String(e))
  }

  const fetchMomentum = () => {
    setLoading((s) => ({ ...s, momentum: true }))
    setError(null)
    api
      .getPicks({ limit: 20, min_cap_yi: 100 })
      .then(setMomentum)
      .catch(handleErr)
      .finally(() => setLoading((s) => ({ ...s, momentum: false })))
  }

  const fetchCore = () => {
    setLoading((s) => ({ ...s, core: true }))
    setError(null)
    api
      .getCorePicks({ limit: 20, min_cap_yi: 1000 })
      .then(setCore)
      .catch(handleErr)
      .finally(() => setLoading((s) => ({ ...s, core: false })))
  }

  const fetchGrowth = () => {
    setLoading((s) => ({ ...s, growth: true }))
    setError(null)
    api
      .getGrowthPicks({ limit: 15, min_cap_yi: 500 })
      .then(setGrowth)
      .catch(handleErr)
      .finally(() => setLoading((s) => ({ ...s, growth: false })))
  }

  const fetchBreakout = () => {
    setLoading((s) => ({ ...s, breakout: true }))
    setError(null)
    api
      .getBreakoutPicks({ limit: 15, min_cap_yi: 100 })
      .then(setBreakout)
      .catch(handleErr)
      .finally(() => setLoading((s) => ({ ...s, breakout: false })))
  }

  const fetchEmerging = () => {
    setLoading((s) => ({ ...s, emerging: true }))
    setError(null)
    api
      .getEmergingPicks({ limit: 20, min_cap_yi: 50, max_cap_yi: 500 })
      .then(setEmerging)
      .catch(handleErr)
      .finally(() => setLoading((s) => ({ ...s, emerging: false })))
  }

  useEffect(() => {
    fetchMomentum()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (mode === 'core' && !core && !loading.core) {
      fetchCore()
    } else if (mode === 'growth' && !growth && !loading.growth) {
      fetchGrowth()
    } else if (mode === 'breakout' && !breakout && !loading.breakout) {
      fetchBreakout()
    } else if (mode === 'emerging' && !emerging && !loading.emerging) {
      fetchEmerging()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode])

  const active =
    mode === 'momentum' ? momentum
    : mode === 'core' ? core
    : mode === 'growth' ? growth
    : mode === 'breakout' ? breakout
    : emerging
  const isLoading =
    mode === 'momentum' ? loading.momentum
    : mode === 'core' ? loading.core
    : mode === 'growth' ? loading.growth
    : mode === 'breakout' ? loading.breakout
    : loading.emerging

  return (
    <>
      <div className="panel">
        <h2 style={{ marginBottom: 8 }}>即時薦股清單</h2>
        <div style={{ display: 'flex', gap: 4, marginBottom: 12, flexWrap: 'wrap' }}>
          <button
            className={mode === 'momentum' ? '' : 'ghost'}
            onClick={() => setMode('momentum')}
            style={{ padding: '6px 16px', fontSize: 13 }}
          >
            波段回檔（抓量縮回測買點）
          </button>
          <button
            className={mode === 'core' ? '' : 'ghost'}
            onClick={() => setMode('core')}
            style={{ padding: '6px 16px', fontSize: 13 }}
          >
            核心價值（抓長線便宜高息）
          </button>
          <button
            className={mode === 'growth' ? '' : 'ghost'}
            onClick={() => setMode('growth')}
            style={{ padding: '6px 16px', fontSize: 13 }}
          >
            核心成長（抓高成長估值合理）
          </button>
          <button
            className={mode === 'breakout' ? '' : 'ghost'}
            onClick={() => setMode('breakout')}
            style={{ padding: '6px 16px', fontSize: 13 }}
          >
            強勢創高（抓帶量突破追強）
          </button>
          <button
            className={mode === 'emerging' ? '' : 'ghost'}
            onClick={() => setMode('emerging')}
            style={{ padding: '6px 16px', fontSize: 13 }}
          >
            初升成長（抓小中型早期成長）
          </button>
        </div>
        {active && (
          <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
            市值快照：{active.snapshot_date ?? '—'}　|
            計算時間：{active.computed_at}　|
            評分股票數：{active.total_scored}　|
            點任一列展開推薦理由
          </div>
        )}

        {/* Tag filter（4 tab 共用，client side 篩選 picks Top N）*/}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 10, flexWrap: 'wrap' }}>
          <span className="filter-group">
            <span className="muted">大類：</span>
            <select
              value={tagGroup}
              onChange={(e) => setTagGroup(e.target.value)}
              className="select"
              title="Level 1 大類（半導體 / 電子零組件 / AI ...）— 篩 primary tag 屬此大類的 picks"
            >
              <option value="">全部</option>
              {groupOptions.map(([g, count]) => (
                <option key={g} value={g}>{g} ({count})</option>
              ))}
            </select>
          </span>
          {tagGroup && (
            <button className="ghost" onClick={() => setTagGroup('')}
              style={{ padding: '3px 10px', fontSize: 12 }}>✕</button>
          )}

          <span className="filter-group" style={{ marginLeft: 12 }}>
            <span className="muted">概念：</span>
          <select
            value={tagL3}
            onChange={(e) => setTagL3(e.target.value)}
            className="select"
            title="Level 3 概念股（AI伺服器 / HBM ...）— 橫切篩出帶此概念的 picks"
          >
            <option value="">全部</option>
            {Array.from(
              tagVocabL3.reduce((map, t) => {
                const g = t.group_name || '其他'
                if (!map.has(g)) map.set(g, [])
                map.get(g)!.push(t)
                return map
              }, new Map<string, TagVocabularyItem[]>()).entries(),
            )
              .sort((a, b) => a[0].localeCompare(b[0]))
              .map(([group, items]) => (
                <optgroup key={group} label={group}>
                  {items
                    .filter((it) => it.count > 0)
                    .sort((a, b) => b.count - a.count)
                    .map((it) => (
                      <option key={it.tag} value={it.tag}>{it.tag} ({it.count})</option>
                    ))}
                </optgroup>
              ))}
          </select>
          </span>
          {tagL3 && (
            <button className="ghost" onClick={() => setTagL3('')}
              style={{ padding: '3px 10px', fontSize: 12 }}>✕</button>
          )}
        </div>

        {isLoading && <span className="muted" style={{ marginLeft: 10 }}>計算中…</span>}
        {error && <div className="banner-warn">錯誤：{error}</div>}
      </div>

      <StrategyDescription mode={mode} />

      <LookupCard universe={universe} />

      {mode === 'momentum' && momentum && (
        <MomentumTable data={momentum} variant="momentum" tagGroup={tagGroup} tagL3={tagL3} />
      )}
      {mode === 'core' && core && (
        <CoreTable data={core} variant="value" tagGroup={tagGroup} tagL3={tagL3} />
      )}
      {mode === 'growth' && growth && (
        <CoreTable data={growth} variant="growth" tagGroup={tagGroup} tagL3={tagL3} />
      )}
      {mode === 'breakout' && breakout && (
        <MomentumTable data={breakout} variant="breakout" tagGroup={tagGroup} tagL3={tagL3} />
      )}
      {mode === 'emerging' && emerging && (
        <CoreTable data={emerging} variant="growth" tagGroup={tagGroup} tagL3={tagL3} />
      )}
    </>
  )
}
