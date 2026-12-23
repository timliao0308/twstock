import { useEffect, useState } from 'react'
import {
  api,
  DataFreshnessResponse,
  DataFreshnessRow,
  EtlRun,
  EtlRunsResponse,
} from '../api'

const STATUS_COLOR: Record<EtlRun['status'], string> = {
  success: '#4ade80',
  // partial = 跑完了但有部分失敗（如 N 篇新聞 LLM 分析失敗）。用琥珀色跟
  // success 區分開 —— 這正是 2026-08 LLM 事故三個月沒被發現的位置。
  partial: '#fbbf24',
  running: '#5aa9ff',
  error: '#ff5c5c',
  cancelled: '#8a93a4',
  interrupted: '#f0a85a',
}

const TRIGGER_LABEL: Record<EtlRun['triggered_by'], string> = {
  cron: '排程',
  manual: 'UI',
  cli: 'CLI',
  unknown: '?',
  catchup: '開機補跑',
}

function fmtDuration(sec: number | null): string {
  if (sec == null) return '—'
  if (sec < 60) return `${sec}s`
  if (sec < 3600) return `${Math.floor(sec / 60)}m ${sec % 60}s`
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  return `${h}h ${m}m`
}

function fmtWait(sec: number | null): string {
  if (sec == null || sec === 0) return '—'
  if (sec < 60) return `${sec.toFixed(1)}s`
  if (sec < 3600) return `${Math.floor(sec / 60)}m ${Math.round(sec % 60)}s`
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  return `${h}h ${m}m`
}

/**
 * LLM run 的後端用量摘要（`{alias, calls}`）。
 *
 * **刻意不做任何判斷**：2026-09-03 遷到 llm-gateway 之後，「這次跑在地端還是雲端」
 * 是 gateway 的路由決策，契約也明說不承諾同一別名由同一顆模型服務
 * （CONTRACT §3）—— 在這裡標紅標黃等於 client 去judge gateway 的正常行為。
 * 要看錢與趨勢請去 gateway 的 Admin UI，那才是權威。這裡只忠實顯示分佈。
 *
 * 相容舊資料：遷移前的列是 `{primary, calls}`，`alias` 會是 undefined。
 */
function llmInfo(r: EtlRun): { alias: string | null; text: string } | null {
  const usage = r.llm_usage
  if (!usage?.calls) return null
  const entries = Object.entries(usage.calls).filter(([, n]) => n > 0)
  if (entries.length === 0) return null
  return {
    alias: usage.alias ?? null,
    text: entries
      .sort(([, a], [, b]) => b - a)
      .map(([k, n]) => `${k} ${n}`)
      .join(' · '),
  }
}

/**
 * 「來源」欄。走 gateway 的 run（`source` 形如 `gateway:bulk`）顯示別名，
 * 其餘沿用 SOURCE_LABEL —— `update_news` 的 source 是 `cnyes`（新聞來源，正確），
 * 不該被 LLM 後端蓋掉。實際落在哪顆後端在展開列裡。
 */
function SourceCell({ r }: { r: EtlRun }) {
  const label = r.source ? (SOURCE_LABEL[r.source] ?? r.source) : '—'
  return <>{r.source?.startsWith('gateway:') ? r.source.slice(8) : label}</>
}

const SOURCE_LABEL: Record<string, string> = {
  twstock: 'twstock',
  finmind: 'FinMind',
  yfinance: 'yfinance',
  mops: 'MOPS',
  twse_tpex: 'TWSE/TPEx',
}

function fmtTime(iso: string | null): string {
  if (!iso) return '—'
  return iso.replace('T', ' ').slice(5, 16) // MM-DD HH:MM
}

function freshClass(daysAgo: number | null, cadence: DataFreshnessRow['cadence']): string {
  if (daysAgo == null) return ''
  // 兩態：在該節奏的週期內 → 綠（健康）；超過 → 紅（過期）。
  const limit = { daily: 3, weekly: 10, monthly: 35, quarterly: 100 }[cadence]
  return daysAgo <= limit ? 'up' : 'down'
}

const CADENCE_LABEL: Record<DataFreshnessRow['cadence'], string> = {
  daily: '每日',
  weekly: '每週',
  monthly: '每月',
  quarterly: '每季',
}

