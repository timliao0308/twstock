export type Thresholds = {
  lookback_months: number
  near_support_pct: number
  trend_window: number
  bounce_lookback_days: number
  volume_ma_window: number
  revenue_lookback_months: number
  revenue_yoy_threshold: number
}

export type InstitutionalSummary = {
  foreign_sum: number
  trust_sum: number
  dealer_sum: number
  total_sum: number
  foreign_streak: number
  days: number
}

export type InstitutionalDay = {
  date: string
  foreign: number
  trust: number
  dealer: number
  total: number
  /** 該日收盤價；無對應價格資料時為 null */
  close?: number | null
}

export type InstitutionalDetail = {
  days: InstitutionalDay[]
  summary_5d: {
    foreign: number
    trust: number
    dealer: number
    total: number
    window: number
  }
  last_date: string
}

export type SignalRow = {
  code: string
  name: string | null
  industry: string | null
  last_date: string
  last_close: number
  support: number
  distance_pct: number
  near_support: boolean
  bouncing: boolean
  volume_confirms: boolean | null
  rev_yoy: number | null
  fundamentals_ok: boolean
  institutional: InstitutionalSummary | null
  signal: boolean
  bar_count: number
}

export type SignalsResponse = {
  thresholds: Thresholds
  rows: SignalRow[]
  skipped: { code: string; reason: string }[]
  freshest_date: string | null
  stale_days: number | null
  total: number
  hits: number
}

export type MacroSnapshotEntry = {
  latest: number
  change: number | null
  position_12m: number
  min_12m: number
  max_12m: number
  as_of: string
}

export type MacroSnapshot = Partial<Record<'VIX' | 'US10Y' | 'DXY' | 'USDTWD' | 'USDJPY', MacroSnapshotEntry>> & {
  risk_state?: 'risk_on' | 'valuation_pressure' | 'pure_risk_off' | 'stocks_bonds_double_pressure'
}

export type WatchlistRow = {
  code: string
  name: string | null
  industry: string | null
  /** ETF / REIT（無產業 tag，儀表板獨立成「ETF」組）。 */
  is_etf?: boolean
  last_date: string
  last_close: number
  chg_1d_pct: number | null
  chg_5d_pct: number | null
  chg_20d_pct: number | null
  from_low_6m_pct: number | null
  from_high_12m_pct: number | null
  per: number | null
  dividend_yield: number | null
  peer_per_rank: number | null
  peer_dy_rank: number | null
  roe: number | null
  fcf_b: number | null
  institutional: InstitutionalSummary | null
  news_today: number
  latest_news_subject: string | null
  latest_news_time: string | null
  /** 最新一則 announcement.serial_number — 給 📢 deep link 用 */
  latest_serial: number | null
  /** 已 cache 的 MOPS detail deep link；null = 點時要 on-the-fly 走 /api/announcements/.../mops-url */
  latest_mops_url: string | null
  core_score: number | null
  core_tag: 'strong' | 'watch' | 'ref' | null
  /** Core-Value chips_bonus 觸發時 +20（外掛裝甲不入 3 維度也不算 tag 判定） */
  core_chips_bonus?: number | null
  /** Core-Value peer_bonus 同 tag 同儕領先觸發時 +5~+20 */
  core_peer_bonus?: number | null
  core_growth_score: number | null
  core_growth_tag: 'strong' | 'watch' | 'ref' | null
  /** Core-Growth 籌碼 veto 觸發時 tag_base != tag（外資連 5 日賣 + 4 週淨賣超）。
   *  前端可比對 base vs current 決定是否顯示 ⚠️ veto chip。null 表示無資料。 */
  core_growth_tag_base: 'strong' | 'watch' | 'ref' | null
  /** Core-Growth peer_bonus 觸發時 +5~+20 */
  core_growth_peer_bonus?: number | null
  swing_score: number | null
  swing_tag: 'strong' | 'watch' | 'ref' | null
  /** universe gate (市值 ≥ 100億 + common)；false = 不在波段 universe */
  swing_in_universe: boolean | null
  breakout_score: number | null
  breakout_tag: 'strong' | 'watch' | 'ref' | null
  breakout_in_universe: boolean | null
  /** stock_tags：primary = Level-2 子產業（唯一）、primary_group = 粗分類、level3 = 概念 overlay */
  tags?: {
    primary: string | null
    primary_group: string | null
    level3: string[]
    low_conf?: boolean
    source?: string
  }
}

export type WatchlistDashboardResponse = {
  as_of: string
  /** news_today 對應的公告日（跟 market_scan 對齊用「最新有資料的公告日」，不是嚴格今日） */
  news_date: string | null
  rows: WatchlistRow[]
  skipped: { code: string; reason: string }[]
  macro: MacroSnapshot
}

export type ConferenceEntry = {
  stock_id: string
  company_name: string | null
  announce_date: string
  subject: string
  serial_number: number
  conference_date: string | null
  host_type: '受邀' | '自辦' | null
  host_broker: string | null
  season: string | null
  uploaded: boolean
  pdf_filename: string | null
  summary: string | null
  summary_model: string | null
  summary_generated_at: string | null
  summary_error: string | null
}

export type ConferencesResponse = {
  upcoming: ConferenceEntry[]
  recent_pending: ConferenceEntry[]
  recent_done: ConferenceEntry[]
  as_of: string
  days_back: number
}

export type Bar = {
  date: string
  open: number
  high: number
  low: number
  close: number
  volume: number
  ma: number | null
  ma5?: number | null
  ma20?: number | null
  ma60?: number | null
  ma240?: number | null
}

export type ChartResponse = {
  code: string
  support: number
  resistance?: number
  high_6m: number
  last_close: number
  last_date: string
  trend_window: number
  lookback_months?: number
  bars: Bar[]
}

export type PeersResponse = {
  code: string
  industry: string
  rows: SignalRow[]
  skipped: { code: string; reason: string }[]
  total: number
  hits: number
}

export type PeerMetricStats = {
  n: number
  median: number | null
  p25?: number | null
  p75?: number | null
  self_rank?: number | null            // 0 = lowest value in peer set, 1 = highest
  self_vs_median_pct?: number | null
}

// stock_tags 系統 (2026-05 起)：個股的 Level 2 子產業 + Level 3 概念 tag。
// primary 由 LLM 打標或人工 override（source）；low_conf 表示 LLM 給 < 0.5
// confidence，建議人工檢視。
export type StockTags = {
  primary: string | null
  primary_group: string | null
  level3: string[]
  low_conf: boolean
  source: 'gemini' | 'manual' | 'seed' | null
}

// 景氣循環提示（2026-06）：is_cyclical=false 表非循環股（無 badge）。
// position: peak=毛利歷史高檔(低 PER 慎防陷阱) / trough=低檔(可能佈局) / mid / null(資料不足)
export type CyclicalInfo = {
  is_cyclical: boolean
  primary_tag?: string
  position?: 'peak' | 'trough' | 'mid' | null
  n_quarters?: number
  gm_now?: number
  gm_percentile?: number
}

