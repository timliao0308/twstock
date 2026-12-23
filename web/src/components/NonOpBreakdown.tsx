import { NonOpInfo } from '../api'

// 獲利來源拆解（2026-10）：近 4 季「本業（營業利益）vs 業外」常駐顯示。
// 動機：業外原本只在 NonOpBadge 出事時才看得到，平常從營益率跳到淨利率中間的
// 落差（處分利益 / 轉投資 / 匯兌）完全隱形 —— 而 EPS / PER 都含這段。
// 門檻與 badge 的 spike 判定一致（業外佔稅前 > 30%）。

const WARN_SHARE = 0.3

function quarterLabel(qe: string): string {
  const [yyyy, mm] = qe.split('-')
  return `${yyyy.slice(2)}Q${Math.ceil(parseInt(mm, 10) / 3)}`
}

function fmtYi(v: number): string {
  return `${v > 0 ? '+' : ''}${v.toLocaleString('en', { maximumFractionDigits: 1 })} 億`
}

function ShareCell({ share }: { share: number | null }) {
  // 稅前 ≤ 0：比值的正負號會反過來，沒有解讀意義
  if (share == null) return <span className="muted">稅前虧損</span>
  // 本業虧損但稅前為正 → 業外 > 100%
  if (share > 1) return <span className="down">本業虧損，全靠業外</span>
  const pct = Math.round(share * 100)
  return (
    <span className={share > WARN_SHARE ? 'down' : share < 0 ? 'muted' : ''}>
      {pct}%{share > WARN_SHARE && ' ⚠️'}
    </span>
  )
}

export default function NonOpBreakdown({ nonop }: { nonop?: NonOpInfo | null }) {
  if (!nonop || nonop.applicable === false || !nonop.quarters?.length) return null
  const ttm = nonop.ttm_nonop_share
  return (
    <div style={{ marginTop: 14 }}>
      <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 6 }}>
        獲利來源：本業 vs 業外
        <span className="muted" style={{ marginLeft: 8, fontSize: 12, fontWeight: 400 }}>
          業外 = 稅前淨利 − 營業利益；營收不含業外，業外只影響 EPS / PER
        </span>
      </div>
      <div className="table-scroll">
        <table style={{ fontSize: 13 }}>
          <thead>
            <tr>
              <th>季</th>
              <th style={{ textAlign: 'right' }}>本業（營業利益）</th>
              <th style={{ textAlign: 'right' }}>業外</th>
              <th style={{ textAlign: 'right' }}>業外佔稅前</th>
            </tr>
          </thead>
          <tbody>
            {nonop.quarters.map((q) => (
              <tr key={q.quarter_end}>
                <td>{quarterLabel(q.quarter_end)}</td>
                <td style={{ textAlign: 'right' }}>{fmtYi(q.op_yi)}</td>
                <td style={{ textAlign: 'right' }}>{fmtYi(q.nonop_yi)}</td>
                <td style={{ textAlign: 'right' }}><ShareCell share={q.nonop_share} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {nonop.quarters.length === 4 && (
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
          近 4 季合計業外佔稅前：<ShareCell share={ttm ?? null} />
          <span style={{ marginLeft: 6 }}>
            （&gt; {Math.round(WARN_SHARE * 100)}% 代表 EPS 有相當部分不是本業賺的；控股 / 轉投資公司屬正常）
          </span>
        </div>
      )}
    </div>
  )
}
