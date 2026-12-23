import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, API_BASE, ConferenceEntry, ConferencesResponse } from '../api'
import { useIsAdmin } from '../state'

function searchPdfUrl(e: ConferenceEntry): string {
  const parts = [e.stock_id, e.company_name, '法說會', '簡報']
  if (e.season) parts.push(e.season.replace('Q', ' Q'))
  return `https://www.google.com/search?q=${encodeURIComponent(parts.filter(Boolean).join(' '))}`
}

function dateOrAnnounce(e: ConferenceEntry): string {
  return e.conference_date ?? e.announce_date
}

function daysBetween(a: string, b: string): number {
  return Math.round((new Date(a).getTime() - new Date(b).getTime()) / 86400000)
}

function ConferenceRow({ e, today, onUpload, isAdmin, onSummaryClick }: {
  e: ConferenceEntry
  today: string
  onUpload: (e: ConferenceEntry) => void
  isAdmin: boolean
  onSummaryClick: (e: ConferenceEntry) => void
}) {
  const ref = dateOrAnnounce(e)
  const delta = daysBetween(ref, today)
  const dayLabel = e.conference_date ? '會議' : '公告'
  return (
    <tr>
      <td style={{ whiteSpace: 'nowrap' }}>
        <span className="muted" style={{ fontSize: 11 }}>{dayLabel}</span>{' '}
        <strong>{ref}</strong>
        <span className="muted" style={{ fontSize: 11, marginLeft: 4 }}>
          {delta === 0 ? '(今天)' : delta > 0 ? `(+${delta}d)` : `(${delta}d)`}
        </span>
      </td>
      <td>
        <Link to={`/stock/${e.stock_id}`} style={{ fontFamily: 'monospace' }}>{e.stock_id}</Link>
        {e.company_name && <span className="muted" style={{ marginLeft: 4 }}>{e.company_name}</span>}
      </td>
      <td>
        {e.host_type && <span className="tag" style={{ fontSize: 10 }}>{e.host_type}</span>}
        {e.host_broker && <span className="muted" style={{ fontSize: 11, marginLeft: 4 }}>{e.host_broker}</span>}
      </td>
      <td className="muted" style={{ fontSize: 11 }}>{e.season ?? '—'}</td>
      <td>
        <a href={searchPdfUrl(e)} target="_blank" rel="noopener noreferrer" className="ghost" style={{ padding: '2px 8px', fontSize: 11, textDecoration: 'none' }}>
          找 PDF →
        </a>
        {e.uploaded && e.summary && (
          <button onClick={() => onSummaryClick(e)} className="ghost" style={{ padding: '2px 8px', fontSize: 11, marginLeft: 4, background: '#1a3', color: 'white', borderColor: '#2c4' }}>
            ✓ 看摘要
          </button>
        )}
        {e.uploaded && !e.summary && e.summary_error && (
          <span className="tag" style={{ marginLeft: 6, background: '#a32', color: 'white', fontSize: 11 }} title={e.summary_error}>⚠️ 摘要失敗</span>
        )}
        {!e.uploaded && isAdmin && (
          <button onClick={() => onUpload(e)} className="ghost" style={{ padding: '2px 8px', fontSize: 11, marginLeft: 4 }}>
            上傳 PDF
          </button>
        )}
      </td>
    </tr>
  )
}

function UploadDialog({ entry, onClose, onUploaded }: {
  entry: ConferenceEntry
  onClose: () => void
  onUploaded: () => void
}) {
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<string>('')
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!file) return
    setBusy(true)
    setError(null)
    setProgress('上傳中…')
    const fd = new FormData()
    fd.append('stock_id', entry.stock_id)
    fd.append('source_serial', String(entry.serial_number))
    fd.append('pdf', file)
    try {
      setProgress('解析 PDF + Gemini 摘要中（5-15 秒）…')
      const r = await fetch(`${API_BASE || ''}/api/conferences/upload`, {
        method: 'POST',
        credentials: 'include',
        body: fd,
      })
      if (!r.ok) {
        const txt = await r.text()
        throw new Error(`${r.status}: ${txt}`)
      }
      const data = await r.json()
      if (data.ok === false) {
        throw new Error(data.error || 'unknown error')
      }
      onUploaded()
      onClose()
    } catch (e: unknown) {
      setError(String(e))
      setBusy(false)
    }
  }

  return (
    <div
      onClick={onClose}
      style={{
        position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100,
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          background: '#1a1d24', padding: 20, borderRadius: 8,
          minWidth: 'min(400px, 92vw)', maxWidth: 'min(500px, 92vw)', color: '#c7ccd6',
        }}
      >
        <h3 style={{ marginTop: 0 }}>上傳法說會 PDF</h3>
        <div className="muted" style={{ fontSize: 12, marginBottom: 12 }}>
          {entry.stock_id} {entry.company_name} · {entry.conference_date ?? entry.announce_date}
          {entry.host_broker && <> · {entry.host_broker}</>}
          {entry.season && <> · {entry.season}</>}
        </div>

        <input
          type="file"
          accept="application/pdf"
          onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          disabled={busy}
          style={{ width: '100%', marginBottom: 12 }}
        />
        {file && (
          <div className="muted" style={{ fontSize: 11, marginBottom: 8 }}>
            {file.name} · {(file.size / 1024 / 1024).toFixed(2)} MB
          </div>
        )}

        {progress && <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>{progress}</div>}
        {error && <div className="banner-warn" style={{ fontSize: 11, marginBottom: 8 }}>{error}</div>}

        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
          <button className="ghost" onClick={onClose} disabled={busy}>取消</button>
          <button onClick={submit} disabled={!file || busy}>
            {busy ? '處理中…' : '上傳 + 摘要'}
          </button>
        </div>
      </div>
    </div>
  )
}

