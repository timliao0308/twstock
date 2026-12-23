import { FormEvent, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../state'

export default function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const { login, user } = useAuth()

  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // ?next=/path 登入完跳回，預設回首頁
  const params = new URLSearchParams(location.search)
  const next = params.get('next') || '/'

  // 已登入直接跳走
  if (user) {
    navigate(next, { replace: true })
    return null
  }

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    setLoading(true)
    try {
      await login(username.trim(), password)
      navigate(next, { replace: true })
    } catch (err) {
      setError('帳號或密碼錯誤')
      setLoading(false)
    }
  }

  return (
    <div className="panel" style={{ maxWidth: 360, margin: '40px auto' }}>
      <h2 style={{ marginTop: 0 }}>登入</h2>
      <div className="muted" style={{ fontSize: 13, marginBottom: 14, lineHeight: 1.6 }}>
        儀表板 / 全市場 / 總經面 / 個股頁不需登入。
        即時薦股清單、資料更新、ETL 監控需要帳號密碼。
        如需帳號請聯絡管理員。
      </div>
      <form onSubmit={onSubmit}>
        <label style={{ display: 'block', marginBottom: 10 }}>
          <div style={{ fontSize: 12, color: '#8a93a4', marginBottom: 4 }}>帳號</div>
          <input
            type="text"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            required
            autoFocus
            autoComplete="username"
            style={{ width: '100%', padding: '6px 10px', fontSize: 14 }}
          />
        </label>
        <label style={{ display: 'block', marginBottom: 16 }}>
          <div style={{ fontSize: 12, color: '#8a93a4', marginBottom: 4 }}>密碼</div>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoComplete="current-password"
            style={{ width: '100%', padding: '6px 10px', fontSize: 14 }}
          />
        </label>
        {error && (
          <div className="banner-warn" style={{ marginBottom: 12, fontSize: 13 }}>
            {error}
          </div>
        )}
        <button
          type="submit"
          disabled={loading || !username || !password}
          style={{ width: '100%', padding: '8px 14px', fontSize: 14 }}
        >
          {loading ? '登入中…' : '登入'}
        </button>
      </form>
    </div>
  )
}
