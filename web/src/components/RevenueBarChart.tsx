import { useMemo } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  LabelList,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

type Item = {
  year: number
  month: number
  revenue: number
  yoy: number | null
  mom: number | null
}

type Props = {
  data: Item[]
}

// 台股慣例：紅 = 上漲 / 綠 = 下跌
const POS = '#ff5c5c'
const NEG = '#4ade80'
const MUTED = '#8a93a4'
const ACCENT = '#5aa9ff'

function fmtRevB(v: number): string {
  return (v / 1e9).toFixed(2) + 'B'
}

function fmtPct(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  return `${v >= 0 ? '+' : ''}${v.toFixed(1)}%`
}

type ChartItem = Item & { label: string }

function CustomTooltip(props: any) {
  const { active, payload, label } = props
  if (!active || !payload || payload.length === 0) return null
  const d = payload[0].payload as ChartItem
  const yoyColor = d.yoy === null ? MUTED : d.yoy >= 0 ? POS : NEG
  const momColor = d.mom === null ? MUTED : d.mom >= 0 ? POS : NEG
  return (
    <div
      style={{
        background: '#181b22',
        border: '1px solid #2a2f3a',
        fontSize: 12,
        padding: '8px 12px',
        lineHeight: 1.6,
      }}
    >
      <div style={{ color: MUTED, marginBottom: 4 }}>{label}</div>
      <div>營收：{fmtRevB(d.revenue)}</div>
      <div style={{ color: MUTED, fontSize: 11 }}>
        ({d.revenue.toLocaleString()} 元)
      </div>
      <div style={{ color: yoyColor }}>YoY：{fmtPct(d.yoy)}</div>
      <div style={{ color: momColor }}>MoM：{fmtPct(d.mom)}</div>
    </div>
  )
}

export default function RevenueBarChart({ data }: Props) {
  const chartData: ChartItem[] = useMemo(() => {
    const sorted = [...data].sort(
      (a, b) => a.year - b.year || a.month - b.month,
    )
    return sorted.map((d) => ({
      ...d,
      label: `${d.year}-${String(d.month).padStart(2, '0')}`,
    }))
  }, [data])

  // closure：custom tick 從 label → yoy 反查
  const yoyByLabel = useMemo(() => {
    const m = new Map<string, number | null>()
    for (const r of chartData) m.set(r.label, r.yoy)
    return m
  }, [chartData])

  const MonthYoYTick = (props: any) => {
    const { x, y, payload } = props
    const yoy = yoyByLabel.get(payload.value)
    const yoyColor =
      yoy === null || yoy === undefined ? MUTED : yoy >= 0 ? POS : NEG
    return (
      <g transform={`translate(${x},${y})`}>
        <text x={0} y={0} dy={14} textAnchor="middle" fill={MUTED} fontSize={11}>
          {payload.value}
        </text>
        {yoy !== null && yoy !== undefined && (
          <text
            x={0}
            y={0}
            dy={28}
            textAnchor="middle"
            fill={yoyColor}
            fontSize={11}
            fontWeight={600}
          >
            {fmtPct(yoy)}
          </text>
        )}
      </g>
    )
  }

  return (
    <div style={{ width: '100%', height: 280 }}>
      <ResponsiveContainer>
        <BarChart
          data={chartData}
          margin={{ top: 25, right: 20, bottom: 35, left: 10 }}
        >
          <CartesianGrid stroke="#2a2f3a" strokeDasharray="3 3" vertical={false} />
          <XAxis
            dataKey="label"
            stroke={MUTED}
            tick={MonthYoYTick}
            interval={0}
            height={50}
          />
          <YAxis
            stroke={MUTED}
            tickFormatter={(v) => `${(v / 1e9).toFixed(0)}B`}
          />
          <Tooltip content={<CustomTooltip />} cursor={{ fill: '#2a2f3a40' }} />
          <Bar dataKey="revenue" fill={ACCENT} radius={[2, 2, 0, 0]}>
            <LabelList
              dataKey="revenue"
              position="top"
              formatter={(v: number) => fmtRevB(v)}
              style={{ fill: '#e6e8ec', fontSize: 11, fontWeight: 500 }}
            />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}
