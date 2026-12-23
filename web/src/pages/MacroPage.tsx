import React, { useEffect, useState } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Line,
  LineChart,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import {
  api, FuturesSentiment, InstitutionSummary, JobState, MacroSeries, MarginOverview, MarketInstitutional,
  MarketPriceVolume,
} from '../api'
import { useIsAdmin } from '../state'

function HelpToggle({ open, onClick }: { open: boolean; onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      title={open ? '收起說明' : '展開說明'}
      style={{
        marginLeft: 8,
        width: 22,
        height: 22,
        borderRadius: '50%',
        border: '1px solid #2a2f3a',
        background: open ? '#2a2f3a' : 'transparent',
        color: '#8a93a4',
        fontSize: 12,
        lineHeight: '20px',
        padding: 0,
        cursor: 'pointer',
      }}
    >
      ?
    </button>
  )
}

type Zone = { max: number; color: string; label: string }

type SeriesConfig = {
  key: string
  title: string
  unit: string
  decimals: number
  zones?: Zone[] // for VIX-style judgement; omit to show plain line
  description: string
}

const SERIES: SeriesConfig[] = [
  {
    key: 'VIX',
    title: 'VIX 恐慌指數',
    unit: '',
    decimals: 2,
    zones: [
      { max: 15, color: '#5aa9ff', label: '過度樂觀 (Complacent)' },
      { max: 20, color: '#2ecc71', label: '正常 (Calm)' },
      { max: 30, color: '#f0b429', label: '緊張 (Anxious)' },
      { max: Infinity, color: '#ff5c5c', label: '恐慌 (Panic)' },
    ],
    description:
      'VIX = S&P 500 隱含波動率（年化%）。一般解讀：<15 過度樂觀、15–20 正常、20–30 緊張、>30 恐慌。VIX 走高通常伴隨股市修正；長期低位 + 突然彈升常為轉折訊號。',
  },
  {
    key: 'US10Y',
    title: '美國 10 年期公債殖利率',
    unit: '%',
    decimals: 3,
    description:
      '美 10Y 殖利率（%）。資金成本指標：殖利率走高 → 折現率上升、成長股估值壓縮；快速走高常伴隨股債雙殺。觀察方向比絕對值重要。',
  },
  {
    key: 'DXY',
    title: 'DXY 美元指數',
    unit: '',
    decimals: 2,
    description:
      'DXY = 美元對一籃子主要貨幣。走強通常代表全球資金回流美元、新興市場（含台股）面臨資金外流壓力。',
  },
  {
    key: 'USDTWD',
    title: 'USD/TWD 美元兌台幣',
    unit: '',
    decimals: 3,
    description:
      '一美元換多少台幣。走升 = 台幣貶值，利好出口（電子代工/半導體），但同步常伴隨外資匯出。',
  },
  {
    key: 'USDJPY',
    title: 'USD/JPY 美元兌日圓',
    unit: '',
    decimals: 2,
    description:
      '一美元換多少日圓。日圓是全球避險貨幣 — USDJPY 1 日跌 > 2% 是強烈 risk-off 警報，常伴隨台/美/新興股市同日下殺（2008、2020、2024-08-05 經典案例）。同時也是 carry trade 風向：日圓緩慢升值常意味套息部位平倉、高 PE 與新興市場慢性承壓。深入背景見 docs/macro/yen-as-risk-gauge.md。',
  },
]

function judge(value: number | null, zones: Zone[] | undefined): { label: string; color: string } {
  if (value === null || !zones) return { label: '', color: '#8a93a4' }
  for (const z of zones) {
    if (value < z.max) return { label: z.label, color: z.color }
  }
  return { label: '', color: '#8a93a4' }
}

// Position of `value` inside [min,max], expressed as a quartile bucket.
function rangeBucket(value: number | null, min: number | null, max: number | null):
  { label: string; color: string } {
  if (value === null || min === null || max === null || max <= min)
    return { label: '—', color: '#8a93a4' }
  const pct = (value - min) / (max - min)
  if (pct >= 0.75) return { label: '12M 高檔', color: '#ff5c5c' }
  if (pct >= 0.5) return { label: '中偏高', color: '#f0b429' }
  if (pct >= 0.25) return { label: '中偏低', color: '#5aa9ff' }
  return { label: '12M 低檔', color: '#2ecc71' }
}

function combinedRiskSignal(vix: MacroSeries | null, us10y: MacroSeries | null):
  { label: string; color: string; note: string } {
  if (!vix || !us10y) return { label: '資料不足', color: '#8a93a4', note: '' }
  const v = vix.latest.value
  const y = us10y.latest.value
  const yPct = us10y.max && us10y.min && us10y.max > us10y.min
    ? (y - us10y.min) / (us10y.max - us10y.min)
    : 0.5
  const vixHigh = v >= 20
  const yHigh = yPct >= 0.6
  const yLow = yPct <= 0.4
  if (vixHigh && yHigh)
    return { label: '⚠️ 股債雙壓', color: '#ff5c5c', note: '波動上升 + 殖利率高檔 → 估值與風險偏好雙重壓力，典型「股債雙殺」場景' }
  if (vixHigh && yLow)
    return { label: '🟡 純避險', color: '#f0b429', note: '波動上升但資金跑進公債（殖利率回落）→ 純風險規避，債券發揮避險功能' }
  if (!vixHigh && yHigh)
    return { label: '🟡 估值壓力', color: '#f0b429', note: '市場波動低但殖利率高檔 → 折現率壓縮成長股，需留意 PE 高的部位' }
  return { label: '🟢 風險偏好佳', color: '#2ecc71', note: '波動低 + 殖利率不高 → 資金環境友善，順風' }
}

function RiskDashboard({ vix, us10y }: { vix: MacroSeries | null; us10y: MacroSeries | null }) {
  const [showHelp, setShowHelp] = useState(false)
  const sig = combinedRiskSignal(vix, us10y)
  const vixZone = judge(vix?.latest.value ?? null, SERIES[0].zones)
  const yBucket = rangeBucket(us10y?.latest.value ?? null, us10y?.min ?? null, us10y?.max ?? null)

  const Cell = ({ children, color }: { children: any; color?: string }) => (
    <td style={{ padding: '6px 10px', color: color || '#e6e8eb' }}>{children}</td>
  )

  return (
    <div className="panel">
      <h3 style={{ marginBottom: 4, display: 'flex', alignItems: 'center' }}>
        風險儀表板
        <span style={{ marginLeft: 10, color: sig.color, fontWeight: 600, fontSize: 16 }}>
          {sig.label}
        </span>
        <HelpToggle open={showHelp} onClick={() => setShowHelp((v) => !v)} />
      </h3>
      {sig.note && (
        <div className="muted" style={{ fontSize: 12, marginBottom: 10 }}>{sig.note}</div>
      )}
      {showHelp && (
        <div
          className="muted"
          style={{ fontSize: 12, lineHeight: 1.7, padding: '10px 12px', background: '#181b22', border: '1px solid #2a2f3a', borderRadius: 4, marginBottom: 10 }}
        >
          <div style={{ marginBottom: 6, color: '#e6e8eb' }}>綜合燈號規則（VIX × US10Y 在 12M 區間中的位置）：</div>
          <div>🟢 <b>風險偏好佳</b> — VIX &lt; 20 且 殖利率位於 12M 區間 60% 以下：資金環境友善。</div>
          <div>🟡 <b>估值壓力</b> — VIX &lt; 20 但 殖利率位於 12M 區間 60% 以上：折現率壓縮成長股。</div>
          <div>🟡 <b>純避險</b> — VIX ≥ 20 且 殖利率位於 12M 區間 40% 以下：資金跑進公債，債券發揮避險功能。</div>
          <div>⚠️ <b>股債雙壓</b> — VIX ≥ 20 且 殖利率位於 12M 區間 60% 以上：典型「股債雙殺」場景。</div>
        </div>
      )}
      <div className="table-scroll">
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
          <thead>
            <tr style={{ color: '#8a93a4', textAlign: 'left', borderBottom: '1px solid #2a2f3a' }}>
              <th style={{ padding: '6px 10px', fontWeight: 500 }}>指標</th>
              <th style={{ padding: '6px 10px', fontWeight: 500 }}>當前值</th>
              <th style={{ padding: '6px 10px', fontWeight: 500 }}>vs 前日</th>
              <th style={{ padding: '6px 10px', fontWeight: 500 }}>12M 區間</th>
              <th style={{ padding: '6px 10px', fontWeight: 500 }}>判讀</th>
            </tr>
          </thead>
          <tbody>
            <tr style={{ borderBottom: '1px solid #1f232c' }}>
              <Cell>VIX</Cell>
              <Cell color={vixZone.color}>
                <span style={{ fontSize: 18, fontWeight: 600 }}>
                  {vix ? vix.latest.value.toFixed(2) : '—'}
                </span>
              </Cell>
              <Cell color={vix?.change != null ? (vix.change >= 0 ? '#ff5c5c' : '#2ecc71') : '#8a93a4'}>
                {vix?.change != null
                  ? `${vix.change >= 0 ? '+' : ''}${vix.change.toFixed(2)}`
                  : '—'}
              </Cell>
              <Cell>
                {vix ? `${vix.min?.toFixed(2)} ~ ${vix.max?.toFixed(2)}` : '—'}
              </Cell>
              <Cell color={vixZone.color}>{vixZone.label}</Cell>
            </tr>
            <tr>
              <Cell>US 10Y</Cell>
              <Cell color={yBucket.color}>
                <span style={{ fontSize: 18, fontWeight: 600 }}>
                  {us10y ? us10y.latest.value.toFixed(3) + '%' : '—'}
                </span>
              </Cell>
              <Cell color={us10y?.change != null ? (us10y.change >= 0 ? '#ff5c5c' : '#2ecc71') : '#8a93a4'}>
                {us10y?.change != null
                  ? `${us10y.change >= 0 ? '+' : ''}${us10y.change.toFixed(3)}`
                  : '—'}
              </Cell>
              <Cell>
                {us10y ? `${us10y.min?.toFixed(2)}% ~ ${us10y.max?.toFixed(2)}%` : '—'}
              </Cell>
              <Cell color={yBucket.color}>{yBucket.label}</Cell>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  )
}

