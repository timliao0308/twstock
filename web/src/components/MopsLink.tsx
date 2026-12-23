import { CSSProperties, ReactNode } from 'react'
import { api } from '../api'

/**
 * 📢 公告連結：優先 deep link 到 MOPS detail 單篇（mopsov ajax_t05st01 step=2）；
 *
 * 行為：
 * - `cachedUrl` 有值 → 直接 window.open 該 URL（instant，0 延遲）
 * - 沒 cache → 同步開空白 tab（繞 popup blocker）→ 非同步打
 *   `/api/announcements/.../mops-url` 取得 deep link → 寫進空白 tab 的 location
 * - fetch 失敗 → fallback 到 MOPS 該檔 search 頁
 *
 * 為什麼要先開空白 tab：popup blocker 會擋「非 user gesture 觸發的 window.open」，
 * 而 async fetch 完成後再開的 tab 就不算 user gesture。先同步開空白 tab、
 * 等 fetch 回來再 navigate location，能繞過這個限制。
 */
export default function MopsLink({
  code,
  date,
  serial,
  cachedUrl,
  children,
  className,
  style,
  title,
}: {
  code: string
  date: string
  serial: number
  cachedUrl: string | null | undefined
  children: ReactNode
  className?: string
  style?: CSSProperties
  title?: string
}) {
  const fallbackSearchUrl =
    `https://mops.twse.com.tw/mops/web/t05st01?step=0&kind=A&TYPEK=&co_id=${code}`
  const href = cachedUrl ?? fallbackSearchUrl

  const handleClick = (e: React.MouseEvent<HTMLAnchorElement>) => {
    e.stopPropagation()
    if (cachedUrl) return // <a href> 已經是對的，讓瀏覽器 default 處理
    // on-the-fly：先同步開空白 tab 避免 popup blocker
    e.preventDefault()
    const win = window.open('', '_blank', 'noopener,noreferrer')
    api
      .getAnnouncementMopsUrl(date, code, serial)
      .then((r) => { if (win) win.location.href = r.url })
      .catch(() => { if (win) win.location.href = fallbackSearchUrl })
  }

  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={handleClick}
      className={className}
      style={style}
      title={title}
    >
      {children}
    </a>
  )
}
