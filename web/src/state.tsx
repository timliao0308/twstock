import { createContext, useContext, useEffect, useMemo, useRef, useState, ReactNode } from 'react'
import { api, Thresholds } from './api'
import { useToast } from './components/Toast'

const DEFAULTS: Thresholds = {
  lookback_months: 6,
  near_support_pct: 3.0,
  trend_window: 10,
  bounce_lookback_days: 5,
  volume_ma_window: 10,
  revenue_lookback_months: 3,
  revenue_yoy_threshold: 0.0,
}

const STORAGE_KEY = 'thresholds.v2'

type Ctx = {
  thresholds: Thresholds
  setThresholds: (t: Thresholds) => void
  reset: () => void
}

const ThresholdsContext = createContext<Ctx | null>(null)

export function ThresholdsProvider({ children }: { children: ReactNode }) {
  const [thresholds, setThresholdsState] = useState<Thresholds>(() => {
    try {
      const raw = localStorage.getItem(STORAGE_KEY)
      if (raw) return { ...DEFAULTS, ...JSON.parse(raw) }
    } catch {}
    return DEFAULTS
  })

  useEffect(() => {
    api.getDefaults().then((d) => {
      // Only adopt server defaults if user hasn't customized
      if (!localStorage.getItem(STORAGE_KEY)) setThresholdsState(d)
    }).catch(() => {})
  }, [])

  const setThresholds = (t: Thresholds) => {
    setThresholdsState(t)
    localStorage.setItem(STORAGE_KEY, JSON.stringify(t))
  }
  const reset = () => {
    localStorage.removeItem(STORAGE_KEY)
    setThresholdsState(DEFAULTS)
  }
  return (
    <ThresholdsContext.Provider value={{ thresholds, setThresholds, reset }}>
      {children}
    </ThresholdsContext.Provider>
  )
}

export function useThresholds() {
  const ctx = useContext(ThresholdsContext)
  if (!ctx) throw new Error('ThresholdsProvider missing')
  return ctx
}

// 2026-05-16: 從 CF Access 改成自架 cookie auth
// Auth state：登入 / 沒登入 / 是 friend 還是 admin
type AuthUser = { username: string; role: 'friend' | 'admin' | 'family' }
type AuthCtx = {
  user: AuthUser | null
  loading: boolean
  refresh: () => Promise<void>
  login: (username: string, password: string) => Promise<void>
  logout: () => Promise<void>
}
const AuthContext = createContext<AuthCtx | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null)
  const [loading, setLoading] = useState(true)

  const refresh = async () => {
    setLoading(true)
    try {
      const me = await api.getAuthMe()
      setUser(me.authenticated ? { username: me.username, role: me.role } : null)
    } catch {
      setUser(null)
    } finally {
      setLoading(false)
    }
  }

  const login = async (username: string, password: string) => {
    const u = await api.login(username, password)
    setUser({ username: u.username, role: u.role })
  }

  const logout = async () => {
    try {
      await api.logout()
    } catch {
      /* swallow; cookie 沒了反正下次 me 也是未登入 */
    }
    setUser(null)
  }

  useEffect(() => {
    refresh()
  }, [])

  return (
    <AuthContext.Provider value={{ user, loading, refresh, login, logout }}>
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth(): AuthCtx {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('AuthProvider missing')
  return ctx
}

// 向後相容：舊組件用 useIsAdmin() / useAdmin()，內部接到 useAuth
export function useIsAdmin(): boolean {
  return useContext(AuthContext)?.user?.role === 'admin'
}

export function useAdmin() {
  const ctx = useAuth()
  return {
    isAdmin: ctx.user?.role === 'admin',
    loading: ctx.loading,
    refresh: ctx.refresh,
  }
}

// Per-user watchlist（2026-06）：登入時綁帳號、存伺服器、跨裝置同步；未登入走
// localStorage（viewer 模式）。localStorage 同時當登入後的本地快取。
const WATCHLIST_KEY = 'watchlist.codes.v1'
// per-code metadata（持有 flag + 自由備註；2026-06）。獨立 key，跟 codes 分開存，
// codes 的讀寫路徑（含登出清快取）不必動。
const WATCHLIST_META_KEY = 'watchlist.meta.v1'

export type WlMeta = { held: boolean; note: string | null }

function readLocalWatchlist(): string[] {
  try {
    const raw = localStorage.getItem(WATCHLIST_KEY)
    if (raw) {
      const parsed = JSON.parse(raw)
      if (Array.isArray(parsed)) return parsed.filter((c) => typeof c === 'string' && c.trim())
    }
  } catch {}
  return []
}

function writeLocalWatchlist(next: string[]): void {
  try {
    localStorage.setItem(WATCHLIST_KEY, JSON.stringify(next))
  } catch {}
}

function readLocalMeta(): Record<string, WlMeta> {
  try {
    const raw = localStorage.getItem(WATCHLIST_META_KEY)
    if (raw) {
      const parsed = JSON.parse(raw)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        const out: Record<string, WlMeta> = {}
        for (const [k, v] of Object.entries(parsed as Record<string, any>)) {
          if (v && typeof v === 'object')
            out[k] = { held: !!v.held, note: typeof v.note === 'string' ? v.note : null }
        }
        return out
      }
    }
  } catch {}
  return {}
}

