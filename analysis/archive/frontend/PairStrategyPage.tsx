import { useEffect, useMemo, useState } from 'react'
import { fetchPairStrategy } from '../api'
import type { PairStrategyResponse, PairVariantSummary } from '../types'

const VARIANT_ORDER = [
  'x2',
  'x3',
  'x4',
  'x5',
  'x6',
  'x7',
  'x8',
  'x9',
  'x10',
  'settle',
  'time',
]

const VARIANT_LABEL: Record<string, string> = {
  time: '시간청산(15:15)',
  settle: '만기결제',
  x2: '2배 익절',
  x3: '3배 익절',
  x4: '4배 익절',
  x5: '5배 익절',
  x6: '6배 익절',
  x7: '7배 익절',
  x8: '8배 익절',
  x9: '9배 익절',
  x10: '10배 익절',
}

const STATUS_LABEL: Record<string, string> = {
  matched_buy_call: 'P0 짝 신호 → 콜 매수',
  matched_buy_put: 'P0 짝 신호 → 풋 매수',
  matched_buy_both: '종목별 P0 짝 신호 → 콜·풋 매수',
  no_pair_signal: 'P0 짝 신호 없음',
  pair_signal_unfilled: 'P0 짝 신호·미체결',
  call_halved_buy_put: '콜 붕괴 → 풋 매수',
  put_halved_buy_call: '풋 붕괴 → 콜 매수',
  both_halved_call_first_buy_put: '양쪽붕괴·콜먼저 → 풋',
  both_halved_put_first_buy_call: '양쪽붕괴·풋먼저 → 콜',
  both_halved_no_opp: '양쪽붕괴·반대편없음',
  both_active: '양쪽 진입',
  one_side_only: '한쪽만 후보',
  no_candidate: '후보 없음',
}

function won(value: number): string {
  const sign = value < 0 ? '-' : ''
  const abs = Math.abs(value)
  if (abs >= 100_000_000) return `${sign}${(abs / 100_000_000).toFixed(2)}억`
  if (abs >= 10_000) return `${sign}${Math.round(abs / 10_000).toLocaleString()}만`
  return `${sign}${abs.toLocaleString()}`
}

function pnlClass(value: number): string {
  if (value > 0) return 'pair-pos'
  if (value < 0) return 'pair-neg'
  return ''
}

