import { useState } from 'react'
import {
  Bar, CartesianGrid, Cell, ComposedChart, LabelList, Line, ReferenceLine,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { StockDashboardRow } from '../api'

// 股價 vs 月營收 vs 季財報「三層聯動」chart。原本內嵌在 StockDashboardPage（戰情
// 看板），2026-06 抽成共用元件，個股頁也用它取代舊的「營收 YoY × 股價」2 層圖。
// 自帶 hoveredLayer state（解決 syncId 把 active 廣播到 3 層、tooltip 重複的問題）。

const COLOR = {
  close: '#5aa9ff',
  ma3: '#a78bfa',
  ma12: '#f0b429',
  gm: '#a78bfa',
  om: '#f0b429',
  npm: '#14b8a6',
  // 台股慣例：紅 = 上漲 / 綠 = 下跌
  positive: '#ff5c5c',
  negative: '#4ade80',
  muted: 'var(--muted, #8a93a4)',
}
const SYNC_ID = 'stock-dashboard'

function fmtPrice(v: number | null | undefined) {
  return v == null ? '—' : v.toFixed(0)
}
function fmtSignedPct(v: number | null | undefined, d = 1) {
  if (v == null) return '—'
  return (v > 0 ? '+' : '') + v.toFixed(d) + '%'
}
function fmtBillion(v: number | null | undefined) {
  if (v == null) return '—'
  if (v >= 10000) return (v / 10000).toFixed(2) + '兆'
  return v.toFixed(0) + '億'
}
function fmtMonth(date: string): string {
  if (!date) return ''
  return date.slice(2) // "26-05"
}

export default function StockDashboardChart({
  rows,
  isFinancial,
}: {
  rows: StockDashboardRow[]
  isFinancial: boolean
}) {
  const [hoveredLayer, setHoveredLayer] = useState<number | null>(null)

  return (
    <div style={{ position: 'relative' }}>
      {/* 第 1 層: 股價 + MA3 + MA12 */}
      <div style={{ marginBottom: 8 }}
        onMouseEnter={() => setHoveredLayer(1)}
        onMouseLeave={() => setHoveredLayer(null)}>
        <ResponsiveContainer width="100%" height={220}>
          <ComposedChart data={rows} syncId={SYNC_ID} margin={{ top: 5, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
            <XAxis dataKey="date" stroke={COLOR.muted} fontSize={10} tickFormatter={fmtMonth} interval="preserveStartEnd" />
            <YAxis stroke={COLOR.muted} fontSize={10} domain={['auto', 'auto']} width={50} />
            <Tooltip
              content={(props: any) => <UnifiedTooltip {...props} myLayer={1} hoveredLayer={hoveredLayer} isFinancial={isFinancial} />}
              wrapperStyle={{ pointerEvents: 'none', zIndex: 30 }}
              allowEscapeViewBox={{ x: true, y: true }}
              isAnimationActive={false}
              cursor={{ stroke: COLOR.muted, strokeWidth: 1, strokeDasharray: '3 3' }}
            />
            <Line type="monotone" dataKey="month_end_close" stroke={COLOR.close} strokeWidth={2.2} dot={false} name="收盤" isAnimationActive={false} />
            <Line type="monotone" dataKey="ma3" stroke={COLOR.ma3} strokeWidth={1} dot={false} name="季均" isAnimationActive={false} />
            <Line type="monotone" dataKey="ma12" stroke={COLOR.ma12} strokeWidth={1} dot={false} name="年均" isAnimationActive={false} />
          </ComposedChart>
        </ResponsiveContainer>
        <LegendStrip items={[
          { color: COLOR.close, label: '月底收盤', bold: true },
          { color: COLOR.ma3, label: '季均 (MA3)' },
          { color: COLOR.ma12, label: '年均 (MA12)' },
        ]} />
      </div>

      {/* 第 2 層: 營收 YoY% 柱狀（正紅往上、負綠往下） */}
      <div style={{ marginBottom: 8 }}
        onMouseEnter={() => setHoveredLayer(2)}
        onMouseLeave={() => setHoveredLayer(null)}>
        <ResponsiveContainer width="100%" height={180}>
          <ComposedChart data={rows} syncId={SYNC_ID} margin={{ top: 18, right: 16, left: 0, bottom: 18 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
            <XAxis dataKey="date" stroke={COLOR.muted} fontSize={10} tickFormatter={fmtMonth} interval="preserveStartEnd" />
            <YAxis stroke={COLOR.muted} fontSize={10} domain={['auto', 'auto']} width={50} tickFormatter={(v: number) => `${v}%`} />
            <Tooltip
              content={(props: any) => <UnifiedTooltip {...props} myLayer={2} hoveredLayer={hoveredLayer} isFinancial={isFinancial} />}
              wrapperStyle={{ pointerEvents: 'none', zIndex: 30 }}
              allowEscapeViewBox={{ x: true, y: true }}
              isAnimationActive={false}
              cursor={{ fill: 'rgba(90,169,255,0.08)' }}
            />
            <ReferenceLine y={0} stroke="#3a3f4a" />
            <Bar dataKey="yoy_3m_pct" name="YoY (%)" isAnimationActive={false}>
              {rows.map((r, i) => (
                <Cell key={i} fill={r.yoy_3m_pct == null ? COLOR.muted : r.yoy_3m_pct >= 0 ? COLOR.positive : COLOR.negative} />
              ))}
              <LabelList dataKey="yoy_3m_pct" content={(p: any) => {
                const v = p.value
                if (v == null) return null
                const positive = v >= 0
                const labelY = positive ? p.y - 4 : p.y + p.height + 4
                return (
                  <text x={p.x + p.width / 2} y={labelY} textAnchor="middle" fontSize={10}
                    dominantBaseline={positive ? 'alphabetic' : 'hanging'}
                    fill={positive ? COLOR.positive : '#dde2eb'} fontWeight={600}>
                    {fmtSignedPct(v, 0)}
                  </text>
                )
              }} />
            </Bar>
          </ComposedChart>
        </ResponsiveContainer>
        <LegendStrip items={[
          { color: COLOR.positive, label: '營收 YoY > 0', bold: true },
          { color: COLOR.negative, label: '營收 YoY < 0', bold: true },
        ]} />
      </div>

      {/* 第 3 層: 季三率折線 + EPS 文字列 */}
      <div
        onMouseEnter={() => setHoveredLayer(3)}
        onMouseLeave={() => setHoveredLayer(null)}>
        <ResponsiveContainer width="100%" height={180}>
          <ComposedChart data={rows} syncId={SYNC_ID} margin={{ top: 5, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
            <XAxis dataKey="date" stroke={COLOR.muted} fontSize={10} tickFormatter={fmtMonth} interval="preserveStartEnd" />
            <YAxis stroke={COLOR.muted} fontSize={10} width={50}
              domain={[0, (dataMax: number) => Math.max(dataMax * 1.2, 50)]}
              tickFormatter={(v: number) => `${v}%`} />
            <Tooltip
              content={(props: any) => <UnifiedTooltip {...props} myLayer={3} hoveredLayer={hoveredLayer} isFinancial={isFinancial} />}
              wrapperStyle={{ pointerEvents: 'none', zIndex: 30 }}
              allowEscapeViewBox={{ x: true, y: true }}
              isAnimationActive={false}
              cursor={{ stroke: COLOR.muted, strokeWidth: 1, strokeDasharray: '3 3' }}
            />
            <ReferenceLine y={0} stroke="#2a2f3a" />
            {!isFinancial && (
              <Line type="stepAfter" dataKey="latest_quarter_gm" stroke={COLOR.gm} strokeWidth={1.5} dot={false} name="毛利率" connectNulls={true} isAnimationActive={false} />
            )}
            {!isFinancial && (
              <Line type="stepAfter" dataKey="latest_quarter_om" stroke={COLOR.om} strokeWidth={1.5} dot={false} name="營益率" connectNulls={true} isAnimationActive={false} />
            )}
            {!isFinancial && (
              <Line type="stepAfter" dataKey="latest_quarter_npm" stroke={COLOR.npm} strokeWidth={1.5} dot={false} name="淨利率" connectNulls={true} isAnimationActive={false} />
            )}
            {!isFinancial && (
              <Line type="monotone" dataKey="quarterly_gm" stroke="transparent" dot={{ r: 3, fill: COLOR.gm }} isAnimationActive={false} legendType="none">
                <LabelList dataKey="quarterly_gm" content={(p: any) => p.value == null ? null : (
                  <text x={p.x} y={p.y - 8} textAnchor="middle" fontSize={9} fill={COLOR.gm}>{`${p.value}%`}</text>
                )} />
              </Line>
            )}
            {!isFinancial && (
              <Line type="monotone" dataKey="quarterly_om" stroke="transparent" dot={{ r: 3, fill: COLOR.om }} isAnimationActive={false} legendType="none">
                <LabelList dataKey="quarterly_om" content={(p: any) => p.value == null ? null : (
                  <text x={p.x} y={p.y - 8} textAnchor="middle" fontSize={9} fill={COLOR.om}>{`${p.value}%`}</text>
                )} />
              </Line>
            )}
            {!isFinancial && (
              <Line type="monotone" dataKey="quarterly_npm" stroke="transparent" dot={{ r: 3, fill: COLOR.npm }} isAnimationActive={false} legendType="none">
                <LabelList dataKey="quarterly_npm" content={(p: any) => p.value == null ? null : (
                  <text x={p.x} y={p.y - 8} textAnchor="middle" fontSize={9} fill={COLOR.npm}>{`${p.value}%`}</text>
                )} />
              </Line>
            )}
          </ComposedChart>
        </ResponsiveContainer>
        {isFinancial ? (
          <div className="muted" style={{ fontSize: 11, paddingLeft: 50, marginTop: 4 }}>
            金融業損益結構與工業不同（無毛利/營業利益、Revenue 為利息淨收益等），三率不可比，僅顯 EPS。
          </div>
        ) : (
          <LegendStrip items={[
            { color: COLOR.gm, label: '毛利率' },
            { color: COLOR.om, label: '營益率' },
            { color: COLOR.npm, label: '淨利率' },
          ]} />
        )}
        <DataLabelRow
          rows={rows}
          getValue={r => r.quarterly_eps}
          format={v => v == null ? '' : `${v.toFixed(2)}`}
          colorRule={() => COLOR.close}
          label="EPS"
        />
      </div>
    </div>
  )
}

function DataLabelRow({
  rows, getValue, format, colorRule, label,
}: {
  rows: StockDashboardRow[]
  getValue: (r: StockDashboardRow) => number | null
  format: (v: number | null) => string
  colorRule: (v: number | null) => string
  label: string
}) {
  return (
    <div style={{
      display: 'grid',
      gridTemplateColumns: `35px repeat(${rows.length}, 1fr) 16px`,
      fontSize: 10,
      lineHeight: 1.4,
      marginTop: -4,
      paddingLeft: 16,
      paddingRight: 4,
      color: COLOR.muted,
    }}>
      <div style={{ textAlign: 'right', paddingRight: 6 }}>{label}</div>
      {rows.map((r, i) => {
        const v = getValue(r)
        return (
          <div key={i} style={{ textAlign: 'center', color: colorRule(v), fontVariantNumeric: 'tabular-nums' }}>
            {format(v)}
          </div>
        )
      })}
      <div></div>
    </div>
  )
}

function LegendStrip({ items }: { items: { color: string; label: string; bold?: boolean }[] }) {
  return (
    <div style={{ display: 'flex', gap: 16, fontSize: 11, color: COLOR.muted, paddingLeft: 50, marginTop: 4 }}>
      {items.map(i => (
        <span key={i.label} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          <span style={{ width: 10, height: 10, background: i.color, display: 'inline-block', borderRadius: 2 }} />
          <span style={{ color: 'var(--fg)', fontWeight: i.bold ? 600 : 400 }}>{i.label}</span>
        </span>
      ))}
    </div>
  )
}

function UnifiedTooltip({ active, payload, isFinancial, myLayer, hoveredLayer }: any) {
  if (!active || !payload?.length) return null
  if (myLayer != null && myLayer !== hoveredLayer) return null
  const r: StockDashboardRow = payload[0]?.payload
  if (!r) return null

  const box: React.CSSProperties = {
    background: 'rgba(17, 20, 26, 0.96)',
    border: '1px solid #2a2f3a',
    padding: '6px 10px',
    fontSize: 11,
    color: 'var(--fg, #dde2eb)',
    lineHeight: 1.55,
    borderRadius: 4,
    minWidth: 'min(240px, 80vw)',
    maxWidth: 'min(300px, 88vw)',
    boxShadow: '0 4px 16px rgba(0,0,0,0.4)',
  }
  const lab: React.CSSProperties = { color: COLOR.muted, marginRight: 6 }

  const qLabel = r.latest_quarter_label ?? '—'
  const gm = isFinancial ? '不適用' : (r.latest_quarter_gm == null ? '—' : `${r.latest_quarter_gm}%`)
  const om = isFinancial ? '不適用' : (r.latest_quarter_om == null ? '—' : `${r.latest_quarter_om}%`)
  const npm = isFinancial ? '不適用' : (r.latest_quarter_npm == null ? '—' : `${r.latest_quarter_npm}%`)
  const eps = r.latest_quarter_eps == null ? '—' : r.latest_quarter_eps.toFixed(2)

  return (
    <div style={box}>
      <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 4 }}>{r.date}</div>
      <div>
        <span style={lab}>📈 股價</span>
        <strong>{fmtPrice(r.month_end_close)}</strong>
        <span style={{ color: COLOR.muted, marginLeft: 8 }}>
          MA3 {fmtPrice(r.ma3)} / MA12 {fmtPrice(r.ma12)}
        </span>
      </div>
      <div>
        <span style={lab}>📊 營收</span>
        <strong>{fmtBillion(r.monthly_revenue_b)}</strong>
        {r.yoy_3m_pct != null && (
          <span style={{ color: r.yoy_3m_pct >= 0 ? COLOR.positive : COLOR.negative, marginLeft: 8 }}>
            YoY {fmtSignedPct(r.yoy_3m_pct)}
          </span>
        )}
        {r.mom_pct != null && (
          <span style={{ color: COLOR.muted, marginLeft: 8 }}>
            MoM {fmtSignedPct(r.mom_pct)}
          </span>
        )}
      </div>
      <div>
        <span style={lab}>💎 體質</span>
        <span style={{ color: COLOR.muted }}>{qLabel} (最近一季)</span>
      </div>
      <div style={{ paddingLeft: 16, color: COLOR.muted }}>
        GM <strong style={{ color: 'var(--fg)' }}>{gm}</strong>
        {' / '}OM <strong style={{ color: 'var(--fg)' }}>{om}</strong>
        {' / '}NPM <strong style={{ color: 'var(--fg)' }}>{npm}</strong>
        {' / '}EPS <strong style={{ color: 'var(--fg)' }}>{eps}</strong>
        {/* 業外佔稅前：NPM 跟 OM 的落差從哪來；> 30% 跟 NonOpBadge spike 同門檻 */}
        {!isFinancial && r.latest_quarter_nonop_pct != null && (
          <>
            {' / '}業外{' '}
            <strong style={{ color: r.latest_quarter_nonop_pct > 30 ? COLOR.negative : 'var(--fg)' }}>
              {r.latest_quarter_nonop_pct > 100 ? '>100' : r.latest_quarter_nonop_pct}%
            </strong>
          </>
        )}
      </div>
      <div>
        <span style={lab}>💰 估值</span>
        <strong>PER {r.month_end_per == null ? '—' : r.month_end_per.toFixed(1)}</strong>
        <span style={{ color: COLOR.muted, marginLeft: 8 }}>
          PBR {r.month_end_pbr == null ? '—' : r.month_end_pbr.toFixed(2)}
        </span>
      </div>
    </div>
  )
}
