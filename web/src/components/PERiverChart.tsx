import {
  Area,
  CartesianGrid,
  ComposedChart,
  Label,
  Legend,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { PERiverCliff, PERiverMode, PERiverPoint } from '../api'

type Props = {
  multipliers: { p10: number; p25: number; p50: number; p75: number; p90: number }
  days: PERiverPoint[]
  cliffs: PERiverCliff[]
  mode: PERiverMode
}

// 由下至上：藍(超低估)→綠→黃→紅(超高估)
const BAND_COLORS = {
  cheap: '#3b82f6',   // p10–p25
  low: '#22c55e',     // p25–p50
  high: '#eab308',    // p50–p75
  expensive: '#ef4444', // p75–p90
}

function fmt(n: number | null | undefined, digits = 2): string {
  if (n == null) return '—'
  return n.toFixed(digits)
}

export default function PERiverChart({ multipliers, days, cliffs, mode }: Props) {
  const valuationLabel = mode === 'pbr' ? 'P/B' : 'PER'
  const denomLabel = mode === 'pbr' ? 'BPS' : (mode === 'operating' ? 'TTM 營業 EPS' : 'TTM EPS')
  const multUnit = mode === 'pbr' ? 'x' : 'x'
  const valDigits = mode === 'pbr' ? 2 : 1

  function CustomTooltip(props: any) {
    const { active, payload, label } = props
    if (!active || !payload || payload.length === 0) return null
    const point = payload[0]?.payload as
      | {
          date: string
          close: number | null
          per: number | null
          p10: number | null
          p25: number | null
          p50: number | null
          p75: number | null
          p90: number | null
        }
      | undefined
    if (!point) return null
    const close = point.close
    let zone: string = '—'
    let zoneColor = '#8a93a4'
    if (
      close != null &&
      point.p10 != null && point.p25 != null && point.p50 != null &&
      point.p75 != null && point.p90 != null
    ) {
      if (close < point.p10) { zone = '超低估（< P10）'; zoneColor = '#60a5fa' }
      else if (close < point.p25) { zone = '低估（P10–P25）'; zoneColor = BAND_COLORS.cheap }
      else if (close < point.p50) { zone = '合理偏低（P25–P50）'; zoneColor = BAND_COLORS.low }
      else if (close < point.p75) { zone = '合理偏高（P50–P75）'; zoneColor = BAND_COLORS.high }
      else if (close < point.p90) { zone = '高估（P75–P90）'; zoneColor = BAND_COLORS.expensive }
      else { zone = '超高估（> P90）'; zoneColor = '#f87171' }
    }
    return (
      <div style={{
        background: '#181b22',
        border: '1px solid #2a2f3a',
        fontSize: 12,
        padding: '8px 12px',
        lineHeight: 1.7,
        minWidth: 'min(180px, 80vw)',
      }}>
        <div style={{ color: '#8a93a4', marginBottom: 4 }}>{label}</div>
        <div>收盤：<b style={{ color: '#e6e8ec' }}>{fmt(close)}</b>　{valuationLabel}：{fmt(point.per, valDigits)}</div>
        <div style={{ marginTop: 4, color: zoneColor, fontWeight: 600 }}>{zone}</div>
        <div style={{ marginTop: 6, color: '#8a93a4', fontSize: 11 }}>
          P90 {fmt(point.p90, valDigits)}　P75 {fmt(point.p75, valDigits)}　P50 {fmt(point.p50, valDigits)}　P25 {fmt(point.p25, valDigits)}　P10 {fmt(point.p10, valDigits)}
        </div>
      </div>
    )
  }
  // 把每點拆成 5 個 absolute band 值 (p10..p90)，以及四個 stacked diffs (b_cheap..b_expensive)
  // stacked Area 要的是「增量」：底 = p10，再依序疊 p25-p10、p50-p25、p75-p50、p90-p75。
  const chartData = days.map((d) => {
    const L = d.lines
    if (!L) {
      return {
        date: d.date,
        close: d.close,
        per: d.per,
        base: null,
        b_cheap: null,
        b_low: null,
        b_high: null,
        b_expensive: null,
        p10: null, p25: null, p50: null, p75: null, p90: null,
      }
    }
    return {
      date: d.date,
      close: d.close,
      per: d.per,
      base: L.p10,
      b_cheap: L.p25 - L.p10,
      b_low: L.p50 - L.p25,
      b_high: L.p75 - L.p50,
      b_expensive: L.p90 - L.p75,
      p10: L.p10, p25: L.p25, p50: L.p50, p75: L.p75, p90: L.p90,
    }
  })

  // Y 軸範圍：用 close + p10..p90 共同 min/max；給 +-8% buffer
  const ys: number[] = []
  for (const d of chartData) {
    if (d.close != null) ys.push(d.close)
    if (d.p10 != null) ys.push(d.p10)
    if (d.p90 != null) ys.push(d.p90)
  }
  const yMin = ys.length ? Math.min(...ys) : 0
  const yMax = ys.length ? Math.max(...ys) : 1
  const span = yMax - yMin || 1
  const yDomain: [number, number] = [
    Math.max(0, yMin - span * 0.08),
    yMax + span * 0.08,
  ]

  return (
    <div style={{ width: '100%', height: 380 }}>
      <ResponsiveContainer>
        <ComposedChart data={chartData} margin={{ top: 10, right: 20, bottom: 10, left: 10 }}>
          <CartesianGrid stroke="#2a2f3a" strokeDasharray="3 3" />
          <XAxis dataKey="date" stroke="#8a93a4" minTickGap={40} />
          <YAxis
            domain={yDomain}
            stroke="#8a93a4"
            tickFormatter={(v) => v.toFixed(0)}
          />
          <Tooltip content={<CustomTooltip />} />
          <Legend wrapperStyle={{ fontSize: 12 }} />

          {/* TTM EPS 公告階梯：用 ReferenceLine 標出公告日 */}
          {cliffs.map((c) => {
            const up = c.jump_pct >= 0
            const stroke = up ? '#94a3b8' : '#f59e0b'
            return (
              <ReferenceLine
                key={c.date}
                x={c.date}
                stroke={stroke}
                strokeDasharray="3 3"
                strokeOpacity={0.7}
                ifOverflow="extendDomain"
              >
                <Label
                  value={`${c.season} ${up ? '+' : ''}${c.jump_pct.toFixed(0)}%`}
                  position="insideTopRight"
                  fontSize={10}
                  fill={stroke}
                  offset={6}
                />
              </ReferenceLine>
            )
          })}

          {/* 底層 base = P10：透明，只用來把後面的 stacked diff 撐起來 */}
          <Area
            type="monotone"
            dataKey="base"
            stackId="river"
            stroke="none"
            fill="transparent"
            fillOpacity={0}
            isAnimationActive={false}
            legendType="none"
          />
          <Area
            type="monotone"
            dataKey="b_cheap"
            stackId="river"
            name="P10–P25 低估"
            stroke={BAND_COLORS.cheap}
            strokeWidth={0.5}
            fill={BAND_COLORS.cheap}
            fillOpacity={0.35}
            isAnimationActive={false}
          />
          <Area
            type="monotone"
            dataKey="b_low"
            stackId="river"
            name="P25–P50 合理偏低"
            stroke={BAND_COLORS.low}
            strokeWidth={0.5}
            fill={BAND_COLORS.low}
            fillOpacity={0.35}
            isAnimationActive={false}
          />
          <Area
            type="monotone"
            dataKey="b_high"
            stackId="river"
            name="P50–P75 合理偏高"
            stroke={BAND_COLORS.high}
            strokeWidth={0.5}
            fill={BAND_COLORS.high}
            fillOpacity={0.35}
            isAnimationActive={false}
          />
          <Area
            type="monotone"
            dataKey="b_expensive"
            stackId="river"
            name="P75–P90 高估"
            stroke={BAND_COLORS.expensive}
            strokeWidth={0.5}
            fill={BAND_COLORS.expensive}
            fillOpacity={0.35}
            isAnimationActive={false}
          />

          {/* 收盤線疊在最上層 */}
          <Line
            type="monotone"
            dataKey="close"
            name="收盤"
            stroke="#e6e8ec"
            strokeWidth={2}
            dot={false}
            isAnimationActive={false}
            connectNulls
          />
        </ComposedChart>
      </ResponsiveContainer>
      <div className="muted" style={{ fontSize: 11, marginTop: 6, lineHeight: 1.6 }}>
        通道乘數（自身近 5 年 {valuationLabel} 分位）：
        P10 <b style={{ color: BAND_COLORS.cheap }}>{multipliers.p10.toFixed(valDigits)}{multUnit}</b>　·
        P25 {multipliers.p25.toFixed(valDigits)}{multUnit}　·
        P50 <b>{multipliers.p50.toFixed(valDigits)}{multUnit}</b>　·
        P75 {multipliers.p75.toFixed(valDigits)}{multUnit}　·
        P90 <b style={{ color: BAND_COLORS.expensive }}>{multipliers.p90.toFixed(valDigits)}{multUnit}</b>
        　│　河道 = {denomLabel} × 乘數
        {mode === 'pbr' ? '；BPS = close ÷ pbr。' : '，由 close ÷ ' + valuationLabel + ' 反推；虧損期河道中斷。'}
      </div>
    </div>
  )
}
