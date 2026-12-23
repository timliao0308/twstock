import { Link } from 'react-router-dom'
import { MacroSnapshot } from '../api'

export const RISK_LABELS: Record<NonNullable<MacroSnapshot['risk_state']>, { emoji: string; label: string; color: string }> = {
  risk_on: { emoji: '🟢', label: '風險偏好佳', color: 'var(--good, #2ecc71)' },
  valuation_pressure: { emoji: '🟡', label: '估值壓力（10Y 高）', color: '#f0b429' },
  pure_risk_off: { emoji: '🟡', label: '純避險（VIX 高）', color: '#f0b429' },
  stocks_bonds_double_pressure: { emoji: '⚠️', label: '股債雙壓', color: 'var(--bad, #ff5c5c)' },
}

export default function MacroBand({ macro }: { macro: MacroSnapshot }) {
  const risk = macro.risk_state
  const ri = risk ? RISK_LABELS[risk] : null
  const fmtNum = (v: number | null | undefined, d = 1) => v == null ? '—' : v.toFixed(d)
  const fmtChg = (v: number | null | undefined, d = 2) =>
    v == null ? '' : (
      <span className={v >= 0 ? 'up' : 'down'} style={{ fontSize: 11, marginLeft: 4 }}>
        {v >= 0 ? '+' : ''}{v.toFixed(d)}
      </span>
    )
  const cell = (label: string, val: string | number | null | undefined, chg: number | null | undefined, d = 2) => (
    <span style={{ marginRight: 14, fontSize: 12 }}>
      <span className="muted">{label} </span>
      <strong>{fmtNum(typeof val === 'number' ? val : null, d)}</strong>
      {fmtChg(chg, d)}
    </span>
  )
  return (
    <div className="panel" style={{ padding: '10px 14px', display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
      {ri && (
        <span style={{ fontSize: 13, marginRight: 12 }}>
          {ri.emoji} <strong style={{ color: ri.color }}>{ri.label}</strong>
        </span>
      )}
      {cell('VIX', macro.VIX?.latest, macro.VIX?.change)}
      {cell('US10Y', macro.US10Y?.latest, macro.US10Y?.change)}
      {cell('DXY', macro.DXY?.latest, macro.DXY?.change)}
      {cell('USDTWD', macro.USDTWD?.latest, macro.USDTWD?.change, 3)}
      {cell('USDJPY', macro.USDJPY?.latest, macro.USDJPY?.change)}
      <Link to="/macro" className="muted" style={{ fontSize: 11, marginLeft: 'auto' }}>
        詳→
      </Link>
    </div>
  )
}
