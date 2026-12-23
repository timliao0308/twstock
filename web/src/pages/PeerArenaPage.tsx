import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, PeerArenaResponse, PeerArenaRow, TagVocabularyItem, UniverseRow } from '../api'
import UniverseSearch from '../components/UniverseSearch'

type SortKey =
  | 'bonus_count' | 'market_cap_yi' | 'per' | 'pbr' | 'dy'
  | 'gm_pct' | 'roe_pct' | 'rev_yoy_3m' | 'rev_yoy_1m'
  | 'momentum_4w_pct' | 'foreign_4w' | 'trust_4w'

const TAG_STORAGE_KEY = 'peer_arena.tag.v1'
const SORT_STORAGE_KEY = 'peer_arena.sort.v1'

function fmt(v: number | null, digits = 1, suffix = ''): string {
  if (v == null) return '—'
  return v.toFixed(digits) + suffix
}
function fmtCap(yi: number | null): string {
  if (yi == null) return '—'
  if (yi >= 10000) return `${(yi / 10000).toFixed(2)}兆`
  return `${yi.toFixed(0)}億`
}
function fmtSigned(v: number | null, digits = 0): string {
  if (v == null) return '—'
  const s = v.toFixed(digits)
  return v > 0 ? `+${s}` : s
}

/** PR (0..1, higher better) → 顏色 */
function prColor(pr: number | null): string {
  if (pr == null) return 'inherit'
  if (pr >= 0.83) return 'var(--good)'
  if (pr >= 0.50) return 'inherit'
  if (pr >= 0.25) return 'var(--muted)'
  return 'var(--bad)'
}