// 業外/一次性獲利提示（2026-06）：flagged=true 表本業撐不起帳面獲利。
// level: pure=本業虧損但淨利為正(獲利全來自業外) / high=本業 < 半數淨利 / null
export type NonOpQuarter = {
  quarter_end: string
  op_yi: number              // 營業利益（億）
  nonop_yi: number           // 業外 = 稅前 − 營業利益（億）
  pretax_yi: number          // 稅前淨利（億）
  nonop_share: number | null // 業外佔稅前；稅前 ≤ 0 時 null
}

export type NonOpInfo = {
  flagged: boolean
  // false = 金融股（業外/投資收益本就是本業），不顯示拆解
  applicable?: boolean
  // pure / high：近 4 季判定；spike：最近一季業外佔稅前 > 30%
  level?: 'pure' | 'high' | 'spike' | null
  op_to_net?: number
  ttm_op_b?: number          // 注意單位是「十億」，顯示成億要 ×10
  ttm_net_b?: number
  quarters?: NonOpQuarter[]  // 近 4 季拆解，舊 → 新
  latest_nonop_share?: number | null
  ttm_nonop_share?: number | null
}

// 近期年化 PER（2026-08，個股頁對照用，不影響評分）。
// trailing PER 分母含一年前舊獲利 → 對獲利陡升的公司系統性判貴；把最近 1/2 季
// 單季 EPS 年化當分母是不需外部預估資料、最接近 forward P/E 的替代口徑。
export type AnnualizedPerBucket = {
  quarters: string[]
  eps_sum: number
  eps_annualized: number
  per: number | null // 年化 EPS ≤ 0（虧損）時為 null
}
export type AnnualizedPer = {
  close: number
  close_date: string
  ttm: AnnualizedPerBucket | null
  q2: AnnualizedPerBucket | null
  q1: AnnualizedPerBucket | null
  latest_quarter: string
  nonop_share: number | null // 最近一季業外佔稅前比重
  nonop_warn: boolean        // > 30% → 年化會放大一次性損益，警示
}

// 現金品質提示（2026-06）：賺帳面不賺現金。
// level: severe=OCF≤0 但淨利>0(賺錢燒現金,會觸發各模式 strong→watch veto) / weak=OCF<淨利一半 / null
export type OcfInfo = {
  flagged: boolean
  level?: 'severe' | 'weak' | null
  ocf_to_net?: number
  ocf_ttm_b?: number
  net_ttm_b?: number
}

export type StockDetail = {
  code: string
  info: {
    name: string
    industry: string | null
    market: string | null
    updated_at: string | null
    market_cap: number | null
    market_cap_date: string | null
    category: string | null   // 'common' | 'etf' | 'reit' | 'preferred'
  } | null
  tags: StockTags          // primary 為 null 表示該股未 tagged（極少數）
  price: {
    last_close: number
    last_date: string
    support: number
    support_distance_pct: number
    high_6m: number
    high_distance_pct: number
    bar_count: number
  } | null
  revenue: {
    year: number
    month: number
    revenue: number
    yoy: number | null
    mom: number | null
  }[]
  financials: {
    is_financial: boolean
    quarters: string[]
    metrics: { key: string; label: string; values: (number | null)[] }[]
    margins: { key: string; label: string; values: (number | null)[] }[]
  }
  institutional: InstitutionalDetail | null
  // 外資持股比率（2026-06）：null = 無資料（非 ≥100億 universe / ETL 尚未抓到）
  foreign_holding: {
    latest_ratio: number | null      // 外資持股 %
    latest_date: string
    upper_limit_ratio: number | null // 外資投資上限 %
    change_20d: number | null        // 近 20 交易日變化 (pp)
    days: { date: string; ratio: number }[]
  } | null
  valuation: {
    days: { date: string; per: number | null; pbr: number | null; dividend_yield: number | null }[]
    latest: { date: string; per: number | null; pbr: number | null; dividend_yield: number | null }
    range: {
      per_min: number | null
      per_max: number | null
      pbr_min: number | null
      pbr_max: number | null
      yield_min: number | null
      yield_max: number | null
    }
    peer: {
      industry: string
      per: PeerMetricStats
      pbr: PeerMetricStats
      dividend_yield: PeerMetricStats
    } | null
    annualized: AnnualizedPer | null
  } | null
  health: {
    quarter_end: string
    ttm_quarters: string[] | null
    is_financial: boolean
    debt_ratio: number | null
    roe: number | null
    roa: number | null
    fcf: number | null
    fcf_period: string
    operating_cf: number | null
    capex: number | null
    ttm_net_income: number | null
    total_assets: number | null
    liabilities: number | null
    equity: number | null
  } | null
  revenue_price_chart: {
    year: number
    month: number
    month_end_date: string
    close: number | null
    ma10: number | null
    yoy: number | null
    gross_margin: number | null
  }[] | null
  /** 季合併財報董事會通過公告快照（regex 抽，FinMind 入庫前 0.5-3 天先看）
   *  null = 沒抽到 OR FinMind 已 catch up 該季 */
  q_report_preview: {
    announce_date: string
    period_end: string
    q_label: string         // "Q1" / "H1 累計" / "Q1~Q3 累計" / "全年"
    is_single_q: boolean    // Q1 才能跟 FinMind single-Q 直接比；其餘是累計
    revenue_yi: number | null
    gross_profit_yi: number | null
    op_income_yi: number | null
    net_income_yi: number | null
    eps: number | null
    gm_pct: number | null
    om_pct: number | null
    npm_pct: number | null
  } | null
  cyclical: CyclicalInfo
  nonop: NonOpInfo
  ocf: OcfInfo
}

export type PERiverPoint = {
  date: string
  close: number | null
  per: number | null
  lines: { p10: number; p25: number; p50: number; p75: number; p90: number } | null
}

export type PERiverCliff = {
  date: string
  ttm_eps_before: number
  ttm_eps_after: number
  jump_pct: number
  season: string
}

export type PERiverMode = 'net' | 'operating' | 'pbr'

export type PERiverWarning = {
  reason: string
  current_multiplier: number
  max_in_distribution: number
  suggested_mode: PERiverMode | null
}

export type PERiverResponse =
  | {
      available: true
      mode: PERiverMode
      multipliers: { p10: number; p25: number; p50: number; p75: number; p90: number }
      days: PERiverPoint[]
      cliffs: PERiverCliff[]
      sample_count: number
      filtered_out_count: number
      max_multiplier: number
      warning: PERiverWarning | null
      history_years: number
      display_months: number
    }
  | {
      available: false
      mode?: PERiverMode
      reason: string
      sample_count: number
      suggested_mode?: PERiverMode | null
    }

export type MacroSeries = {
  series: string
  days: { date: string; value: number }[]
  latest: { date: string; value: number }
  previous: { date: string; value: number } | null
  change: number | null
  min: number | null
  max: number | null
  mean: number | null
}

