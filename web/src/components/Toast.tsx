import { createContext, useCallback, useContext, useRef, useState, ReactNode } from 'react'

// 輕量 toast（可重用）。最初動機：關注清單移除後給「〔復原〕」undo，避免「無聲消失
// 又不能救」。show() 回傳的 toast 5 秒後自動消失，可帶一個 action 按鈕（如復原）。

export type ToastSpec = {
  message: string
  actionLabel?: string
  onAction?: () => void
  duration?: number // ms，預設 5000
}
type ToastItem = ToastSpec & { id: number }
type ToastApi = { show: (spec: ToastSpec) => void }

const ToastContext = createContext<ToastApi | null>(null)

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([])
  const nextId = useRef(1)
  const timers = useRef<Map<number, ReturnType<typeof setTimeout>>>(new Map())

  const dismiss = useCallback((id: number) => {
    setItems((xs) => xs.filter((x) => x.id !== id))
    const t = timers.current.get(id)
    if (t) {
      clearTimeout(t)
      timers.current.delete(id)
    }
  }, [])

  const show = useCallback(
    (spec: ToastSpec) => {
      const id = nextId.current++
      setItems((xs) => [...xs, { ...spec, id }])
      const t = setTimeout(() => dismiss(id), spec.duration ?? 5000)
      timers.current.set(id, t)
    },
    [dismiss],
  )

  return (
    <ToastContext.Provider value={{ show }}>
      {children}
      <div className="toast-stack">
        {items.map((it) => (
          <div key={it.id} className="toast">
            <span className="toast-msg">{it.message}</span>
            {it.actionLabel && (
              <button
                className="toast-action"
                onClick={() => {
                  it.onAction?.()
                  dismiss(it.id)
                }}
              >
                {it.actionLabel}
              </button>
            )}
            <button className="toast-close" onClick={() => dismiss(it.id)} aria-label="關閉">
              ×
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext)
  if (!ctx) throw new Error('ToastProvider missing')
  return ctx
}
