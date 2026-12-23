import { useMemo } from 'react'
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

type Metric = { key: string; label: string; values: (number | null)[] }

type Props = {
  quarters: string[]   // ['2024-09-30', '2024-12-31', ...]
  metrics: Metric[]    // 含 Revenue / GrossProfit / OperatingIncome / IncomeAfterTaxes / EPS
  margins: Metric[]    // 含 GrossProfit / OperatingIncome / IncomeAfterTaxes（已是 %）
}

const MUTED = '#8a93a4'
const ACCENT = '#5aa9ff'
const COLOR_GROSS = '#a78bfa'   // 毛利率：紫
const COLOR_OP = '#f0b429'      // 營業利益率：黃
const COLOR_NET = '#14b8a6'     // 淨利率：teal

function quarterLabel(qe: string): string {
  // '2024-09-30' → '24Q3'
  const [yyyy, mm] = qe.split('-')
  const y = yyyy.slice(2)
  const q = (() => {
    const m = parseInt(mm, 10)
    if (m === 3) return 'Q1'
    if (m === 6) return 'Q2'
    if (m === 9) return 'Q3'
    if (m === 12) return 'Q4'
    return `M${m}`
  })()
  return `${y}${q}`
}

function fmtBillion(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  return (v / 1e9).toFixed(2) + 'B'
}

function fmtPct(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  return v.toFixed(1) + '%'
}

type Row = {
  label: string
  revenue: number | null
  grossProfit: number | null
  operatingIncome: number | null
  netIncome: number | null
  eps: number | null
  grossMargin: number | null
  operatingMargin: number | null
  netMargin: number | null
}

function CustomTooltip(props: any) {
  const { active, payload, label } = props
  if (!active || !payload || payload.length === 0) return null
  const d = payload[0].payload as Row
  return (
    <div
      style={{
        background: '#181b22',
        border: '1px solid #2a2f3a',
        fontSize: 12,
        padding: '8px 12px',
        lineHeight: 1.7,
      }}
    >
      <div style={{ color: MUTED, marginBottom: 4 }}>{label}</div>
      <div>營收：{fmtBillion(d.revenue)}</div>
      <div style={{ color: COLOR_GROSS }}>
        毛利：{fmtBillion(d.grossProfit)}（毛利率 {fmtPct(d.grossMargin)}）
      </div>
      <div style={{ color: COLOR_OP }}>
        營業利益：{fmtBillion(d.operatingIncome)}（{fmtPct(d.operatingMargin)}）
      </div>
      <div style={{ color: COLOR_NET }}>
        稅後淨利：{fmtBillion(d.netIncome)}（淨利率 {fmtPct(d.netMargin)}）
      </div>
      <div style={{ color: MUTED, fontSize: 11, marginTop: 2 }}>
        EPS：{d.eps === null || d.eps === undefined ? '—' : d.eps.toFixed(2)} 元
      </div>
    </div>
  )
}

export default function QuarterlyFinancialsChart({ quarters, metrics, margins }: Props) {
  const rows: Row[] = useMemo(() => {
    const get = (xs: Metric[], key: string) =>
      xs.find((m) => m.key === key)?.values ?? quarters.map(() => null)
    const rev = get(metrics, 'Revenue')
    const gp = get(metrics, 'GrossProfit')
    const op = get(metrics, 'OperatingIncome')
    const ni = get(metrics, 'IncomeAfterTaxes')
    const eps = get(metrics, 'EPS')
    const gm = get(margins, 'GrossProfit')
    const om = get(margins, 'OperatingIncome')
    const nm = get(margins, 'IncomeAfterTaxes')
    return quarters.map((q, i) => ({
      label: quarterLabel(q),
      revenue: rev[i],
      grossProfit: gp[i],
      operatingIncome: op[i],
      netIncome: ni[i],
      eps: eps[i],
      grossMargin: gm[i],
      operatingMargin: om[i],
      netMargin: nm[i],
    }))
  }, [quarters, metrics, margins])

  return (
    <div style={{ width: '100%', height: 320 }}>
      <ResponsiveContainer>
        <ComposedChart data={rows} margin={{ top: 10, right: 20, bottom: 10, left: 10 }}>
          <CartesianGrid stroke="#2a2f3a" strokeDasharray="3 3" />
          <XAxis dataKey="label" stroke={MUTED} />
          <YAxis
            yAxisId="rev"
            stroke={MUTED}
            tickFormatter={(v) => `${(v / 1e9).toFixed(0)}B`}
          />
          <YAxis
            yAxisId="margin"
            orientation="right"
            stroke={MUTED}
            tickFormatter={(v) => `${v.toFixed(0)}%`}
            domain={[(dataMin: number) => Math.min(0, Math.floor(dataMin / 10) * 10), 'auto']}
          />
          <Tooltip content={<CustomTooltip />} />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <Bar
            yAxisId="rev"
            dataKey="revenue"
            name="營收"
            fill={ACCENT}
            fillOpacity={0.7}
            radius={[2, 2, 0, 0]}
          />
          <Line
            yAxisId="margin"
            type="monotone"
            dataKey="grossMargin"
            name="毛利率"
            stroke={COLOR_GROSS}
            strokeWidth={1.6}
            dot={{ r: 2.5 }}
            connectNulls
          />
          <Line
            yAxisId="margin"
            type="monotone"
            dataKey="operatingMargin"
            name="營業利益率"
            stroke={COLOR_OP}
            strokeWidth={1.6}
            dot={{ r: 2.5 }}
            connectNulls
          />
          <Line
            yAxisId="margin"
            type="monotone"
            dataKey="netMargin"
            name="淨利率"
            stroke={COLOR_NET}
            strokeWidth={2}
            dot={{ r: 3 }}
            connectNulls
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  )
}
