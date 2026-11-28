import { useEffect, useMemo, useState } from 'react'
import { fetchBacktestOptions, fetchBacktestResult } from '../api'
import type {
  BacktestExitMode,
  BacktestLiquidityMode,
  BacktestOptionsResponse,
  BacktestResultResponse,
} from '../types'
import { BacktestEquityChart } from './BacktestEquityChart'

const EXIT_LABELS: Record<BacktestExitMode, string> = {
  time_only: '15:15 시간청산',
  two_x_all: '2배 전량청산',
  runner: '2배·5배 분할추적',
}

const LIQUIDITY_LABELS: Record<BacktestLiquidityMode, string> = {
  next_bar: '다음 실제 봉 전량',
  volume_10pct: '청산 거래량 10%',
}

function money(value: number, withSign = false) {
  const sign = withSign && value > 0 ? '+' : ''
  return `${sign}${value.toLocaleString('ko-KR')}원`
}

function dateLabel(value: string) {
  return `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6, 8)}`
}

function inputDate(value: string | null) {
  return value ? dateLabel(value) : ''
}

function apiDate(value: string) {
  return value.replaceAll('-', '')
}

function minuteLabel(value: number | null) {
  if (value === null) return '—'
  return `${String(Math.floor(value / 100)).padStart(2, '0')}:${String(value % 100).padStart(2, '0')}`
}

function isAbortError(error: unknown) {
  return error instanceof DOMException && error.name === 'AbortError'
}

