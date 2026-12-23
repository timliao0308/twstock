import { FormEvent, useState } from 'react'
import { Navigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../state'

function extractDetail(e: any): string {
  const msg = String(e?.message ?? e)
  const m = msg.match(/\{"detail":"([^"]+)"\}/)
  return m ? m[1] : msg
}

export default function AccountPage() {
  const { user, loading } = useAuth()
  const [currentPw, setCurrentPw] = useState('')
  const [newPw, setNewPw] = useState('')
  const [confirmPw, setConfirmPw] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [ok, setOk] = useState(false)

  if (loading) return null
  if (!user) return <Navigate to="/login?next=/account" replace />

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    setErr(null)
    setOk(false)
    if (newPw.length < 8) {
      setErr('新密碼至少 8 字')
      return
    }
    if (newPw !== confirmPw) {
      setErr('兩次新密碼不一致')
      return
    }
    if (newPw === currentPw) {
      setErr('新密碼不能跟舊密碼相同')
      return
    }
    setBusy(true)
    try {
      await api.changeOwnPassword(currentPw, newPw)
      setOk(true)
      setCurrentPw('')
      setNewPw('')
      setConfirmPw('')
    } catch (e) {
      setErr(extractDetail(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="panel" style={{ maxWidth: 420, margin: '40px auto' }}>
      <h2 style={{ marginTop: 0 }}>帳號設定</h2>
      <div className="muted" style={{ fontSize: 13, marginBottom: 16, lineHeight: 1.6 }}>
        帳號：<b style={{ color: '#e6e9ef' }}>{user.username}</b>
        <span style={{ marginLeft: 10 }}>
          角色：{user.role === 'admin' ? '管理員' : '朋友'}
        </span>
      </div>

      <h3 style={{ fontSize: 14, margin: '14px 0 10px' }}>修改密碼</h3>
      <form onSubmit={onSubmit} autoComplete="off">
        <label style={{ display: 'block', marginBottom: 10 }}>
          <div style={{ fontSize: 12, color: '#8a93a4', marginBottom: 4 }}>舊密碼</div>
          <input
            type="password"
            value={currentPw}
            onChange={(e) => setCurrentPw(e.target.value)}
            required
            autoComplete="current-password"
            style={{ width: '100%', padding: '6px 10px', fontSize: 14 }}
            disabled={busy}
          />
        </label>
        <label style={{ display: 'block', marginBottom: 10 }}>
          <div style={{ fontSize: 12, color: '#8a93a4', marginBottom: 4 }}>新密碼（≥ 8 字）</div>
          <input
            type="password"
            value={newPw}
            onChange={(e) => setNewPw(e.target.value)}
            required
            autoComplete="new-password"
            style={{ width: '100%', padding: '6px 10px', fontSize: 14 }}
            disabled={busy}
          />
        </label>
        <label style={{ display: 'block', marginBottom: 16 }}>
          <div style={{ fontSize: 12, color: '#8a93a4', marginBottom: 4 }}>再輸一次新密碼</div>
          <input
            type="password"
            value={confirmPw}
            onChange={(e) => setConfirmPw(e.target.value)}
            required
            autoComplete="new-password"
            style={{ width: '100%', padding: '6px 10px', fontSize: 14 }}
            disabled={busy}
          />
        </label>
        {err && (
          <div className="banner-warn" style={{ marginBottom: 12, fontSize: 13 }}>
            {err}
          </div>
        )}
        {ok && (
          <div
            className="banner-warn"
            style={{ marginBottom: 12, fontSize: 13, background: '#1a3a1a', color: '#9be79b' }}
          >
            ✓ 密碼已更新
          </div>
        )}
        <button
          type="submit"
          disabled={busy || !currentPw || !newPw || !confirmPw}
          style={{ width: '100%', padding: '8px 14px', fontSize: 14 }}
        >
          {busy ? '更新中…' : '更新密碼'}
        </button>
      </form>
      <div className="muted" style={{ fontSize: 11, marginTop: 12, lineHeight: 1.6 }}>
        備註：cookie 是 stateless，密碼改完後其他裝置已登入的 session 仍有效到 90 天到期。
        若懷疑帳號外洩，請告知管理員強制重發 secret。
      </div>
    </div>
  )
}