export type FuturesDayPoint = {
  date: string
  foreign?: { net_volume: number; net_oi: number }
  trust?: { net_volume: number; net_oi: number }
  dealer?: { net_volume: number; net_oi: number }
  basis?: number       // 期現價差 = TX 近月收盤 − TAIEX 現貨
  basis_pct?: number   // basis / 現貨 × 100
}

export type FuturesSentiment = {
  contract: string  // 'TX' (臺股期貨大型)
  lookback_days: number
  days: FuturesDayPoint[]
  latest_date: string
  prev_date: string | null
  summary: {
    foreign_net_oi: number | null
    foreign_net_oi_change: number | null
    foreign_net_volume: number | null
    trust_net_oi: number | null
    trust_net_oi_change: number | null
    trust_net_volume: number | null
    dealer_net_oi: number | null
    dealer_net_volume: number | null
    // 期現 cross-check (5 trading day window)
    foreign_oi_5d_change: number | null    // 期貨 OI 5d 變化 (口)
    foreign_cash_5d_amount: number | null  // 全市場外資現股 5d 累計 (元 raw)
    cross_check: {
      label: string                        // '⚠️ 期現雙殺' / '🟡 避險換倉' / ...
      color: 'red' | 'yellow' | 'green' | 'gray'
      note: string
    }
    // 期現價差 basis（最新一日）
    basis: number | null                   // TX 近月收盤 − TAIEX 現貨（點）
    basis_pct: number | null               // basis / 現貨 × 100
    basis_label: string | null             // '正價差' / '逆價差' / '平水'
  }
}

export type LookthroughRow = {
  stock_no: string
  name: string | null
  value: number            // 總曝險（直接 + 透過 ETF）
  direct: number           // 直接持股部分
  via: Record<string, number>   // {ETF 代號: 該 ETF 貢獻的曝險}
  pct_of_total: number | null
  is_tw: boolean           // 台股代號才連得到個股頁
}

export type LookthroughResponse = {
  owner: string | null
  total_value: number
  rows: LookthroughRow[]
  row_count: number
  coverage: {
    etf_total: number
    etf_covered: number
    pct: number | null
    skipped: { etf_code: string; name: string | null; market_value: number; reason: string }[]
  } | null
}

export type EtfHolding = {
  stock_no: string
  stock_name: string | null
  weight: number | null       // 佔基金淨值 %
  shares: number | null
  cum_weight: number          // 由高到低的累計權重 %
}

export type EtfHoldingsResponse = {
  etf_code: string
  date: string                // PCF 生效日
  nav_date: string | null     // 淨值基準日（通常前一交易日）
  nav: number | null
  total_units: number | null
  stock_count: number | null
  stock_weight_pct: number | null
  cash: number | null
  cash_pct: number | null
  adapter: string | null
  holdings: EtfHolding[]
  truncated: boolean
  changes: {
    prev_date: string
    added: { stock_no: string; stock_name: string | null; weight: number | null }[]
    removed: { stock_no: string; stock_name: string | null; weight: number | null }[]
    adjusted: {
      stock_no: string; stock_name: string | null
      shares: number; prev_shares: number
      share_change: number; share_change_pct: number | null
      weight: number | null
    }[]
  } | null
}

export type PriceVolumeDay = {
  date: string
  close: number
  chg1d: number | null
  ma20: number | null
  ma60: number | null
  dev60: number | null              // 距 MA60 乖離 %
  turnover: number | null           // 成交金額（元，TWSE 上市）
  turnover_ratio: number | null     // ÷ 前 20 日均
  pct_advancing: number | null
  pct_above_ma20: number | null
  pct_above_ma60: number | null
  pct_net_new_high: number | null
}

export type MarketPriceVolume = {
  lookback_days: number
  days: PriceVolumeDay[]
  latest_date: string
  summary: {
    close: number
    chg1d: number | null
    chg5: number | null
    chg20: number | null
    drawdown_250d: number | null
    ma20: number | null
    ma60: number | null
    dev60: number | null
    dev60_percentile: number | null
    turnover: number | null
    turnover_ratio: number | null
    turnover_date: string | null
    price_volume: string | null
    breadth_date: string | null
    pct_advancing: number | null
    pct_above_ma20: number | null
    pct_above_ma60: number | null
    pct_net_new_high: number | null
    state: 'deep' | 'below' | 'above' | 'hot' | null
    label: string | null
    note: string | null
  }
  thresholds: { dev60_deep: number; dev60_hot: number; turnover_heavy: number; turnover_light: number }
}

export type MarginDay = {
  date: string
  margin_balance: number | null        // 融資餘額（張）
  margin_balance_amt: number | null    // 融資餘額（元）
  short_balance: number | null         // 融券餘額（張）
  short_margin_ratio: number | null    // 券資比 %
  chg5: number | null                  // 融資餘額 5 日變化 %
  chg20: number | null                 // 融資餘額 20 日變化 %
}

export type MarginOverview = {
  lookback_days: number
  days: MarginDay[]
  latest_date: string
  summary: {
    margin_balance: number | null
    margin_balance_amt: number | null
    short_balance: number | null
    short_margin_ratio: number | null
    chg5: number | null
    chg20: number | null
    level_percentile: number | null    // 融資水位在全歷史的百分位
    state: 'flush' | 'partial' | 'leveraging' | 'normal' | null
    label: string | null
    note: string | null
  }
  thresholds: { flush: number; partial: number }
}

export type MarketInstitutionalDay = {
  date: string
  foreign_net: number   // 元 raw
  trust_net: number
  dealer_net: number
  total_net: number
  foreign_5d: number | null    // 滾動累計（元）
  foreign_20d: number | null
  trust_20d: number | null
  dealer_20d: number | null
  foreign_cum: number          // 視窗起點起累計（元）
  twii: number | null          // 加權指數收盤
}

// 單一法人的摘要。`x_*` = 累計金額 ÷ 該法人過去 250 日 |單日買賣超| 均值
// （「相當於幾個平常日的量」）—— 金額會隨市場規模漂移，倍數才能跨年比較。
export type InstitutionSummary = {
  latest: number
  sum_5d: number | null
  sum_20d: number | null
  streak: number               // 連買為正、連賣為負
  streak_amount: number        // 這段連買/連賣的累計（元）
  x_1d: number | null
  x_5d: number | null
  x_20d: number | null
  pct_20d: number | null       // x_20d 在全歷史的百分位
  typical_day: number | null   // 尺度本身（元）
}

export type MarketInstitutional = {
  lookback_days: number
  days: MarketInstitutionalDay[]
  latest_date: string
  history_start: string
  summary: {
    foreign: InstitutionSummary
    trust: InstitutionSummary
    dealer: InstitutionSummary
    state: string | null
    label: string | null
    note: string | null
    color: 'red' | 'yellow' | 'green' | 'gray' | null
  }
  thresholds: { extreme_sell: number; heavy_sell: number; heavy_buy: number }
}

export type UniverseRow = {
  stock_id: string
  stock_name: string
  industry: string | null
  market: string
  category: string  // 'common' | 'etf' | 'reit' | 'preferred'
}

