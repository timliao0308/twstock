import { useEffect, useMemo, useRef, useState } from 'react'
import { UniverseRow } from '../api'

function scoreMatch(q: string, row: UniverseRow): number {
  const id = row.stock_id
  const name = row.stock_name
  if (id === q) return 1000
  if (id.toLowerCase().startsWith(q.toLowerCase())) return 500 - (id.length - q.length)
  if (name.startsWith(q)) return 300 - (name.length - q.length) * 0.1
  if (name.includes(q)) return 200 - (name.length - q.length) * 0.1
  return 0
}

type Props = {
  universe: UniverseRow[]
  onSelect: (row: UniverseRow) => void
  placeholder?: string
  // 是否在 onSelect 後清空輸入框（add-to-list 用 true，navigate 也是 true）
  clearOnSelect?: boolean
  // 排除已存在於外部清單的代號（畫上 disabled / muted 標示）
  excludedCodes?: Set<string>
}

export default function UniverseSearch({
  universe,
  onSelect,
  placeholder,
  clearOnSelect = true,
  excludedCodes,
}: Props) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [cursor, setCursor] = useState(0)
  const containerRef = useRef<HTMLDivElement>(null)

  const suggestions = useMemo(() => {
    const q = query.trim()
    if (!q) return []
    const scored = universe
      .map((r) => ({ row: r, s: scoreMatch(q, r) }))
      .filter((x) => x.s > 0)
    scored.sort((a, b) => b.s - a.s || a.row.stock_id.localeCompare(b.row.stock_id))
    return scored.slice(0, 10).map((x) => x.row)
  }, [query, universe])

  useEffect(() => {
    setCursor(0)
  }, [query])

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (!containerRef.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDocClick)
    return () => document.removeEventListener('mousedown', onDocClick)
  }, [])

  const pick = (row: UniverseRow) => {
    if (excludedCodes?.has(row.stock_id)) return
    onSelect(row)
    if (clearOnSelect) setQuery('')
    setOpen(false)
  }

  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (!open || suggestions.length === 0) {
      if (e.key === 'Enter' && query.trim()) {
        const exact = universe.find((r) => r.stock_id === query.trim())
        if (exact) pick(exact)
      }
      return
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setCursor((c) => Math.min(c + 1, suggestions.length - 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setCursor((c) => Math.max(c - 1, 0))
    } else if (e.key === 'Enter') {
      e.preventDefault()
      pick(suggestions[cursor])
    } else if (e.key === 'Escape') {
      setOpen(false)
    }
  }

  const ph = placeholder ?? `🔍 代號或名稱（${universe.length} 檔可查）`

  return (
    <div ref={containerRef} style={{ position: 'relative', flex: '1 1 280px', maxWidth: 420 }}>
      <input
        type="text"
        value={query}
        onChange={(e) => {
          setQuery(e.target.value)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={onKey}
        placeholder={universe.length ? ph : '🔍 載入中…'}
        style={{
          width: '100%',
          padding: '6px 10px',
          fontSize: 13,
          background: 'var(--panel-2)',
          border: '1px solid #2a2f3a',
          borderRadius: 4,
          color: 'inherit',
        }}
        disabled={universe.length === 0}
      />
      {open && suggestions.length > 0 && (
        <div
          style={{
            position: 'absolute',
            top: '100%',
            left: 0,
            right: 0,
            background: 'var(--panel)',
            border: '1px solid #2a2f3a',
            borderRadius: 4,
            marginTop: 2,
            zIndex: 10,
            boxShadow: '0 4px 12px rgba(0,0,0,0.5)',
          }}
        >
          {suggestions.map((r, i) => {
            const excluded = excludedCodes?.has(r.stock_id) ?? false
            return (
              <div
                key={r.stock_id}
                onMouseDown={(e) => {
                  e.preventDefault()
                  pick(r)
                }}
                onMouseEnter={() => setCursor(i)}
                style={{
                  padding: '6px 10px',
                  cursor: excluded ? 'not-allowed' : 'pointer',
                  background: i === cursor && !excluded ? 'var(--panel-2)' : 'transparent',
                  fontSize: 13,
                  display: 'flex',
                  gap: 10,
                  alignItems: 'center',
                  opacity: excluded ? 0.45 : 1,
                }}
              >
                <span style={{ fontFamily: 'monospace', minWidth: 56 }}>{r.stock_id}</span>
                <span style={{ flex: 1 }}>{r.stock_name}</span>
                {excluded && <span className="muted" style={{ fontSize: 11 }}>已加入</span>}
                {!excluded && r.category !== 'common' && (
                  <span className="tag" style={{ marginLeft: 0 }}>{r.category.toUpperCase()}</span>
                )}
                {!excluded && r.industry && r.category === 'common' && (
                  <span className="muted" style={{ fontSize: 11 }}>{r.industry}</span>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
