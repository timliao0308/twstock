import { useEffect, useState } from 'react'

// 手機斷點。跟 styles.css 的 @media (max-width: 768px) 必須一致 —— 兩邊不同步會出現
// 「CSS 已經切手機版但 JS 還在渲染桌面表格」的錯位。改這裡記得同時改 CSS。
export const MOBILE_BREAKPOINT = 768

/**
 * 是否為手機寬度。用 matchMedia 而非 resize listener（後者每 px 都觸發、要自己 debounce）。
 *
 * 為什麼用 JS 判斷而不是純 CSS `display:none` 切換兩份 DOM：
 * 儀表板/薦股清單動輒數百列 × 15~33 欄，同時渲染表格版與卡片版等於 DOM 直接翻倍，
 * 手機上最吃不消。這裡讓 React 只渲染其中一份。
 *
 * SSR 安全（本專案目前純 CSR，但保持 window 保護免得未來踩到）。
 */
export function useIsMobile(breakpoint: number = MOBILE_BREAKPOINT): boolean {
  const query = `(max-width: ${breakpoint}px)`
  const [isMobile, setIsMobile] = useState(() =>
    typeof window === 'undefined' ? false : window.matchMedia(query).matches,
  )

  useEffect(() => {
    if (typeof window === 'undefined') return
    const mql = window.matchMedia(query)
    const onChange = (e: MediaQueryListEvent) => setIsMobile(e.matches)
    setIsMobile(mql.matches)  // 掛載時同步一次（斷點參數變動或 hydration 落差）
    mql.addEventListener('change', onChange)
    return () => mql.removeEventListener('change', onChange)
  }, [query])

  return isMobile
}
