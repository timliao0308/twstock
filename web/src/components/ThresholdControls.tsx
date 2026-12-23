import { Thresholds } from '../api'

type Props = {
  value: Thresholds
  onChange: (t: Thresholds) => void
}

type Field = {
  key: keyof Thresholds
  label: string
  step: number
  min: number
  max: number
  hint?: string
}

const signalFields: Field[] = [
  { key: 'lookback_months', label: '回看月數', step: 1, min: 1, max: 24, hint: '計算支撐的時間窗' },
  { key: 'near_support_pct', label: '貼近支撐 ±%', step: 0.5, min: 0.5, max: 20, hint: '|收盤 − 支撐| / 支撐 ≤ 此值；同時用於判定「曾觸及支撐」' },
  { key: 'bounce_lookback_days', label: '反彈回看天數', step: 1, min: 1, max: 20, hint: '近 N 日內須曾觸及支撐區' },
  { key: 'revenue_lookback_months', label: '營收 YoY 取樣', step: 1, min: 1, max: 12, hint: '近 N 個月平均 YoY' },
  { key: 'revenue_yoy_threshold', label: 'YoY 門檻 %', step: 1, min: -50, max: 50, hint: '平均 YoY 須 > 此值' },
]

const displayFields: Field[] = [
  { key: 'trend_window', label: 'MA 視窗', step: 1, min: 3, max: 60, hint: '圖上 MA 線的窗口（不再影響訊號）' },
  { key: 'volume_ma_window', label: '量能均量視窗', step: 1, min: 3, max: 60, hint: '今日量 vs 近 N 日均量（顯示用，不擋訊號）' },
]

function FieldGrid({ fields, value, onChange }: Props & { fields: Field[] }) {
  return (
    <div className="controls">
      {fields.map((f) => (
        <div className="control" key={f.key}>
          <label>
            {f.label}
            {f.hint && <span className="tag hint" data-hint={f.hint}>?</span>}
          </label>
          <input
            type="number"
            value={value[f.key]}
            step={f.step}
            min={f.min}
            max={f.max}
            onChange={(e) => onChange({ ...value, [f.key]: Number(e.target.value) })}
          />
        </div>
      ))}
    </div>
  )
}

export default function ThresholdControls({ value, onChange }: Props) {
  return (
    <div className="threshold-groups">
      <div className="threshold-group">
        <h3 className="threshold-group-title">影響訊號</h3>
        <FieldGrid fields={signalFields} value={value} onChange={onChange} />
      </div>
      <div className="threshold-group">
        <h3 className="threshold-group-title">
          顯示參數
          <span className="muted" style={{ marginLeft: 8, fontSize: 12, fontWeight: 400 }}>
            （不影響訊號）
          </span>
        </h3>
        <FieldGrid fields={displayFields} value={value} onChange={onChange} />
      </div>
    </div>
  )
}