/**
 * codes 三狀態顯示：
 *   succeeded ✓（綠/預設色）· failed ✗（紅）· skipped ⊘（灰，pre-scan 跳過的）
 *
 * - 任一值 > 0 才出現該段；全 0/null 顯示「—」
 * - pre-scan 前的舊紀錄 codes_skipped 為 null → 退化成 `N ✓`（向後相容）
 * - 常見三種型態：
 *     pre-scan 命中全部:        `685 ⊘`
 *     pre-scan + 少量補抓:      `1 ✓ · 684 ⊘`
 *     有失敗:                   `2 ✓ · 1 ✗ · 682 ⊘`
 *     舊紀錄 / 非 code-loop ETL: `685 ✓` 或 `—`
 */
function CodesCell({ r }: { r: EtlRun }) {
  const ok = r.codes_succeeded
  const fail = r.codes_failed
  const skip = r.codes_skipped
  const segments: { label: string; cls?: string; title: string }[] = []
  if (ok != null && ok > 0) {
    segments.push({ label: `${ok} ✓`, title: `succeeded：實際打 FinMind 成功 ${ok} 檔` })
  }
  if (fail != null && fail > 0) {
    segments.push({ label: `${fail} ✗`, cls: 'down', title: `failed：FinMind 呼叫失敗 ${fail} 檔` })
  }
  if (skip != null && skip > 0) {
    segments.push({ label: `${skip} ⊘`, cls: 'muted', title: `skipped：pre-scan 判定資料已最新、跳過 FinMind ${skip} 檔` })
  }
  if (segments.length === 0) return <>—</>
  return (
    <>
      {segments.map((seg, i) => (
        <span key={i}>
          {i > 0 && <span className="muted"> · </span>}
          <span className={seg.cls} title={seg.title}>{seg.label}</span>
        </span>
      ))}
    </>
  )
}

