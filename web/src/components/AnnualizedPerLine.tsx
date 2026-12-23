import { AnnualizedPer, AnnualizedPerBucket } from '../api'
import Tooltip from './Tooltip'

// 近期年化 PER 對照（2026-08，純對照不影響評分）。
//
// 為什麼要這個：估值 panel 上方那個 PER 是 trailing（分母 = 近 4 季獲利），對
// 「獲利正在陡升」的公司會系統性判貴 —— 分母還拖著一年前的爛數字。實證案例
// 3037 欣興 2026Q2：毛利率一年內 13.1% → 24.8%，trailing PER 64.6 倍，但把最近
// 一季 EPS 年化只有 29.6 倍。賣方報告用的 forward P/E 更低（拿明年預估 EPS），
// 我們沒有預估數字，年化是不需外部資料、最接近的替代。
//
// 三個口徑並排而不是只給一個，是因為它們的偏誤方向相反：TTM 最穩最滯後、
// 近 1 季最即時最容易被單季一次性損益扭曲。看「差多少」比看單一數字有意義。

const CELL: React.CSSProperties = {
  display: 'flex', flexDirection: 'column', alignItems: 'center',
  padding: '4px 10px', borderRadius: 4, background: 'rgba(255,255,255,0.04)',
  minWidth: 62,
}

function Cell({ label, bucket, emphasis }: {
  label: string
  bucket: AnnualizedPerBucket | null
  emphasis?: boolean
}) {
  const tip = bucket
    ? `分母：${bucket.quarters.join(' + ')}（單季 EPS 合計 ${bucket.eps_sum}）` +
      ` → 年化 EPS ${bucket.eps_annualized}` +
      (bucket.per == null ? '。年化 EPS ≤ 0，PER 無解讀意義。' : '')
    : '資料季數不足'
  // per 為 null 有兩種原因：虧損（年化 EPS ≤ 0）或缺季數。前者顯示「虧損」比
  // 一個破折號有用得多 —— 那正是 trailing PER 最會騙人的情境（見 4123：TTM
  // 還有 23.9 倍看起來便宜，但近兩季其實已經在虧）。
  const loss = bucket != null && bucket.per == null && bucket.eps_annualized <= 0
  return (
    <Tooltip text={tip}>
      <div style={{ ...CELL, cursor: 'help' }}>
        <span style={{
          fontSize: loss ? 13 : emphasis ? 16 : 14,
          fontWeight: emphasis && !loss ? 700 : 500,
          color: loss ? '#ff9b9b' : emphasis ? '#8fd3ff' : undefined,
        }}>
          {loss ? '虧損' : bucket?.per?.toFixed(1) ?? '—'}
        </span>
        <span className="muted" style={{ fontSize: 11, whiteSpace: 'nowrap' }}>{label}</span>
      </div>
    </Tooltip>
  )
}

export default function AnnualizedPerLine({ data }: { data?: AnnualizedPer | null }) {
  if (!data) return null
  // 三個口徑全缺（新股/無 EPS）就整列不顯示
  if (!data.ttm && !data.q2 && !data.q1) return null

  // 「年化比 TTM 便宜多少」——這條線的重點就在這個差距
  const gap =
    data.q1?.per != null && data.ttm?.per != null
      ? (data.q1.per / data.ttm.per - 1) * 100
      : null

  const nonopPct = data.nonop_share != null ? Math.round(data.nonop_share * 100) : null

  return (
    <>
      <dt>
        近期年化 PER
        <Tooltip
          text={
            '把最近 1 季 / 2 季的單季 EPS 年化（×4 / ×2）當分母算的 PER，跟上方 trailing ' +
            'PER 對照。用途：獲利正在陡升或陡降的公司，trailing 分母含一年前的舊獲利 → ' +
            '高估（或低估）估值。三個數字差很大 = 獲利正在快速變化；差不多 = 獲利平穩，' +
            '此時看 trailing 就夠。注意這不是 forward P/E —— 它假設「最近一季的獲利水準' +
            '延續一整年」，不含任何對未來的預估。' +
            '「近4季TTM」跟上方本益比會有小差距：上方是 FinMind 每日計算值，這裡是用季報 ' +
            'EPS 自行加總，兩者股數口徑與更新時點不同，差幾個百分點屬正常。'
          }
        >
          <span className="muted" style={{ marginLeft: 4, cursor: 'help', fontSize: 12 }}>ⓘ</span>
        </Tooltip>
      </dt>
      <dd>
        <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', flexWrap: 'wrap' }}>
          <Cell label="近1季×4" bucket={data.q1} emphasis />
          <Cell label="近2季×2" bucket={data.q2} />
          <Cell label="近4季TTM" bucket={data.ttm} />
          {gap != null && Math.abs(gap) >= 15 && (
            <span
              className="muted"
              style={{ fontSize: 12, alignSelf: 'center', whiteSpace: 'nowrap' }}
            >
              年化比 TTM {gap < 0 ? '便宜' : '貴'} {Math.abs(gap).toFixed(0)}%
            </span>
          )}
        </div>
        <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>
          最新季報 {data.latest_quarter}．股價 {data.close}（{data.close_date}）
        </div>
        {data.nonop_warn && (
          <Tooltip
            text={
              `最近一季（${data.latest_quarter}）稅前淨利有 ${nonopPct}% 來自業外` +
              '（處分資產 / 轉投資 / 匯兌），而年化會把這筆一次性收益放大 4 倍 → ' +
              '「近1季×4」那個數字可能是假便宜。請改看「近2季×2」或 TTM，並到體質 / ' +
              '業外提示區確認獲利品質。'
            }
          >
            <span
              style={{
                display: 'inline-flex', marginTop: 6, gap: 4,
                background: '#5a4820', color: '#f0d28a',
                padding: '2px 8px', borderRadius: 4, fontSize: 12, fontWeight: 600,
                cursor: 'help',
              }}
            >
              ⚠️ 最近一季業外佔稅前 {nonopPct}% — 年化恐失真
            </span>
          </Tooltip>
        )}
      </dd>
    </>
  )
}
