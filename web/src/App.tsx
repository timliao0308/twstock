import { useEffect, useState } from 'react'
import { Navigate, NavLink, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import SignalsPage from './pages/SignalsPage'
import StockDetailPage from './pages/StockDetailPage'
import SettingsPage from './pages/SettingsPage'
import MacroPage from './pages/MacroPage'
import MarketPage from './pages/MarketPage'
import PicksPage from './pages/PicksPage'
import PeerArenaPage from './pages/PeerArenaPage'
import StockDashboardPage from './pages/StockDashboardPage'
import EtlMonitorPage from './pages/EtlMonitorPage'
import PortfolioPage from './pages/PortfolioPage'
import UserAdminPage from './pages/UserAdminPage'
import TagReviewPage from './pages/TagReviewPage'
import LoginPage from './pages/LoginPage'
import AccountPage from './pages/AccountPage'
import ProtectedRoute from './components/ProtectedRoute'
import { AuthProvider, ThresholdsProvider, WatchlistProvider, useAuth } from './state'
import { ToastProvider } from './components/Toast'

function Nav() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const canSeePortfolio = user?.role === 'admin' || user?.role === 'family'
  // 手機漢堡選單開合。桌面時 CSS 讓 .nav-links 永遠 display:flex，這個 state 不生效。
  const [open, setOpen] = useState(false)
  const location = useLocation()
  // 換頁後自動收合，否則點完連結選單還開著擋住內容
  useEffect(() => { setOpen(false) }, [location.pathname])

  return (
    <nav className="nav">
      <span className="brand">
        <span className="brand-prefix">Follow the</span>
        <span className="brand-name">Tim</span>
      </span>
      <button
        className="nav-toggle"
        onClick={() => setOpen((v) => !v)}
        aria-label={open ? '收合選單' : '展開選單'}
        aria-expanded={open}
      >
        {open ? '\u2715' : '\u2630'}
      </button>
      <span className={`nav-links${open ? ' open' : ''}`}>
        <NavLink to="/" end>關注清單</NavLink>
        <NavLink to="/macro">總經面</NavLink>
        <NavLink to="/market">全市場</NavLink>
        <NavLink to="/picks">即時薦股清單</NavLink>
        <NavLink to="/peer-arena">同業擂台</NavLink>
        {canSeePortfolio && <NavLink to="/portfolio">我的持股</NavLink>}
        {isAdmin && <NavLink to="/settings">資料更新</NavLink>}
        {isAdmin && <NavLink to="/etl-monitor">ETL 監控</NavLink>}
        {isAdmin && <NavLink to="/tag-review">Tag 審核</NavLink>}
        {isAdmin && <NavLink to="/users">帳號管理</NavLink>}
        <AuthStatus />
      </span>
    </nav>
  )
}

function AuthStatus() {
  const { user, loading, logout } = useAuth()
  const navigate = useNavigate()

  if (loading) return null

  if (!user) {
    return (
      <NavLink to="/login" className="auth-status" style={{ marginLeft: 'auto' }}>
        登入
      </NavLink>
    )
  }

  const onLogout = async () => {
    await logout()
    navigate('/', { replace: true })
  }

  return (
    <span
      className="auth-status"
      style={{
        marginLeft: 'auto',
        fontSize: 13,
        color: '#c7ccd6',
        display: 'inline-flex',
        alignItems: 'center',
        gap: 8,
      }}
    >
      <span>
        Hi, <strong>{user.username}</strong>
        {user.role === 'admin' && (
          <span className="muted" style={{ fontSize: 11, marginLeft: 4 }}>(admin)</span>
        )}
      </span>
      <button
        onClick={() => navigate('/account')}
        className="ghost"
        style={{ padding: '2px 10px', fontSize: 12 }}
      >
        改密碼
      </button>
      <button
        onClick={onLogout}
        className="ghost"
        style={{ padding: '2px 10px', fontSize: 12 }}
      >
        登出
      </button>
    </span>
  )
}

export default function App() {
  return (
    <AuthProvider>
    <ThresholdsProvider>
    <WatchlistProvider>
    <ToastProvider>
      <div className="app">
        <Nav />
        <Routes>
          {/* 2026-06: 預設首頁 = 關注清單；全市場移到 /market */}
          <Route path="/" element={<SignalsPage />} />
          <Route path="/market" element={<MarketPage />} />
          {/* /watchlist 給舊 bookmark 轉跳緩衝 */}
          <Route path="/watchlist" element={<Navigate to="/" replace />} />
          <Route path="/macro" element={<MacroPage />} />
          <Route path="/stock/:code" element={<StockDetailPage />} />
          <Route path="/stock/:code/dashboard" element={<StockDashboardPage />} />
          <Route path="/peer-arena" element={<PeerArenaPage />} />
          <Route
            path="/picks"
            element={
              <ProtectedRoute role="friend">
                <PicksPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/portfolio"
            element={
              <ProtectedRoute allow={['admin', 'family']}>
                <PortfolioPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/settings"
            element={
              <ProtectedRoute role="admin">
                <SettingsPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/etl-monitor"
            element={
              <ProtectedRoute role="admin">
                <EtlMonitorPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/tag-review"
            element={
              <ProtectedRoute role="admin">
                <TagReviewPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/users"
            element={
              <ProtectedRoute role="admin">
                <UserAdminPage />
              </ProtectedRoute>
            }
          />
          <Route path="/login" element={<LoginPage />} />
          <Route path="/account" element={<AccountPage />} />
        </Routes>
      </div>
    </ToastProvider>
    </WatchlistProvider>
    </ThresholdsProvider>
    </AuthProvider>
  )
}