function writeLocalMeta(next: Record<string, WlMeta>): void {
  try {
    localStorage.setItem(WATCHLIST_META_KEY, JSON.stringify(next))
  } catch {}
}

type Watchlist = {
  /** 手動關注成員（add/remove/has 的依據）。 */
  codes: string[]
  /** 儀表板實際呈現的清單 = 關注 ∪ 實際持股。持股即使沒手動關注也會出現。 */
  displayCodes: string[]
  /** per-code 視圖：held 由實際持股自動判定（唯讀）、note 為手動自由備註。 */
  meta: Record<string, WlMeta>
  has: (code: string) => boolean
  add: (code: string) => void
  /** undo 復原用：加回 + 還原 note（held 已改自動判定、不還原；登入時 PATCH 排在 PUT 之後避免 race 404）。 */
  addWithMeta: (code: string, m: WlMeta) => void
  remove: (code: string) => void
  toggle: (code: string) => void
  setNote: (code: string, note: string | null) => void
}

type ServerWatchlist = {
  codes: string[]
  items: { code: string; note: string | null }[]
  holdings: string[]
}

const WatchlistContext = createContext<Watchlist | null>(null)

// 登入狀態下的同步模型（2026-09 改寫）：
//
// **伺服器是唯一真相，client 只送「這次改了哪一檔」**（單檔 PUT / DELETE）。
// 舊版每次增刪都把整份清單 PUT 回去，於是任何拿著過時清單的畫面 —— 另一台電腦、
// 開了好幾天沒重新整理的分頁 —— 一改動就把使用者早已刪掉的股票整批寫回來
// （實例：廣達 2382 刪了好幾次一直復活）。單檔操作彼此可交換，舊畫面最多只影響
// 它這次點的那一檔。
//
// 另外在三個時點重新向伺服器對齊，讓舊畫面「看起來」也不會是舊的：
//   - 視窗／分頁重新可見（visibilitychange / focus）
//   - 同瀏覽器其他分頁改了清單（storage 事件）
//   - 本頁送出的寫入全部完成後（pending 歸零）；寫入進行中不對齊，免得被尚未
//     反映本次操作的回應蓋掉而閃爍。
export function WatchlistProvider({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth()
  const [codes, setCodes] = useState<string[]>(() => readLocalWatchlist())
  // metaStore 只存「手動 note」（held 已改由實際持股自動判定，不再手動／不存 localStorage）。
  const [metaStore, setMetaStore] = useState<Record<string, WlMeta>>(() => readLocalMeta())
  // 該帳號實際持股代號（含 ETF），由伺服器 /api/user/watchlist 回傳。匿名 = 空。
  // held / displayCodes 都由此推導。
  const [holdings, setHoldings] = useState<string[]>([])
  // 追蹤上一次的登入身分。`undefined` = 尚未 settle（首次 auth 解析前）；
  // `null` = 已確認匿名；string = 已登入。用來區分三種 transition。
  const prevUserRef = useRef<string | null | undefined>(undefined)
  // 目前登入者（給事件 handler 讀，避免 closure 抓到舊值）。
  const userRef = useRef<string | null>(null)
  // 本頁尚未完成的伺服器寫入數。> 0 時不從伺服器對齊。
  const pendingRef = useRef(0)

  const itemsToMeta = (items: { code: string; note: string | null }[]) => {
    const m: Record<string, WlMeta> = {}
    for (const it of items) m[it.code] = { held: false, note: it.note ?? null }
    return m
  }

  const applyServer = (final: ServerWatchlist) => {
    setCodes(final.codes)
    writeLocalWatchlist(final.codes) // 鏡像當本地快取
    setHoldings(final.holdings ?? [])
    const m = itemsToMeta(final.items ?? [])
    setMetaStore(m)
    writeLocalMeta(m)
  }

  const syncFromServer = () => {
    if (!userRef.current || pendingRef.current > 0) return
    const who = userRef.current
    api
      .getUserWatchlist()
      .then((final) => {
        // 回應回來時身分變了（登出／換人）或又有新寫入 → 丟棄
        if (userRef.current !== who || pendingRef.current > 0) return
        applyServer(final)
      })
      .catch(() => {
        /* 伺服器失敗就維持目前狀態 */
      })
  }

  // 包住一次伺服器寫入：結束後（成功或失敗）若已無其他寫入進行中，就向伺服器對齊。
  // 失敗時對齊 = 把樂觀更新還原成真相，不會讓畫面跟 DB 默默分岔。
  const track = (p: Promise<unknown>) => {
    pendingRef.current += 1
    p.catch(() => {}).finally(() => {
      pendingRef.current -= 1
      if (pendingRef.current === 0) syncFromServer()
    })
  }

  useEffect(() => {
    if (loading) return
    const prev = prevUserRef.current
    const curr = user?.username ?? null
    prevUserRef.current = curr
    userRef.current = curr
    let cancelled = false

    if (curr) {
      // localStorage→server 的 union-merge 只該在「**這個 session 內**從匿名
      // (prev===null) 真的登入」那一刻做一次，把登入前匿名加的股票帶上去。
      // restore session（重新整理、cookie 還在 → prev===undefined）**不能 merge**，
      // 否則過時的 localStorage 會把使用者剛移除的股票 union 回 server。
      const justLoggedIn = prev === null
      const localAtLogin = justLoggedIn ? readLocalWatchlist() : []
      const localMetaAtLogin = justLoggedIn ? readLocalMeta() : {}
      api
        .getUserWatchlist()
        .then((srv): Promise<ServerWatchlist> | ServerWatchlist => {
          const newlyAdded = localAtLogin.filter((c) => !srv.codes.includes(c))
          if (!newlyAdded.length) return srv
          // 匿名期間加的股票逐檔加上去；note 只推這批新增的（server 既有的不覆蓋），
          // 且必須排在該檔 PUT 之後（code 還沒進 server 就 PATCH 會 404）。
          return Promise.all(
            newlyAdded.map((c) =>
              api.addUserWatchlist(c).then(() => {
                const note = localMetaAtLogin[c]?.note
                if (note) return api.patchUserWatchlistMeta(c, { note }).then(() => undefined)
              }),
            ),
          ).then(() => api.getUserWatchlist())
        })
        .then((final) => {
          if (!cancelled) applyServer(final)
        })
        .catch(() => {
          /* 伺服器失敗就維持目前 local，不中斷 */
        })
    } else if (prev) {
      // 剛登出：清掉本地快取，避免共用瀏覽器時洩漏給下一個登入者
      writeLocalWatchlist([])
      writeLocalMeta({})
      setCodes([])
      setMetaStore({})
      setHoldings([])
    } else {
      // 匿名訪客（這個 session 從未登入）：保留 localStorage（viewer 模式）。
      // 匿名無持股 → holdings 空、無自動持有判定。
      setCodes(readLocalWatchlist())
      setMetaStore(readLocalMeta())
      setHoldings([])
    }
    return () => {
      cancelled = true
    }
  }, [user, loading])

  // 回到這個視窗／分頁、或同瀏覽器別的分頁改了清單 → 重新對齊。
  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === 'visible') syncFromServer()
    }
    const onStorage = (e: StorageEvent) => {
      if (e.key !== WATCHLIST_KEY && e.key !== WATCHLIST_META_KEY) return
      if (userRef.current) {
        syncFromServer()
      } else {
        // 匿名：localStorage 就是真相，直接讀
        setCodes(readLocalWatchlist())
        setMetaStore(readLocalMeta())
      }
    }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', syncFromServer)
    window.addEventListener('storage', onStorage)
    return () => {
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', syncFromServer)
      window.removeEventListener('storage', onStorage)
    }
    // syncFromServer 只透過 ref 讀狀態，掛一次即可
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 本地（樂觀）更新 membership：codes 持久化 + 把 note 修剪到只剩仍在清單上的 code
  const setLocalCodes = (next: string[]) => {
    setCodes(next)
    writeLocalWatchlist(next)
    setMetaStore((m) => {
      const pruned: Record<string, WlMeta> = {}
      for (const c of next) if (m[c]) pruned[c] = m[c]
      writeLocalMeta(pruned)
      return pruned
    })
  }

  const addCode = (c: string, note?: string | null) => {
    if (!c || codes.includes(c)) return
    setLocalCodes([...codes, c])
    if (note) {
      setMetaStore((prev) => {
        const nm = { ...prev, [c]: { held: false, note } }
        writeLocalMeta(nm)
        return nm
      })
    }
    if (user)
      track(
        api.addUserWatchlist(c).then(() => {
          if (note) return api.patchUserWatchlistMeta(c, { note })
        }),
      )
  }

  const removeCode = (c: string) => {
    if (!codes.includes(c)) return
    setLocalCodes(codes.filter((x) => x !== c))
    if (user) track(api.removeUserWatchlist(c))
  }

  const persistNote = (code: string, note: string | null) => {
    setMetaStore((m) => {
      const cur = m[code] ?? { held: false, note: null }
      const next = { ...m, [code]: { ...cur, note } }
      writeLocalMeta(next)
      return next
    })
    if (user) track(api.patchUserWatchlistMeta(code, { note }))
  }

  // 持有判定（唯讀）= 在實際持股清單內；displayCodes = 關注 ∪ 持股（持股自動現身）。
  const heldSet = useMemo(() => new Set(holdings), [holdings])
  const displayCodes = useMemo(() => {
    const out = [...codes]
    for (const h of holdings) if (!out.includes(h)) out.push(h)
    return out
  }, [codes, holdings])
  // 對外 meta 視圖：held 一律由 heldSet 推導（覆蓋任何殘留手動值）、note 取自 metaStore。
  // 含 holdings-only（沒手動關注但持有）的 code，讓儀表板的持有列也有 meta。
  const meta = useMemo(() => {
    const out: Record<string, WlMeta> = {}
    for (const c of displayCodes) out[c] = { held: heldSet.has(c), note: metaStore[c]?.note ?? null }
    return out
  }, [displayCodes, heldSet, metaStore])

  const value: Watchlist = {
    codes,
    displayCodes,
    meta,
    has: (c) => codes.includes(c),
    add: (c) => addCode(c),
    // held 已自動判定、不還原；只還原 note。
    addWithMeta: (c, m) => addCode(c, m.note),
    remove: (c) => removeCode(c),
    toggle: (c) => (codes.includes(c) ? removeCode(c) : addCode(c)),
    setNote: (c, note) => persistNote(c, note && note.trim() ? note.trim() : null),
  }

  return <WatchlistContext.Provider value={value}>{children}</WatchlistContext.Provider>
}

export function useLocalWatchlist(): Watchlist {
  const ctx = useContext(WatchlistContext)
  if (!ctx) throw new Error('WatchlistProvider missing')
  return ctx
}

// 統一的關注清單操作（含 undo toast）。移除一律走 removeWithUndo / toggleWithUndo，
// 讓「移除 = 可一鍵復原」的行為跨所有頁面一致（儀表板 / 個股 / 全市場）。
// 需要 ToastProvider 在上層（見 App.tsx）。
export function useWatchlistUndo() {
  const wl = useLocalWatchlist()
  const toast = useToast()
  const removeWithUndo = (code: string, name?: string | null) => {
    const savedMeta = wl.meta[code] // 移除前抓住，復原時還原 note（held 已自動判定）
    wl.remove(code)
    toast.show({
      message: `已從關注清單移除 ${name ? name + ' ' : ''}${code}`,
      actionLabel: '復原',
      onAction: () =>
        savedMeta && savedMeta.note ? wl.addWithMeta(code, savedMeta) : wl.add(code),
    })
  }
  const toggleWithUndo = (code: string, name?: string | null) => {
    if (wl.has(code)) removeWithUndo(code, name)
    else wl.add(code)
  }
  return { ...wl, removeWithUndo, toggleWithUndo }
}