function pctChange(s: MacroSeries | null): number | null {
  if (!s || s.days.length < 2) return null
  const first = s.days[0].value
  const last = s.days[s.days.length - 1].value
  if (!first) return null
  return ((last - first) / first) * 100
}

function mergeByDate(
  a: MacroSeries | null,
  b: MacroSeries | null,
  aKey: string,
  bKey: string,
): { date: string; [k: string]: number | string | null }[] {
  const m = new Map<string, { date: string; [k: string]: number | string | null }>()
  if (a) for (const p of a.days) m.set(p.date, { date: p.date, [aKey]: p.value, [bKey]: null })
  if (b) {
    for (const p of b.days) {
      const row = m.get(p.date)
      if (row) row[bKey] = p.value
      else m.set(p.date, { date: p.date, [aKey]: null, [bKey]: p.value })
    }
  }
  return Array.from(m.values()).sort((x, y) => (x.date < y.date ? -1 : 1))
}

function DollarStrengthPanel({ dxy, twd }: { dxy: MacroSeries | null; twd: MacroSeries | null }) {
  const [showHelp, setShowHelp] = useState(false)
  const merged = mergeByDate(dxy, twd, 'dxy', 'twd')

  const dxyPct = pctChange(dxy)
  const twdPct = pctChange(twd)
  const diverge = dxyPct !== null && twdPct !== null ? twdPct - dxyPct : null

  let divergeNote: { label: string; color: string; detail: string } = {
    label: '—', color: '#8a93a4', detail: '',
  }
  if (diverge !== null) {
    if (diverge > 1)
      divergeNote = {
        label: '⚠️ 台幣額外弱勢',
        color: '#ff5c5c',
        detail: '台幣貶值幅度大於美元整體強度 → 可能伴隨外資匯出，需留意股匯雙殺風險',
      }
    else if (diverge < -1)
      divergeNote = {
        label: '🟢 台幣相對抗跌',
        color: '#2ecc71',
        detail: '台幣貶值幅度小於美元整體強度 → 出口表現好或央行干預，外資資金壓力較小',
      }
    else
      divergeNote = {
        label: '🟡 同步',
        color: '#f0b429',
        detail: '台幣走勢與美元整體強度同步，純美元因素主導',
      }
  }

  const fmtPct = (v: number | null) => (v === null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`)

  return (
    <div className="panel">
      <h3 style={{ display: 'flex', alignItems: 'center' }}>
        美元強度（DXY × USDTWD）
        <span style={{ marginLeft: 10, color: divergeNote.color, fontWeight: 600, fontSize: 14 }}>
          {divergeNote.label}
        </span>
        <HelpToggle open={showHelp} onClick={() => setShowHelp((v) => !v)} />
      </h3>
      {divergeNote.detail && (
        <div className="muted" style={{ fontSize: 12, marginBottom: 10 }}>{divergeNote.detail}</div>
      )}
      {showHelp && (
        <div
          className="muted"
          style={{ fontSize: 12, lineHeight: 1.7, padding: '10px 12px', background: '#181b22', border: '1px solid #2a2f3a', borderRadius: 4, marginBottom: 10 }}
        >
          <div style={{ marginBottom: 6, color: '#e6e8eb' }}>解讀方式：</div>
          <div>• <b>DXY</b>（藍線、左軸）= 美元對一籃子主要貨幣，反映美元整體強度。</div>
          <div>• <b>USDTWD</b>（橘線、右軸）= 一美元換多少台幣，反映台幣貶值幅度。</div>
          <div style={{ marginTop: 6 }}>兩線同向 → 純美元因素；台幣明顯貶得比 DXY 多（&gt; 1pp）→ 有額外的台幣弱勢因子（常見：外資大舉匯出）；反之則代表台幣抗跌。</div>
          <div style={{ marginTop: 6 }}>差距以兩條線「12M 起點到當前」的累計 % 變化相減計算。</div>
        </div>
      )}
      <div style={{ display: 'flex', gap: 24, fontSize: 13, marginBottom: 8 }}>
        <div>
          <span style={{ color: '#5aa9ff' }}>● DXY</span>{' '}
          <span style={{ fontWeight: 600 }}>{dxy ? dxy.latest.value.toFixed(2) : '—'}</span>{' '}
          <span className="muted" style={{ fontSize: 12 }}>12M {fmtPct(dxyPct)}</span>
        </div>
        <div>
          <span style={{ color: '#f59e3b' }}>● USDTWD</span>{' '}
          <span style={{ fontWeight: 600 }}>{twd ? twd.latest.value.toFixed(3) : '—'}</span>{' '}
          <span className="muted" style={{ fontSize: 12 }}>12M {fmtPct(twdPct)}</span>
        </div>
        <div className="muted" style={{ fontSize: 12, marginLeft: 'auto' }}>
          差距 (TWD − DXY): {fmtPct(diverge)}
        </div>
      </div>

      <div style={{ width: '100%', height: 320 }}>
        <ResponsiveContainer>
          <LineChart data={merged} margin={{ top: 10, right: 20, bottom: 10, left: 10 }}>
            <CartesianGrid stroke="#2a2f3a" strokeDasharray="3 3" />
            <XAxis dataKey="date" stroke="#8a93a4" minTickGap={40} />
            <YAxis yAxisId="left" stroke="#5aa9ff" domain={['auto', 'auto']} />
            <YAxis yAxisId="right" orientation="right" stroke="#f59e3b" domain={['auto', 'auto']} />
            <Tooltip
              contentStyle={{ background: '#181b22', border: '1px solid #2a2f3a', fontSize: 12 }}
              labelStyle={{ color: '#8a93a4' }}
              formatter={(v, name) => {
                const num = typeof v === 'number' ? v : Number(v)
                if (name === 'dxy') return [num.toFixed(2), 'DXY']
                return [num.toFixed(3), 'USDTWD']
              }}
            />
            <Line yAxisId="left" type="monotone" dataKey="dxy" stroke="#5aa9ff" dot={false} strokeWidth={1.6} connectNulls />
            <Line yAxisId="right" type="monotone" dataKey="twd" stroke="#f59e3b" dot={false} strokeWidth={1.6} connectNulls />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function MacroPanel({ cfg, data }: { cfg: SeriesConfig; data: MacroSeries | null }) {
  const [showHelp, setShowHelp] = useState(false)
  if (!data) {
    return (
      <div className="panel">
        <h3>{cfg.title}</h3>
        <div className="muted" style={{ fontSize: 12 }}>尚無資料 — 請按上方「更新資料」</div>
      </div>
    )
  }

  const fmt = (v: number | null | undefined) =>
    v === null || v === undefined ? '—' : v.toFixed(cfg.decimals)

  const z = judge(data.latest.value, cfg.zones)
  const valueColor = cfg.zones ? z.color : '#e6e8eb'

  return (
    <div className="panel">
      <h3 style={{ display: 'flex', alignItems: 'center' }}>
        {cfg.title}
        <HelpToggle open={showHelp} onClick={() => setShowHelp((v) => !v)} />
      </h3>
      {showHelp && (
        <div
          className="muted"
          style={{ fontSize: 12, lineHeight: 1.6, padding: '8px 10px', background: '#181b22', border: '1px solid #2a2f3a', borderRadius: 4, marginBottom: 10 }}
        >
          {cfg.description}
        </div>
      )}
      <dl className="kv">
        <dt>當前值</dt>
        <dd>
          <span style={{ fontSize: 22, fontWeight: 600, color: valueColor }}>
            {fmt(data.latest.value)}{cfg.unit}
          </span>{' '}
          <span className="muted" style={{ fontSize: 12 }}>({data.latest.date})</span>
          {data.change !== null && (
            <span
              className={data.change >= 0 ? 'down' : 'up'}
              style={{ marginLeft: 10, fontSize: 13 }}
            >
              {data.change >= 0 ? '+' : ''}
              {fmt(data.change)} vs 前一交易日
            </span>
          )}
        </dd>
        {cfg.zones && (
          <>
            <dt>判讀</dt>
            <dd>
              <span style={{ color: z.color, fontWeight: 600 }}>{z.label}</span>
            </dd>
          </>
        )}
        <dt>12M 區間</dt>
        <dd>
          {fmt(data.min)} ~ {fmt(data.max)}
          <span className="muted" style={{ fontSize: 12, marginLeft: 8 }}>
            (均值 {fmt(data.mean)})
          </span>
        </dd>
      </dl>

      <div style={{ width: '100%', height: 280, marginTop: 8 }}>
        <ResponsiveContainer>
          <LineChart data={data.days} margin={{ top: 10, right: 20, bottom: 10, left: 10 }}>
            <CartesianGrid stroke="#2a2f3a" strokeDasharray="3 3" />
            <XAxis dataKey="date" stroke="#8a93a4" minTickGap={40} />
            <YAxis stroke="#8a93a4" domain={cfg.zones ? undefined : ['auto', 'auto']} />
            <Tooltip
              contentStyle={{ background: '#181b22', border: '1px solid #2a2f3a', fontSize: 12 }}
              labelStyle={{ color: '#8a93a4' }}
              formatter={(v) => {
                const num = typeof v === 'number' ? v : Number(v)
                return [num.toFixed(cfg.decimals) + cfg.unit, cfg.key]
              }}
            />
            {cfg.zones && (
              <>
                <ReferenceArea y1={0} y2={15} fill="#5aa9ff" fillOpacity={0.06} />
                <ReferenceArea y1={15} y2={20} fill="#2ecc71" fillOpacity={0.06} />
                <ReferenceArea y1={20} y2={30} fill="#f0b429" fillOpacity={0.08} />
                <ReferenceArea y1={30} y2={100} fill="#ff5c5c" fillOpacity={0.1} />
                <ReferenceLine y={20} stroke="#f0b429" strokeDasharray="3 3" label={{ value: '20 緊張', position: 'right', fill: '#f0b429', fontSize: 11 }} />
                <ReferenceLine y={30} stroke="#ff5c5c" strokeDasharray="3 3" label={{ value: '30 恐慌', position: 'right', fill: '#ff5c5c', fontSize: 11 }} />
              </>
            )}
            <Line type="monotone" dataKey="value" stroke="#e6e8eb" dot={false} strokeWidth={1.6} />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function fmtK(n: number | null | undefined): string {
  if (n == null) return '—'
  const abs = Math.abs(n)
  if (abs >= 1000) return `${(n / 1000).toFixed(1)}k`
  return `${n}`
}

// 元 (raw) → 億元 (display)
function fmtYi(n: number | null | undefined, digits = 0): string {
  if (n == null) return '—'
  const yi = n / 1e8
  return yi.toFixed(digits)
}

// 融資餘額（信用交易）判讀 panel。純顯示、不影響任何選股評分。
// 判讀邏輯與實證背景在後端 services._classify_margin —— 門檻是從 2015 起 2618 天
// 的分桶實證讀出來的，重點是**非單調**：-8%~-4% 的「半吊子去槓桿」是全表最差的一桶。
const MARGIN_STATE_COLOR: Record<string, string> = {
  flush: '#4caf50',       // 徹底去槓桿
  partial: '#ff5c5c',     // 半吊子（最差）
  leveraging: '#e8a93b',  // 加槓桿
  normal: '#888',
}

function MarginPanel({ data }: { data: MarginOverview | null }) {
  const [open, setOpen] = useState(true)
  const [help, setHelp] = useState(false)
  if (!data) {
    return (
      <div className="panel">
        <h2>融資餘額（信用交易）{' '}
          <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>— 無資料</span>
        </h2>
      </div>
    )
  }
  const s = data.summary
  const color = MARGIN_STATE_COLOR[s.state ?? 'normal'] ?? '#888'

  const chartData = data.days.map((d) => ({
    date: d.date.slice(5),
    lots: d.margin_balance != null ? d.margin_balance / 10000 : null,  // 萬張
    chg20: d.chg20,
    ratio: d.short_margin_ratio,
  }))

  const fmtSigned = (v: number | null, digits = 2) =>
    v == null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(digits)}%`

  return (
    <div className="panel">
      <h2 style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        融資餘額（信用交易）
        <span style={{ color, fontSize: 14, fontWeight: 600 }}>{s.label}</span>
        <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
          {s.margin_balance != null ? `${(s.margin_balance / 10000).toFixed(1)} 萬張` : '—'}
          {' · 20 日 '}{fmtSigned(s.chg20)}
          {' · 5 日 '}{fmtSigned(s.chg5)}
        </span>
        <HelpToggle open={help} onClick={() => setHelp(!help)} />
        <span style={{ marginLeft: 'auto', cursor: 'pointer', fontSize: 12 }} onClick={() => setOpen(!open)}>
          {open ? '收合 ▼' : '展開 ▶'}
        </span>
      </h2>

      {s.note && (
        <div style={{
          marginBottom: 12, padding: '8px 12px', borderRadius: 4,
          background: '#11141a', borderLeft: `3px solid ${color}`,
          fontSize: 12, lineHeight: 1.6,
        }}>
          <span style={{ color, fontWeight: 600 }}>{s.label}</span>
          <span className="muted"> · {s.note}</span>
          <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>
            融資水位在歷史 {s.level_percentile ?? '—'} 百分位
            {' · 融資金額 '}
            {s.margin_balance_amt != null ? `${(s.margin_balance_amt / 1e8).toFixed(0)} 億` : '—'}
            {' · 券資比 '}
            {s.short_margin_ratio != null ? `${s.short_margin_ratio.toFixed(2)}%` : '—'}
            {s.short_margin_ratio != null && s.short_margin_ratio < 2.4 && (
              <span style={{ color: '#e8a93b' }}>（歷史低檔 — 空單少，缺軋空燃料）</span>
            )}
          </div>
        </div>
      )}

      {help && (
        <div className="help-box" style={{ fontSize: 12, lineHeight: 1.7, marginBottom: 12 }}>
          <p style={{ marginTop: 0 }}>
            <b>為什麼看融資：</b>台股「大跌又大漲」最常見的機制是融資斷頭 → 強制賣壓 → 洗乾淨 → 反彈。
            這是美股 VIX 看不到、台股獨有的觀測點（2026-07 那波 TWII 峰谷 −12.5%，VIX 全程只有 15.7~20.7）。
          </p>
          <p>
            <b>看張數不看金額：</b>融資金額 = 張數 × 股價 × 融資成數，是內生於指數的
            —— 指數跌 12%，金額自動掉，哪怕一張都沒賣。張數才是乾淨的「多少人被迫賣掉」。
          </p>
          <p>
            <b>20 日變化的分桶實證</b>（2015 起 2618 天，後續 20 日平均報酬，基準 +1.42%）：
          </p>
          <div className="table-scroll">
            <table style={{ fontSize: 11, borderCollapse: 'collapse', marginBottom: 8 }}>
              <tbody>
                <tr><td style={{ paddingRight: 12 }}>&lt; −8%（徹底去槓桿）</td><td>n=118</td><td style={{ color: '#4caf50', paddingLeft: 12 }}>+5.10%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>−8% ~ −4%（半吊子）</td><td>n=239</td><td style={{ color: '#ff5c5c', paddingLeft: 12 }}>−0.30%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>−4% ~ 0%</td><td>n=768</td><td style={{ paddingLeft: 12 }}>+0.77%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>0% ~ +4%</td><td>n=1039</td><td style={{ paddingLeft: 12 }}>+1.35%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>+4% ~ +8%</td><td>n=324</td><td style={{ paddingLeft: 12 }}>+2.26%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>&gt; +8%（加槓桿）</td><td>n=90</td><td style={{ paddingLeft: 12 }}>+3.41%</td></tr>
              </tbody>
            </table>
          </div>
          <p>
            <b>重點是這張表不是單調的。</b>直覺以為「融資減越多越該買」，但半吊子的去槓桿是全表最差
            —— 有人被洗掉，但大部分槓桿還在，通常代表還沒殺完。只有一次清乾淨（&lt; −8%）才是歷史上值得留意的位置。
          </p>
          <p>
            順帶推翻兩個常見說法：<b>融資暴增不是賣訊</b>（&gt; +8% 那桶優於基準）；
            <b>「指數跌但融資不減 = 散戶不認輸 = 看空」的四象限背離框架實測沒有鑑別度</b>
            （fwd20 全落在 +0.68% ~ +1.77%），所以這裡不做那個判讀。
          </p>
          <p style={{ marginBottom: 0 }}>
            <b>限制（重要）：</b>這是 20~60 日尺度的統計平均，<b>對明天漲跌零資訊</b>；
            只在空頭有效（空頭觸發 n=43 → +6.21%／多頭 n=7 → −0.09%）；2022 年整年失效；
            門檻是分桶後事後讀出來的，有 overfit 風險。<b>當方向感用，不要當機械訊號，也不影響任何選股評分。</b>
          </p>
        </div>
      )}

      {open && (
        <>
          <div style={{ height: 200, marginBottom: 8 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 5, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#222" />
                <XAxis dataKey="date" tick={{ fontSize: 10, fill: '#888' }} minTickGap={30} />
                <YAxis tick={{ fontSize: 10, fill: '#888' }} width={45} domain={['auto', 'auto']}
                  label={{ value: '萬張', angle: -90, position: 'insideLeft', fontSize: 10, fill: '#888' }} />
                <Tooltip
                  contentStyle={{ background: '#11141a', border: '1px solid #333', fontSize: 12 }}
                  formatter={(v: number) => [`${v?.toFixed(1)} 萬張`, '融資餘額']}
                />
                <Line type="monotone" dataKey="lots" stroke="#7aa2f7" dot={false} strokeWidth={2} />
              </LineChart>
            </ResponsiveContainer>
          </div>

          <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>
            融資餘額 20 日變化 %（紅線 −4% / 綠線 −8% 為實證門檻）
          </div>
          <div style={{ height: 160 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 5, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#222" />
                <XAxis dataKey="date" tick={{ fontSize: 10, fill: '#888' }} minTickGap={30} />
                <YAxis tick={{ fontSize: 10, fill: '#888' }} width={45} />
                <Tooltip
                  contentStyle={{ background: '#11141a', border: '1px solid #333', fontSize: 12 }}
                  formatter={(v: number) => [`${v?.toFixed(2)}%`, '20 日變化']}
                />
                <ReferenceLine y={0} stroke="#444" />
                <ReferenceLine y={data.thresholds.partial} stroke="#ff5c5c" strokeDasharray="4 4" />
                <ReferenceLine y={data.thresholds.flush} stroke="#4caf50" strokeDasharray="4 4" />
                <Line type="monotone" dataKey="chg20" stroke="#e8a93b" dot={false} strokeWidth={2} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
    </div>
  )
}

// 逐根上色（<Cell>）的 Bar 必須另給一個 series 層級的 fill：recharts 的 tooltip 文字色取
// series 的 fill，缺了會退成 '#000'，在深色底上等於看不見（成交金額、外資買賣超）。
// Cell 仍決定柱子本身的紅綠，這個顏色只用在 tooltip / legend。
const CELL_BAR_TOOLTIP_COLOR = '#e6e8eb'

// 大盤價量與寬度 panel。純顯示、不影響任何選股評分。
// 判讀只用「距季線乖離」—— 它是本專案所有大盤訊號的對照組、至今沒被打贏；
// 成交金額與寬度只描述、不給方向（實證都很弱，見後端 services._classify_index_dev60）。
const PV_STATE_COLOR: Record<string, string> = {
  deep: '#4caf50',
  below: '#ff5c5c',
  hot: '#e8a93b',
  above: '#888',
}

function PvStat({ label, value, sub, color }: { label: string; value: React.ReactNode; sub?: string; color?: string }) {
  return (
    <div style={{ background: '#11141a', borderRadius: 4, padding: '8px 10px', minWidth: 0 }}>
      <div className="muted" style={{ fontSize: 11 }}>{label}</div>
      <div style={{ fontSize: 16, fontWeight: 600, color: color ?? 'inherit', fontVariantNumeric: 'tabular-nums' }}>{value}</div>
      {sub && <div className="muted" style={{ fontSize: 11 }}>{sub}</div>}
    </div>
  )
}

function PriceVolumePanel({ data }: { data: MarketPriceVolume | null }) {
  const [open, setOpen] = useState(true)
  const [help, setHelp] = useState(false)
  if (!data) {
    return (
      <div className="panel">
        <h2>大盤價量與寬度{' '}
          <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>— 無資料</span>
        </h2>
      </div>
    )
  }
  const s = data.summary
  const color = PV_STATE_COLOR[s.state ?? 'above'] ?? '#888'
  const UP = '#ff5c5c'    // 台股慣例：紅漲綠跌
  const DOWN = '#4caf50'
  const dirColor = (v: number | null) => (v == null || v === 0 ? undefined : v > 0 ? UP : DOWN)
  const pct = (v: number | null, digits = 2) =>
    v == null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(digits)}%`
  const num = (v: number | null, digits = 0) =>
    v == null ? '—' : v.toLocaleString('en-US', { maximumFractionDigits: digits, minimumFractionDigits: digits })

  const chartData = data.days.map((d, i) => {
    // 前 20 日均量（不含當日）= 當日金額 ÷ 量能比，省得前端再算一次滾動平均
    const avg = d.turnover != null && d.turnover_ratio ? d.turnover / d.turnover_ratio / 1e8 : null
    return {
      date: d.date.slice(5),
      close: d.close,
      ma20: d.ma20,
      ma60: d.ma60,
      dev60: d.dev60,
      turnover: d.turnover != null ? d.turnover / 1e8 : null,
      avg20: avg,
      up: (d.chg1d ?? 0) >= 0,
      above20: d.pct_above_ma20,
      above60: d.pct_above_ma60,
      i,
    }
  })
  const tip = { background: '#11141a', border: '1px solid #333', fontSize: 12 }
  const axis = { fontSize: 10, fill: '#888' }

  return (
    <div className="panel">
      <h2 style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        大盤價量與寬度
        <span style={{ color, fontSize: 14, fontWeight: 600 }}>{s.label}</span>
        <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
          加權 {num(s.close)} · {pct(s.chg1d)} · 距季線 {pct(s.dev60)}
        </span>
        <HelpToggle open={help} onClick={() => setHelp(!help)} />
        <span style={{ marginLeft: 'auto', cursor: 'pointer', fontSize: 12 }} onClick={() => setOpen(!open)}>
          {open ? '收合 ▼' : '展開 ▶'}
        </span>
      </h2>

      {s.note && (
        <div style={{
          marginBottom: 12, padding: '8px 12px', borderRadius: 4,
          background: '#11141a', borderLeft: `3px solid ${color}`,
          fontSize: 12, lineHeight: 1.6,
        }}>
          <span style={{ color, fontWeight: 600 }}>{s.label}</span>
          <span className="muted"> · {s.note}</span>
          <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>
            距季線乖離在 2015 年以來的 {s.dev60_percentile ?? '—'} 百分位
            {' · 距 250 日高點 '}{pct(s.drawdown_250d, 1)}
          </div>
        </div>
      )}

      {help && (
        <div className="help-box" style={{ fontSize: 12, lineHeight: 1.7, marginBottom: 12 }}>
          <p style={{ marginTop: 0 }}>
            <b>為什麼判讀只用「距季線乖離」：</b>它是這個專案所有大盤訊號的對照組，
            寬度、外資現股買賣超、選擇權 Put/Call 比都沒有打贏它。成交金額與寬度在這裡只描述現況，不給方向。
          </p>
          <p><b>距季線乖離的分桶實證</b>（2015-11 起 2,670 天，後續 20 日平均報酬／勝率，基準 +1.41%／63%）：</p>
          <div className="table-scroll">
            <table style={{ fontSize: 11, borderCollapse: 'collapse', marginBottom: 8 }}>
              <tbody>
                <tr><td style={{ paddingRight: 12 }}>&lt; −8%（深度超跌）</td><td>n=84</td><td style={{ color: '#4caf50', paddingLeft: 12 }}>+7.58%</td><td style={{ paddingLeft: 12 }}>85%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>−8% ~ −4%</td><td>n=182</td><td style={{ paddingLeft: 12 }}>+1.20%</td><td style={{ paddingLeft: 12 }}>58%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>−4% ~ 0%</td><td>n=553</td><td style={{ color: '#ff5c5c', paddingLeft: 12 }}>+0.06%</td><td style={{ paddingLeft: 12 }}>60%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>0% ~ +4%</td><td>n=1015</td><td style={{ paddingLeft: 12 }}>+1.30%</td><td style={{ paddingLeft: 12 }}>62%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>+4% ~ +8%</td><td>n=585</td><td style={{ paddingLeft: 12 }}>+1.79%</td><td style={{ paddingLeft: 12 }}>66%</td></tr>
                <tr><td style={{ paddingRight: 12 }}>&gt; +8%（強勢乖離）</td><td>n=251</td><td style={{ paddingLeft: 12 }}>+2.09%</td><td style={{ paddingLeft: 12 }}>66%</td></tr>
              </tbody>
            </table>
          </div>
          <p>
            <b>不是單調的：</b>剛跌破季線（−4% ~ 0%）是全表最差的一桶，「跌一點就接」沒有優勢；
            強勢乖離也不是賣訊（&gt; +8% 優於基準）。
          </p>
          <p>
            <b>成交金額：</b>只有上市（TWSE），不含上櫃。金額會隨市場規模長大，所以看「量能比」＝
            當日 ÷ 前 20 日均。&gt; {data.thresholds.turnover_heavy} 算放量、&lt; {data.thresholds.turnover_light} 算量縮
            （分別約佔 8%、11% 的交易日）。量能比對後續報酬的相關性很弱（r≈+0.11），只當描述。
          </p>
          <p>
            <b>寬度：</b>約 780 檔普通股裡站上月線／季線的比例。用途是看「指數撐住但多數股票已經跌破均線」這種背離。
            歷史只到 2024-04、實證上打不贏距季線乖離，所以不做判讀。
          </p>
          <p style={{ marginBottom: 0 }}>
            <b>限制（重要）：</b>深度超跌那 84 天分散在六個年份，但觸發後 5 日最差曾再跌 16.7%
            —— 極端讀數分不出崩盤中段與底部。這是 20~60 日尺度的統計平均，<b>對明天漲跌零資訊，也不影響任何選股評分。</b>
          </p>
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 8, marginBottom: 12 }}>
        <PvStat label="5 日 / 20 日漲跌" value={<>
          <span style={{ color: dirColor(s.chg5) }}>{pct(s.chg5, 1)}</span>
          <span className="muted"> / </span>
          <span style={{ color: dirColor(s.chg20) }}>{pct(s.chg20, 1)}</span>
        </>} />
        <PvStat label="成交金額（上市）" value={s.turnover != null ? `${num(s.turnover / 1e8)} 億` : '—'}
          sub={s.turnover_ratio != null ? `量能比 ${s.turnover_ratio.toFixed(2)} · ${s.price_volume ?? ''}` : undefined} />
        <PvStat label="站上月線 / 季線" value={
          s.pct_above_ma20 != null ? `${s.pct_above_ma20.toFixed(0)}% / ${s.pct_above_ma60?.toFixed(0) ?? '—'}%` : '—'}
          sub={s.pct_advancing != null ? `當日上漲家數 ${s.pct_advancing.toFixed(0)}%` : undefined} />
        <PvStat label="120 日新高 − 新低" value={pct(s.pct_net_new_high, 1)}
          color={dirColor(s.pct_net_new_high)} sub="佔全部股票比例" />
      </div>

      {open && (
        <>
          <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>
            加權指數（<span style={{ color: '#e6e9ef' }}>收盤</span> ·{' '}
            <span style={{ color: '#7aa2f7' }}>月線 MA20</span> ·{' '}
            <span style={{ color: '#e8a93b' }}>季線 MA60</span>）
          </div>
          <div style={{ height: 220, marginBottom: 8 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 5, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#222" />
                <XAxis dataKey="date" tick={axis} minTickGap={30} />
                <YAxis tick={axis} width={45} domain={['auto', 'auto']}
                  tickFormatter={(v: number) => `${(v / 1000).toFixed(0)}k`} />
                <Tooltip contentStyle={tip}
                  formatter={(v: number, name: string) => [num(v), name]} />
                <Line type="monotone" dataKey="ma60" name="季線" stroke="#e8a93b" dot={false} strokeWidth={1.5} />
                <Line type="monotone" dataKey="ma20" name="月線" stroke="#7aa2f7" dot={false} strokeWidth={1.5} />
                <Line type="monotone" dataKey="close" name="收盤" stroke="#e6e9ef" dot={false} strokeWidth={2} />
              </LineChart>
            </ResponsiveContainer>
          </div>

          <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>
            成交金額（億，上市）—— <span style={{ color: UP }}>紅</span>＝指數收漲、
            <span style={{ color: DOWN }}>綠</span>＝收跌，線為前 20 日均
          </div>
          <div style={{ height: 130, marginBottom: 8 }}>
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={chartData} margin={{ top: 5, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#222" />
                <XAxis dataKey="date" tick={axis} minTickGap={30} />
                <YAxis tick={axis} width={45}
                  tickFormatter={(v: number) => `${(v / 1000).toFixed(0)}k`} />
                <Tooltip contentStyle={tip} cursor={{ fill: '#ffffff10' }}
                  formatter={(v: number, name: string) => [`${num(v)} 億`, name]} />
                <Bar dataKey="turnover" name="成交金額" fill={CELL_BAR_TOOLTIP_COLOR} isAnimationActive={false}>
                  {chartData.map((d) => (
                    <Cell key={d.i} fill={d.up ? UP : DOWN} fillOpacity={0.75} />
                  ))}
                </Bar>
                <Line type="monotone" dataKey="avg20" name="前 20 日均" stroke="#e6e9ef" dot={false} strokeWidth={1.5} />
              </ComposedChart>
            </ResponsiveContainer>
          </div>

          <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>
            距季線乖離 %（綠線 {data.thresholds.dev60_deep}% 為深度超跌門檻）
          </div>
          <div style={{ height: 130, marginBottom: 8 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 5, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#222" />
                <XAxis dataKey="date" tick={axis} minTickGap={30} />
                <YAxis tick={axis} width={45} />
                <Tooltip contentStyle={tip}
                  formatter={(v: number) => [`${v?.toFixed(2)}%`, '距季線']} />
                <ReferenceLine y={0} stroke="#444" />
                <ReferenceLine y={data.thresholds.dev60_deep} stroke="#4caf50" strokeDasharray="4 4" />
                <Line type="monotone" dataKey="dev60" stroke="#e8a93b" dot={false} strokeWidth={2} />
              </LineChart>
            </ResponsiveContainer>
          </div>

          <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>
            市場寬度 %（<span style={{ color: '#7aa2f7' }}>站上月線</span> ·{' '}
            <span style={{ color: '#e8a93b' }}>站上季線</span> 的股票比例）
          </div>
          <div style={{ height: 150 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 5, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#222" />
                <XAxis dataKey="date" tick={axis} minTickGap={30} />
                <YAxis tick={axis} width={45} domain={[0, 100]} ticks={[0, 25, 50, 75, 100]} />
                <Tooltip contentStyle={tip}
                  formatter={(v: number, name: string) => [`${v?.toFixed(1)}%`, name]} />
                <ReferenceLine y={50} stroke="#444" />
                <Line type="monotone" dataKey="above60" name="站上季線" stroke="#e8a93b" dot={false} strokeWidth={1.5} />
                <Line type="monotone" dataKey="above20" name="站上月線" stroke="#7aa2f7" dot={false} strokeWidth={2} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
    </div>
  )
}

// 三大法人現股買賣超（全市場）panel。純顯示、不影響任何選股評分。
// 判讀與實證背景在後端 services._classify_foreign_flow；實證腳本 analyze_institutional_flow.py。
// 金額一律搭配「倍數」（÷ 該法人過去 250 日 |單日買賣超| 均值）—— 金額會隨市場規模
// 漂移（外資單日均量 2015 年 ~60 億、2026 年 ~600 億），只看金額無法跨年比較。
const FLOW_COLOR: Record<string, string> = {
  red: '#ff5c5c', yellow: '#e8a93b', green: '#4caf50', gray: '#888',
}

function fmtYiSigned(n: number | null | undefined, digits = 0): string {
  if (n == null) return '—'
  const yi = n / 1e8
  return `${yi > 0 ? '+' : ''}${yi.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`
}

function streakText(n: number): string {
  if (n > 0) return `連買 ${n} 天`
  if (n < 0) return `連賣 ${-n} 天`
  return '持平'
}

const flowColor = (n: number | null | undefined) =>
  n == null || n === 0 ? '#aaa' : n > 0 ? '#4caf50' : '#ff5c5c'

function InstitutionCell({ label, s }: { label: string; s: InstitutionSummary }) {
  const row = (name: string, amt: number | null, x: number | null) => (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 12, marginTop: 3 }}>
      <span className="muted">{name}</span>
      <span style={{ whiteSpace: 'nowrap' }}>
        <span style={{ color: flowColor(amt), fontWeight: 600 }}>{fmtYiSigned(amt)}</span>
        <span className="muted" style={{ fontSize: 11 }}> 億{x != null ? ` · ${x > 0 ? '+' : ''}${x.toFixed(1)}x` : ''}</span>
      </span>
    </div>
  )
  return (
    <div style={{ padding: 10, background: '#11141a', borderRadius: 4, minWidth: 0 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 8, marginBottom: 4 }}>
        <span style={{ fontSize: 13, fontWeight: 600 }}>{label}</span>
        <span style={{ fontSize: 11, color: flowColor(s.streak), whiteSpace: 'nowrap' }}>
          {streakText(s.streak)}
          {Math.abs(s.streak) >= 2 && ` ${fmtYiSigned(s.streak_amount)} 億`}
        </span>
      </div>
      {row('今日', s.latest, s.x_1d)}
      {row('5 日', s.sum_5d, s.x_5d)}
      {row('20 日', s.sum_20d, s.x_20d)}
      <div className="muted" style={{ fontSize: 11, marginTop: 5 }}>
        20 日讀數在歷史 {s.pct_20d ?? '—'} 百分位
      </div>
    </div>
  )
}

function InstitutionalFlowHelp({ historyStart }: { historyStart: string }) {
  const td = { paddingRight: 12 } as const
  return (
    <div className="help-box" style={{ fontSize: 12, lineHeight: 1.7, marginBottom: 12 }}>
      <p style={{ marginTop: 0 }}>
        <b>這個面板回答什麼：</b>現在是誰在賣、賣了多少、相對它自己的常態有多極端。
        <b>它不回答「接下來會漲還是跌」</b> —— 下面是實證。
      </p>
      <p>
        <b>為什麼看「倍數」不只看金額：</b>外資單日買賣超的平均量 2015 年約 55 億、2026 年約 445 億，
        市場規模放大了好幾倍。「賣超 1,000 億」十年前是天量、現在只是兩個平常日。
        倍數 = 累計金額 ÷ 該法人過去 250 個交易日 |單日買賣超| 的均值，才能跨年比較。
      </p>
      <p>
        <b>外資 20 日累計的分桶實證</b>（2016-08 起 2,477 天，後續報酬，基準 20 日 +1.45% / 勝率 64%）：
      </p>
      <div className="table-scroll">
        <table style={{ fontSize: 11, borderCollapse: 'collapse', marginBottom: 8 }}>
          <thead>
            <tr className="muted"><td style={td}>外資 20 日（倍數）</td><td style={td}>天數</td><td style={td}>後 5 日</td><td style={td}>後 20 日</td><td style={td}>後 60 日</td><td>勝率</td></tr>
          </thead>
          <tbody>
            <tr><td style={td}>&lt; −30（極端）</td><td style={td}>60</td><td style={td}>+0.99%</td><td style={{ ...td, color: '#4caf50' }}>+7.47%</td><td style={td}>+16.62%</td><td>68%</td></tr>
            <tr><td style={td}>−30 ~ −22</td><td style={td}>113</td><td style={td}>−0.15%</td><td style={{ ...td, color: '#ff5c5c' }}>+0.32%</td><td style={td}>+4.45%</td><td>63%</td></tr>
            <tr><td style={td}>−22 ~ −10</td><td style={td}>473</td><td style={td}>+0.08%</td><td style={td}>+1.56%</td><td style={td}>+5.10%</td><td>66%</td></tr>
            <tr><td style={td}>−10 ~ +6</td><td style={td}>1,235</td><td style={td}>+0.49%</td><td style={td}>+1.21%</td><td style={td}>+3.72%</td><td>60%</td></tr>
            <tr><td style={td}>&gt; +6</td><td style={td}>596</td><td style={td}>+0.29%</td><td style={td}>+1.52%</td><td style={td}>+4.65%</td><td>69%</td></tr>
          </tbody>
        </table>
      </div>
      <p>
        <b>1. 「外資大賣」是常態不是事件。</b>賣超超過 10 個平常日的讀數佔了 26% 的日子，
        後續報酬跟基準沒有差別。外資在台股長期結構性賣超（被動資金的單一持股上限、ETF 換股），
        水位本身沒有資訊。
      </p>
      <p>
        <b>2. 線性預測力是零。</b>當日 / 5 日 / 20 日 / 連賣天數、外資 / 投信 / 自營，
        對後續 5~60 日報酬的相關係數全部低於 0.14。「外資連賣 N 天該不該怕」在數字上沒有答案
        （連賣 7~10 天後 20 日 +1.57%、超過 10 天 +1.97%，都在基準附近）。
      </p>
      <p>
        <b>3. 「賣壓收手」也沒有鑑別度。</b>重賣期間當日幾乎停手 vs 繼續賣，後續 20 日 +1.66% vs +1.74%。
      </p>
      <p>
        <b>4. 只有最極端的尾部有東西，但樣本其實只有 5 段。</b>&lt; −30 倍的 60 天擠在
        2018-10、2020-03、2022-03、2024-08、2026 五段行情。其中 2022 那段後 60 日 −7.5%；
        2020-03 那段觸發後一週平均仍 −0.7%（還在跌）。跟融資一樣，
        <b>極端讀數分不出「崩盤中段」和「底部」</b>。
      </p>
      <p>
        <b>5. 打不贏一條均線。</b>那 60 天裡指數距季線的乖離中位數是 −7.1%，
        而單純「指數跌破季線 8%」（84 天）的後續 20 日是 +7.58%、勝率 85%，比外資訊號更強。
        同樣乖離下，外資流向沒有穩定的額外資訊 —— 外資大賣和指數大跌是同一件事的兩面。
      </p>
      <p style={{ marginBottom: 0 }}>
        <b>定位：</b>背景知識，跟融資、期貨價差同一級，<b>不影響任何選股評分、不做方向判斷</b>。
        投信長期買超同樣是結構性的（ETF 申購），不代表看多。資料自 {historyStart} 起；
        門檻由分桶事後讀出，有 overfit 風險。
      </p>
    </div>
  )
}

function InstitutionalFlowPanel({ data }: { data: MarketInstitutional | null }) {
  const [open, setOpen] = useState(true)
  const [help, setHelp] = useState(false)
  if (!data) {
    return (
      <div className="panel">
        <h2>三大法人現股買賣超（全市場）{' '}
          <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>— 無資料</span>
        </h2>
      </div>
    )
  }
  const s = data.summary
  const f = s.foreign
  const color = FLOW_COLOR[s.color ?? 'gray']

  const chartData = data.days.map((d) => ({
    date: d.date.slice(5),
    foreign: d.foreign_net / 1e8,
    cum: d.foreign_cum / 1e8,
    twii: d.twii,
    f20: d.foreign_20d != null ? d.foreign_20d / 1e8 : null,
    t20: d.trust_20d != null ? d.trust_20d / 1e8 : null,
    d20: d.dealer_20d != null ? d.dealer_20d / 1e8 : null,
  }))
  const tipStyle = { background: '#11141a', border: '1px solid #333', fontSize: 12 }
  const yiTick = (v: number) => (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(1)}兆` : `${Math.round(v)}`)

  return (
    <div className="panel">
      <h2 style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        三大法人現股買賣超（全市場）
        {s.label && <span style={{ color, fontSize: 14, fontWeight: 600 }}>{s.label}</span>}
        <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
          外資 今日 {fmtYiSigned(f.latest)} 億 · 20 日 {fmtYiSigned(f.sum_20d)} 億 · {streakText(f.streak)}
        </span>
        <HelpToggle open={help} onClick={() => setHelp(!help)} />
        <span style={{ marginLeft: 'auto', cursor: 'pointer', fontSize: 12 }} onClick={() => setOpen(!open)}>
          {open ? '收合 ▼' : '展開 ▶'}
        </span>
      </h2>

      {s.note && (
        <div style={{
          marginBottom: 12, padding: '8px 12px', borderRadius: 4,
          background: '#11141a', borderLeft: `3px solid ${color}`,
          fontSize: 12, lineHeight: 1.6,
        }}>
          <span style={{ color, fontWeight: 600 }}>{s.label}</span>
          <span className="muted"> · {s.note}</span>
          <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>
            外資 20 日累計相當於 {f.x_20d != null ? `${Math.abs(f.x_20d).toFixed(1)} 個平常日的量` : '—'}
            （平常日 ≈ {f.typical_day != null ? `${(f.typical_day / 1e8).toFixed(0)} 億` : '—'}）
            {' · 歷史 '}{f.pct_20d ?? '—'}{' 百分位'}
          </div>
        </div>
      )}

      {help && <InstitutionalFlowHelp historyStart={data.history_start} />}

      {open && (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 10, marginBottom: 12 }}>
            <InstitutionCell label="外資" s={s.foreign} />
            <InstitutionCell label="投信" s={s.trust} />
            <InstitutionCell label="自營商" s={s.dealer} />
          </div>

          <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>
            外資每日買賣超（億，柱）＋ 加權指數（線，右軸）
          </div>
          <div style={{ height: 220, marginBottom: 8 }}>
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={chartData} syncId="inst-flow" margin={{ top: 5, right: 0, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#222" />
                <XAxis dataKey="date" tick={{ fontSize: 10, fill: '#888' }} minTickGap={30} />
                <YAxis yAxisId="amt" tick={{ fontSize: 10, fill: '#888' }} width={45} tickFormatter={yiTick} />
                <YAxis yAxisId="idx" orientation="right" tick={{ fontSize: 10, fill: '#888' }} width={45}
                  domain={['auto', 'auto']} tickFormatter={(v: number) => `${(v / 1000).toFixed(0)}k`} />
                <Tooltip
                  contentStyle={tipStyle}
                  formatter={(v: number, name: string) =>
                    name === '加權指數'
                      ? [v?.toLocaleString('en-US', { maximumFractionDigits: 0 }), name]
                      : [`${v > 0 ? '+' : ''}${v?.toFixed(0)} 億`, name]}
                />
                <ReferenceLine yAxisId="amt" y={0} stroke="#555" />
                <Bar yAxisId="amt" dataKey="foreign" name="外資買賣超" fill={CELL_BAR_TOOLTIP_COLOR} isAnimationActive={false}>
                  {chartData.map((d, i) => (
                    <Cell key={i} fill={d.foreign >= 0 ? '#4caf50' : '#ff5c5c'} />
                  ))}
                </Bar>
                <Line yAxisId="idx" type="monotone" dataKey="twii" name="加權指數" stroke="#7aa2f7" dot={false} strokeWidth={2} />
              </ComposedChart>
            </ResponsiveContainer>
          </div>

          <div className="muted" style={{ fontSize: 11, marginBottom: 4, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
            <span>20 日累計買賣超（億）</span>
            <span style={{ color: '#ff7043' }}>━ 外資</span>
            <span style={{ color: '#4caf50' }}>━ 投信</span>
            <span style={{ color: '#9e9e9e' }}>━ 自營商</span>
          </div>
          <div style={{ height: 180 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} syncId="inst-flow" margin={{ top: 5, right: 45, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#222" />
                <XAxis dataKey="date" tick={{ fontSize: 10, fill: '#888' }} minTickGap={30} />
                <YAxis tick={{ fontSize: 10, fill: '#888' }} width={45} tickFormatter={yiTick} />
                <Tooltip
                  contentStyle={tipStyle}
                  formatter={(v: number, name: string) => [`${v > 0 ? '+' : ''}${v?.toFixed(0)} 億`, name]}
                />
                <ReferenceLine y={0} stroke="#555" />
                <Line type="monotone" dataKey="f20" name="外資 20 日" stroke="#ff7043" dot={false} strokeWidth={2} />
                <Line type="monotone" dataKey="t20" name="投信 20 日" stroke="#4caf50" dot={false} strokeWidth={2} />
                <Line type="monotone" dataKey="d20" name="自營商 20 日" stroke="#9e9e9e" dot={false} strokeWidth={1.5} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <div className="muted" style={{ fontSize: 11, marginTop: 8 }}>
            最新資料 {data.latest_date} · 來源 FinMind 全市場三大法人（含 ETF，單位元）· 每日晚班 ETL 入庫
          </div>
        </>
      )}
    </div>
  )
}

function FuturesSentimentPanel({ data }: { data: FuturesSentiment | null }) {
  const [open, setOpen] = useState(true)
  if (!data) {
    return (
      <div className="panel">
        <h2>期貨三大法人 (TX){' '}
          <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>— 無資料</span>
        </h2>
      </div>
    )
  }
  const s = data.summary
  // 外資 OI 主訊號：> +3000 偏多 / < -3000 偏空 / 中間中性（門檻取 TX 一般波動區間）
  const foreignOi = s.foreign_net_oi ?? 0
  let foreignLabel = '🟡 中性'
  let foreignColor = '#aaa'
  if (foreignOi > 3000) { foreignLabel = '🟢 偏多'; foreignColor = '#4caf50' }
  else if (foreignOi < -3000) { foreignLabel = '⚠️ 偏空'; foreignColor = '#ff5c5c' }

  // 連動方向
  const foreignChange = s.foreign_net_oi_change ?? 0
  const directionLabel =
    foreignChange > 1000 ? '↑ 加多' :
    foreignChange < -1000 ? '↓ 加空' :
    '→ 持平'

  // 期現 cross-check (5 day window)：機械標籤是當日 OI 絕對值，cross_check 是
  // 期貨 OI 5d 變化 × 全市場外資現股 5d 累計 → 真實判讀（避免「避險換倉」被當「真看空」嚇出來）
  const cc = s.cross_check
  const ccColorMap: Record<string, string> = {
    red: '#ff5c5c', yellow: '#e8a93b', green: '#4caf50', gray: '#888',
  }
  const ccColor = ccColorMap[cc?.color ?? 'gray']

  // chart data: 取最近 60 個交易日
  const chartData = data.days.slice(-60).map((d) => ({
    date: d.date.slice(5),  // MM-DD
    foreign: d.foreign?.net_oi ?? null,
    trust: d.trust?.net_oi ?? null,
    dealer: d.dealer?.net_oi ?? null,
    basis_pct: d.basis_pct ?? null,
  }))

  // 期現價差 basis：正價差(>0.2%)偏多 / 逆價差(<-0.2%)避險 / 平水
  const basisColor = s.basis_label === '正價差' ? '#4caf50' : s.basis_label === '逆價差' ? '#ff5c5c' : '#888'

  return (
    <div className="panel">
      <h2 style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        期貨三大法人 (TX 臺股期貨)
        <span style={{ color: foreignColor, fontSize: 14 }}>{foreignLabel}</span>
        {cc && (
          <span
            style={{ color: ccColor, fontSize: 14, fontWeight: 600 }}
            title="期貨 OI 5d 變化 × 全市場外資現股 5d 累計 → 真實判讀"
          >
            → {cc.label}
          </span>
        )}
        {s.basis_label && (
          <span
            style={{ color: basisColor, fontSize: 14, fontWeight: 600 }}
            title="期現價差 = TX 近月收盤 − TAIEX 現貨。正價差=期貨溢價(實證偏多續強)、逆價差=避險/恐慌需求"
          >
            {s.basis_label}{s.basis_pct != null ? ` ${s.basis_pct > 0 ? '+' : ''}${s.basis_pct.toFixed(2)}%` : ''}
          </span>
        )}
        <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
          外資 OI {fmtK(foreignOi)} 口 · 今日 {directionLabel} {s.foreign_net_volume != null ? fmtK(s.foreign_net_volume) : '—'} 口
        </span>
        <span style={{ marginLeft: 'auto', cursor: 'pointer', fontSize: 12 }} onClick={() => setOpen(!open)}>
          {open ? '收合 ▼' : '展開 ▶'}
        </span>
      </h2>
      {cc && cc.note && (
        <div style={{
          marginBottom: 12, padding: '8px 12px', borderRadius: 4,
          background: '#11141a', borderLeft: `3px solid ${ccColor}`,
          fontSize: 12, lineHeight: 1.6,
        }}>
          <span style={{ color: ccColor, fontWeight: 600 }}>{cc.label}</span>
          <span className="muted"> · {cc.note}</span>
          {(s.foreign_oi_5d_change != null || s.foreign_cash_5d_amount != null) && (
            <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>
              {s.foreign_cash_5d_amount != null && (
                <>外資現股 5d {s.foreign_cash_5d_amount > 0 ? '+' : ''}{fmtYi(s.foreign_cash_5d_amount, 0)} 億</>
              )}
              {s.foreign_cash_5d_amount != null && s.foreign_oi_5d_change != null && ' · '}
              {s.foreign_oi_5d_change != null && <>期貨 OI 5d {s.foreign_oi_5d_change > 0 ? '+' : ''}{fmtK(s.foreign_oi_5d_change)} 口</>}
              {' · 全市場數字 (FinMind)'}
            </div>
          )}
        </div>
      )}
      {open && (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12, marginBottom: 12 }}>
            <SummaryCell
              label="外資 (主訊號)"
              oi={s.foreign_net_oi}
              change={s.foreign_net_oi_change}
              flow={s.foreign_net_volume}
            />
            <SummaryCell
              label="投信"
              oi={s.trust_net_oi}
              change={s.trust_net_oi_change}
              flow={s.trust_net_volume}
            />
            <SummaryCell
              label="自營商"
              oi={s.dealer_net_oi}
              change={null}
              flow={s.dealer_net_volume}
            />
          </div>

          <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>
            ▼ 期貨三大法人 未平倉淨額 (口)
          </div>
          <div style={{ height: 240 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} syncId="futures-cross-check" margin={{ top: 5, right: 20, bottom: 5, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#2a2e38" />
                <XAxis dataKey="date" tick={{ fill: '#7a8290', fontSize: 11 }} interval="preserveStartEnd" />
                <YAxis tick={{ fill: '#7a8290', fontSize: 11 }} tickFormatter={(v) => fmtK(v as number)} />
                <Tooltip
                  contentStyle={{ background: '#1a1e26', border: '1px solid #333' }}
                  labelStyle={{ color: '#aaa' }}
                  formatter={(v: number | string | (number | string)[]) =>
                    typeof v === 'number' ? fmtK(v) + ' 口' : '—'
                  }
                />
                <ReferenceLine y={0} stroke="#555" />
                <Line type="monotone" dataKey="foreign" stroke="#ff7043" strokeWidth={2} dot={false} name="外資 OI" />
                <Line type="monotone" dataKey="trust" stroke="#4caf50" strokeWidth={2} dot={false} name="投信 OI" />
                <Line type="monotone" dataKey="dealer" stroke="#9e9e9e" strokeWidth={1.5} dot={false} name="自營 OI" />
              </LineChart>
            </ResponsiveContainer>
          </div>

          <div className="muted" style={{ fontSize: 11, marginTop: 16, marginBottom: 4 }}>
            ▼ 期現價差 basis (%) = TX 近月收盤 − TAIEX 現貨 — 正 = 期貨溢價(偏多)、負 = 逆價差(避險/恐慌)
          </div>
          <div style={{ height: 160 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} syncId="futures-cross-check" margin={{ top: 5, right: 20, bottom: 5, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#2a2e38" />
                <XAxis dataKey="date" tick={{ fill: '#7a8290', fontSize: 11 }} interval="preserveStartEnd" />
                <YAxis tick={{ fill: '#7a8290', fontSize: 11 }} tickFormatter={(v) => `${(v as number).toFixed(1)}%`} />
                <Tooltip
                  contentStyle={{ background: '#1a1e26', border: '1px solid #333' }}
                  labelStyle={{ color: '#aaa' }}
                  formatter={(v: number | string | (number | string)[]) =>
                    typeof v === 'number' ? v.toFixed(2) + '%' : '—'
                  }
                />
                <ReferenceLine y={0} stroke="#555" />
                <Line type="monotone" dataKey="basis_pct" stroke="#42a5f5" strokeWidth={2} dot={false} name="期現價差 %" />
              </LineChart>
            </ResponsiveContainer>
          </div>

          <div className="muted" style={{ fontSize: 11, marginTop: 12 }}>
            外資現股每日買賣超、累計與連買連賣天數，見下方「三大法人現股買賣超」面板。
          </div>

          <div className="muted" style={{ fontSize: 11, lineHeight: 1.7, marginTop: 10 }}>
            <strong>怎麼讀</strong>：OI = 未平倉口數淨額（正 = 偏多倉位、負 = 偏空）。標題的 <strong>cross-check</strong> 已自動把
            「期貨 OI 5d 變化 × 全市場外資現股 5d 累計」配對成 4 種情境（雙殺 / 避險換倉 / 共振 / 期多現空），
            避免被當日機械標籤誤導。
            <br />
            <strong>外資</strong> 是最有意義的 sentiment proxy — OI 持續加深淨空 + 現股賣超 = 真實看空訊號；
            OI 加深淨空 + 現股仍淨買 = 只是避險換倉（不是真出貨）。
            <br />
            <strong>投信</strong> 長期偏多（護盤角色），看「動能變化」勝過絕對值。
            <strong>自營商</strong> 多為避險，噪音多。
            <br />
            <strong>結算日</strong>每月第 3 個禮拜三；前 5 個交易日易有結算行情，OI 大幅變動需放軟解讀。
            <br />
            最新資料 {data.latest_date}（TAIFEX 盤後 ~16:00 公布、daily ETL 18:30 入庫；morning sync 補抓）。
          </div>
        </>
      )}
    </div>
  )
}

function SummaryCell({ label, oi, change, flow }: {
  label: string
  oi: number | null
  change: number | null
  flow: number | null
}) {
  const oiColor = oi == null ? '#aaa' : oi > 0 ? '#4caf50' : '#ff5c5c'
  const changeStr = change == null ? '' : change > 0 ? `+${fmtK(change)}` : fmtK(change)
  return (
    <div style={{ padding: 10, background: '#11141a', borderRadius: 4 }}>
      <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>{label}</div>
      <div style={{ fontSize: 18, fontWeight: 600, color: oiColor }}>
        {fmtK(oi)} <span style={{ fontSize: 11, fontWeight: 400, color: '#888' }}>口 OI</span>
      </div>
      <div style={{ fontSize: 11, color: '#888', marginTop: 4 }}>
        {change != null && <>vs 昨 {changeStr}　</>}
        {flow != null && <>今日 {flow > 0 ? '+' : ''}{fmtK(flow)}</>}
      </div>
    </div>
  )
}

function SectionLabel({ title, note }: { title: string; note: string }) {
  return (
    <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap', margin: '20px 4px 8px' }}>
      <span style={{ fontSize: 15, fontWeight: 600 }}>{title}</span>
      <span className="muted" style={{ fontSize: 12 }}>{note}</span>
    </div>
  )
}

export default function MacroPage() {
  const isAdmin = useIsAdmin()
  const [data, setData] = useState<Record<string, MacroSeries | null>>({})
  const [futures, setFutures] = useState<FuturesSentiment | null>(null)
  const [market, setMarket] = useState<MarketInstitutional | null>(null)
  const [margin, setMargin] = useState<MarginOverview | null>(null)
  const [pv, setPv] = useState<MarketPriceVolume | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [job, setJob] = useState<JobState | null>(null)
  const [busy, setBusy] = useState(false)

  const load = () => {
    Promise.all(
      SERIES.map((s) =>
        api
          .getMacro(s.key, 12)
          .then((d) => [s.key, d] as const)
          .catch(() => [s.key, null] as const),
      ),
    )
      .then((pairs) => setData(Object.fromEntries(pairs)))
      .catch((e) => setError(String(e)))
    api.getFuturesSentiment(90).then(setFutures).catch(() => setFutures(null))
    api.getMarketInstitutional(120).then(setMarket).catch(() => setMarket(null))
    api.getMargin(120).then(setMargin).catch(() => setMargin(null))
    api.getMarketPriceVolume(120).then(setPv).catch(() => setPv(null))
  }

  useEffect(() => {
    load()
  }, [])

  useEffect(() => {
    if (!busy) return
    const id = setInterval(() => {
      api.getEtlStatus().then((s) => {
        const j = s.macro || null
        setJob(j)
        if (j && j.status !== 'running') {
          setBusy(false)
          load()
        }
      })
    }, 1500)
    return () => clearInterval(id)
  }, [busy])

  const triggerUpdate = async () => {
    setBusy(true)
    setJob(null)
    await api.runMacro()
  }

  return (
    <>
      <div className="panel">
        <h2 style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 0 }}>
          總經面
          {isAdmin && (
            <button onClick={triggerUpdate} disabled={busy} style={{ marginLeft: 'auto' }}>
              {busy ? '更新中…' : '更新資料'}
            </button>
          )}
        </h2>
        {error && <div className="banner-warn" style={{ marginTop: 12 }}>錯誤：{error}</div>}
        {isAdmin && job && job.log.length > 0 && (
          <details style={{ marginTop: 12 }}>
            <summary className="muted" style={{ fontSize: 12, cursor: 'pointer' }}>
              更新 log（{job.status}）
            </summary>
            <pre style={{ fontSize: 11, background: '#0f1115', padding: 10, marginTop: 6, overflow: 'auto' }}>
              {job.log.join('\n')}
            </pre>
          </details>
        )}
      </div>

      {/* 排序原則：離台股價量越近的越上面。台股內部的資金/槓桿面板在前，
          全球風險環境（VIX / 美債 / 日圓）是慢訊號、對台股內部去槓桿事件
          幾乎沒有靈敏度（開發筆記「大盤 regime 訊號」），所以放後面。 */}
      <SectionLabel title="大盤價量" note="指數位置、成交量能、多少股票跟著走" />

      <PriceVolumePanel data={pv} />

      <SectionLabel title="台股資金與槓桿" note="直接反映台股當下的買賣力道" />

      <InstitutionalFlowPanel data={market} />

      <MarginPanel data={margin} />

      <FuturesSentimentPanel data={futures} />

      <DollarStrengthPanel dxy={data['DXY'] ?? null} twd={data['USDTWD'] ?? null} />

      <SectionLabel title="全球風險環境" note="慢訊號，當背景看" />

      <RiskDashboard vix={data['VIX'] ?? null} us10y={data['US10Y'] ?? null} />

      {['VIX', 'US10Y', 'USDJPY'].map((k) => {
        const cfg = SERIES.find((s) => s.key === k)!
        return <MacroPanel key={k} cfg={cfg} data={data[k] ?? null} />
      })}
    </>
  )
}
