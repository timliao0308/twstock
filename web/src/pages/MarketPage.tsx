import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, MacroSnapshot, MarketResponse, MarketRow, TagVocabularyItem, UniverseRow } from '../api'
import MacroBand from '../components/MacroBand'
import MopsLink from '../components/MopsLink'
import UniverseSearch from '../components/UniverseSearch'
import { useWatchlistUndo } from '../state'
import { useIsMobile } from '../hooks/useIsMobile'

const NO_INDUSTRY_KEY = '__none__'
const MIN_CAP_PRESETS = [100, 300, 500, 1000, 10000] // 億
const MIN_CAP_PREF_KEY = 'market.minCapYi.v1'
const MARKET_PREF_KEY = 'market.market.v1'
const TAG_PREF_KEY = 'market.tag.v1'
const TAG_GROUP_PREF_KEY = 'market.tagGroup.v1'
const TAG_L3_PREF_KEY = 'market.tagL3.v1'

type SortKey = 'market_cap' | 'stock_id' | 'stock_name' | 'industry' | 'close' | 'news_count'
type SortDir = 'asc' | 'desc'

function fmtCap(yi: number | null): string {
  if (yi == null) return '—'
  if (yi >= 10000) return `${(yi / 10000).toFixed(2)}兆`
  return `${yi.toFixed(0)}億`
}


function MarketBadge({ market }: { market: string }) {
  const label = market === 'twse' ? '上市' : market === 'tpex' ? '上櫃' : market
  const cls = market === 'twse' ? 'tag market-twse' : 'tag market-tpex'
  return <span className={cls}>{label}</span>
}

function NewsCell({ row, newsDate }: { row: MarketRow; newsDate: string | null }) {
  if (row.news_count === 0 || row.latest_serial == null || !newsDate) {
    return <span className="flag-na">—</span>
  }
  const hint = row.latest_subject
    ? `${row.latest_news_time ?? ''}  ${row.latest_subject}${row.news_count > 1 ? `（共 ${row.news_count} 則，點圖示打開最新一篇）` : '（點圖示打開該篇 MOPS）'}`
    : `共 ${row.news_count} 則重大訊息（點圖示打開最新一篇）`
  return (
    <span className="hint" data-hint={hint}>
      <MopsLink
        code={row.stock_id}
        date={newsDate}
        serial={row.latest_serial}
        cachedUrl={row.latest_mops_url}
        className="tag news-tag"
      >
        📢 {row.news_count}
      </MopsLink>
    </span>
  )
}

// 手機版全市場卡片。桌面 8 欄表格在 390px 要橫滑，且這頁動輒 600+ 列，
// 卡片能把「代號名稱 / 收盤 / 子產業 tag / 訊息 / 追蹤」壓進一屏可掃的密度。
function MarketCards({
  rows, newsDate, watchlist, onTagClick, onIndustryClick,
}: {
  rows: MarketRow[]
  newsDate: string | null
  watchlist: ReturnType<typeof useWatchlistUndo>
  onTagClick: (t: string) => void
  onIndustryClick: (t: string) => void
}) {
  return (
    <div className="mobile-cards">
      {rows.map((r) => (
        <div className="mcard" key={r.stock_id}>
          <div className="mcard-head">
            <span className="mcard-code"><Link to={`/stock/${r.stock_id}`}>{r.stock_id}</Link></span>
            <span className="mcard-name">{r.stock_name}</span>
            <span className="mcard-price">
              <span className="val">{r.close != null ? r.close.toFixed(2) : '—'}</span>
              <span className="chg muted">{fmtCap(r.market_cap_yi)}</span>
            </span>
          </div>
          <div className="mcard-tags">
            <MarketBadge market={r.market} />
            {r.tags?.primary ? (
              <span className="tag tag-primary" onClick={() => onTagClick(r.tags!.primary!)}>
                {r.tags.primary}{r.tags.low_conf && ' ⚠'}
              </span>
            ) : r.industry ? (
              <span className="tag" onClick={() => onIndustryClick(r.industry!)}>{r.industry}</span>
            ) : null}
            <NewsCell row={r} newsDate={newsDate} />
            <button
              className="ghost"
              style={{ padding: '2px 8px', fontSize: 12, marginLeft: 'auto' }}
              onClick={() => watchlist.toggleWithUndo(r.stock_id, r.stock_name)}
              title={watchlist.has(r.stock_id) ? '從關注清單移除' : '加入關注清單'}
            >
              {watchlist.has(r.stock_id) ? '★' : '☆'}
            </button>
          </div>
        </div>
      ))}
    </div>
  )
}