export type UniverseResponse = {
  rows: UniverseRow[]
  total: number
}

export type MarketRow = {
  stock_id: string
  stock_name: string
  industry: string | null
  tags?: StockTags
  market: string  // 'twse' | 'tpex'
  close: number | null
  market_cap: number | null
  market_cap_yi: number | null
  news_count: number
  latest_subject: string | null
  latest_news_time: string | null
  latest_serial: number | null
  latest_mops_url: string | null
}

export type MarketResponse = {
  snapshot_date: string | null
  news_date: string | null
  filters: {
    min_cap_yi: number
    market: string | null
    industry: string | null
    tag: string | null
    tag_group: string | null
    tag_l3: string | null
  }
  rows: MarketRow[]
  total: number
}

export type TagVocabularyItem = {
  tag: string
  group_name: string | null
  description: string | null
  count: number
}

export type TagVocabularyResponse = {
  level2: TagVocabularyItem[]
  level3: TagVocabularyItem[]
  groups: string[]
}

export type TagReviewItem = {
  code: string
  name: string | null
  primary_tag: string | null
  primary_group: string | null
  confidence: number | null
  vocab_version: string | null
  source?: string | null
  industry: string | null
  market_cap_yi: number | null
  level3: string[]
}

export type TagReviewResponse = {
  total: number
  returned: number
  items: TagReviewItem[]
}

export type TagProposal = {
  code: string
  name: string | null
  current_tag: string
  current_group: string | null
  suggested_tag: string
  suggested_group: string | null
  confidence: number | null
  reason: string | null
  detected_at: string
  market_cap_yi: number | null
}

export type TagProposalsResponse = {
  count: number
  items: TagProposal[]
}

export type NewsRow = {
  announce_date: string
  announce_time: string
  stock_id: string
  company_name: string | null
  industry: string | null
  market_cap: number | null
  market_cap_yi: number | null
  subject: string
  serial_number: number
}

export type NewsResponse = {
  date: string | null
  snapshot_date: string | null
  filters: { min_cap_yi: number; code: string | null; industry: string | null }
  rows: NewsRow[]
  total: number
}

/** 該股在自己 stock_tags primary tag 內、依該 mode total score 的排名 */
export type PeerRankInTag = {
  rank: number          // 1-based
  total: number         // 該 tag 同類股票的總數
  peer_tag: string | null  // primary tag；null 表示該股未 tagged
}

export type PickRow = {
  code: string
  name: string | null
  industry: string | null
  tags?: StockTags
  peer_rank_in_tag?: PeerRankInTag
  last_close: number
  scores: {
    fundamental: number
    technical: number
    chips: number
    total: number
  }
  tag: 'strong' | 'watch' | 'ref'
  details: {
    fundamental: Record<string, number | boolean | null>
    technical: Record<string, number | boolean | null>
    chips: Record<string, number | boolean | null>
  }
  reasons: {
    fundamental: string[]
    technical: string[]
    chips: string[]
  }
}

export type PicksResponse = {
  snapshot_date: string | null
  computed_at: string
  limit: number
  min_cap_yi: number
  weights: { fundamental: number; technical: number; chips: number }
  default_cap: number
  hot_cap: number
  hot_industries: string[]
  rows: PickRow[]
  total_scored: number
}

export type CorePickRow = {
  code: string
  name: string | null
  industry: string | null
  tags?: StockTags
  peer_rank_in_tag?: PeerRankInTag
  market_cap_yi: number | null
  last_close: number
  scores: {
    fundamental: number
    valuation: number
    technical: number
    /** Core-Value 獨有：高股息 + 投信買盤觸發時 +20，外掛裝甲不入 3 維度 */
    chips_bonus?: number
    /** Core-Growth 獨有：同 Level 2 tag 同儕領先觸發時 +5~+20（cap 20） */
    peer_bonus?: number
    total: number
  }
  tag: 'strong' | 'watch' | 'ref'
  /** Core-Growth 獨有：veto cap 前的原始 tag。tag_base != tag 表示被籌碼 veto
   *  override 過（外資連 5 日賣 + 4 週淨賣超 -0.5% 流通量 → 上限 watch；
   *  同時跌破 MA60 → 上限 ref）。前端用此判斷是否顯示 ⚠️ veto chip。 */
  tag_base?: 'strong' | 'watch' | 'ref'
  details: {
    fundamental: Record<string, number | boolean | null | string>
    valuation: Record<string, number | boolean | null | string>
    technical: Record<string, number | boolean | null | string>
    chips_bonus?: Record<string, number | boolean | null | string>
    peer_bonus?: Record<string, number | boolean | null | string>
  }
  reasons: {
    fundamental: string[]
    valuation: string[]
    technical: string[]
    /** Core-Value 獨有：ETF 護體 bonus 觸發時的文字提示 */
    chips_bonus?: string[]
    /** Core-Growth 獨有：同 tag 同儕加分觸發時的文字提示 */
    peer_bonus?: string[]
  }
}

export type CorePicksResponse = {
  mode: 'core'
  snapshot_date: string | null
  computed_at: string
  limit: number
  min_cap_yi: number
  weights: { fundamental: number; valuation: number; technical: number }
  default_cap: number
  hot_cap: number
  hot_industries: string[]
  rows: CorePickRow[]
  overflow: (CorePickRow & { _blocked_industry?: string })[]
  total_scored: number
}

// Breakout (強勢創高) picks: same row shape as momentum (fund + tech + chips).
export type BreakoutPicksResponse = {
  mode: 'breakout'
  snapshot_date: string | null
  computed_at: string
  limit: number
  min_cap_yi: number
  weights: { fundamental: number; technical: number; chips: number }
  default_cap: number
  hot_cap: number
  hot_industries: string[]
  rows: PickRow[]
  total_scored: number
}

// Core-Growth picks: same row shape as Core-Value. No per-industry cap by design,
// so default_cap / hot_cap come back null and overflow / hot_industries stay empty.
export type GrowthPicksResponse = {
  mode: 'growth'
  snapshot_date: string | null
  computed_at: string
  limit: number
  min_cap_yi: number
  weights: { fundamental: number; valuation: number; technical: number }
  default_cap: number | null
  hot_cap: number | null
  hot_industries: string[]
  momentum_top25_threshold_pct: number | null
  rows: CorePickRow[]
  overflow: (CorePickRow & { _blocked_industry?: string })[]
  total_scored: number
}

// 初升成長 (Emerging) picks：小中型成長股初升段。row shape 同 Core（fund/val/tech
// + chips_bonus）。max_cap_yi 上限把它鎖在前四模式看不到的 50-500億 缺口。
export type EmergingPicksResponse = {
  mode: 'emerging'
  snapshot_date: string | null
  computed_at: string
  limit: number
  min_cap_yi: number
  max_cap_yi: number
  weights: { fundamental: number; valuation: number; technical: number }
  default_cap: number
  hot_cap: number
  hot_industries: string[]
  rows: CorePickRow[]
  overflow: (CorePickRow & { _blocked_industry?: string })[]
  total_scored: number
}

