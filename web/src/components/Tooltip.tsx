import { ReactNode, useState } from 'react'

// 自訂 hover tooltip（取代原生 title — title 有 ~1 秒延遲、常常不顯示）。
// 立即顯示、有樣式、可換行。定位在 trigger 下方避免被頂部 nav 裁切。
export default function Tooltip({ text, children }: { text: string; children: ReactNode }) {
  const [show, setShow] = useState(false)
  return (
    <span
      style={{ position: 'relative', display: 'inline-flex' }}
      onMouseEnter={() => setShow(true)}
      onMouseLeave={() => setShow(false)}
    >
      {children}
      {show && (
        <span
          style={{
            position: 'absolute',
            top: 'calc(100% + 6px)',
            left: 0,
            zIndex: 100,
            background: 'rgba(17,20,26,0.98)',
            border: '1px solid #3a3f4a',
            borderRadius: 6,
            padding: '8px 11px',
            fontSize: 12,
            fontWeight: 400,
            lineHeight: 1.55,
            color: '#dde2eb',
            width: 300,
            maxWidth: '78vw',
            whiteSpace: 'normal',
            textAlign: 'left',
            boxShadow: '0 6px 20px rgba(0,0,0,0.5)',
            pointerEvents: 'none',
          }}
        >
          {text}
        </span>
      )}
    </span>
  )
}