export default function MarketPage() {
  const navigate = useNavigate()
  const isMobile = useIsMobile()
  const watchlist = useWatchlistUndo()
  const [minCapYi, setMinCapYi] = useState<number>(() => {
    try {
      const v = Number(localStorage.getItem(MIN_CAP_PREF_KEY))
      return Number.isFinite(v) && v > 0 ? v : 100
    } catch {
      return 100
    }
  })
  const [market, setMarket] = useState<string | null>(() => {
    try {
      const v = localStorage.getItem(MARKET_PREF_KEY)
      return v === 'twse' || v === 'tpex' ? v : null
    } catch {
      return null
    }
  })
  const [industryFilter, setIndustryFilter] = useState<string>('') // '' = 全部
  const [tagFilter, setTagFilter] = useState<string>(() => {
    try { return localStorage.getItem(TAG_PREF_KEY) ?? '' } catch { return '' }
  })
  const [tagGroupFilter, setTagGroupFilter] = useState<string>(() => {
    try { return localStorage.getItem(TAG_GROUP_PREF_KEY) ?? '' } catch { return '' }
  })
  const [tagL3Filter, setTagL3Filter] = useState<string>(() => {
    try { return localStorage.getItem(TAG_L3_PREF_KEY) ?? '' } catch { return '' }
  })
  const [data, setData] = useState<MarketResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [sortKey, setSortKey] = useState<SortKey>('market_cap')
  const [sortDir, setSortDir] = useState<SortDir>('desc')
  const [universe, setUniverse] = useState<UniverseRow[]>([])
  // Level 2 + Level 3 都拿；前者 → 子產業 dropdown，後者 → 概念 dropdown
  const [tagVocabL2, setTagVocabL2] = useState<TagVocabularyItem[]>([])
  const [tagVocabL3, setTagVocabL3] = useState<TagVocabularyItem[]>([])
  const [macro, setMacro] = useState<MacroSnapshot | null>(null)

  useEffect(() => {
    api.getUniverse()
      .then((d) => setUniverse(d.rows))
      .catch((e) => console.error('universe load failed', e))
    api.getTagVocabulary()
      .then((v) => { setTagVocabL2(v.level2); setTagVocabL3(v.level3) })
      .catch((e) => console.error('tag vocab load failed', e))
    api.getMacroSnapshot()
      .then(setMacro)
      .catch((e) => console.error('macro snapshot load failed', e))
  }, [])

  useEffect(() => {
    try { localStorage.setItem(MIN_CAP_PREF_KEY, String(minCapYi)) } catch { /* */ }
  }, [minCapYi])
  useEffect(() => {
    try { localStorage.setItem(MARKET_PREF_KEY, market ?? '') } catch { /* */ }
  }, [market])
  useEffect(() => {
    try { localStorage.setItem(TAG_PREF_KEY, tagFilter) } catch { /* */ }
  }, [tagFilter])
  useEffect(() => {
    try { localStorage.setItem(TAG_GROUP_PREF_KEY, tagGroupFilter) } catch { /* */ }
  }, [tagGroupFilter])
  useEffect(() => {
    try { localStorage.setItem(TAG_L3_PREF_KEY, tagL3Filter) } catch { /* */ }
  }, [tagL3Filter])

  // 從 vocab 推「大類」清單 (Level 2 的 group_names)
  const groupOptions = useMemo(() => {
    const m = new Map<string, number>()
    for (const t of tagVocabL2) {
      if (!t.group_name) continue
      m.set(t.group_name, (m.get(t.group_name) ?? 0) + (t.count || 0))
    }
    return Array.from(m.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  }, [tagVocabL2])

  // 當 tag_group 設定時，子產業 dropdown 只顯示該 group 下的 Level 2
  const tagVocabL2Filtered = useMemo(() => {
    if (!tagGroupFilter) return tagVocabL2
    return tagVocabL2.filter((t) => t.group_name === tagGroupFilter)
  }, [tagVocabL2, tagGroupFilter])

  const load = () => {
    setLoading(true)
    setError(null)
    api.getMarket({
      min_cap_yi: minCapYi,
      market,
      tag: tagFilter || null,
      tag_group: tagGroupFilter || null,
      tag_l3: tagL3Filter || null,
    })
      .then((d) => setData(d))
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [minCapYi, market, tagFilter, tagGroupFilter, tagL3Filter])

  const industryGroups = useMemo(() => {
    if (!data) return new Map<string, number>()
    const m = new Map<string, number>()
    for (const r of data.rows) {
      const key = r.industry ?? NO_INDUSTRY_KEY
      m.set(key, (m.get(key) ?? 0) + 1)
    }
    return m
  }, [data])

  const visibleRows = useMemo(() => {
    if (!data) return []
    const rows = industryFilter
      ? data.rows.filter((r) => (r.industry ?? NO_INDUSTRY_KEY) === industryFilter)
      : data.rows
    const sorted = [...rows]
    const dir = sortDir === 'asc' ? 1 : -1
    sorted.sort((a, b) => {
      const av = a[sortKey] as string | number | null
      const bv = b[sortKey] as string | number | null
      if (av == null && bv == null) return 0
      if (av == null) return 1
      if (bv == null) return -1
      if (typeof av === 'number' && typeof bv === 'number') return (av - bv) * dir
      return String(av).localeCompare(String(bv)) * dir
    })
    return sorted
  }, [data, industryFilter, sortKey, sortDir])

  const headerClick = (key: SortKey) => {
    if (key === sortKey) {
      setSortDir(sortDir === 'asc' ? 'desc' : 'asc')
    } else {
      setSortKey(key)
      setSortDir(key === 'stock_id' || key === 'stock_name' || key === 'industry' ? 'asc' : 'desc')
    }
  }

  const sortIndicator = (key: SortKey) =>
    key === sortKey ? (sortDir === 'desc' ? ' ▼' : ' ▲') : ''

  const totalNewsRows = data ? data.rows.reduce((s, r) => s + (r.news_count > 0 ? 1 : 0), 0) : 0

  return (
    <>
      {macro && <MacroBand macro={macro} />}
      <div className="panel">
        <h2>全市場掃描</h2>
        <div style={{ marginBottom: 12 }}>
          <UniverseSearch
            universe={universe}
            onSelect={(r) => navigate(`/stock/${r.stock_id}`)}
          />
        </div>
        <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <span className="muted">市值門檻：</span>
            {MIN_CAP_PRESETS.map((v) => (
              <button
                key={v}
                className={minCapYi === v ? '' : 'ghost'}
                onClick={() => setMinCapYi(v)}
                style={{ padding: '3px 10px', fontSize: 12 }}
              >
                ≥ {v >= 10000 ? `${v / 10000}兆` : `${v}億`}
              </button>
            ))}
          </div>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <span className="muted">市場：</span>
            <button
              className={market === null ? '' : 'ghost'}
              onClick={() => setMarket(null)}
              style={{ padding: '3px 10px', fontSize: 12 }}
            >全部</button>
            <button
              className={market === 'twse' ? '' : 'ghost'}
              onClick={() => setMarket('twse')}
              style={{ padding: '3px 10px', fontSize: 12 }}
            >上市</button>
            <button
              className={market === 'tpex' ? '' : 'ghost'}
              onClick={() => setMarket('tpex')}
              style={{ padding: '3px 10px', fontSize: 12 }}
            >上櫃</button>
          </div>
        </div>
        {data && (
          <div className="muted" style={{ marginTop: 10, fontSize: 12 }}>
            市值快照：{data.snapshot_date ?? '—'}　|　訊息日：{data.news_date ?? '—'}　|
            符合條件 {data.total} 檔（{totalNewsRows} 檔當日有訊息）
          </div>
        )}
      </div>

      <div className="panel">
        <h2>
          列表{' '}
          {data ? `(${visibleRows.length}${industryFilter ? ` / ${data.total}` : ''})` : ''}
          {loading && <span className="muted" style={{ marginLeft: 10 }}>載入中…</span>}
        </h2>
        {error && <div className="banner-warn">{error}</div>}

        {data && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10, flexWrap: 'wrap' }}>
            {/* Level 1 — 大類 (group_name) */}
            <span className="filter-group">
              <span className="muted">大類：</span>            <select
                value={tagGroupFilter}
                onChange={(e) => {
                  setTagGroupFilter(e.target.value)
                  // 切大類時清掉子產業（避免 stale 不在新大類裡的 tag）
                  if (tagFilter) setTagFilter('')
                }}
                className="select"
                title="Level 1 大類（半導體 / 電子零組件 / AI / ...），會涵蓋該大類下所有子產業"
              >
                <option value="">全部</option>
                {groupOptions.map(([g, count]) => (
                  <option key={g} value={g}>{g} ({count})</option>
                ))}
              </select>
            </span>

            {tagGroupFilter && (
              <button
                className="ghost"
                onClick={() => setTagGroupFilter('')}
                style={{ padding: '3px 10px', fontSize: 12 }}
                title="清除大類篩選"
              >
                ✕
              </button>
            )}

            {/* Level 2 — 子產業 (primary tag) */}
            <span className="filter-group" style={{ marginLeft: 12 }}>
              <span className="muted">子產業：</span>            <select
                value={tagFilter}
                onChange={(e) => setTagFilter(e.target.value)}
                className="select"
                title="Level 2 子產業（散熱、ABF載板...）。選大類後此處會自動 narrow"
              >
                <option value="">全部</option>
                {Array.from(
                  tagVocabL2Filtered.reduce((map, t) => {
                    const g = t.group_name || '其他'
                    if (!map.has(g)) map.set(g, [])
                    map.get(g)!.push(t)
                    return map
                  }, new Map<string, TagVocabularyItem[]>()).entries(),
                )
                  .sort((a, b) => a[0].localeCompare(b[0]))
                  .map(([group, items]) => (
                    <optgroup key={group} label={group}>
                      {items
                        .filter((it) => it.count > 0)
                        .sort((a, b) => b.count - a.count)
                        .map((it) => (
                          <option key={it.tag} value={it.tag}>
                            {it.tag} ({it.count})
                          </option>
                        ))}
                    </optgroup>
                  ))}
              </select>
            </span>

            {tagFilter && (
              <button
                className="ghost"
                onClick={() => setTagFilter('')}
                style={{ padding: '3px 10px', fontSize: 12 }}
                title="清除子產業篩選"
              >
                ✕
              </button>
            )}

            {/* Level 3 — 概念股（橫切多子產業） */}
            <span className="filter-group" style={{ marginLeft: 12 }}>
              <span className="muted">概念：</span>            <select
                value={tagL3Filter}
                onChange={(e) => setTagL3Filter(e.target.value)}
                className="select"
                title="Level 3 概念股（AI伺服器、HBM、CoWoS...）會橫切篩出帶此題材的個股，跨多子產業"
              >
                <option value="">全部</option>
                {Array.from(
                  tagVocabL3.reduce((map, t) => {
                    const g = t.group_name || '其他'
                    if (!map.has(g)) map.set(g, [])
                    map.get(g)!.push(t)
                    return map
                  }, new Map<string, TagVocabularyItem[]>()).entries(),
                )
                  .sort((a, b) => a[0].localeCompare(b[0]))
                  .map(([group, items]) => (
                    <optgroup key={group} label={group}>
                      {items
                        .filter((it) => it.count > 0)
                        .sort((a, b) => b.count - a.count)
                        .map((it) => (
                          <option key={it.tag} value={it.tag}>
                            {it.tag} ({it.count})
                          </option>
                        ))}
                    </optgroup>
                  ))}
              </select>
            </span>

            {tagL3Filter && (
              <button
                className="ghost"
                onClick={() => setTagL3Filter('')}
                style={{ padding: '3px 10px', fontSize: 12 }}
                title="清除概念篩選"
              >
                ✕
              </button>
            )}

            {/* FinMind 粗 industry filter（保留參考） */}
            {industryGroups.size > 0 && (
              <>
                <span className="filter-group" style={{ marginLeft: 12 }}>
                  <span className="muted">粗產業：</span>                <select
                    value={industryFilter}
                    onChange={(e) => setIndustryFilter(e.target.value)}
                    className="select"
                    title="FinMind 粗產業（電子工業/金融保險...，保留參考）"
                  >
                    <option value="">全部 ({data.total})</option>
                    {[...industryGroups.entries()]
                      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
                      .map(([key, count]) => (
                        <option key={key} value={key}>
                          {key === NO_INDUSTRY_KEY ? '未分類' : key} ({count})
                        </option>
                      ))}
                  </select>
                </span>

                {industryFilter && (
                  <button
                    className="ghost"
                    onClick={() => setIndustryFilter('')}
                    style={{ padding: '3px 10px', fontSize: 12 }}
                    title="清除粗產業篩選"
                  >
                    ✕
                  </button>
                )}
              </>
            )}
          </div>
        )}

        {data && (
          isMobile ? (
              <MarketCards
                rows={visibleRows}
                newsDate={data?.news_date ?? null}
                watchlist={watchlist}
                onTagClick={setTagFilter}
                onIndustryClick={setIndustryFilter}
              />
            ) : (
            <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th
                    style={{ cursor: 'pointer' }}
                    onClick={() => headerClick('stock_id')}
                  >代號{sortIndicator('stock_id')}</th>
                  <th
                    style={{ cursor: 'pointer', textAlign: 'left' }}
                    onClick={() => headerClick('stock_name')}
                  >名稱{sortIndicator('stock_name')}</th>
                  <th>市場</th>
                  <th
                    style={{ cursor: 'pointer', textAlign: 'left' }}
                    onClick={() => headerClick('industry')}
                  >產業{sortIndicator('industry')}</th>
                  <th
                    style={{ cursor: 'pointer' }}
                    onClick={() => headerClick('close')}
                  >收盤{sortIndicator('close')}</th>
                  <th
                    style={{ cursor: 'pointer' }}
                    onClick={() => headerClick('market_cap')}
                  >市值{sortIndicator('market_cap')}</th>
                  <th
                    style={{ cursor: 'pointer' }}
                    onClick={() => headerClick('news_count')}
                    title={`最新公告日（${data?.news_date ?? '—'}）的重大訊息數`}
                  >最新訊息{sortIndicator('news_count')}</th>
                  <th>追蹤</th>
                </tr>
              </thead>
              <tbody>
                {visibleRows.map((r) => (
                  <tr key={r.stock_id}>
                    <td><Link to={`/stock/${r.stock_id}`}>{r.stock_id}</Link></td>
                    <td style={{ textAlign: 'left' }}>{r.stock_name}</td>
                    <td><MarketBadge market={r.market} /></td>
                    <td style={{ textAlign: 'left' }}>
                      {r.tags?.primary ? (
                        <span
                          className="tag tag-primary"
                          style={{ cursor: 'pointer' }}
                          onClick={() => setTagFilter(r.tags!.primary!)}
                          title={
                            (r.industry ? `FinMind 粗產業：${r.industry}` : '') +
                            (r.tags?.low_conf ? '（低信心待覆核）' : '') +
                            ' — 點擊只看此子產業'
                          }
                        >
                          {r.tags.primary}
                          {r.tags.low_conf && ' ⚠'}
                        </span>
                      ) : r.industry ? (
                        <span
                          className="tag"
                          style={{ cursor: 'pointer' }}
                          onClick={() => setIndustryFilter(r.industry!)}
                          title="只看此產業"
                        >{r.industry}</span>
                      ) : (
                        <span className="flag-na">—</span>
                      )}
                    </td>
                    <td>{r.close != null ? r.close.toFixed(2) : '—'}</td>
                    <td>{fmtCap(r.market_cap_yi)}</td>
                    <td><NewsCell row={r} newsDate={data?.news_date ?? null} /></td>
                    <td>
                      <button
                        className="ghost"
                        style={{ padding: '2px 8px', fontSize: 12 }}
                        onClick={() => watchlist.toggleWithUndo(r.stock_id, r.stock_name)}
                        title={watchlist.has(r.stock_id) ? '從關注清單移除' : '加入關注清單'}
                      >
                        {watchlist.has(r.stock_id) ? '★' : '☆'}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          )
        )}
      </div>
    </>
  )
}
