import { useEffect, useMemo, useState } from 'react'
import { TagProposal, TagReviewItem, TagVocabularyItem, UniverseRow, api } from '../api'
import UniverseSearch from '../components/UniverseSearch'

function fmtCap(yi: number | null): string {
  if (yi == null) return '—'
  if (yi >= 10000) return `${(yi / 10000).toFixed(1)} 兆`
  return `${yi.toFixed(0)} 億`
}

function ConfBadge({ conf }: { conf: number | null }) {
  if (conf == null) return <span className="muted">—</span>
  const color = conf < 0.3 ? '#ff5c5c' : conf < 0.5 ? '#e0b341' : '#7fd17f'
  return <span style={{ color, fontVariantNumeric: 'tabular-nums' }}>{conf.toFixed(2)}</span>
}

function extractDetail(e: any): string {
  const msg = String(e?.message ?? e)
  const m = msg.match(/\{"detail":"([^"]+)"\}/)
  return m ? m[1] : msg
}

// 把 Level 2 vocabulary 依 group_name 分組，給 <optgroup> 用
function groupLevel2(level2: TagVocabularyItem[]): { group: string; tags: TagVocabularyItem[] }[] {
  const order: string[] = []
  const by: Record<string, TagVocabularyItem[]> = {}
  for (const t of level2) {
    const g = t.group_name ?? '其他'
    if (!by[g]) {
      by[g] = []
      order.push(g)
    }
    by[g].push(t)
  }
  return order.map((g) => ({ group: g, tags: by[g] }))
}