export default function PeerArenaPage() {
  const [params, setParams] = useSearchParams()
  const initTag = params.get('tag') || (() => {
    try { return localStorage.getItem(TAG_STORAGE_KEY) || '' } catch { return '' }
  })()
  const initSort = (params.get('sort') || (() => {
    try { return localStorage.getItem(SORT_STORAGE_KEY) || 'bonus_count' } catch { return 'bonus_count' }
  })()) as SortKey

  const [tag, setTag] = useState<string>(initTag)
  const [sortBy, setSortBy] = useState<SortKey>(initSort)
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>(
    (params.get('dir') === 'asc') ? 'asc' : 'desc',
  )
  const [vocab, setVocab] = useState<TagVocabularyItem[]>([])
  const [universe, setUniverse] = useState<UniverseRow[]>([])
  const [data, setData] = useState<PeerArenaResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [lookupHint, setLookupHint] = useState<string | null>(null)

  // load Level 2 tag vocabulary + universe (給 stock lookup 用)
  useEffect(() => {
    api.getTagVocabulary()
      .then(v => setVocab(v.level2))
      .catch(e => console.error('tag vocab load failed', e))
    api.getUniverse()
      .then(d => setUniverse(d.rows))
      .catch(e => console.error('universe load failed', e))
  }, [])

  const lookupByCode = async (code: string, name: string) => {
    setLookupHint(`查 ${code} ${name} 的族群…`)
    try {
      const r = await api.getStockPrimaryTag(code)
      setTag(r.primary_tag)
      setLookupHint(`✓ ${code} ${r.name} → ${r.primary_tag}`)
      setTimeout(() => setLookupHint(null), 3500)
    } catch (e: any) {
      setLookupHint(`✗ ${code} 沒 primary tag（可能未上市 / 未 LLM 打標）`)
      setTimeout(() => setLookupHint(null), 5000)
    }
  }

  // persist + URL sync
  useEffect(() => {
    try { localStorage.setItem(TAG_STORAGE_KEY, tag) } catch { /* */ }
    try { localStorage.setItem(SORT_STORAGE_KEY, sortBy) } catch { /* */ }
    const next = new URLSearchParams()
    if (tag) next.set('tag', tag)
    if (sortBy !== 'bonus_count') next.set('sort', sortBy)
    if (sortDir !== 'desc') next.set('dir', sortDir)
    setParams(next, { replace: true })
  }, [tag, sortBy, sortDir, setParams])

  // fetch
  useEffect(() => {
    if (!tag) { setData(null); return }
    setLoading(true); setError(null)
    api.getPeerArena(tag, sortBy, sortDir, 200)
      .then(setData)
      .catch(e => { setError(String(e)); setData(null) })
      .finally(() => setLoading(false))
  }, [tag, sortBy, sortDir])

  // group vocab by group_name for dropdown
  const grouped = useMemo(() => {
    const m = new Map<string, TagVocabularyItem[]>()
    for (const v of vocab) {
      const g = v.group_name || '其他'
      if (!m.has(g)) m.set(g, [])
      m.get(g)!.push(v)
    }
    return Array.from(m.entries()).sort((a, b) => a[0].localeCompare(b[0]))
  }, [vocab])

  const flipSort = (key: SortKey) => {
    if (sortBy === key) {
      setSortDir(d => d === 'desc' ? 'asc' : 'desc')
    } else {
      setSortBy(key)
      // higher-better defaults desc，lower-better (per/pbr) defaults asc
      setSortDir(['per', 'pbr'].includes(key) ? 'asc' : 'desc')
    }
  }

  const indicator = (key: SortKey) =>
    sortBy === key ? (sortDir === 'desc' ? ' ▼' : ' ▲') : ''

  return (
    <>
      <div className="panel">
        <h2>
          同業擂台
          <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
            選 Level 2 子產業 tag，看該族群所有股的 metrics + ★ icon 標族群前段
          </span>
        </h2>

        <div style={{ marginBottom: 12, display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <span className="muted">族群：</span>
          <select
            className="select"
            value={tag}
            onChange={e => setTag(e.target.value)}
            style={{ minWidth: 'min(220px, 100%)' }}
          >
            <option value="">— 選擇族群 —</option>
            {grouped.map(([groupName, items]) => (
              <optgroup key={groupName} label={groupName}>
                {items.map(t => (
                  <option key={t.tag} value={t.tag}>
                    {t.tag.replace(/^[^_]+_/, '')} ({t.count} 檔)
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
          <span className="muted" style={{ marginLeft: 8 }}>或打代號/名稱跳族群：</span>
          <div style={{ minWidth: 'min(220px, 100%)', flex: '0 1 280px' }}>
            <UniverseSearch
              universe={universe}
              onSelect={(r) => lookupByCode(r.stock_id, r.stock_name)}
              placeholder={`🔍 例如 2382 廣達 / 5443 均豪`}
            />
          </div>
          {data && (
            <span className="muted" style={{ fontSize: 12 }}>
              {data.n_stocks} 檔 ・ as of {data.as_of}
            </span>
          )}
        </div>
        {lookupHint && (
          <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>{lookupHint}</div>
        )}

        {!tag && (
          <div className="muted" style={{ padding: '20px 0' }}>
            ☝️ 先選一個族群（譬如「半導體_封測」或「散熱」）才會出現排名表
          </div>
        )}
        {error && <div className="banner-warn">{error}</div>}
        {loading && <div className="muted">載入中…</div>}
      </div>

      {data && data.rows.length > 0 && (
        <div className="panel">
          <div className="table-scroll sticky-first">
            <table style={{ fontSize: 12 }}>
              <thead>
                <tr>
                  <th>代號</th>
                  <th style={{ textAlign: 'left' }}>名稱</th>
                  <ThHint label={`市值${indicator('market_cap_yi')}`} hint="市值（億）。資料來自 market_cap_snapshot，每天 18:30 重算。" onClick={() => flipSort('market_cap_yi')} />
                  <ThHint label={`PE${indicator('per')}`} hint="本益比 = 收盤 / EPS。低=便宜=綠。虧損股 (PE≤0) 不入族群比較。" onClick={() => flipSort('per')} />
                  <ThHint label={`PB${indicator('pbr')}`} hint="股價淨值比 = 收盤 / 每股淨值。低=便宜=綠。PB≤0 不入比較。" onClick={() => flipSort('pbr')} />
                  <ThHint label={`殖利率${indicator('dy')}`} hint="現金殖利率（%）。高=配息好=綠。注意：景氣循環股殖利率高可能是「即將砍配息」陷阱。" onClick={() => flipSort('dy')} />
                  <ThHint label={`GM%${indicator('gm_pct')}`} hint="最新單季毛利率。高=產品 mix 好=綠。半導體 IC 設計 / 軟體高、EMS / 通路低。金融業 N/A。" onClick={() => flipSort('gm_pct')} />
                  <ThHint label={`ROE%${indicator('roe_pct')}`} hint="股東權益報酬率 (TTM 4 季淨利 / 期末權益)。≥15% 優等、≥20% 頂級。" onClick={() => flipSort('roe_pct')} />
                  <ThHint label={`3M YoY${indicator('rev_yoy_3m')}`} hint="近 3 個月營收 YoY 平均（%）。短中期業績趨勢，高=好=綠。" onClick={() => flipSort('rev_yoy_3m')} />
                  <ThHint label={`1M YoY${indicator('rev_yoy_1m')}`} hint="最新單月營收 YoY（%）。短期業績加速度，跟 3M 比可看「加速/減速」。" onClick={() => flipSort('rev_yoy_1m')} />
                  <ThHint label={`4w%${indicator('momentum_4w_pct')}`} hint="近 20 個交易日股價漲跌幅（%）。動能追勢派：高=綠=好；逢低派可能反過來看。" onClick={() => flipSort('momentum_4w_pct')} />
                  <ThHint label={`外資 4w${indicator('foreign_4w')}`} hint="近 20 日外資累計淨買賣（千張）。正大=外資進貨=綠；負大=外資出貨=紅。" onClick={() => flipSort('foreign_4w')} />
                  <ThHint label={`★${indicator('bonus_count')}`} hint="★ flag 數：族群動能王（3M YoY 前 10%）/ 毛利率領先（前 17%）/ ROE 領先（前 17%）/ 估值錯置（PE 前 40% 便宜）。hover row 看詳細。" onClick={() => flipSort('bonus_count')} />
                </tr>
              </thead>
              <tbody>
                {data.rows.map(r => (
                  <PeerRow key={r.code} row={r} />
                ))}
              </tbody>
            </table>
          </div>
          <div className="muted" style={{ fontSize: 11, marginTop: 10, lineHeight: 1.7 }}>
            <strong>顏色慣例</strong>：綠 = 族群前 17%（PR ≥ 0.83）／淡灰 = 族群後 25%／紅 = 族群最差 25%。
            「好」的方向：PE / PB 低、其他都高。<br />
            <strong>★ flags</strong>：族群動能王（3M YoY 前 10%）／毛利率領先（前 17%）／
            ROE 領先（前 17%）／估值錯置（PE 前 40% 便宜）。hover 欄頭看每欄詳細解釋。<br />
            <strong>注意</strong>：PE/PB 過濾 ≤ 0（虧損股不算「便宜」）。排序點擊欄頭，再點同欄反向。
            <br />
            <span style={{ color: 'var(--bad)' }}>⚠️ 反直覺提醒</span>：
            「4w 動能 +20% 顯綠」對動能追勢派是好（趨勢強）；對逢低布局派可能是「已經漲完追不到便宜」反而不好。
            <strong>顏色純粹是該指標相對族群排名，不是 buy/sell signal</strong> — 要搭配你的投資哲學判斷。
          </div>
        </div>
      )}
    </>
  )
}

function ThHint({ label, hint, onClick }: { label: string; hint: string; onClick: () => void }) {
  return (
    <th onClick={onClick} style={{ cursor: 'pointer' }}>
      <span className="hint" data-hint={hint}>{label}</span>
    </th>
  )
}

function PeerRow({ row: r }: { row: PeerArenaRow }) {
  return (
    <tr
      onClick={() => (window.location.href = `/stock/${r.code}`)}
      style={{ cursor: 'pointer' }}
    >
      <td><Link to={`/stock/${r.code}`} onClick={e => e.stopPropagation()}>{r.code}</Link></td>
      <td style={{ textAlign: 'left' }}>{r.name}</td>
      <td>{fmtCap(r.market_cap_yi)}</td>
      <td style={{ color: prColor(r.per_pr) }}>{fmt(r.per, 1)}</td>
      <td style={{ color: prColor(r.pbr_pr) }}>{fmt(r.pbr, 2)}</td>
      <td style={{ color: prColor(r.dy_pr) }}>{fmt(r.dy, 2, '%')}</td>
      <td style={{ color: prColor(r.gm_pr) }}>{fmt(r.gm_pct, 1)}</td>
      <td style={{ color: prColor(r.roe_pr) }}>{fmt(r.roe_pct, 1)}</td>
      <td style={{ color: prColor(r.rev_yoy_3m_pr) }}>{fmtSigned(r.rev_yoy_3m, 1)}%</td>
      <td>{fmtSigned(r.rev_yoy_1m, 1)}%</td>
      <td style={{ color: prColor(r.momentum_4w_pr) }}>{fmtSigned(r.momentum_4w_pct, 1)}%</td>
      <td style={{ color: prColor(r.foreign_4w_pr) }}>{r.foreign_4w == null ? '—' : fmtSigned(r.foreign_4w / 1000, 0) + 'K'}</td>
      <td title={r.bonus_flags.join(' / ')}>{r.bonus_count > 0 ? '★'.repeat(r.bonus_count) : ''}</td>
    </tr>
  )
}