export function PairStrategyPage() {
  const [data, setData] = useState<PairStrategyResponse | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [variant, setVariant] = useState('settle')
  const [onlyTraded, setOnlyTraded] = useState(true)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    fetchPairStrategy(controller.signal)
      .then((response) => {
        setData(response)
        setError('')
      })
      .catch((err: unknown) => {
        if ((err as { name?: string }).name === 'AbortError') return
        setError(err instanceof Error ? err.message : '불러오기 실패')
      })
      .finally(() => setLoading(false))
    return () => controller.abort()
  }, [])

  const years = useMemo(
    () => (data ? Object.keys(data.by_year).sort() : []),
    [data],
  )

  const dailyRows = useMemo(() => {
    if (!data) return []
    const rows = onlyTraded
      ? data.daily.filter((d) => d.positions.length > 0)
      : data.daily
    return rows
  }, [data, onlyTraded])

  if (loading) {
    return (
      <section className="pair-page">
        <p className="pair-muted">백테스트 결과를 불러오는 중…</p>
      </section>
    )
  }
  if (error || !data) {
    return (
      <section className="pair-page">
        <p className="pair-error">결과를 불러오지 못했습니다: {error}</p>
        <p className="pair-muted">
          백엔드가 켜져 있고 <code>strategy6_v01_pair.json</code>이 생성되어
          있어야 합니다.
        </p>
      </section>
    )
  }

  const seedM = data.initial_cash / 10_000
  const compareYear = years.includes('2026')
    ? '2026'
    : years[years.length - 1]

  return (
    <section className="pair-page">
      <header className="pair-head">
        <h2>하프컷리버스</h2>
        <p className="pair-muted">
          같은 만기·주차에서 P0가 같은 반대 옵션을 짝으로 고르고, 없으면 가장 가까운 P0를 사용합니다.
          그 짝이 먼저 반토막 나면 다음 분봉부터 매수를 시도합니다.
          P0 0.40~1.20 밴드 전량 대상, 물량 제한 시 분봉 10%씩 분할매수, 0.5×P0 손절, 0.5×P0 이하는 매수 제외, 11시 이후 신규진입 금지. 시드{' '}
          {seedM.toLocaleString()}만원 기준.
        </p>
        <div className="pair-badges">
          <span>만기일 {data.expiry_days}일</span>
          <span>포지션 {data.total_positions}건</span>
          <span>
            즉시매수 {data.branch_count.below_p0 ?? 0} / 가격→갭보정 MA120 돌파{' '}
            {data.branch_count.ma120_cross ?? 0}
          </span>
        </div>
      </header>

      <div className="pair-grid">
        <article className="pair-card">
          <h3>청산 변형별 성과 (전체 기간)</h3>
          <table className="pair-table">
            <thead>
              <tr>
                <th>변형</th>
                <th className="pair-r">수익률%</th>
                <th className="pair-r">승률%</th>
                <th className="pair-r">승/패</th>
                <th className="pair-r">총손익</th>
              </tr>
            </thead>
            <tbody>
              {VARIANT_ORDER.map((key) => {
                const s = data.summary[key] as PairVariantSummary | undefined
                if (!s) return null
                return (
                  <tr
                    key={key}
                    className={variant === key ? 'pair-selected' : ''}
                    onClick={() => setVariant(key)}
                  >
                    <td>{VARIANT_LABEL[key] ?? key}</td>
                    <td className="pair-r">{s.return_pct.toFixed(1)}</td>
                    <td className="pair-r">{s.win_rate_pct.toFixed(1)}</td>
                    <td className="pair-r">
                      {s.win_days}/{s.loss_days}
                    </td>
                    <td className={`pair-r ${pnlClass(s.pnl)}`}>
                      {won(s.pnl)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          <p className="pair-muted pair-small">
            행을 클릭하면 아래 연도별·일별 표가 해당 변형 기준으로 바뀝니다.
          </p>
        </article>

        {compareYear && data.by_year[compareYear] ? (
          <article className="pair-card">
            <h3>청산 변형별 성과 ({compareYear}년만)</h3>
            <table className="pair-table">
              <thead>
                <tr>
                  <th>변형</th>
                  <th className="pair-r">수익률%</th>
                  <th className="pair-r">승률%</th>
                  <th className="pair-r">승/패</th>
                  <th className="pair-r">총손익</th>
                </tr>
              </thead>
              <tbody>
                {VARIANT_ORDER.map((key) => {
                  const s = data.by_year[compareYear][key] as
                    | PairVariantSummary
                    | undefined
                  if (!s) return null
                  return (
                    <tr
                      key={key}
                      className={variant === key ? 'pair-selected' : ''}
                      onClick={() => setVariant(key)}
                    >
                      <td>{VARIANT_LABEL[key] ?? key}</td>
                      <td className="pair-r">{s.return_pct.toFixed(1)}</td>
                      <td className="pair-r">{s.win_rate_pct.toFixed(1)}</td>
                      <td className="pair-r">
                        {s.win_days}/{s.loss_days}
                      </td>
                      <td className={`pair-r ${pnlClass(s.pnl)}`}>
                        {won(s.pnl)}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            <p className="pair-muted pair-small">
              전체 기간 표와 비교용. 만기결제·시간청산은 2026년에도 특정 급락일
              한 날(예: 20260713 +2.17억)이 수익률을 크게 끌어올립니다. 익절형
              (2~4배)은 그 꼬리를 먹지 않아 훨씬 안정적입니다.
            </p>
          </article>
        ) : null}

        <article className="pair-card">
          <h3>
            연도별 성과 — <strong>{VARIANT_LABEL[variant] ?? variant}</strong>{' '}
            기준
          </h3>
          <table className="pair-table">
            <thead>
              <tr>
                <th>연도</th>
                <th className="pair-r">수익률%</th>
                <th className="pair-r">승률%</th>
                <th className="pair-r">승/매매일</th>
                <th className="pair-r">총손익</th>
              </tr>
            </thead>
            <tbody>
              {years.map((year) => {
                const s = data.by_year[year][variant]
                return (
                  <tr key={year}>
                    <td>{year}</td>
                    <td className="pair-r">{s.return_pct.toFixed(1)}</td>
                    <td className="pair-r">{s.win_rate_pct.toFixed(1)}</td>
                    <td className="pair-r">
                      {s.win_days}/{s.trade_days}
                    </td>
                    <td className={`pair-r ${pnlClass(s.pnl)}`}>
                      {won(s.pnl)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          <p className="pair-muted pair-small">
            ⚠ 로직이 해마다 강건하지 않습니다(2025 손실). 2026 전용·국면별 로직
            전제.
          </p>
        </article>
      </div>

      <article className="pair-card">
        <div className="pair-daily-head">
          <h3>일별 매매 — {VARIANT_LABEL[variant] ?? variant} 기준</h3>
          <label className="pair-toggle">
            <input
              type="checkbox"
              checked={onlyTraded}
              onChange={(event) => setOnlyTraded(event.target.checked)}
            />
            매매한 날만
          </label>
        </div>
        <div className="pair-daily-scroll">
          <table className="pair-table pair-daily">
            <thead>
              <tr>
                <th>만기일</th>
                <th>구분</th>
                <th>상태</th>
                <th className="pair-r">포지션</th>
                <th className="pair-r">투입</th>
                <th className="pair-r">손익</th>
              </tr>
            </thead>
            <tbody>
              {dailyRows.map((d) => {
                const pnl = d.pnl[variant] ?? 0
                return (
                  <tr key={`${d.date}-${d.product_kind}`}>
                    <td>{d.date}</td>
                    <td>{d.product_kind === 'MONDAY' ? '월' : '목'}</td>
                    <td className="pair-status">
                      {STATUS_LABEL[d.status] ?? d.status}
                    </td>
                    <td className="pair-r">{d.positions.length}</td>
                    <td className="pair-r">{won(d.invested)}</td>
                    <td className={`pair-r ${pnlClass(pnl)}`}>{won(pnl)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </article>
    </section>
  )
}