function SummaryDialog({ entry, onClose }: { entry: ConferenceEntry; onClose: () => void }) {
  return (
    <div
      onClick={onClose}
      style={{
        position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100,
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          background: '#1a1d24', padding: 20, borderRadius: 8,
          width: 'min(720px, 90vw)', maxHeight: '80vh', overflow: 'auto',
          color: '#c7ccd6',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 8 }}>
          <h3 style={{ margin: 0 }}>
            {entry.stock_id} {entry.company_name} · 法說會摘要
          </h3>
          <button className="ghost" onClick={onClose}>關閉</button>
        </div>
        <div className="muted" style={{ fontSize: 11, marginBottom: 12 }}>
          {entry.conference_date ?? entry.announce_date}
          {entry.host_broker && <> · {entry.host_broker}</>}
          {entry.season && <> · {entry.season}</>}
          {entry.pdf_filename && <> · 來源：{entry.pdf_filename}</>}
          {entry.summary_model && <> · 模型：{entry.summary_model}</>}
        </div>
        <pre style={{
          whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: 13,
          fontFamily: 'inherit', lineHeight: 1.7, margin: 0,
        }}>{entry.summary}</pre>
      </div>
    </div>
  )
}

function Section({ title, color, entries, today, onUpload, isAdmin, onSummaryClick, emptyHint }: {
  title: string
  color: string
  entries: ConferenceEntry[]
  today: string
  onUpload: (e: ConferenceEntry) => void
  isAdmin: boolean
  onSummaryClick: (e: ConferenceEntry) => void
  emptyHint?: string
}) {
  if (entries.length === 0 && !emptyHint) return null
  return (
    <div style={{ marginBottom: 12 }}>
      <div style={{ fontSize: 12, color, marginBottom: 4, fontWeight: 600 }}>
        {title}（{entries.length}）
      </div>
      {entries.length > 0 ? (
        <div className="table-scroll">
          <table>
            <tbody>
              {entries.map((e) => (
                <ConferenceRow
                  key={`${e.stock_id}-${e.serial_number}`}
                  e={e}
                  today={today}
                  onUpload={onUpload}
                  isAdmin={isAdmin}
                  onSummaryClick={onSummaryClick}
                />
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="muted" style={{ fontSize: 11 }}>{emptyHint}</div>
      )}
    </div>
  )
}

export default function ConferencePanel({ codes }: { codes: string[] }) {
  const isAdmin = useIsAdmin()
  const [data, setData] = useState<ConferencesResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [uploadFor, setUploadFor] = useState<ConferenceEntry | null>(null)
  const [summaryFor, setSummaryFor] = useState<ConferenceEntry | null>(null)

  const reload = () => {
    if (codes.length === 0) {
      setData(null)
      return
    }
    setLoading(true)
    api.getConferences(codes, 30).then(setData).finally(() => setLoading(false))
  }

  useEffect(() => {
    reload()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [codes])

  const onUpload = (e: ConferenceEntry) => setUploadFor(e)
  const onSummaryClick = (e: ConferenceEntry) => setSummaryFor(e)

  if (codes.length === 0) return null

  const total = data ? data.upcoming.length + data.recent_pending.length + data.recent_done.length : 0

  return (
    <div className="panel">
      <h2>
        法說會
        <span className="muted" style={{ fontSize: 12, fontWeight: 400, marginLeft: 10 }}>
          觀察清單近 30 天 · {data?.as_of}
          {loading && <span style={{ marginLeft: 6 }}>載入中…</span>}
        </span>
      </h2>
      {data && total === 0 && (
        <div className="muted" style={{ fontSize: 13 }}>近 30 天內沒有觀察清單股票的法說會。</div>
      )}
      {data && (
        <>
          <Section title="📅 即將舉行" color="#5aa9ff" entries={data.upcoming}
                   today={data.as_of} onUpload={onUpload} isAdmin={isAdmin} onSummaryClick={onSummaryClick} />
          <Section title="⏳ 已舉行 / 待補資料" color="#f0b429" entries={data.recent_pending}
                   today={data.as_of} onUpload={onUpload} isAdmin={isAdmin} onSummaryClick={onSummaryClick} emptyHint="—" />
          {data.recent_done.length > 0 && (
            <Section title="✓ 已完成" color="#2ecc71" entries={data.recent_done}
                     today={data.as_of} onUpload={onUpload} isAdmin={isAdmin} onSummaryClick={onSummaryClick} />
          )}
        </>
      )}
      {uploadFor && (
        <UploadDialog
          entry={uploadFor}
          onClose={() => setUploadFor(null)}
          onUploaded={reload}
        />
      )}
      {summaryFor && (
        <SummaryDialog entry={summaryFor} onClose={() => setSummaryFor(null)} />
      )}
    </div>
  )
}