export function BacktestPanel() {
  const [options, setOptions] = useState<BacktestOptionsResponse | null>(null)
  const [premiumRange, setPremiumRange] = useState('2.50-5.00')
  const [exitMode, setExitMode] =
    useState<BacktestExitMode>('two_x_all')
  const [liquidityMode, setLiquidityMode] =
    useState<BacktestLiquidityMode>('next_bar')
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [result, setResult] = useState<BacktestResultResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    fetchBacktestOptions(controller.signal)
      .then(async (response) => {
        const defaults = response.default
        const availableStart = response.availablePeriod.start ?? ''
        const availableEnd = response.availablePeriod.end ?? ''
        const initialResult = await fetchBacktestResult(
          defaults.premiumRange,
          defaults.exitMode,
          defaults.liquidityMode,
          availableStart,
          availableEnd,
          controller.signal,
        )
        setOptions(response)
        setPremiumRange(defaults.premiumRange)
        setExitMode(defaults.exitMode)
        setLiquidityMode(defaults.liquidityMode)
        setStartDate(inputDate(availableStart))
        setEndDate(inputDate(availableEnd))
        setResult(initialResult)
      })
      .catch((reason: unknown) => {
        if (!isAbortError(reason)) {
          setError(
            reason instanceof Error
              ? reason.message
              : '백테스트 결과 조회 실패',
          )
        }
      })
      .finally(() => setLoading(false))
    return () => controller.abort()
  }, [])

  const recentDays = useMemo(
    () => [...(result?.daily ?? [])].reverse().slice(0, 12),
    [result],
  )
  const recentPrincipal = useMemo(
    () => recentDays.reduce((total, day) => total + day.buyPrincipal, 0),
    [recentDays],
  )

  async function runBacktest() {
    if (!startDate || !endDate || startDate > endDate) {
      setError('시작일은 종료일보다 늦을 수 없습니다.')
      return
    }
    setLoading(true)
    setError('')
    try {
      setResult(
        await fetchBacktestResult(
          premiumRange,
          exitMode,
          liquidityMode,
          apiDate(startDate),
          apiDate(endDate),
        ),
      )
    } catch (reason) {
      setError(
        reason instanceof Error ? reason.message : '백테스트 결과 조회 실패',
      )
    } finally {
      setLoading(false)
    }
  }

  const summary = result?.summary
  const availableStart = inputDate(options?.availablePeriod.start ?? null)
  const availableEnd = inputDate(options?.availablePeriod.end ?? null)

  return (
    <section className="backtest-card">
      <div className="backtest-header">
        <div>
          <span className="card-kicker">AUDITED LONG-ONLY BACKTEST</span>
          <h2>고정 500만원 전략 백테스트</h2>
          <p>
            8,000만원 연속 계좌 · 동일 봉 AND 신호 · 하루 최초 1회 진입
          </p>
        </div>
        <div className="backtest-header-meta">
          <div className="backtest-capital">
            <small>백테스트 시작금</small>
            <strong>{money(options?.initialCash ?? 80_000_000)}</strong>
            <span>선택 기간마다 동일하게 시작</span>
          </div>
          <div className="backtest-status">
            <span className={options?.audit.passed ? 'passed' : ''} />
            <div>
              <strong>
                {options?.audit.passed
                  ? '현금·수량 감사 통과'
                  : '결과 확인 중'}
              </strong>
              <small>미사용 홀드아웃 전 탐색 결과</small>
            </div>
          </div>
        </div>
      </div>

      <div className="backtest-controls">
        <label>
          <span>진입 프리미엄</span>
          <select
            value={premiumRange}
            onChange={(event) => setPremiumRange(event.target.value)}
          >
            {(options?.premiumRanges ?? []).map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>청산 규칙</span>
          <select
            value={exitMode}
            onChange={(event) =>
              setExitMode(event.target.value as BacktestExitMode)
            }
          >
            {(options?.exitModes ?? []).map((value) => (
              <option key={value} value={value}>
                {EXIT_LABELS[value]}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>청산 체결</span>
          <select
            value={liquidityMode}
            onChange={(event) =>
              setLiquidityMode(
                event.target.value as BacktestLiquidityMode,
              )
            }
          >
            {(options?.liquidityModes ?? []).map((value) => (
              <option key={value} value={value}>
                {LIQUIDITY_LABELS[value]}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>백테스트 시작일</span>
          <input
            max={endDate || availableEnd}
            min={availableStart}
            onChange={(event) => setStartDate(event.target.value)}
            type="date"
            value={startDate}
          />
        </label>
        <label>
          <span>백테스트 종료일</span>
          <input
            max={availableEnd}
            min={startDate || availableStart}
            onChange={(event) => setEndDate(event.target.value)}
            type="date"
            value={endDate}
          />
        </label>
        <button
          className="period-reset"
          disabled={!options}
          onClick={() => {
            setStartDate(availableStart)
            setEndDate(availableEnd)
          }}
          type="button"
        >
          전체 기간
        </button>
        <button
          className="run-backtest"
          disabled={loading || !options}
          onClick={runBacktest}
          type="button"
        >
          {loading ? '계산 중…' : '백테스트 실행'}
        </button>
      </div>

      {error && <div className="backtest-error">{error}</div>}

      {summary && result && (
        <>
          <div
            className={`backtest-verdict ${
              summary.totalPnl >= 0 ? 'positive' : 'negative'
            }`}
          >
            <div>
              <small>선택한 조합의 백테스트 판정</small>
              <strong>
                {summary.totalPnl >= 0
                  ? `백테스트상 수익 ${money(summary.totalPnl, true)}`
                  : `백테스트상 손실 ${money(summary.totalPnl)}`}
              </strong>
            </div>
            <p>
              과거 전체 자료에서 고른 표본 내 결과입니다. 실제 미래 수익
              보장이나 미사용 홀드아웃 통과를 뜻하지 않습니다.
            </p>
          </div>

          <div className="backtest-metrics">
            <div>
              <small>종료 자금</small>
              <strong>{money(summary.endingCash)}</strong>
              <span>시작 {money(summary.initialCash)}</span>
            </div>
            <div className={summary.totalPnl >= 0 ? 'positive' : 'negative'}>
              <small>누적 순손익</small>
              <strong>{money(summary.totalPnl, true)}</strong>
              <span>
                수익 {summary.profitableDays}일 · 손실 {summary.losingDays}일
              </span>
            </div>
            <div>
              <small>최대 낙폭</small>
              <strong>{money(summary.maxDrawdown)}</strong>
              <span>최대 일손실 {money(summary.minimumDayPnl)}</span>
            </div>
            <div
              className={
                summary.pnlExcludingBest5Days >= 0 ? 'positive' : 'negative'
              }
            >
              <small>최고 5일 제외</small>
              <strong>{money(summary.pnlExcludingBest5Days, true)}</strong>
              <span>대형 수익일 의존도</span>
            </div>
            <div
              className={summary.latePeriodPnl >= 0 ? 'positive' : 'negative'}
            >
              <small>2026-05~08</small>
              <strong>{money(summary.latePeriodPnl, true)}</strong>
              <span>후반 기간 참고값</span>
            </div>
            <div>
              <small>체결 현황</small>
              <strong>
                {summary.tradeDays}/{summary.expiryDays}일
              </strong>
              <span>미청산 잔량 {summary.expiryResidualDays}일</span>
            </div>
          </div>

          <div className="backtest-yearly">
            <div className="backtest-subheader">
              <div>
                <h3>선택 기간 연도별 성과</h3>
                <p>
                  최초 보유일이 2023-08-01이므로 2023년은 부분 연도입니다.
                </p>
              </div>
            </div>
            <div className="backtest-yearly-grid">
              {result.yearly.map((year) => (
                <div key={year.year}>
                  <div>
                    <strong>{year.year}</strong>
                    <span>
                      거래 {year.tradeDays}/{year.expiryDays}일
                    </span>
                  </div>
                  <b className={year.totalPnl >= 0 ? 'gain' : 'loss'}>
                    {money(year.totalPnl, true)}
                  </b>
                  <small>
                    수익 {year.profitableDays}일 · 손실 {year.losingDays}일 ·
                    투입 {money(year.totalBuyPrincipal)}
                  </small>
                </div>
              ))}
            </div>
          </div>

          <div className="backtest-body">
            <div className="backtest-chart-wrap">
              <div className="backtest-subheader">
                <div>
                  <h3>계좌곡선과 만기일 손익</h3>
                  <p>
                    {dateLabel(result.source.period.start ?? '')} ~{' '}
                    {dateLabel(result.source.period.end ?? '')}
                  </p>
                </div>
                <div className="strategy-pills">
                  <span>{result.strategy.premiumRange}</span>
                  <span>{EXIT_LABELS[result.strategy.exitMode]}</span>
                  <span>
                    {LIQUIDITY_LABELS[result.strategy.liquidityMode]}
                  </span>
                </div>
              </div>
              <BacktestEquityChart daily={result.daily} />
            </div>

            <aside className="backtest-rules">
              <h3>고정 진입 규칙</h3>
              <ol>
                <li>MA5 상향 회복과 MA5 &gt; MA20</li>
                <li>직전 5분 고점 돌파</li>
                <li>거래량이 직전 20분 평균 초과</li>
                <li>다음 실제 봉에서 최대 500만원 매수</li>
              </ol>
              <div>
                <span>총 수수료</span>
                <strong>{money(summary.totalFees)}</strong>
              </div>
              <div>
                <span>전체 실제 투입원금</span>
                <strong>{money(summary.totalBuyPrincipal)}</strong>
              </div>
              <div>
                <span>일일 최대 매수원금</span>
                <strong>{money(summary.maximumDailyPrincipal)}</strong>
              </div>
              <p>{result.source.limitations.join(' ')}</p>
            </aside>
          </div>

          <div className="backtest-table-wrap">
            <div className="backtest-subheader">
              <div>
                <h3>최근 만기일 결과</h3>
                <p>최신 12개 만기일 · 무거래일 포함</p>
              </div>
              <div className="recent-principal">
                <small>최근 12개 만기일 실제 투입액</small>
                <strong>{money(recentPrincipal)}</strong>
              </div>
            </div>
            <div className="table-scroll">
              <table className="backtest-table">
                <thead>
                  <tr>
                    <th>만기일</th>
                    <th>종목코드</th>
                    <th>신호/진입</th>
                    <th>수량</th>
                    <th>실제 투입액</th>
                    <th>순손익</th>
                    <th>종료자금</th>
                    <th>미청산</th>
                  </tr>
                </thead>
                <tbody>
                  {recentDays.map((day) => (
                    <tr key={day.date}>
                      <td>{dateLabel(day.date)}</td>
                      <td>{day.code || '—'}</td>
                      <td>
                        {minuteLabel(day.signalMinute)} /{' '}
                        {minuteLabel(day.entryMinute)}
                      </td>
                      <td>{day.entryQuantity.toLocaleString('ko-KR')}</td>
                      <td>{money(day.buyPrincipal)}</td>
                      <td className={day.pnl >= 0 ? 'gain' : 'loss'}>
                        {money(day.pnl, true)}
                      </td>
                      <td>{money(day.endCash)}</td>
                      <td>{day.expiredQuantity || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </section>
  )
}