// 共用編輯器：primary 下拉（按 group 分組）+ level3 toggle chips + 儲存。
// init from `item`；用 key={item.code} 強制重新掛載即可換股票重置 state。
function TagEditorBody({
  item,
  level2Groups,
  level3,
  onSaved,
}: {
  item: TagReviewItem
  level2Groups: { group: string; tags: TagVocabularyItem[] }[]
  level3: TagVocabularyItem[]
  onSaved: () => void
}) {
  const [primary, setPrimary] = useState(item.primary_tag ?? '')
  const [selL3, setSelL3] = useState<Set<string>>(new Set(item.level3))
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const toggleL3 = (tag: string) => {
    setSelL3((prev) => {
      const next = new Set(prev)
      if (next.has(tag)) next.delete(tag)
      else next.add(tag)
      return next
    })
  }

  const onSave = async () => {
    setErr(null)
    if (!primary) {
      setErr('請先選一個主分類 (Level 2)')
      return
    }
    setBusy(true)
    try {
      await api.saveTagOverride(item.code, primary, Array.from(selL3))
      onSaved()
    } catch (e: any) {
      setErr(extractDetail(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <span className="muted" style={{ fontSize: 12, minWidth: 90 }}>主分類 (Level 2)</span>
        <select
          className="select"
          value={primary}
          onChange={(e) => setPrimary(e.target.value)}
          disabled={busy}
          style={{ minWidth: 'min(260px, 100%)' }}
        >
          <option value="">（未分類，請選）</option>
          {level2Groups.map((g) => (
            <optgroup key={g.group} label={g.group}>
              {g.tags.map((t) => (
                <option key={t.tag} value={t.tag}>{t.tag}</option>
              ))}
            </optgroup>
          ))}
        </select>
      </div>
      <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
        <span className="muted" style={{ fontSize: 12, minWidth: 90, paddingTop: 4 }}>概念 (Level 3)</span>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
          {level3.map((t) => {
            const on = selL3.has(t.tag)
            return (
              <button
                key={t.tag}
                onClick={() => toggleL3(t.tag)}
                disabled={busy}
                title={t.description ?? ''}
                style={{
                  padding: '2px 9px',
                  fontSize: 11,
                  borderRadius: 12,
                  cursor: 'pointer',
                  border: on ? '1px solid #4a90d9' : '1px solid #333',
                  background: on ? '#1d3a52' : 'transparent',
                  color: on ? '#bcd9f2' : '#9aa0ab',
                }}
              >
                {t.tag}
              </button>
            )
          })}
        </div>
      </div>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
        <button onClick={onSave} disabled={busy} style={{ padding: '3px 14px', fontSize: 12 }}>
          {busy ? '儲存中…' : '儲存 (manual override)'}
        </button>
        {err && <span style={{ color: '#ff5c5c', fontSize: 12 }}>{err}</span>}
        <span className="muted" style={{ fontSize: 11 }}>
          儲存後此檔標為 source=manual（最高優先，不再被 gemini 重標覆蓋）。
        </span>
      </div>
    </div>
  )
}

function ReviewRow({
  item,
  level2Groups,
  level3,
  onSaved,
}: {
  item: TagReviewItem
  level2Groups: { group: string; tags: TagVocabularyItem[] }[]
  level3: TagVocabularyItem[]
  onSaved: (code: string) => void
}) {
  const [editing, setEditing] = useState(false)

  return (
    <>
      <tr>
        <td style={{ textAlign: 'left' }}>
          <b>{item.code}</b> <span style={{ marginLeft: 4 }}>{item.name ?? '—'}</span>
        </td>
        <td className="muted" style={{ fontSize: 12 }}>{item.industry ?? '—'}</td>
        <td style={{ fontVariantNumeric: 'tabular-nums' }}>{fmtCap(item.market_cap_yi)}</td>
        <td>
          <span className="tag">{item.primary_tag ?? '—'}</span>
          {item.primary_group && (
            <span className="muted" style={{ fontSize: 11, marginLeft: 6 }}>{item.primary_group}</span>
          )}
        </td>
        <td><ConfBadge conf={item.confidence} /></td>
        <td>
          <button
            className="ghost"
            onClick={() => setEditing(!editing)}
            style={{ padding: '2px 10px', fontSize: 11 }}
          >
            {editing ? '取消' : '修正'}
          </button>
        </td>
      </tr>
      {editing && (
        <tr>
          <td colSpan={6} style={{ background: '#11141a', padding: '12px 14px' }}>
            <TagEditorBody
              item={item}
              level2Groups={level2Groups}
              level3={level3}
              onSaved={() => onSaved(item.code)}
            />
          </td>
        </tr>
      )}
    </>
  )
}

// 搜代號 → 直接 override（不限信心 / 來源，補審核清單只列低信心的盲點）
function SearchOverridePanel({
  level2Groups,
  level3,
  onSaved,
}: {
  level2Groups: { group: string; tags: TagVocabularyItem[] }[]
  level3: TagVocabularyItem[]
  onSaved: (code: string) => void
}) {
  const [universe, setUniverse] = useState<UniverseRow[]>([])
  const [found, setFound] = useState<TagReviewItem | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [savedMsg, setSavedMsg] = useState<string | null>(null)

  useEffect(() => {
    api.getUniverse().then((d) => setUniverse(d.rows)).catch(() => {})
  }, [])

  const onPick = async (row: UniverseRow) => {
    setErr(null)
    setSavedMsg(null)
    setFound(null)
    setBusy(true)
    try {
      const item = await api.getTagForOverride(row.stock_id)
      setFound(item)
    } catch (e: any) {
      setErr(extractDetail(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="panel">
      <h2>
        搜股票 → 直接修正
        <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
          不限信心 / 來源 —— 高信心但你知道標錯的也能在這改
        </span>
      </h2>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <UniverseSearch
          universe={universe}
          onSelect={onPick}
          clearOnSelect={false}
          placeholder="🔍 代號或中文名（如 福裕 / 4513）"
        />
        {busy && <span className="muted" style={{ fontSize: 12 }}>查詢中…</span>}
        {err && <span style={{ color: '#ff5c5c', fontSize: 12 }}>{err}</span>}
        {savedMsg && <span style={{ color: '#7fd17f', fontSize: 12 }}>{savedMsg}</span>}
      </div>

      {found && (
        <div style={{ marginTop: 12, padding: '12px 14px', background: '#11141a', borderRadius: 6 }}>
          <div style={{ marginBottom: 10, fontSize: 13 }}>
            <b>{found.code}</b> {found.name ?? '—'}
            <span className="muted" style={{ fontSize: 12, marginLeft: 10 }}>
              {found.industry ?? '—'} · {fmtCap(found.market_cap_yi)}
            </span>
            <span style={{ marginLeft: 10 }}>
              現分類：
              <span className="tag">{found.primary_tag ?? '未分類'}</span>
              <span className="muted" style={{ fontSize: 11, marginLeft: 6 }}>
                {found.source ?? '無'}
                {found.confidence != null && (
                  <> · conf <ConfBadge conf={found.confidence} /></>
                )}
              </span>
            </span>
          </div>
          <TagEditorBody
            key={found.code}
            item={found}
            level2Groups={level2Groups}
            level3={level3}
            onSaved={() => {
              setSavedMsg(`✓ ${found.code} 已儲存為 manual override`)
              onSaved(found.code)
              // 重新拉一次顯示最新狀態（source 變 manual）
              api.getTagForOverride(found.code).then(setFound).catch(() => {})
            }}
          />
        </div>
      )}
    </div>
  )
}

// Stage C：LLM 判斷「現有 primary 標錯」的改分類提案（補高信心盲點）
function ProposalsPanel() {
  const [items, setItems] = useState<TagProposal[] | null>(null)
  const [busy, setBusy] = useState<Set<string>>(new Set())
  const [err, setErr] = useState<string | null>(null)

  const load = () => {
    setErr(null)
    api
      .listTagProposals()
      .then((d) => setItems(d.items))
      .catch((e) => setErr(String(e?.message ?? e)))
  }
  useEffect(() => {
    load()
  }, [])

  const act = async (code: string, kind: 'apply' | 'dismiss') => {
    setBusy((p) => new Set(p).add(code))
    setErr(null)
    try {
      if (kind === 'apply') await api.applyTagProposal(code)
      else await api.dismissTagProposal(code)
      setItems((prev) => (prev ? prev.filter((p) => p.code !== code) : prev))
    } catch (e: any) {
      setErr(extractDetail(e))
    } finally {
      setBusy((p) => {
        const n = new Set(p)
        n.delete(code)
        return n
      })
    }
  }

  if (items && items.length === 0) return null // 沒提案就不佔版面

  return (
    <div className="panel">
      <h2>
        ⚑ LLM 建議改分類
        {items && (
          <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
            {items.length} 筆待核准（drift 偵測抓「高信心但可能標錯」）
          </span>
        )}
      </h2>
      {err && <div className="banner-warn">{err}</div>}
      {items && items.length > 0 && (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th style={{ textAlign: 'left' }}>代號 / 名稱</th>
                <th>市值</th>
                <th>現分類 → 建議</th>
                <th>信心</th>
                <th style={{ textAlign: 'left' }}>理由</th>
                <th>動作</th>
              </tr>
            </thead>
            <tbody>
              {items.map((p) => {
                const b = busy.has(p.code)
                return (
                  <tr key={p.code}>
                    <td style={{ textAlign: 'left' }}>
                      <b>{p.code}</b> <span style={{ marginLeft: 4 }}>{p.name ?? '—'}</span>
                    </td>
                    <td style={{ fontVariantNumeric: 'tabular-nums' }}>{fmtCap(p.market_cap_yi)}</td>
                    <td>
                      <span className="tag" style={{ opacity: 0.6 }}>{p.current_tag}</span>
                      <span style={{ margin: '0 6px' }}>→</span>
                      <span className="tag" style={{ background: '#1d3a52', color: '#bcd9f2' }}>
                        {p.suggested_tag}
                      </span>
                    </td>
                    <td><ConfBadge conf={p.confidence} /></td>
                    <td className="muted" style={{ textAlign: 'left', fontSize: 12, maxWidth: 280 }}>
                      {p.reason ?? '—'}
                    </td>
                    <td>
                      <div style={{ display: 'inline-flex', gap: 6 }}>
                        <button
                          onClick={() => act(p.code, 'apply')}
                          disabled={b}
                          style={{ padding: '2px 10px', fontSize: 11 }}
                        >
                          採納
                        </button>
                        <button
                          className="ghost"
                          onClick={() => act(p.code, 'dismiss')}
                          disabled={b}
                          style={{ padding: '2px 10px', fontSize: 11 }}
                        >
                          駁回
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="muted" style={{ fontSize: 11, marginTop: 8, lineHeight: 1.6 }}>
        採納 = 把建議套成 manual override（保留現有 level3 概念標），此檔之後不再被自動重標 / 偵測覆蓋。
        駁回 = 保留現分類；同一個建議不會再跳出來。
      </div>
    </div>
  )
}

export default function TagReviewPage() {
  const [data, setData] = useState<TagReviewItem[] | null>(null)
  const [total, setTotal] = useState(0)
  const [level2, setLevel2] = useState<TagVocabularyItem[]>([])
  const [level3, setLevel3] = useState<TagVocabularyItem[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)

  const load = () => {
    setLoadError(null)
    Promise.all([api.listTagReview(300), api.getTagVocabulary()])
      .then(([rev, vocab]) => {
        setData(rev.items)
        setTotal(rev.total)
        setLevel2(vocab.level2)
        setLevel3(vocab.level3)
      })
      .catch((e) => setLoadError(String(e?.message ?? e)))
  }

  useEffect(() => {
    load()
  }, [])

  const level2Groups = useMemo(() => groupLevel2(level2), [level2])

  // 從待審清單移除已審的那檔（樂觀更新）
  const removeFromList = (code: string) => {
    setData((prev) => {
      if (!prev) return prev
      const next = prev.filter((it) => it.code !== code)
      if (next.length !== prev.length) setTotal((t) => Math.max(0, t - 1))
      return next
    })
  }

  return (
    <>
      <ProposalsPanel />

      <SearchOverridePanel
        level2Groups={level2Groups}
        level3={level3}
        onSaved={removeFromList}
      />

      <div className="panel">
        <h2>
          低信心待審清單
          {data && (
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              待審 {total} 檔（顯示前 {data.length}，按市值排序）
            </span>
          )}
        </h2>
        <div className="muted" style={{ fontSize: 12, marginBottom: 10, lineHeight: 1.6 }}>
          這裡列出 Gemini 自動打標時信心不足（confidence &lt; 0.5）且尚未人工修正的股票。
          市值大的排前面。⚠️ 注意：confidence ≥ 0.5 的「高信心」標記不在此清單（自動套用、未驗證），
          若你知道某檔高信心標錯，用上方「搜代號」直接改。
        </div>
        {loadError && <div className="banner-warn">{loadError}</div>}
        {data && data.length === 0 && (
          <div className="muted" style={{ fontSize: 13 }}>目前沒有待審的低信心 tag 🎉</div>
        )}
        {data && data.length > 0 && (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th style={{ textAlign: 'left' }}>代號 / 名稱</th>
                  <th>產業 (FinMind)</th>
                  <th>市值</th>
                  <th>現主分類</th>
                  <th>信心</th>
                  <th>動作</th>
                </tr>
              </thead>
              <tbody>
                {data.map((it) => (
                  <ReviewRow
                    key={it.code}
                    item={it}
                    level2Groups={level2Groups}
                    level3={level3}
                    onSaved={removeFromList}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  )
}
