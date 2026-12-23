import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Legend,
  Line,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { ChartResponse } from '../api'
import { useIsMobile } from '../hooks/useIsMobile'

type Props = {
  chart: ChartResponse
  nearSupportPct: number
  /** 哪些 MA 線要顯示，按目前 lookback timeframe 決定（由父層計算傳入） */
  showMAs?: { ma5?: boolean; ma20?: boolean; ma60?: boolean; ma240?: boolean }
}

const MA_COLORS = {
  ma5: '#ff9eb1',   // 週線：粉
  ma20: '#f0b429',  // 月線：黃
  ma60: '#5aa9ff',  // 季線：藍（與收盤同色但較細）
  ma240: '#a78bfa', // 年線：紫
}

function PriceTooltip(props: { active?: boolean; payload?: any[]; label?: string }) {
  const { active, payload, label } = props
  if (!active || !payload || payload.length === 0) return null
  return (
    <div style={{
      background: '#181b22',
      border: '1px solid #2a2f3a',
      fontSize: 12,
      padding: '8px 12px',
      lineHeight: 1.6,
    }}>
      <div style={{ color: '#8a93a4', marginBottom: 4 }}>{label}</div>
      {payload
        .filter((e) => e.value !== null && e.value !== undefined)
        .map((entry, i) => (
          <div key={i} style={{ color: entry.color || '#c7ccd6' }}>
            {entry.name}：{typeof entry.value === 'number' ? entry.value.toFixed(2) : entry.value}
          </div>
        ))}
    </div>
  )
}

function VolumeTooltip(props: { active?: boolean; payload?: any[]; label?: string }) {
  const { active, payload, label } = props
  if (!active || !payload || payload.length === 0) return null
  const entry = payload[0]
  const color = entry.payload?.volumeColor || '#c7ccd6'
  return (
    <div style={{
      background: '#181b22',
      border: '1px solid #2a2f3a',
      fontSize: 12,
      padding: '8px 12px',
      lineHeight: 1.6,
    }}>
      <div style={{ color: '#8a93a4', marginBottom: 4 }}>{label}</div>
      <div style={{ color }}>
        成交量：{fmtVolumeTooltip(entry.value)}
      </div>
    </div>
  )
}

