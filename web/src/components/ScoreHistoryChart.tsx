import { useMemo, useState } from 'react'
import {
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { PicksMode, PicksScoreSnapshot, StockScoreHistoryResponse } from '../api'

const MODE_LABEL: Record<PicksMode, string> = {
  momentum: '波段回檔',
  core_value: '核心價值',
  core_growth: '核心成長',
  breakout: '強勢創高',
}

const COLOR = {
  total: '#5aa9ff',
  fundamental: '#a78bfa',
  valuation: '#14b8a6',
  technical: '#f0b429',
  chips: '#ec4899',
}

const TAG_COLOR: Record<string, string> = {
  strong: '#2ecc71',
  watch: '#f0b429',
  ref: '#8a93a4',
}

/**
 * 個股 4 模式評分歷史趨勢圖。Tabs 切換模式，每模式一張 LineChart：
 *   - 總分 (粗藍線) + 4 維度 (細彩色線)
 *   - 底部 tag bar (strong=綠 / watch=黃 / ref=灰)
 *   - Hover tooltip 看全 breakdown
 */
export default function ScoreHistoryChart({ data }: { data: StockScoreHistoryResponse }) {
  const [mode, setMode] = useState<PicksMode>('momentum')

  // 點選 tab 時自動跳到第一個有資料的 mode
  const modesWithData = useMemo(
    () => (Object.keys(data.series) as PicksMode[]).filter(m => data.series[m].length > 0),
    [data.series],
  )
  const activeMode = modesWithData.includes(mode) ? mode : (modesWithData[0] ?? mode)

  const series = data.series[activeMode] ?? []
  const points = useMemo(() => series.map(p => ({
    date: p.snapshot_date.slice(5), // MM-DD
    total: p.total,
    fundamental: p.fundamental,
    valuation: p.valuation,
    technical: p.technical,
    chips: p.chips,
    peer_bonus: p.peer_bonus,
    chips_bonus: p.chips_bonus,
    tag: p.tag,
    tag_base: p.tag_base,
    in_universe: p.in_universe,
  })), [series])

  if (modesWithData.length === 0) {
    return (
      <div className="muted" style={{ fontSize: 13, padding: '12px 4px' }}>
        本檔近 {data.days} 天沒有評分快照。snapshot 範圍 = watchlist ∪ 4 模式 Top 30 ∪
        strong overflow；要進入此範圍才會被每日紀錄。
      </div>
    )
  }

  // tag 顏色 band 用 reference area (一段一段)
  // simplified: 在 tooltip 顯示就好（畫 area 會擋住 line 視覺）
  return (
    <div>
      <div style={{ display: 'flex', gap: 6, marginBottom: 10, flexWrap: 'wrap' }}>
        {(Object.keys(data.series) as PicksMode[]).map(m => {
          const has = data.series[m].length > 0
          return (
            <button
              key={m}
              onClick={() => setMode(m)}
              disabled={!has}
              className={activeMode === m ? '' : 'ghost'}
              style={{
                padding: '3px 12px', fontSize: 12,
                opacity: has ? 1 : 0.4,
                cursor: has ? 'pointer' : 'not-allowed',
              }}
              title={has ? '' : '此模式無快照（不在 snapshot scope 範圍）'}
            >
              {MODE_LABEL[m]} {has && `(${data.series[m].length})`}
            </button>
          )
        })}
      </div>

      <ResponsiveContainer width="100%" height={280}>
        <ComposedChart data={points} margin={{ top: 5, right: 16, left: -10, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
          <XAxis dataKey="date" stroke="#8a93a4" fontSize={11} />
          <YAxis domain={[0, 100]} stroke="#8a93a4" fontSize={11} />
          <Tooltip
            content={(props: any) => {
              if (!props.active || !props.payload?.length) return null
              const p = props.payload[0].payload
              return (
                <div style={{
                  background: '#11141a', border: '1px solid #2a2f3a',
                  padding: '8px 10px', fontSize: 12, color: '#dde2eb',
                }}>
                  <div style={{ marginBottom: 4 }}>
                    <strong>{p.date}</strong>
                    <span style={{
                      marginLeft: 8,
                      color: TAG_COLOR[p.tag] || '#8a93a4',
                      fontWeight: 700,
                    }}>{p.tag ?? '—'}</span>
                    {p.tag_base && p.tag_base !== p.tag && (
                      <span className="muted" style={{ marginLeft: 6, fontSize: 11 }}>
                        (base={p.tag_base}, veto 降級)
                      </span>
                    )}
                    {!p.in_universe && (
                      <span className="muted" style={{ marginLeft: 6, fontSize: 11 }}>(出 universe)</span>
                    )}
                  </div>
                  <div>總分 <strong>{p.total?.toFixed(1) ?? '—'}</strong></div>
                  {p.fundamental != null && <div>基本面 {p.fundamental.toFixed(0)}</div>}
                  {p.valuation != null && <div>估值 {p.valuation.toFixed(0)}</div>}
                  {p.technical != null && <div>技術 {p.technical.toFixed(0)}</div>}
                  {p.chips != null && <div>籌碼 {p.chips.toFixed(0)}</div>}
                  {p.peer_bonus != null && p.peer_bonus > 0 && <div>peer +{p.peer_bonus}</div>}
                  {p.chips_bonus != null && p.chips_bonus > 0 && <div>chips +{p.chips_bonus}</div>}
                </div>
              )
            }}
          />
          <Legend wrapperStyle={{ fontSize: 11 }} />
          <ReferenceLine y={75} stroke="#2ecc71" strokeDasharray="2 4" label={{ value: 'strong 75', position: 'right', fill: '#2ecc71', fontSize: 10 }} />
          <ReferenceLine y={60} stroke="#f0b429" strokeDasharray="2 4" label={{ value: 'watch 60', position: 'right', fill: '#f0b429', fontSize: 10 }} />
          <Line type="monotone" dataKey="total" stroke={COLOR.total} strokeWidth={2.5} dot={{ r: 3 }} name="總分" />
          <Line type="monotone" dataKey="fundamental" stroke={COLOR.fundamental} strokeWidth={1} dot={false} name="基本面" />
          <Line type="monotone" dataKey="valuation" stroke={COLOR.valuation} strokeWidth={1} dot={false} name="估值" />
          <Line type="monotone" dataKey="technical" stroke={COLOR.technical} strokeWidth={1} dot={false} name="技術" />
          <Line type="monotone" dataKey="chips" stroke={COLOR.chips} strokeWidth={1} dot={false} name="籌碼" />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  )
}
