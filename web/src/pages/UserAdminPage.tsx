import { useEffect, useState } from 'react'
import { AdminUser, api } from '../api'
import { useAuth } from '../state'

function fmtTime(iso: string | null): string {
  if (!iso) return '—'
  return iso.replace('T', ' ').slice(0, 19)
}

type Role = 'friend' | 'admin' | 'family'

function RoleBadge({ role }: { role: Role }) {
  const cls = role === 'admin' ? 'tag market-twse' : role === 'family' ? 'tag market-tpex' : 'tag'
  const label = role === 'admin' ? '管理員' : role === 'family' ? '家庭' : '朋友'
  return <span className={cls}>{label}</span>
}

function CreateUserPanel({ onCreated }: { onCreated: () => void }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState<Role>('friend')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const onSubmit = async () => {
    setErr(null)
    if (!username.trim()) {
      setErr('帳號不能空白')
      return
    }
    if (password.length < 8) {
      setErr('密碼至少 8 字')
      return
    }
    setBusy(true)
    try {
      await api.createAdminUser(username.trim(), password, role)
      setUsername('')
      setPassword('')
      setRole('friend')
      onCreated()
    } catch (e: any) {
      const msg = String(e?.message ?? e)
      const m = msg.match(/\{"detail":"([^"]+)"\}/)
      setErr(m ? m[1] : msg)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="panel">
      <h2>新增帳號</h2>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <label style={{ fontSize: 12, color: '#c7ccd6' }}>
          帳號
          <input
            type="text"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder="username"
            autoComplete="off"
            style={{ marginLeft: 6, padding: '4px 8px', fontSize: 13, width: 160 }}
            disabled={busy}
          />
        </label>
        <label style={{ fontSize: 12, color: '#c7ccd6' }}>
          密碼
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="≥ 8 字"
            autoComplete="new-password"
            style={{ marginLeft: 6, padding: '4px 8px', fontSize: 13, width: 160 }}
            disabled={busy}
          />
        </label>
        <label style={{ fontSize: 12, color: '#c7ccd6' }}>
          角色
          <select
            className="select"
            value={role}
            onChange={(e) => setRole(e.target.value as Role)}
            style={{ marginLeft: 6 }}
            disabled={busy}
          >
            <option value="friend">朋友（可看薦股清單）</option>
            <option value="family">家庭（只看家庭持股頁）</option>
            <option value="admin">管理員（可改設定 / ETL / 帳號）</option>
          </select>
        </label>
        <button
          onClick={onSubmit}
          disabled={busy}
          style={{ padding: '4px 14px', fontSize: 13 }}
        >
          {busy ? '建立中…' : '建立'}
        </button>
      </div>
      {err && (
        <div className="banner-warn" style={{ marginTop: 10 }}>
          {err}
        </div>
      )}
      <div className="muted" style={{ fontSize: 11, marginTop: 8 }}>
        角色說明：朋友只能看薦股清單，管理員可改 threshold / 觸發 ETL / 改帳號。密碼之後可在這裡改。
      </div>
    </div>
  )
}

function UserRow({
  user,
  isSelf,
  onChanged,
}: {
  user: AdminUser
  isSelf: boolean
  onChanged: () => void
}) {
  const [editingPw, setEditingPw] = useState(false)
  const [newPw, setNewPw] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const extractDetail = (e: any): string => {
    const msg = String(e?.message ?? e)
    const m = msg.match(/\{"detail":"([^"]+)"\}/)
    return m ? m[1] : msg
  }

  const onSavePassword = async () => {
    setErr(null)
    if (newPw.length < 8) {
      setErr('密碼至少 8 字')
      return
    }
    setBusy(true)
    try {
      await api.setAdminUserPassword(user.username, newPw)
      setEditingPw(false)
      setNewPw('')
      onChanged()
    } catch (e: any) {
      setErr(extractDetail(e))
    } finally {
      setBusy(false)
    }
  }

  const onChangeRole = async (newRole: Role) => {
    if (newRole === user.role) return
    if (!window.confirm(`確認把 ${user.username} 從 ${user.role} 改為 ${newRole}？`)) return
    setBusy(true)
    setErr(null)
    try {
      await api.setAdminUserRole(user.username, newRole)
      onChanged()
    } catch (e: any) {
      setErr(extractDetail(e))
    } finally {
      setBusy(false)
    }
  }

  const onDelete = async () => {
    if (!window.confirm(`確認刪除帳號 ${user.username}？此操作不可復原。`)) return
    setBusy(true)
    setErr(null)
    try {
      await api.deleteAdminUser(user.username)
      onChanged()
    } catch (e: any) {
      setErr(extractDetail(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <tr style={isSelf ? { background: '#11141a' } : {}}>
        <td>{user.user_id}</td>
        <td style={{ textAlign: 'left' }}>
          <b>{user.username}</b>
          {isSelf && (
            <span className="muted" style={{ fontSize: 11, marginLeft: 6 }}>（你自己）</span>
          )}
        </td>
        <td>
          <RoleBadge role={user.role} />
          {!isSelf && (
            <select
              className="select"
              value={user.role}
              onChange={(e) => onChangeRole(e.target.value as Role)}
              style={{ marginLeft: 8, padding: '1px 4px', fontSize: 11 }}
              disabled={busy}
            >
              <option value="friend">→ friend</option>
              <option value="family">→ family</option>
              <option value="admin">→ admin</option>
            </select>
          )}
        </td>
        <td className="muted" style={{ fontSize: 12 }}>{fmtTime(user.created_at)}</td>
        <td className="muted" style={{ fontSize: 12 }}>{fmtTime(user.last_login_at)}</td>
        <td>
          <div style={{ display: 'inline-flex', gap: 6 }}>
            <button
              className="ghost"
              onClick={() => {
                setEditingPw(!editingPw)
                setNewPw('')
                setErr(null)
              }}
              disabled={busy}
              style={{ padding: '2px 8px', fontSize: 11 }}
            >
              {editingPw ? '取消' : '改密碼'}
            </button>
            <button
              className="ghost"
              onClick={onDelete}
              disabled={busy || isSelf}
              title={isSelf ? '不能刪除自己' : '刪除此帳號'}
              style={{
                padding: '2px 8px',
                fontSize: 11,
                color: isSelf ? '#5a5e68' : '#ff5c5c',
              }}
            >
              刪除
            </button>
          </div>
        </td>
      </tr>
      {editingPw && (
        <tr>
          <td colSpan={6} style={{ background: '#11141a', padding: '8px 12px' }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12 }}>
              <span className="muted">為 {user.username} 設新密碼：</span>
              <input
                type="password"
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                placeholder="≥ 8 字"
                autoComplete="new-password"
                style={{ padding: '3px 8px', fontSize: 12, width: 200 }}
                disabled={busy}
              />
              <button
                onClick={onSavePassword}
                disabled={busy}
                style={{ padding: '3px 10px', fontSize: 12 }}
              >
                {busy ? '更新中…' : '更新密碼'}
              </button>
              {err && <span style={{ color: '#ff5c5c', fontSize: 12 }}>{err}</span>}
            </div>
          </td>
        </tr>
      )}
      {err && !editingPw && (
        <tr>
          <td colSpan={6} style={{ background: '#11141a' }}>
            <span style={{ color: '#ff5c5c', fontSize: 12 }}>{err}</span>
          </td>
        </tr>
      )}
    </>
  )
}

export default function UserAdminPage() {
  const { user: currentUser } = useAuth()
  const [users, setUsers] = useState<AdminUser[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)

  const load = () => {
    setLoadError(null)
    api
      .listAdminUsers()
      .then((d) => setUsers(d.rows))
      .catch((e) => setLoadError(String(e?.message ?? e)))
  }

  useEffect(() => {
    load()
  }, [])

  return (
    <>
      <CreateUserPanel onCreated={load} />

      <div className="panel">
        <h2>
          帳號清單
          {users && (
            <span className="muted" style={{ marginLeft: 10, fontSize: 12, fontWeight: 400 }}>
              共 {users.length} 個帳號（admin {users.filter((u) => u.role === 'admin').length} · friend {users.filter((u) => u.role === 'friend').length}）
            </span>
          )}
        </h2>
        {loadError && <div className="banner-warn">{loadError}</div>}
        {users && (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th style={{ textAlign: 'left' }}>帳號</th>
                  <th>角色</th>
                  <th>建立時間</th>
                  <th>最後登入</th>
                  <th>動作</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <UserRow
                    key={u.user_id}
                    user={u}
                    isSelf={currentUser?.username === u.username}
                    onChanged={load}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div className="muted" style={{ fontSize: 11, marginTop: 10, lineHeight: 1.6 }}>
          安全規則：不能刪除自己 · 不能把自己降權 · 不能刪 / 降權最後一個 admin（避免系統失去管理員）。密碼為 bcrypt 雜湊儲存，無法檢視原文。
        </div>
      </div>
    </>
  )
}
