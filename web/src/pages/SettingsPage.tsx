import { useEffect, useMemo, useState } from 'react'
import { api, JobState, UniverseRow } from '../api'
import { useThresholds } from '../state'
import ThresholdControls from '../components/ThresholdControls'
import UniverseSearch from '../components/UniverseSearch'

// 進入此頁前 App.tsx 已用 <ProtectedRoute role="admin"> 包好，
// 所以本元件內 isAdmin 一定為 true，不再做 admin 偵測 / 顯示登入提示。
export default function SettingsPage() {
  const { thresholds, setThresholds, reset } = useThresholds()
  const [universe, setUniverse] = useState<UniverseRow[]>([])
  const [etlCodes, setEtlCodes] = useState<string[]>([])
  const [jobs, setJobs] = useState<Record<string, JobState>>({})
  const [actionMsg, setActionMsg] = useState<string | null>(null)

  useEffect(() => {
    api.getUniverse().then((d) => setUniverse(d.rows)).catch(() => {})
  }, [])

  const nameByCode = useMemo(() => {
    const m = new Map<string, UniverseRow>()
    for (const r of universe) m.set(r.stock_id, r)
    return m
  }, [universe])

  const etlSet = useMemo(() => new Set(etlCodes), [etlCodes])

  useEffect(() => {
    const tick = () => api.getEtlStatus().then(setJobs).catch(() => {})
    tick()
    const id = setInterval(tick, 1500)
    return () => clearInterval(id)
  }, [])

  const addEtlCode = (code: string) => {
    if (!code || etlCodes.includes(code)) return
    setEtlCodes([...etlCodes, code])
  }
  const removeEtlCode = (code: string) =>
    setEtlCodes(etlCodes.filter((c) => c !== code))
  const clearEtl = () => setEtlCodes([])

  const hasSelection = etlCodes.length > 0
  const pricesRunning = jobs.prices?.status === 'running'
  const fundRunning = jobs.fundamentals?.status === 'running'
  const chipsRunning = jobs.chips?.status === 'running'
  const valuationRunning = jobs.valuation?.status === 'running'
  const anyRunning = pricesRunning || fundRunning || chipsRunning || valuationRunning

  const trigger = async (name: string, fn: () => Promise<{ started: boolean; message: string }>) => {
    setActionMsg(`觸發 ${name}…`)
    try {
      const r = await fn()
      setActionMsg(`${name}: ${r.started ? '✓ 已啟動' : '⚠️ 未啟動'} (${r.message})`)
    } catch (e: any) {
      setActionMsg(`${name}: ✗ ${e?.message ?? e}`)
    }
  }

  const runAll = async () => {
    if (!hasSelection) return
    setActionMsg('觸發 全部更新…')
    const tasks: Array<[string, () => Promise<{ started: boolean; message: string }>]> = [
      ['prices', () => api.runPrices(false, etlCodes)],
      ['fundamentals', () => api.runFundamentals(etlCodes)],
      ['chips', () => api.runChips(etlCodes)],
      ['valuation', () => api.runValuation(etlCodes)],
    ]
    const results = await Promise.allSettled(tasks.map(([, fn]) => fn()))
    const lines = results.map((r, i) => {
      const name = tasks[i][0]
      if (r.status === 'fulfilled') {
        return `${name}: ${r.value.started ? '✓' : '⚠️'} ${r.value.message}`
      }
      return `${name}: ✗ ${(r.reason as any)?.message ?? r.reason}`
    })
    setActionMsg(lines.join('  |  '))
  }

  return (
    <>
      <div className="panel">
        <h2>訊號條件（瀏覽器本機儲存）</h2>
        <ThresholdControls value={thresholds} onChange={setThresholds} />
        <div style={{ marginTop: 10 }}>
          <button className="ghost" onClick={reset}>還原預設</button>
        </div>
      </div>

      <div className="panel">
        <h2>資料更新（admin）</h2>
        <div className="muted" style={{ marginBottom: 8, fontSize: 12 }}>
          從全市場下拉選股要單支更新的股票，按下面任一顆按鈕觸發 ETL。
          全 universe 的排程更新交給 cron（不在 UI 操作）。
        </div>
        <div style={{ marginBottom: 10 }}>
          <UniverseSearch
            universe={universe}
            onSelect={(r) => addEtlCode(r.stock_id)}
            placeholder={`🔍 輸入代號或名稱加入更新清單（${universe.length || '…'} 檔可查）`}
            excludedCodes={etlSet}
          />
        </div>
        {hasSelection ? (
          <div className="watch-list" style={{ marginBottom: 10 }}>
            {etlCodes.map((c) => {
              const meta = nameByCode.get(c)
              return (
                <span key={c} className="watch-chip selected" title={meta?.industry ?? ''}>
                  <span style={{ fontFamily: 'monospace' }}>{c}</span>
                  {meta && <span className="muted" style={{ marginLeft: 2 }}>{meta.stock_name}</span>}
                  <button onClick={() => removeEtlCode(c)} title="移除">×</button>
                </span>
              )
            })}
            <button
              className="ghost"
              onClick={clearEtl}
              style={{ padding: '3px 10px', fontSize: 12, marginLeft: 6 }}
            >
              清除全部
            </button>
          </div>
        ) : (
          <div className="muted" style={{ marginBottom: 10, fontSize: 12 }}>
            尚未選擇任何股票。
          </div>
        )}
        <div className="row-actions" style={{ marginBottom: 12 }}>
          <button onClick={runAll} disabled={anyRunning || !hasSelection} title="同時觸發價格 / 基本面 / 籌碼 / 估值">
            全部更新{hasSelection ? `（${etlCodes.length}）` : ''}
          </button>
          <button onClick={() => trigger('prices', () => api.runPrices(false, etlCodes))} disabled={pricesRunning || !hasSelection}>
            更新價格{hasSelection ? `（${etlCodes.length}）` : ''}
          </button>
          <button className="ghost" onClick={() => trigger('prices(backfill)', () => api.runPrices(true, etlCodes))} disabled={pricesRunning || !hasSelection}>
            回補價格（--backfill）{hasSelection ? `（${etlCodes.length}）` : ''}
          </button>
          <button onClick={() => trigger('fundamentals', () => api.runFundamentals(etlCodes))} disabled={fundRunning || !hasSelection}>
            更新基本面 / 營收{hasSelection ? `（${etlCodes.length}）` : ''}
          </button>
          <button onClick={() => trigger('chips', () => api.runChips(etlCodes))} disabled={chipsRunning || !hasSelection}>
            更新籌碼（三大法人）{hasSelection ? `（${etlCodes.length}）` : ''}
          </button>
          <button onClick={() => trigger('valuation', () => api.runValuation(etlCodes))} disabled={valuationRunning || !hasSelection}>
            更新估值（PER/PBR/殖利率）{hasSelection ? `（${etlCodes.length}）` : ''}
          </button>
        </div>
        {actionMsg && (
          <div
            className="muted"
            style={{
              marginBottom: 12,
              padding: '8px 10px',
              background: '#11141a',
              borderLeft: '3px solid var(--accent)',
              borderRadius: 4,
              fontSize: 12,
              lineHeight: 1.6,
              wordBreak: 'break-all',
            }}
          >
            {actionMsg}
          </div>
        )}
        {(['prices', 'fundamentals', 'chips', 'valuation'] as const).map((name) => {
          const j = jobs[name]
          if (!j) return null
          return (
            <div key={name} style={{ marginBottom: 12 }}>
              <div className="muted" style={{ marginBottom: 4 }}>
                <strong style={{ color: 'var(--text)' }}>{name}</strong> · 狀態：
                <span className={j.status === 'success' ? 'up' : j.status === 'error' ? 'down' : ''}>
                  {' '}{j.status}
                </span>
                {j.started_at && <> · 開始 {j.started_at}</>}
                {j.finished_at && <> · 結束 {j.finished_at}</>}
                {j.returncode !== null && <> · rc={j.returncode}</>}
              </div>
              <div className="log">{j.log.join('\n')}</div>
            </div>
          )
        })}
      </div>
    </>
  )
}