function TodayPanel({ runs }: { runs: EtlRun[] }) {
  const today = new Date().toISOString().slice(0, 10)
  const todayRuns = runs.filter((r) => r.started_at.slice(0, 10) === today)
  const byJob = new Map<string, EtlRun>()
  for (const r of todayRuns) {
    if (!byJob.has(r.job_name)) byJob.set(r.job_name, r) // sorted DESC, first = latest
  }
  const dow = new Date().getDay()
  const isWeekday = dow >= 1 && dow <= 5
  const dowLabel = ['日', '一', '二', '三', '四', '五', '六'][dow]

  return (
    <div className="panel">
      <h2>
        今日總覽
        <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
          {today}（星期{dowLabel}{!isWeekday && ' — morning/daily 排程不跑'}）
        </span>
      </h2>
      {todayRuns.length === 0 ? (
        <div className="muted" style={{ fontSize: 13 }}>
          今日尚未有任何 ETL 執行紀錄。{!isWeekday && ' （週末本來就不跑）'}
        </div>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th style={{ textAlign: 'left' }}>Job</th>
                <th>資料源</th>
                <th>狀態</th>
                <th>觸發</th>
                <th>開始</th>
                <th>耗時</th>
                <th title="✓ 成功 · ✗ 失敗 · ⊘ pre-scan 跳過">codes (✓·✗·⊘)</th>
                <th>+rows</th>
              </tr>
            </thead>
            <tbody>
              {[...byJob.values()].map((r) => (
                <tr key={r.id}>
                  <td style={{ textAlign: 'left', fontFamily: 'monospace' }}>{r.job_name}</td>
                  <td className="muted"><SourceCell r={r} /></td>
                  <td><span style={{ color: STATUS_COLOR[r.status], fontWeight: 600 }}>{r.status}</span></td>
                  <td className="muted">{TRIGGER_LABEL[r.triggered_by]}</td>
                  <td>{fmtTime(r.started_at)}</td>
                  <td>{fmtDuration(r.duration_sec)}</td>
                  <td><CodesCell r={r} /></td>
                  <td>{r.rows_inserted?.toLocaleString() ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function FreshnessPanel({ data }: { data: DataFreshnessResponse | null }) {
  if (!data) return null
  return (
    <div className="panel">
      <h2>
        資料新鮮度
        <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
          各表最後更新 · {data.computed_at}
        </span>
      </h2>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th style={{ textAlign: 'left' }}>表</th>
              <th>節奏</th>
              <th>最新</th>
              <th>距今</th>
              <th>當日 codes</th>
              <th>總列數</th>
            </tr>
          </thead>
          <tbody>
            {data.tables.map((t) => (
              <tr key={t.table}>
                <td style={{ textAlign: 'left', fontFamily: 'monospace' }}>{t.table}</td>
                <td className="muted">{CADENCE_LABEL[t.cadence]}</td>
                <td>{t.latest ?? '—'}</td>
                <td className={freshClass(t.days_ago, t.cadence)}>
                  {t.days_ago == null ? '—' : t.days_ago === 0 ? '今天' : `${t.days_ago} 天前`}
                </td>
                <td>{t.codes_on_latest ?? '—'}</td>
                <td>{t.total_rows?.toLocaleString() ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="muted" style={{ marginTop: 8, fontSize: 11, lineHeight: 1.6 }}>
        節奏說明：在週期內標綠（每日 ≤ 3 天 / 每週 ≤ 10 天 / 每月 ≤ 35 天 / 每季 ≤ 100 天），超過則標紅。
        季表的「最新」是 quarter_end 或上次 init job 跑的日期，會比今日早幾十天屬正常。
      </div>
    </div>
  )
}

function RunRow({ r, expanded, onToggle }: { r: EtlRun; expanded: boolean; onToggle: () => void }) {
  return (
    <>
      <tr style={{ cursor: 'pointer', background: expanded ? '#181c25' : undefined }} onClick={onToggle}>
        <td className="muted" style={{ width: 18 }}>{expanded ? '▼' : '▶'}</td>
        <td style={{ textAlign: 'left', fontFamily: 'monospace' }}>{r.job_name}</td>
        <td className="muted"><SourceCell r={r} /></td>
        <td><span style={{ color: STATUS_COLOR[r.status], fontWeight: 600 }}>{r.status}</span></td>
        <td className="muted">{TRIGGER_LABEL[r.triggered_by]}</td>
        <td>{fmtTime(r.started_at)}</td>
        <td>{fmtDuration(r.duration_sec)}</td>
        <td><CodesCell r={r} /></td>
        <td>{r.rows_inserted?.toLocaleString() ?? '—'}</td>
        <td>{r.finmind_calls ?? '—'}</td>
        <td>{fmtWait(r.finmind_waits)}</td>
      </tr>
      {expanded && (
        <tr>
          <td colSpan={11} style={{ background: '#11141a', padding: '10px 14px', fontSize: 12, lineHeight: 1.7 }}>
            <div><span className="muted">id:</span> {r.id}　<span className="muted">source:</span> {r.source ?? '—'}　<span className="muted">args:</span> <code style={{ color: '#c7ccd6' }}>{r.args ?? '—'}</code></div>
            <div><span className="muted">started:</span> {r.started_at}　<span className="muted">finished:</span> {r.finished_at ?? '（still running / process killed）'}　<span className="muted">rc:</span> {r.returncode ?? '—'}</div>
            {r.failed_codes && r.failed_codes.length > 0 && (
              <div><span className="muted">失敗的 codes（{r.failed_codes.length}）:</span> <code style={{ color: '#ff5c5c' }}>{r.failed_codes.join(', ')}</code></div>
            )}
            {r.error_msg && (
              <div><span className="muted">錯誤訊息:</span> <code style={{ color: '#ff5c5c' }}>{r.error_msg}</code></div>
            )}
            {(() => {
              const llm = llmInfo(r)
              if (!llm) return null
              return (
                <div>
                  <span className="muted">LLM 後端（服務次數）:</span>{' '}
                  <code style={{ color: '#c7ccd6' }}>{llm.text}</code>
                  {llm.alias && <span className="muted">　別名: {llm.alias}</span>}
                </div>
              )
            })()}
            <div className="muted" style={{ marginTop: 4, fontSize: 11 }}>
              完整 log: <code>data/logs/*-{r.started_at.slice(0, 10)}.log</code>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

function HistoryPanel({
  runs,
  filter,
  setFilter,
  onRefresh,
}: {
  runs: EtlRunsResponse
  filter: { job: string; status: string }
  setFilter: (f: { job: string; status: string }) => void
  onRefresh: () => void
}) {
  const [expanded, setExpanded] = useState<Set<number>>(new Set())
  const toggle = (id: number) =>
    setExpanded((p) => {
      const next = new Set(p)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  return (
    <div className="panel">
      <h2>
        歷史紀錄
        <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
          最近 {runs.rows.length} / 共 {runs.total} 筆 · 點任一列展開
        </span>
      </h2>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 10, fontSize: 12, flexWrap: 'wrap' }}>
        <span className="filter-group">
        <span className="muted">job：</span>
        <select
          className="select"
          value={filter.job}
          onChange={(e) => setFilter({ ...filter, job: e.target.value })}
        >
          <option value="">全部</option>
          {[
            'prices',
            'chips',
            'valuation',
            'fundamentals',
            'macro',
            'announcements',
            'universe',
            'market_cap_snapshot',
            'shares_outstanding',
          ].map((j) => (
            <option key={j} value={j}>{j}</option>
          ))}
        </select>
        </span>
        <span className="filter-group">
        <span className="muted">status：</span>
        <select
          className="select"
          value={filter.status}
          onChange={(e) => setFilter({ ...filter, status: e.target.value })}
        >
          <option value="">全部</option>
          <option value="success">success</option>
          <option value="error">error</option>
          <option value="running">running</option>
          <option value="interrupted">interrupted</option>
          <option value="cancelled">cancelled</option>
        </select>
        </span>
        <button className="ghost" onClick={onRefresh} style={{ padding: '3px 10px', fontSize: 12 }}>
          重新整理
        </button>
      </div>
      {runs.rows.length === 0 ? (
        <div className="muted" style={{ fontSize: 13 }}>沒有紀錄符合篩選。</div>
      ) : (
        <div className="table-scroll sticky-first">
          <table>
            <thead>
              <tr>
                <th></th>
                <th style={{ textAlign: 'left' }}>Job</th>
                <th>資料源</th>
                <th>狀態</th>
                <th>觸發</th>
                <th>開始</th>
                <th>耗時</th>
                <th title="✓ 成功 · ✗ 失敗 · ⊘ pre-scan 跳過">codes (✓·✗·⊘)</th>
                <th>+rows</th>
                <th>FM calls</th>
                <th>FM 等候</th>
              </tr>
            </thead>
            <tbody>
              {runs.rows.map((r) => (
                <RunRow key={r.id} r={r} expanded={expanded.has(r.id)} onToggle={() => toggle(r.id)} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

// 進入此頁前 App.tsx 已用 <ProtectedRoute role="admin"> 包好，
// 所以本元件內 isAdmin 一定為 true。
export default function EtlMonitorPage() {
  const [runs, setRuns] = useState<EtlRunsResponse | null>(null)
  const [freshness, setFreshness] = useState<DataFreshnessResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [filter, setFilter] = useState<{ job: string; status: string }>({ job: '', status: '' })

  const load = () => {
    setError(null)
    Promise.all([
      api.getEtlRuns({ limit: 200, job: filter.job || undefined, status: filter.status || undefined }),
      api.getDataFreshness(),
    ])
      .then(([r, f]) => {
        setRuns(r)
        setFreshness(f)
      })
      .catch((e: unknown) => setError(String(e)))
  }

  useEffect(() => {
    load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filter])

  return (
    <>
      <div className="panel">
        <h2>ETL 監控</h2>
        <div className="muted" style={{ fontSize: 13, lineHeight: 1.7 }}>
          每次 ETL 執行（排程 / UI / CLI）都寫進 <code>etl_runs</code> 表。
          這頁顯示今日總覽、各資料表的新鮮度、近 200 筆歷史紀錄。
          完整 stdout/stderr 看 主機上的 <code>data/logs/*.log</code>。
        </div>
        {error && <div className="banner-warn" style={{ marginTop: 10 }}>{error}</div>}
      </div>

      {runs && <TodayPanel runs={runs.rows} />}
      <FreshnessPanel data={freshness} />
      {runs && <HistoryPanel runs={runs} filter={filter} setFilter={setFilter} onRefresh={load} />}
    </>
  )
}