export type StockScoreResponse = {
  code: string
  name: string | null
  industry: string | null
  market_cap_yi: number | null
  last_close: number
  momentum: {
    in_universe: boolean
    scores: { fundamental: number; technical: number; chips: number; total: number }
    tag: 'strong' | 'watch' | 'ref'
    reasons: { fundamental: string[]; technical: string[]; chips: string[] }
  }
  /** Alias of `core_value` kept for backward compat. */
  core: {
    in_universe: boolean
    scores: { fundamental: number; valuation: number; technical: number; chips_bonus?: number; total: number }
    tag: 'strong' | 'watch' | 'ref'
    reasons: { fundamental: string[]; valuation: string[]; technical: string[]; chips_bonus?: string[] }
  }
  core_value: {
    in_universe: boolean
    scores: { fundamental: number; valuation: number; technical: number; chips_bonus?: number; total: number }
    tag: 'strong' | 'watch' | 'ref'
    reasons: { fundamental: string[]; valuation: string[]; technical: string[]; chips_bonus?: string[] }
  }
  core_growth: {
    in_universe: boolean
    scores: { fundamental: number; valuation: number; technical: number; total: number }
    tag: 'strong' | 'watch' | 'ref'
    reasons: { fundamental: string[]; valuation: string[]; technical: string[] }
  } | null
  breakout: {
    in_universe: boolean
    scores: { fundamental: number; technical: number; chips: number; total: number }
    tag: 'strong' | 'watch' | 'ref'
    reasons: { fundamental: string[]; technical: string[]; chips: string[] }
  } | null
  emerging: {
    in_universe: boolean
    scores: { fundamental: number; valuation: number; technical: number; chips_bonus?: number; total: number }
    tag: 'strong' | 'watch' | 'ref'
    reasons: { fundamental: string[]; valuation: string[]; technical: string[]; chips_bonus?: string[] }
  } | null
  cyclical: CyclicalInfo
  nonop: NonOpInfo
  ocf: OcfInfo
}

export type EtlRun = {
  id: number
  job_name: string
  source: string | null
  triggered_by: 'cron' | 'manual' | 'cli' | 'unknown' | 'catchup'
  started_at: string
  finished_at: string | null
  duration_sec: number | null
  status: 'running' | 'success' | 'partial' | 'error' | 'cancelled' | 'interrupted'
  returncode: number | null
  args: string | null
  rows_inserted: number | null
  codes_attempted: number | null
  codes_succeeded: number | null
  codes_failed: number | null
  codes_skipped: number | null
  failed_codes: string[] | null
  finmind_calls: number | null
  finmind_waits: number | null
  error_msg: string | null
  /**
   * 該次 run 的 LLM 後端用量。`alias` = 送去 gateway 的別名（`bulk` / `chat-smart`），
   * `calls` = 各後端 deployment 實際服務幾次（`{"bulk-local": 26, "bulk-gemini": 1}`）。
   * 非 LLM 的 ETL 為 null。2026-09 加；同月遷到 gateway 後由 `primary` 改成 `alias`。
   */
  llm_usage: {
    alias?: string
    calls: Record<string, number>
  } | null
}

export type EtlRunsResponse = {
  rows: EtlRun[]
  total: number
  limit: number
}

export type DataFreshnessRow = {
  table: string
  cadence: 'daily' | 'weekly' | 'monthly' | 'quarterly'
  latest: string | null
  days_ago: number | null
  codes_on_latest: number | null
  total_rows: number | null
  error?: string
}

export type DataFreshnessResponse = {
  tables: DataFreshnessRow[]
  computed_at: string
}

export type AdminUser = {
  user_id: number
  username: string
  role: 'friend' | 'admin' | 'family'
  created_at: string
  last_login_at: string | null
}

export type JobState = {
  name: string
  status: 'idle' | 'running' | 'success' | 'error'
  started_at: string | null
  finished_at: string | null
  returncode: number | null
  log: string[]
}

// Per-user 關注清單項目（含持有 flag + 自由備註；2026-06）
export type WatchlistItem = {
  code: string
  held: boolean
  note: string | null
  added_at?: string
}

// VITE_API_BASE_URL: 部署時前端與後端不同源（Cloudflare Pages → Cloudflare Tunnel）
// 才需要設。dev / 同源部署留空。
export const API_BASE = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '')
const apiUrl = (p: string) => `${API_BASE}${p}`

// `credentials: 'include'` 是為了讓 cookie auth 能跨子網域帶過去
// （twstock.tcoredata.com → api-twstock.tcoredata.com）。2026-05-16 起改用
// 自架 cookie auth 取代 CF Access；cookie 設 SameSite=Strict 仍能 work
// 因為兩個子網域共享 registrable domain。
const COMMON: RequestInit = { credentials: 'include' }

async function jget<T>(path: string): Promise<T> {
  const r = await fetch(apiUrl(path), COMMON)
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`)
  return r.json()
}

async function jsend<T>(method: string, path: string, body?: any): Promise<T> {
  const r = await fetch(apiUrl(path), {
    ...COMMON,
    method,
    headers: { 'content-type': 'application/json' },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`)
  return r.json()
}

function thresholdsParams(t: Thresholds): URLSearchParams {
  return new URLSearchParams({
    lookback_months: String(t.lookback_months),
    near_support_pct: String(t.near_support_pct),
    trend_window: String(t.trend_window),
    bounce_lookback_days: String(t.bounce_lookback_days),
    volume_ma_window: String(t.volume_ma_window),
    revenue_lookback_months: String(t.revenue_lookback_months),
    revenue_yoy_threshold: String(t.revenue_yoy_threshold),
  })
}

// 個股新聞 + LLM 抽取的 forward guidance（2026-05 起）
export type NewsArticleSummary = {
  id: number
  title: string
  url: string
  source: string
  published_at: string
  summary: string | null
  category: string | null
  sentiment: '利多' | '中性' | '利空' | null
}

export type ForwardStatement = {
  id: number
  article_id: number
  direction: '增加' | '減少' | '持平' | '未說明'
  value: string | null
  confidence: '確定' | '預估' | '可能' | '聽說'
  extracted_at: string
}

export type GuidanceGroup = {
  period: string             // "2026 Q3" / "今年" / "下季"
  metric: string             // 營收 / 毛利率 / 出貨量 ...
  latest: ForwardStatement
  history: ForwardStatement[]
  change_alert: 'reversed' | 'revised' | null
}

export type StockNewsResponse = {
  code: string
  as_of: string
  days_back: number
  articles: NewsArticleSummary[]
  guidance_groups: GuidanceGroup[]
}

// 相關公告影響（PlanC，2026-05 起）：別檔公告對本檔影響的清單
export type CrossStockImpact = {
  src_announce_date: string
  src_stock_id: string
  src_serial_number: number
  src_company_name: string | null
  src_subject: string
  relationship_type: '處分股權' | '取得股權' | '合資' | '採購承諾' | '併購' | '上下游' | '其他'
  direction: '利多' | '中性' | '利空'
  summary: string | null
  confidence: '高' | '中' | '低'
  analyzed_at: string
}

