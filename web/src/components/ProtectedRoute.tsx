import { ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '../state'

/**
 * 保護路由的 wrapper。
 * - loading 中：顯示 placeholder（避免閃登入頁）
 * - 沒登入：跳 /login?next=<current>
 * - 登入但 role 不夠（friend 想看 admin 頁）：顯示權限不足提示
 * - role OK：渲染 children
 */
export default function ProtectedRoute({
  children,
  role = 'friend',
  allow,
}: {
  children: ReactNode
  role?: 'friend' | 'admin'
  /** 若提供，改用「role 必須在此集合內」的精確比對（取代 role 階層）。
   *  例：家庭持股頁 allow={['admin','family']} → 只有 admin 與 family 進得去。 */
  allow?: string[]
}) {
  const { user, loading } = useAuth()
  const location = useLocation()

  if (loading) {
    return (
      <div className="panel" style={{ maxWidth: 400, margin: '40px auto', textAlign: 'center' }}>
        <span className="muted">驗證中…</span>
      </div>
    )
  }

  if (!user) {
    const next = encodeURIComponent(location.pathname + location.search)
    return <Navigate to={`/login?next=${next}`} replace />
  }

  if (allow && !allow.includes(user.role)) {
    return (
      <div className="panel" style={{ maxWidth: 480, margin: '40px auto' }}>
        <h2 style={{ marginTop: 0 }}>權限不足</h2>
        <div className="muted" style={{ lineHeight: 1.7 }}>
          這頁僅限特定成員。你目前是 <strong>{user.username}</strong>（role: {user.role}）。
        </div>
      </div>
    )
  }

  if (!allow && role === 'admin' && user.role !== 'admin') {
    return (
      <div className="panel" style={{ maxWidth: 480, margin: '40px auto' }}>
        <h2 style={{ marginTop: 0 }}>權限不足</h2>
        <div className="muted" style={{ lineHeight: 1.7 }}>
          這頁僅限 admin 使用。你目前是 <strong>{user.username}</strong>（role: {user.role}）。
        </div>
      </div>
    )
  }

  return <>{children}</>
}