export default function PriceChart({ chart, nearSupportPct, showMAs }: Props) {
  const data = chart.bars.map((b) => ({
    date: b.date,
    close: b.close,
    ma5: b.ma5 ?? null,
    ma20: b.ma20 ?? null,
    ma60: b.ma60 ?? null,
    ma240: b.ma240 ?? null,
    volume: b.volume,
    // 台股慣例：紅 K（收漲）= 紅色、黑 K（收跌）= 綠色，跟美股相反
    volumeColor: b.close >= b.open ? '#ff5c5c' : '#2ecc71',
  }))
  const support = chart.support
  const resistance = chart.resistance ?? chart.high_6m
  const isMobile = useIsMobile()
  const lowBand = support * (1 - nearSupportPct / 100)
  const highBand = support * (1 + nearSupportPct / 100)
  const minY = Math.min(...chart.bars.map((b) => b.low)) * 0.98
  const maxY = Math.max(...chart.bars.map((b) => b.high)) * 1.02
  const showResistance = chart.bars.length > 30  // 短期看支撐就好

  const flags = showMAs ?? { ma5: true, ma20: true, ma60: true, ma240: false }

  // 手機上實測繪圖區只剩容器的 55%（340×260 的容器 → 188×188 的圖），6 個月日線
  // 塞進 188px = 每個交易日 1.5px。被吃掉的寬度是：右側 82px 的支撐/壓力標籤 margin
  // + Y 軸 47px。以下三個調整只在手機生效，桌面（繪圖區佔 87%）維持原樣：
  //   1. 支撐/壓力標籤移進圖內 → right margin 82 → 10
  //   2. Y 軸數字縮寫（2586 → 2.59k）+ 縮字級 + 收窄
  //   3. 圖例縮字級、隱藏 dot icon（原本在手機換兩行吃掉 34px 高）
  // 手機標籤移進圖內時要避開價格線：壓力線在上方 → 標籤壓在線下方（insideBottomRight），
  // 支撐線在下方 → 標籤放線上方（insideTopRight），兩者都落在通常沒有價格的區域。
  // 另外手機省掉小數（「壓力 2510」而非「壓力 2510.00」），省約 20px。
  const supportLabelPos = isMobile ? 'insideTopRight' : 'right'
  const resistLabelPos = isMobile ? 'insideBottomRight' : 'right'
  const fmtLevel = (v: number) => (isMobile ? Math.round(v).toString() : v.toFixed(2))
  const rightMargin = isMobile ? 10 : 82
  const yTickFmt = isMobile
    ? (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(2)}k` : v.toFixed(0))
    : (v: number) => v.toFixed(0)

  return (
    <div style={{ width: '100%' }}>
      <div style={{ height: isMobile ? 300 : 320 }}>
        <ResponsiveContainer>
          <ComposedChart data={data} margin={{ top: 8, right: rightMargin, bottom: 0, left: isMobile ? 0 : 10 }}>
            <CartesianGrid stroke="#2a2f3a" strokeDasharray="3 3" />
            <XAxis dataKey="date" stroke="#8a93a4" minTickGap={40} tick={{ fontSize: isMobile ? 10 : 12 }} />
            <YAxis
              domain={[minY, maxY]}
              stroke="#8a93a4"
              tickFormatter={yTickFmt}
              width={isMobile ? 38 : 60}
              tick={{ fontSize: isMobile ? 10 : 12 }}
            />
            <Tooltip content={<PriceTooltip />} />
            <Legend
              wrapperStyle={{ fontSize: isMobile ? 10 : 12 }}
              iconSize={isMobile ? 8 : 14}
              iconType="plainline"
            />
            {/* 台股慣例：支撐 = 綠（下檔守得住）、壓力 = 紅（上檔擋住） */}
            <ReferenceArea y1={lowBand} y2={highBand} fill="#2ecc71" fillOpacity={0.08} />
            <ReferenceLine
              y={support}
              stroke="#2ecc71"
              strokeDasharray="4 4"
              label={{ value: `支撐 ${fmtLevel(support)}`, position: supportLabelPos, fill: '#2ecc71', fontSize: isMobile ? 10 : 11 }}
            />
            {showResistance && (
              <ReferenceLine
                y={resistance}
                stroke="#ff5c5c"
                strokeDasharray="4 4"
                strokeOpacity={0.6}
                label={{ value: `壓力 ${fmtLevel(resistance)}`, position: resistLabelPos, fill: '#ff5c5c', fontSize: isMobile ? 10 : 11 }}
              />
            )}
            <Line type="monotone" dataKey="close" name="收盤" stroke="#c7ccd6" dot={false} strokeWidth={1.7} />
            {flags.ma5 && <Line type="monotone" dataKey="ma5" name="MA5（週）" stroke={MA_COLORS.ma5} dot={false} strokeWidth={1.1} />}
            {flags.ma20 && <Line type="monotone" dataKey="ma20" name="MA20（月）" stroke={MA_COLORS.ma20} dot={false} strokeWidth={1.3} />}
            {flags.ma60 && <Line type="monotone" dataKey="ma60" name="MA60（季）" stroke={MA_COLORS.ma60} dot={false} strokeWidth={1.3} />}
            {flags.ma240 && <Line type="monotone" dataKey="ma240" name="MA240（年）" stroke={MA_COLORS.ma240} dot={false} strokeWidth={1.3} />}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div style={{ fontSize: 11, color: '#8a93a4', marginTop: 6, paddingLeft: 12 }}>
        成交量 <span style={{ color: '#ff5c5c' }}>■ 收漲</span>{' '}
        <span style={{ color: '#2ecc71' }}>■ 收跌</span>
      </div>
      <div style={{ height: isMobile ? 90 : 72, marginTop: 2 }}>
        <ResponsiveContainer>
          {/* margin/left 必須跟主圖一致，否則兩張圖的 X 軸對不齊 */}
          <BarChart data={data} margin={{ top: 0, right: rightMargin, bottom: 8, left: isMobile ? 0 : 10 }}>
            <CartesianGrid stroke="#2a2f3a" strokeDasharray="3 3" />
            <XAxis dataKey="date" stroke="#8a93a4" tick={false} axisLine={{ stroke: '#2a2f3a' }} />
            <YAxis
              stroke="#8a93a4"
              tickFormatter={fmtVolumeAxis}
              width={isMobile ? 38 : 56}
              tick={{ fontSize: 10 }}
            />
            <Tooltip content={<VolumeTooltip />} />
            <Bar dataKey="volume" name="成交量">
              {data.map((entry, idx) => (
                <Cell key={idx} fill={entry.volumeColor} />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

// price_daily.volume 是 twstock 回傳的 capacity（成交股數，不是張數）。
// 顯示時轉成「張」（÷ 1000）並依量級給單位，避免 "50000k" 這種看不出大小的字串。
function fmtVolumeAxis(v: number): string {
  const lots = v / 1000  // shares → 張
  if (lots >= 100_000) return `${(lots / 10_000).toFixed(0)} 萬`   // ≥ 10 萬張
  if (lots >= 10_000) return `${(lots / 1_000).toFixed(0)}k`      // 1-10 萬張 → 'Xk'
  if (lots >= 1_000) return `${(lots / 1_000).toFixed(1)}k`
  return Math.round(lots).toString()
}

function fmtVolumeTooltip(v: number): string {
  const lots = v / 1000
  if (lots >= 10_000) return `${(lots / 10_000).toFixed(2)} 萬張`
  return `${Math.round(lots).toLocaleString()} 張`
}