export type CrossStockImpactsResponse = {
  code: string
  as_of: string
  days_back: number
  high_quality_only: boolean
  impacts: CrossStockImpact[]
}

// 本檔近期公告（個股頁自家公告 panel）：announcements.subject + LLM self_sentiment
export type SelfAnnouncementRow = {
  announce_date: string
  announce_time: string
  serial_number: number
  subject: string
  self_sentiment: '利多' | '中性' | '利空' | null
  self_summary: string | null
  mops_url: string | null
  has_content: boolean
  analyzed: boolean
  fetch_failed: boolean
}

// 個股 4 模式評分歷史快照（2026-05-23 起）
export type PicksMode = 'momentum' | 'core_value' | 'core_growth' | 'breakout'

export type PicksScoreSnapshot = {
  snapshot_date: string         // YYYY-MM-DD
  total: number | null
  fundamental: number | null
  valuation: number | null
  technical: number | null
  chips: number | null
  peer_bonus: number | null
  chips_bonus: number | null
  tag: 'strong' | 'watch' | 'ref' | null
  tag_base: 'strong' | 'watch' | 'ref' | null
  in_universe: boolean
}

export type StockScoreHistoryResponse = {
  code: string
  as_of: string
  days: number
  series: Record<PicksMode, PicksScoreSnapshot[]>
}

// 戰情看板 (stock dashboard) — 2026-05-24 起
// unified array: 1 row = 1 month, 包含 3 個 sub-plot 需要的所有欄位 + LOCF
export type StockDashboardRow = {
  date: string                          // "YYYY-MM"
  month_end_close: number | null
  ma3: number | null                    // 季均 (3-month rolling)
  ma12: number | null                   // 年均 (12-month rolling)
  monthly_revenue_b: number | null      // 億
  yoy_3m_pct: number | null
  mom_pct: number | null
  quarterly_gm: number | null           // % (只在 Q 末月有)
  quarterly_om: number | null
  quarterly_npm: number | null
  quarterly_eps: number | null
  // LOCF (Last Observation Carried Forward) — 每 row 都有最近一季資訊給 tooltip
  latest_quarter_label: string | null   // "2026 Q1"
  latest_quarter_gm: number | null
  latest_quarter_om: number | null
  latest_quarter_npm: number | null
  latest_quarter_nonop_pct: number | null // 業外佔稅前 %
  latest_quarter_eps: number | null
  // 第 4 層 PE River 用
  month_end_per: number | null
  month_end_pbr: number | null
}

export type StockDashboardResponse = {
  code: string
  name: string | null
  industry: string | null
  is_financial: boolean
  as_of: string
  months: number
  rows: StockDashboardRow[]
  // 視窗內 PER percentile bands (給第 4 層 PE River 畫 5 條水平 reference line)
  per_bands: {
    p10: number | null
    p25: number | null
    p50: number | null
    p75: number | null
    p90: number | null
  }
}

// 同業擂台 (peer arena) — 2026-05-23 起
export type PeerArenaRow = {
  code: string
  name: string
  industry: string | null
  market_cap_yi: number | null
  close: number | null
  per: number | null
  pbr: number | null
  dy: number | null
  gm_pct: number | null
  roe_pct: number | null
  rev_yoy_3m: number | null
  rev_yoy_1m: number | null
  momentum_4w_pct: number | null
  foreign_4w: number | null
  trust_4w: number | null
  per_pr: number | null
  pbr_pr: number | null
  dy_pr: number | null
  gm_pr: number | null
  roe_pr: number | null
  rev_yoy_3m_pr: number | null
  momentum_4w_pr: number | null
  foreign_4w_pr: number | null
  bonus_flags: string[]
  bonus_count: number
}

export type PeerArenaResponse = {
  tag: string
  as_of: string
  n_stocks: number
  sort_by: string
  sort_dir: 'asc' | 'desc'
  rows: PeerArenaRow[]
}

export type StockPeerArenaDetail = {
  code: string
  tag: string
  as_of: string
  n_in_tag: number
  row: PeerArenaRow
  medians: Record<string, number | null>
  ranks: Record<string, number | null>
}

export type StockAnnouncementsResponse = {
  code: string
  as_of: string
  days_back: number
  rows: SelfAnnouncementRow[]
}

export type AuthMe =
  | { authenticated: false }
  | { authenticated: true; username: string; role: 'friend' | 'admin' | 'family' }

export type ModeDigest = {
  tag: 'strong' | 'watch' | 'ref' | null
  total: number | null
  in_universe: boolean | null
}

export type PortfolioHolding = {
  code: string
  name: string | null
  shares: number
  avg_cost: number | null
  cur_price: number | null
  cost: number | null
  market_value: number | null
  pnl: number | null
  pnl_pct: number | null
  currency: string
  is_etf: boolean
  has_analysis: boolean
  modes: Partial<Record<'momentum' | 'core_value' | 'core_growth' | 'breakout' | 'emerging', ModeDigest>>
  cyclical: CyclicalInfo | null
  nonop: NonOpInfo | null
  ocf: OcfInfo | null
  market_cap_yi: number | null
}

export type PortfolioGroupTotals = {
  market_value: number
  cost_known: number
  pnl: number | null
  pnl_pct: number | null
  count: number
  currency: string
}

export type PortfolioGroup = {
  owner: string
  label: string
  as_of: string | null
  totals: PortfolioGroupTotals
  stocks: PortfolioHolding[]
  etfs: PortfolioHolding[]
}

export type PortfolioResponse = {
  groups: PortfolioGroup[]
  synced_at: string | null
}

export const api = {
  // 自架 cookie auth（2026-05-16 取代 CF Access）
  login: (username: string, password: string) =>
    jsend<{ username: string; role: 'friend' | 'admin' | 'family' }>('POST', '/api/auth/login', {
      username,
      password,
    }),
  logout: () => jsend<{ ok: boolean }>('POST', '/api/auth/logout'),
  getAuthMe: () => jget<AuthMe>('/api/auth/me'),
  changeOwnPassword: (currentPassword: string, newPassword: string) =>
    jsend<{ ok: boolean }>('POST', '/api/auth/change-password', {
      current_password: currentPassword,
      new_password: newPassword,
    }),
  // 舊版 /api/me 保留向後相容；新前端用 getAuthMe()
  getMe: () => jget<{ email: string | null; is_admin: boolean; mode: string }>('/api/me'),
  getDefaults: () => jget<Thresholds>('/api/defaults'),
  getSignals: (codes: string[], t: Thresholds) => {
    const qs = thresholdsParams(t)
    if (codes.length) qs.set('codes', codes.join(','))
    return jget<SignalsResponse>('/api/signals?' + qs.toString())
  },
  getWatchlistDashboard: (codes: string[]) => {
    const qs = new URLSearchParams()
    if (codes.length) qs.set('codes', codes.join(','))
    return jget<WatchlistDashboardResponse>(
      '/api/watchlist/dashboard' + (qs.toString() ? '?' + qs : ''),
    )
  },
  // Per-user 關注清單（綁登入帳號）。未登入時呼叫會 401 → 前端 fallback localStorage。
  // items 帶 per-code 持有 flag + 備註（2026-06）。
  getUserWatchlist: () =>
    jget<{ codes: string[]; items: WatchlistItem[]; holdings: string[] }>('/api/user/watchlist'),
  // 增刪一律單檔（2026-09）：不再有整批覆寫，過時的畫面沒辦法把已刪的股票寫回去。
  addUserWatchlist: (code: string) =>
    jsend<{ ok: boolean; codes: string[]; items: WatchlistItem[]; holdings: string[] }>(
      'PUT',
      `/api/user/watchlist/${encodeURIComponent(code)}`,
    ),
  removeUserWatchlist: (code: string) =>
    jsend<{ ok: boolean; codes: string[]; items: WatchlistItem[]; holdings: string[] }>(
      'DELETE',
      `/api/user/watchlist/${encodeURIComponent(code)}`,
    ),
  patchUserWatchlistMeta: (code: string, meta: { held?: boolean; note?: string | null }) =>
    jsend<{ ok: boolean }>('PATCH', `/api/user/watchlist/${code}`, meta),
  getConferences: (codes: string[], daysBack = 30) => {
    const qs = new URLSearchParams()
    if (codes.length) qs.set('codes', codes.join(','))
    qs.set('days_back', String(daysBack))
    return jget<ConferencesResponse>('/api/conferences?' + qs.toString())
  },
  getStock: (code: string, lookback_months: number, trend_window: number) =>
    jget<StockDetail>(
      `/api/stocks/${encodeURIComponent(code)}?lookback_months=${lookback_months}&trend_window=${trend_window}`,
    ),
  getStockNews: (code: string, days_back: number = 90, article_limit: number = 30) =>
    jget<StockNewsResponse>(
      `/api/stocks/${encodeURIComponent(code)}/news?days_back=${days_back}&article_limit=${article_limit}`,
    ),
  getStockDashboard: (code: string, months: number = 36) =>
    jget<StockDashboardResponse>(
      `/api/stocks/${encodeURIComponent(code)}/dashboard?months=${months}`,
    ),
  getStockScoreHistory: (code: string, days: number = 60) =>
    jget<StockScoreHistoryResponse>(
      `/api/stocks/${encodeURIComponent(code)}/score_history?days=${days}`,
    ),
  getPeerArena: (tag: string, sortBy = 'bonus_count', sortDir: 'asc' | 'desc' = 'desc', limit = 50) => {
    const qs = new URLSearchParams({ tag, sort_by: sortBy, sort_dir: sortDir, limit: String(limit) })
    return jget<PeerArenaResponse>('/api/peer-arena?' + qs.toString())
  },
  getStockPeerArenaDetail: (code: string) =>
    jget<StockPeerArenaDetail>(`/api/stocks/${encodeURIComponent(code)}/peer-arena-detail`),
  getStockPrimaryTag: (code: string) =>
    jget<{ code: string; primary_tag: string; primary_group: string | null; name: string }>(
      `/api/stocks/${encodeURIComponent(code)}/primary-tag`,
    ),
  getStockAnnouncements: (code: string, days_back: number = 30, limit: number = 20) =>
    jget<StockAnnouncementsResponse>(
      `/api/stocks/${encodeURIComponent(code)}/announcements?days_back=${days_back}&limit=${limit}`,
    ),
  getStockCrossImpacts: (
    code: string,
    days_back: number = 30,
    include_low: boolean = false,
  ) =>
    jget<CrossStockImpactsResponse>(
      `/api/stocks/${encodeURIComponent(code)}/cross_impacts?days_back=${days_back}&include_low=${include_low}`,
    ),
  // 點 📢 圖示時，若 row 沒 cache mops_url 才呼叫這支：on-the-fly fetch + parse listing
  // → 回 deep link URL；同時順手寫回 DB 下次點就 instant
  getAnnouncementMopsUrl: (announce_date: string, stock_id: string, serial_number: number) =>
    jget<{ url: string; cached: boolean }>(
      `/api/announcements/${encodeURIComponent(announce_date)}/${encodeURIComponent(stock_id)}/${serial_number}/mops-url`,
    ),
  getChart: (code: string, lookback_months: number, trend_window: number) =>
    jget<ChartResponse>(
      `/api/stocks/${encodeURIComponent(code)}/chart?lookback_months=${lookback_months}&trend_window=${trend_window}`,
    ),
  getPERiver: (code: string, mode: PERiverMode = 'net', displayMonths: number = 60) =>
    jget<PERiverResponse>(
      `/api/stocks/${encodeURIComponent(code)}/pe-river?mode=${mode}&display_months=${displayMonths}`,
    ),
  getPeers: (code: string, codes: string[], t: Thresholds) => {
    const qs = thresholdsParams(t)
    if (codes.length) qs.set('codes', codes.join(','))
    return jget<PeersResponse>(
      `/api/stocks/${encodeURIComponent(code)}/peers?` + qs.toString(),
    )
  },
  runPrices: (backfill: boolean, codes?: string[]) =>
    jsend<{ started: boolean; message: string }>(
      'POST',
      `/api/etl/prices?backfill=${backfill}`,
      { codes: codes && codes.length ? codes : null },
    ),
  runFundamentals: (codes?: string[]) =>
    jsend<{ started: boolean; message: string }>('POST', '/api/etl/fundamentals', {
      codes: codes && codes.length ? codes : null,
    }),
  runChips: (codes?: string[]) =>
    jsend<{ started: boolean; message: string }>('POST', '/api/etl/chips', {
      codes: codes && codes.length ? codes : null,
    }),
  runValuation: (codes?: string[]) =>
    jsend<{ started: boolean; message: string }>('POST', '/api/etl/valuation', {
      codes: codes && codes.length ? codes : null,
    }),
  runMacro: () =>
    jsend<{ started: boolean; message: string }>('POST', '/api/etl/macro'),
  getMacro: (series: string, lookback_months = 12) =>
    jget<MacroSeries>(`/api/macro/${encodeURIComponent(series)}?lookback_months=${lookback_months}`),
  getMacroSnapshot: () => jget<MacroSnapshot>('/api/macro/snapshot'),
  getFuturesSentiment: (lookback_days = 90, contract = 'TX') =>
    jget<FuturesSentiment>(`/api/futures/sentiment?lookback_days=${lookback_days}&contract=${contract}`),
  getMarketInstitutional: (lookback_days = 120) =>
    jget<MarketInstitutional>(`/api/macro/market-institutional?lookback_days=${lookback_days}`),
  getPortfolioLookthrough: (owner?: string, top = 30) =>
    jget<LookthroughResponse>(`/api/portfolio/lookthrough?top=${top}${owner ? `&owner=${owner}` : ''}`),
  getEtfHoldings: (code: string, top = 0) =>
    jget<EtfHoldingsResponse>(`/api/etf/${encodeURIComponent(code)}/holdings${top ? `?top=${top}` : ''}`),
  getMarketPriceVolume: (lookback_days = 120) =>
    jget<MarketPriceVolume>(`/api/macro/price-volume?lookback_days=${lookback_days}`),
  getMargin: (lookback_days = 120) =>
    jget<MarginOverview>(`/api/macro/margin?lookback_days=${lookback_days}`),
  getEtlStatus: () => jget<Record<string, JobState>>('/api/etl/status'),
  getEtlRuns: (params: { limit?: number; job?: string; status?: string; since?: string } = {}) => {
    const qs = new URLSearchParams()
    if (params.limit != null) qs.set('limit', String(params.limit))
    if (params.job) qs.set('job', params.job)
    if (params.status) qs.set('status', params.status)
    if (params.since) qs.set('since', params.since)
    return jget<EtlRunsResponse>(`/api/etl/runs${qs.toString() ? '?' + qs : ''}`)
  },
  getDataFreshness: () => jget<DataFreshnessResponse>('/api/etl/data-freshness'),
  getPortfolio: () => jget<PortfolioResponse>('/api/portfolio'),
  listAdminUsers: () => jget<{ rows: AdminUser[] }>('/api/admin/users'),
  createAdminUser: (username: string, password: string, role: 'friend' | 'admin' | 'family') =>
    jsend<{ ok: boolean; username: string; role: string }>('POST', '/api/admin/users', {
      username,
      password,
      role,
    }),
  setAdminUserPassword: (username: string, password: string) =>
    jsend<{ ok: boolean }>(
      'PATCH',
      `/api/admin/users/${encodeURIComponent(username)}/password`,
      { password },
    ),
  setAdminUserRole: (username: string, role: 'friend' | 'admin' | 'family') =>
    jsend<{ ok: boolean }>(
      'PATCH',
      `/api/admin/users/${encodeURIComponent(username)}/role`,
      { role },
    ),
  deleteAdminUser: (username: string) =>
    jsend<{ ok: boolean }>('DELETE', `/api/admin/users/${encodeURIComponent(username)}`),
  getUniverse: () => jget<UniverseResponse>('/api/universe'),
  getMarket: (params: {
    min_cap_yi?: number
    market?: string | null
    industry?: string | null
    tag?: string | null
    tag_group?: string | null
    tag_l3?: string | null
  } = {}) => {
    const qs = new URLSearchParams()
    if (params.min_cap_yi != null) qs.set('min_cap_yi', String(params.min_cap_yi))
    if (params.market) qs.set('market', params.market)
    if (params.industry) qs.set('industry', params.industry)
    if (params.tag) qs.set('tag', params.tag)
    if (params.tag_group) qs.set('tag_group', params.tag_group)
    if (params.tag_l3) qs.set('tag_l3', params.tag_l3)
    return jget<MarketResponse>(`/api/market${qs.toString() ? '?' + qs : ''}`)
  },
  getTagVocabulary: () => jget<TagVocabularyResponse>('/api/tags/list'),
  listTagReview: (limit = 200) =>
    jget<TagReviewResponse>(`/api/admin/tags/review?limit=${limit}`),
  getTagForOverride: (code: string) =>
    jget<TagReviewItem>(`/api/admin/tags/${encodeURIComponent(code)}`),
  listTagProposals: () => jget<TagProposalsResponse>('/api/admin/tags/proposals'),
  applyTagProposal: (code: string) =>
    jsend<{ ok: boolean; code: string; applied_primary: string }>(
      'POST',
      `/api/admin/tags/proposals/${encodeURIComponent(code)}/apply`,
    ),
  dismissTagProposal: (code: string) =>
    jsend<{ ok: boolean; code: string }>(
      'POST',
      `/api/admin/tags/proposals/${encodeURIComponent(code)}/dismiss`,
    ),
  saveTagOverride: (code: string, primary: string, level3: string[]) =>
    jsend<{ ok: boolean; code: string; rows_written: number }>(
      'POST',
      `/api/admin/tags/${encodeURIComponent(code)}`,
      { primary, level3 },
    ),
  getPicks: (params: { limit?: number; min_cap_yi?: number } = {}) => {
    const qs = new URLSearchParams()
    if (params.limit != null) qs.set('limit', String(params.limit))
    if (params.min_cap_yi != null) qs.set('min_cap_yi', String(params.min_cap_yi))
    return jget<PicksResponse>(`/api/picks${qs.toString() ? '?' + qs : ''}`)
  },
  getCorePicks: (params: { limit?: number; min_cap_yi?: number } = {}) => {
    const qs = new URLSearchParams()
    if (params.limit != null) qs.set('limit', String(params.limit))
    if (params.min_cap_yi != null) qs.set('min_cap_yi', String(params.min_cap_yi))
    return jget<CorePicksResponse>(`/api/picks/core${qs.toString() ? '?' + qs : ''}`)
  },
  getGrowthPicks: (params: { limit?: number; min_cap_yi?: number } = {}) => {
    const qs = new URLSearchParams()
    if (params.limit != null) qs.set('limit', String(params.limit))
    if (params.min_cap_yi != null) qs.set('min_cap_yi', String(params.min_cap_yi))
    return jget<GrowthPicksResponse>(`/api/picks/growth${qs.toString() ? '?' + qs : ''}`)
  },
  getEmergingPicks: (params: { limit?: number; min_cap_yi?: number; max_cap_yi?: number } = {}) => {
    const qs = new URLSearchParams()
    if (params.limit != null) qs.set('limit', String(params.limit))
    if (params.min_cap_yi != null) qs.set('min_cap_yi', String(params.min_cap_yi))
    if (params.max_cap_yi != null) qs.set('max_cap_yi', String(params.max_cap_yi))
    return jget<EmergingPicksResponse>(`/api/picks/emerging${qs.toString() ? '?' + qs : ''}`)
  },
  getBreakoutPicks: (params: { limit?: number; min_cap_yi?: number } = {}) => {
    const qs = new URLSearchParams()
    if (params.limit != null) qs.set('limit', String(params.limit))
    if (params.min_cap_yi != null) qs.set('min_cap_yi', String(params.min_cap_yi))
    return jget<BreakoutPicksResponse>(`/api/picks/breakout${qs.toString() ? '?' + qs : ''}`)
  },
  getStockScore: (code: string) =>
    jget<StockScoreResponse>(`/api/picks/score?code=${encodeURIComponent(code)}`),
  getNews: (params: { date?: string; min_cap_yi?: number; code?: string; industry?: string } = {}) => {
    const qs = new URLSearchParams()
    if (params.date) qs.set('date', params.date)
    if (params.min_cap_yi != null) qs.set('min_cap_yi', String(params.min_cap_yi))
    if (params.code) qs.set('code', params.code)
    if (params.industry) qs.set('industry', params.industry)
    return jget<NewsResponse>(`/api/news${qs.toString() ? '?' + qs : ''}`)
  },
}
