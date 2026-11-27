import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  fetchStrategyFiveAnalysis,
  fetchStrategyFiveV03Analysis,
  fetchStrategyFiveV04Analysis,
  fetchStrategyFiveV05Analysis,
  fetchStrategyFiveV06Analysis,
  fetchStrategyFourAnalysis,
  fetchStrategyOneAnalysis,
  fetchStrategyPerformanceMetrics,
  fetchStrategyThreeAnalysis,
  fetchStrategyThreeV02Analysis,
  fetchStrategyThreeV03Analysis,
  fetchStrategyThreeV04Analysis,
  fetchStrategyTwoAnalysis,
  fetchStrategyTwoV02Analysis,
  fetchStrategyTwoV03Analysis,
} from '../api'
import type {
  StrategyAnalysisResponse,
  StrategyFiveAnalysisResponse,
  StrategyFiveV03AnalysisResponse,
  StrategyFiveV04AnalysisResponse,
  StrategyFiveV05AnalysisResponse,
  StrategyFiveV06AnalysisResponse,
  StrategyFourAnalysisResponse,
  StrategyLossGroup,
  StrategyPerformanceMetricsResponse,
  StrategyThreeAnalysisResponse,
  StrategyThreeV02AnalysisResponse,
  StrategyThreeV03AnalysisResponse,
  StrategyThreeV04AnalysisResponse,
  StrategyTwoAnalysisResponse,
} from '../types'
import { BacktestEquityChart } from './BacktestEquityChart'
import {
  StrategyTradeInspector,
  type StrategyTradeSelection,
} from './StrategyTradeInspector'

const EXIT_LABELS: Record<string, string> = {
  STOP_30_PERCENT: '-30% 손절',
  STOP_MA_REVERSAL: 'MA 역전',
  STOP_SETUP_LOW: '기준 저점 이탈',
  TARGET_2X_RECOVER: '2배 원금회수',
  TRAIL_OR_MA20: '추적·MA20',
  TARGET_2X_INITIAL: '최초가 2배',
  LATE_1_5_ALL: '미확인 1.5배 전량',
  TARGET_2X_ALL: '2배 전량',
  TARGET_5X_REMAINDER: '5배 잔량',
  DYNAMIC_TRAIL: '원금회수 후 추적',
  DYNAMIC_TRAIL_ALL: '2배 이후 전량 추적',
  NO_1_5X_30M: '30분 1.5배 미확인',
  TARGET_2X_HALF: '2배 절반',
  TARGET_5X_HALF_REMAINDER: '5배 잔량 절반',
  TARGET_10X_ALL: '10배 전량',
  DAILY_LOSS_STOP: '평가손실 200만원 손절',
  P0_FAILURE_STOP: '최초 기준가 이탈',
  P0_TARGET_2X: '최초 기준가 2배',
  EXPECTED_PEAK_3_9076X_ALL: '기대 최고배수 3.9076배',
  TARGET_1_5X_10PCT: '1.5배 누적 10%',
  TARGET_2X_CUMULATIVE_30PCT: '2배 누적 30%',
  TARGET_5X_CUMULATIVE_60PCT: '5배 누적 60%',
  DECAY_HALF_STOP: '하락 중간선 절반',
  DECAY_FINAL_STOP: '0.03·0.04 잔량',
  NO_1_5X_09_30_EXIT: '09:30 1.5배 미확인',
  UNFILLED_ZERO_VALUE: '미체결 잔량 0원',
  TIME: '시간청산',
}

const S3_EXIT_LABELS: Record<string, string> = {
  time_only: '시간청산만',
  two_x_all: '2배 전량',
  two_x_half_five_all: '2배 절반·5배 잔량',
  two_x_recover_five_all: '2배 원금회수·5배 잔량',
  ladder_2_5_10: '2·5·10배 분할',
  recover_trail: '원금회수·넓은 추적',
  recover_trail_balanced: '원금회수·중간 추적',
  recover_trail_tight: '원금회수·촘촘한 추적',
  trailing_only: '2배 이후 전량 추적',
}

const S4_DIRECTION_LABELS: Record<string, string> = {
  baseline: '선물 필터 없음',
  toward_gate: '논문 방향·기존 신호 게이트',
  toward_filter: '논문 방향·후보 선필터',
  away_filter: 'LSMA 추세 방향',
  slope_filter: 'LSMA 기울기 방향',
  consensus_filter: '평균회귀·기울기 합의',
}

type StrategyGuideKey =
  | 'strategy-1'
  | 'strategy-2'
  | 'strategy-3'
  | 'strategy-4'
  | 'strategy-5'

interface StrategyGuide {
  label: string
  version: string
  performanceVersion: string
  title: string
  summary: string
  status: string
  anchorId: string
  entry: string[]
  exit: string[]
  risk: string[]
}

const STRATEGY_GUIDES: Record<StrategyGuideKey, StrategyGuide> = {
  'strategy-1': {
    label: '전략 1',
    version: 'S1-v0.1',
    performanceVersion: 'S1-v0.1',
    title: '고변동성 회복·추세확인 분할매수',
    summary:
      '변동성이 높은 만기일에 급락한 옵션이 회복하고 단기 추세까지 확인될 때 세 단계로 매수하는 기준 전략입니다.',
    status: '기준 전략',
    anchorId: 'strategy-1-section',
    entry: [
      '직전 변동성지수 종가 30 이상',
      '프리미엄 1.00~1.49 후보',
      '회복·거래량·이동평균 확인 후 최대 3회 분할매수',
    ],
    exit: [
      '기준 저점 이탈·-30%·MA 역전 시 실패청산',
      '2배에서 원금회수 후 5배·추적청산',
    ],
    risk: [
      '하루 신규매수 원금 최대 500만원',
      '수수료·슬리피지·거래량 한도와 미체결 0원 평가 반영',
    ],
  },
  'strategy-2': {
    label: '전략 2',
    version: 'S2-v0.2',
    performanceVersion: 'S2-v0.2',
    title: 'MA20 상승 확인·탐색 후 증액',
    summary:
      '처음부터 전액을 매수하지 않고 탐색 포지션으로 시작한 뒤, 20분 안에 1.5배와 MA20 상승을 확인한 날만 증액합니다.',
    status: '개선 후보',
    anchorId: 'strategy-2-section',
    entry: [
      '프리미엄 2.50~5.00과 엄격한 AND 신호',
      '250만원 탐색 진입',
      '20분 내 1.5배·MA20 상승 확인 시 총 500만원까지 증액',
    ],
    exit: [
      '확인 거래는 최초 체결가 2배에서 전량청산',
      '15:15 시간청산과 만기 미체결 잔량 0원 평가',
    ],
    risk: [
      '확인 전 과도한 원금 투입 방지',
      '고정 가격 손절과 재진입은 사용하지 않음',
    ],
  },
  'strategy-3': {
    label: '전략 3',
    version: 'S3-v0.1~v0.4',
    performanceVersion: 'S3-v0.1',
    title: '저점 회복·돌파와 분할매수 비교',
    summary:
      '큰 상승이 나온 옵션의 공통 저점 패턴을 실제 매매 가능한 회복·돌파 신호로 바꾸고, 단일진입과 쌍바닥·저점갱신 분할매수를 비교합니다.',
    status: '고정 비교 전략',
    anchorId: 'strategy-3-section',
    entry: [
      '직전 60분 저점에서 1.2배 회복',
      '최근 5분 고점 돌파와 MA20 상승 확인',
      '버전별 단일진입·확인증액·최대 4회 분할매수 비교',
    ],
    exit: [
      '고정 기준은 최초가격 2배 전량청산',
      '개선안은 원금회수·추적청산 또는 평가손실 제한 사용',
    ],
    risk: [
      '하루 계획원금 최대 500만원',
      '개선 버전은 S3-v0.1을 대체하지 않고 별도 비교',
    ],
  },
  'strategy-4': {
    label: '전략 4',
    version: 'S4-v0.2',
    performanceVersion: 'S4-v0.2',
    title: '코스피200 선물 LSMA 방향 결합',
    summary:
      '옵션 신호에 누출 보정 LSMA를 결합해 선물 시가가 LSMA 위면 CALL, 아래면 PUT 후보만 남기는 방향 필터입니다.',
    status: '전진검증 후보',
    anchorId: 'strategy-4-section',
    entry: [
      '옵션 진입 후보는 S3 계열 신호 사용',
      '거래일 이전 주봉 LSMA와 당일 선물 시가만 사용',
      '선물 시가가 LSMA 위면 CALL, 아래면 PUT',
    ],
    exit: [
      '선택된 S3 청산 규칙을 그대로 적용',
      'LSMA는 종목 방향만 제한하고 청산가격을 바꾸지 않음',
    ],
    risk: [
      '미래 주봉과 당일 종가 사용 금지',
      '신규 만기일 검증 전 S3 고정 전략을 대체하지 않음',
    ],
  },
  'strategy-5': {
    label: '전략 5',
    version: 'S5-v0.2~v0.6',
    performanceVersion: 'S5-v0.6-10X',
    title: 'PPT 오전 1.5배 모멘텀·바스켓',
    summary:
      '09:00~09:10의 저가 옵션을 관찰하거나 먼저 매수한 뒤, 09:30 전 1.5배 확인 여부에 따라 청산·보유를 분리한 연구 전략입니다.',
    status: '연구 버전',
    anchorId: 'strategy-5-section',
    entry: [
      '최초 프리미엄 0.40~1.20의 P0 관찰',
      '버전별 1.5배 확인 후 매수 또는 09:10 이후 바스켓 선매수',
      '0.1 프리미엄 구간과 하루 최대 500만원 사용',
    ],
    exit: [
      '미확인 포지션은 09:30 시가 청산',
      '확인 포지션은 3.907583배 또는 10배 목표를 비교',
    ],
    risk: [
      '재진입 없는 버전을 별도 보존',
      'PPT 집계 미재현과 극단 수익일 의존을 화면에 함께 표시',
    ],
  },
}

function money(value: number, withSign = false) {
  const sign = withSign && value > 0 ? '+' : ''
  return `${sign}${value.toLocaleString('ko-KR')}원`
}

function percent(value: number) {
  return `${value.toFixed(2)}%`
}

function metricValue(
  value: number | null,
  digits = 3,
  suffix = '',
) {
  return value === null
    ? '계산 불가'
    : `${value.toLocaleString('ko-KR', {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      })}${suffix}`
}

function winRate(profitableDays: number, tradeDays: number) {
  return percent(tradeDays > 0 ? (profitableDays / tradeDays) * 100 : 0)
}

function dateLabel(value: string) {
  return `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6, 8)}`
}

function minuteLabel(value: number) {
  return `${String(Math.floor(value / 100)).padStart(2, '0')}:${String(value % 100).padStart(2, '0')}`
}

function labelForGroup(value: string) {
  return EXIT_LABELS[value] ?? value
}

function isAbortError(error: unknown) {
  return error instanceof DOMException && error.name === 'AbortError'
}

interface LossBreakdownProps {
  title: string
  subtitle: string
  rows: StrategyLossGroup[]
}

function LossBreakdown({ title, subtitle, rows }: LossBreakdownProps) {
  const maximum = Math.max(...rows.map((row) => Math.abs(row.totalLoss)), 1)
  return (
    <article className="loss-breakdown">
      <div>
        <h3>{title}</h3>
        <p>{subtitle}</p>
      </div>
      <div className="loss-bars">
        {rows.map((row) => (
          <div className="loss-bar-row" key={row.group}>
            <div className="loss-bar-label">
              <span>{labelForGroup(row.group)}</span>
              <small>{row.lossCount}건</small>
            </div>
            <div className="loss-bar-track">
              <span
                style={{
                  width: `${Math.max(4, (Math.abs(row.totalLoss) / maximum) * 100)}%`,
                }}
              />
            </div>
            <strong>{money(row.totalLoss)}</strong>
          </div>
        ))}
      </div>
    </article>
  )
}

export function StrategyAnalysisPage() {
  const [data, setData] = useState<StrategyAnalysisResponse | null>(null)
  const [strategyTwo, setStrategyTwo] =
    useState<StrategyTwoAnalysisResponse | null>(null)
  const [strategyTwoImproved, setStrategyTwoImproved] =
    useState<StrategyTwoAnalysisResponse | null>(null)
  const [strategyTwoAdaptive, setStrategyTwoAdaptive] =
    useState<StrategyTwoAnalysisResponse | null>(null)
  const [strategyThree, setStrategyThree] =
    useState<StrategyThreeAnalysisResponse | null>(null)
  const [strategyThreeDouble, setStrategyThreeDouble] =
    useState<StrategyThreeV02AnalysisResponse | null>(null)
  const [strategyThreeImproved, setStrategyThreeImproved] =
    useState<StrategyThreeV03AnalysisResponse | null>(null)
  const [strategyThreeAveraging, setStrategyThreeAveraging] =
    useState<StrategyThreeV04AnalysisResponse | null>(null)
  const [strategyFour, setStrategyFour] =
    useState<StrategyFourAnalysisResponse | null>(null)
  const [strategyFive, setStrategyFive] =
    useState<StrategyFiveAnalysisResponse | null>(null)
  const [strategyFiveV03, setStrategyFiveV03] =
    useState<StrategyFiveV03AnalysisResponse | null>(null)
  const [strategyFiveV04, setStrategyFiveV04] =
    useState<StrategyFiveV04AnalysisResponse | null>(null)
  const [strategyFiveV05, setStrategyFiveV05] =
    useState<StrategyFiveV05AnalysisResponse | null>(null)
  const [strategyFiveV06, setStrategyFiveV06] =
    useState<StrategyFiveV06AnalysisResponse | null>(null)
  const [selectedGuideKey, setSelectedGuideKey] =
    useState<StrategyGuideKey>('strategy-1')
  const [performanceMetrics, setPerformanceMetrics] =
    useState<StrategyPerformanceMetricsResponse | null>(null)
  const [performanceMetricsLoading, setPerformanceMetricsLoading] =
    useState(true)
  const [performanceMetricsError, setPerformanceMetricsError] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [tradeSelection, setTradeSelection] =
    useState<StrategyTradeSelection | null>(null)

  const inspectLossDate = useCallback(
    (
      strategy: string,
      date: string,
      code?: string,
      campaign?: number,
    ) => {
      setTradeSelection({
        requestId: Date.now(),
        strategy,
        date,
        code,
        campaign,
      })
    },
    [],
  )
  const lossDayHandlers = useMemo(
    () => ({
      strategyOne: (date: string) => inspectLossDate('S1-v0.1', date),
      strategyTwo: (date: string) => inspectLossDate('S2-v0.2', date),
      strategyThree: (date: string) => inspectLossDate('S3-v0.1', date),
      strategyThreeDouble: (date: string) =>
        inspectLossDate('S3-v0.2', date),
      strategyThreeImproved: (date: string) =>
        inspectLossDate('S3-v0.3', date),
      strategyThreeAveraging: (date: string) =>
        inspectLossDate('S3-v0.4', date),
      strategyFour: (date: string) => inspectLossDate('S4-v0.2', date),
      strategyFive: (date: string) => inspectLossDate('S5-v0.2', date),
      strategyFiveV03Early: (date: string) =>
        inspectLossDate('S5-v0.3-EARLY', date),
      strategyFiveV03Late: (date: string) =>
        inspectLossDate('S5-v0.3-LATE', date),
      strategyFiveV04Ev: (date: string) =>
        inspectLossDate('S5-v0.4-EV', date),
      strategyFiveV04Staged: (date: string) =>
        inspectLossDate('S5-v0.4-STAGED', date),
      strategyFiveV05: (date: string) =>
        inspectLossDate('S5-v0.5', date),
      strategyFiveV06: (date: string) =>
        inspectLossDate('S5-v0.6-10X', date),
    }),
    [inspectLossDate],
  )

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    Promise.all([
      fetchStrategyOneAnalysis(controller.signal),
      fetchStrategyTwoAnalysis(controller.signal),
      fetchStrategyTwoV02Analysis(controller.signal),
      fetchStrategyTwoV03Analysis(controller.signal),
      fetchStrategyThreeAnalysis(controller.signal),
      fetchStrategyThreeV02Analysis(controller.signal),
      fetchStrategyThreeV03Analysis(controller.signal),
      fetchStrategyThreeV04Analysis(controller.signal),
      fetchStrategyFourAnalysis(controller.signal),
      fetchStrategyFiveAnalysis(controller.signal),
      fetchStrategyFiveV03Analysis(controller.signal),
      fetchStrategyFiveV04Analysis(controller.signal),
      fetchStrategyFiveV05Analysis(controller.signal),
      fetchStrategyFiveV06Analysis(controller.signal),
    ])
      .then(
        ([
          strategyOneResponse,
          strategyTwoResponse,
          strategyTwoImprovedResponse,
          strategyTwoAdaptiveResponse,
          strategyThreeResponse,
          strategyThreeDoubleResponse,
          strategyThreeImprovedResponse,
          strategyThreeAveragingResponse,
          strategyFourResponse,
          strategyFiveResponse,
          strategyFiveV03Response,
          strategyFiveV04Response,
          strategyFiveV05Response,
          strategyFiveV06Response,
        ]) => {
          if (active) {
            setData(strategyOneResponse)
            setStrategyTwo(strategyTwoResponse)
            setStrategyTwoImproved(strategyTwoImprovedResponse)
            setStrategyTwoAdaptive(strategyTwoAdaptiveResponse)
            setStrategyThree(strategyThreeResponse)
            setStrategyThreeDouble(strategyThreeDoubleResponse)
            setStrategyThreeImproved(strategyThreeImprovedResponse)
            setStrategyThreeAveraging(strategyThreeAveragingResponse)
            setStrategyFour(strategyFourResponse)
            setStrategyFive(strategyFiveResponse)
            setStrategyFiveV03(strategyFiveV03Response)
            setStrategyFiveV04(strategyFiveV04Response)
            setStrategyFiveV05(strategyFiveV05Response)
            setStrategyFiveV06(strategyFiveV06Response)
          }
        },
      )
      .catch((reason: unknown) => {
        if (active && !isAbortError(reason)) {
          setError(
            reason instanceof Error ? reason.message : '전략 분석 조회 실패',
          )
        }
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    const guide = STRATEGY_GUIDES[selectedGuideKey]
    fetchStrategyPerformanceMetrics(
      guide.performanceVersion,
      controller.signal,
    )
      .then((response) => {
        if (active) setPerformanceMetrics(response)
      })
      .catch((reason: unknown) => {
        if (active && !isAbortError(reason)) {
          setPerformanceMetricsError(
            reason instanceof Error
              ? reason.message
              : '논문 성과지표 조회 실패',
          )
        }
      })
      .finally(() => {
        if (active) setPerformanceMetricsLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [selectedGuideKey])

  const findings = useMemo(() => {
    if (!data) return []
    const exit = data.lossAnalysis.byExitReason[0]
    const staged = data.lossAnalysis.byTrancheCount.find(
      (row) => row.group === '3',
    )
    const opening = data.lossAnalysis.byEntryTime.find(
      (row) => row.group === '08:45-09:59',
    )
    return [
      exit && {
        title: `${labelForGroup(exit.group)} 손실 집중`,
        value: money(exit.totalLoss),
        detail: `${exit.lossCount}건 · 평균 ${money(exit.averageLoss)}`,
      },
      staged && {
        title: '3단계 전량 진입 손실',
        value: money(staged.totalLoss),
        detail: `${staged.lossCount}건 · 평균 ${money(staged.averageLoss)}`,
      },
      opening && {
        title: '오전 10시 이전 손실',
        value: money(opening.totalLoss),
        detail: `${opening.lossCount}건의 손실 캠페인`,
      },
    ].filter(Boolean) as {
      title: string
      value: string
      detail: string
    }[]
  }, [data])

  if (loading) {
    return <div className="analysis-loading">전략 손실을 집계하는 중입니다.</div>
  }
  if (
    error ||
    !data ||
    !strategyTwo ||
    !strategyTwoImproved ||
    !strategyTwoAdaptive ||
    !strategyThree ||
    !strategyThreeDouble ||
    !strategyThreeImproved ||
    !strategyThreeAveraging ||
    !strategyFour ||
    !strategyFive ||
    !strategyFiveV03 ||
    !strategyFiveV04 ||
    !strategyFiveV05 ||
    !strategyFiveV06
  ) {
    return (
      <div className="analysis-error">
        {error || '표시할 전략 분석 결과가 없습니다.'}
      </div>
    )
  }

  const { summary, lossAnalysis } = data
  const breakoutPattern = strategyThree.eventStudy.features.find(
    (row) => row.feature === 'r20_break5_ma20_up',
  )
  const volumeBreakoutPattern = strategyThree.eventStudy.features.find(
    (row) => row.feature === 'r20_break5_volume_ma20_up',
  )
  const selectedExit = strategyThree.exitCandidates.find(
    (row) => row.exitMode === strategyThree.rules.selected_exit,
  )
  const s3DoubleTwoStage = strategyThreeDouble.analysis.byEntryStages.find(
    (row) => row.group === '2',
  )
  const s3DoubleCrossExit = strategyThreeDouble.analysis.byExitReason.find(
    (row) => row.group === 'SECOND_DEATH_CROSS',
  )
  const s3ImprovedFailure =
    strategyThreeImproved.analysis.byExitReason.find(
      (row) => row.group === 'PATTERN_FAILURE_DEATH_CROSS',
    )
  const s3ImprovedTrail = strategyThreeImproved.analysis.byExitReason.find(
    (row) => row.group === 'RECOVER_THEN_TRAIL_25PCT',
  )
  const lsmaStudy = strategyFour.futuresStudy.indicators.find(
    (row) => row.name === 'LSMA',
  )
  const s5Confirmed = strategyFive.analysis.byConfirmation.find(
    (row) => row.group === 'True',
  )
  const s5Unconfirmed = strategyFive.analysis.byConfirmation.find(
    (row) => row.group === 'False',
  )
  const s5V03Early = strategyFiveV03.portfolios.early
  const s5V03Late = strategyFiveV03.portfolios.late
  const s5V04Ev = strategyFiveV04.portfolios.ev
  const s5V04Staged = strategyFiveV04.portfolios.staged
  const s5V04StagedConfirmed =
    s5V04Staged.positionExpectation.find(
      (row) => row.group === 'EARLY_CONFIRMED',
    )
  const s5V04StagedFailed = s5V04Staged.positionExpectation.find(
    (row) => row.group === 'EARLY_FAILED',
  )
  const s5V04StagedLate = s5V04Staged.positionExpectation.find(
    (row) => row.group === 'LATE_REENTRY',
  )
  const s5V05Confirmed = strategyFiveV05.positionExpectation.find(
    (row) => row.group === 'EARLY_CONFIRMED',
  )
  const s5V05Failed = strategyFiveV05.positionExpectation.find(
    (row) => row.group === 'EARLY_FAILED',
  )
  const s5V06Confirmed = strategyFiveV06.positionExpectation.find(
    (row) => row.group === 'EARLY_CONFIRMED',
  )
  const selectedStrategyGuide = STRATEGY_GUIDES[selectedGuideKey]
  const scrollToSelectedStrategy = () => {
    document
      .getElementById(selectedStrategyGuide.anchorId)
      ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  return (
    <div className="strategy-analysis-page">
      <section className="analysis-hero">
        <div>
          <span className="card-kicker">STRATEGY RESEARCH LAB</span>
          <h2>옵션 전략 연구·손실 분석</h2>
          <p>
            전략 1~5의 진입·청산 규칙과 실제 체결 성과를 분리 검증
          </p>
        </div>
        <div className="analysis-audit">
          <span
            className={
              data.audit.passed &&
              strategyTwo.audit.passed &&
              strategyTwoImproved.audit.passed &&
              strategyTwoAdaptive.audit.passed &&
              strategyThree.audit.passed &&
              strategyThreeDouble.audit.passed &&
              strategyThreeImproved.audit.passed &&
              strategyThreeAveraging.audit.passed &&
              strategyFour.audit.passed &&
              strategyFive.audit.passed &&
              strategyFiveV03.audit.passed &&
              strategyFiveV04.audit.passed &&
              strategyFiveV05.audit.passed &&
              strategyFiveV06.audit.passed
                ? 'passed'
                : ''
            }
          />
          <div>
            <strong>
              {data.audit.passed &&
              strategyTwo.audit.passed &&
              strategyTwoImproved.audit.passed &&
              strategyTwoAdaptive.audit.passed &&
              strategyThree.audit.passed &&
              strategyThreeDouble.audit.passed &&
              strategyThreeImproved.audit.passed &&
              strategyThreeAveraging.audit.passed &&
              strategyFour.audit.passed &&
              strategyFive.audit.passed &&
              strategyFiveV03.audit.passed &&
              strategyFiveV04.audit.passed &&
              strategyFiveV05.audit.passed &&
              strategyFiveV06.audit.passed
                ? 'S1~S5 현금·수량 감사 통과'
                : '감사 확인 필요'}
            </strong>
            <small>전략 규칙은 stratgy.md에서만 변경</small>
          </div>
        </div>
      </section>

      <section className="strategy-guide-panel">
        <div className="strategy-guide-selector">
          <label htmlFor="strategy-guide-select">
            <span>전략</span>
            <select
              id="strategy-guide-select"
              value={selectedGuideKey}
              onChange={(event) => {
                setSelectedGuideKey(event.target.value as StrategyGuideKey)
                setPerformanceMetrics(null)
                setPerformanceMetricsError('')
                setPerformanceMetricsLoading(true)
              }}
            >
              {Object.entries(STRATEGY_GUIDES).map(([key, guide]) => (
                <option key={key} value={key}>
                  {guide.label} · {guide.title}
                </option>
              ))}
            </select>
          </label>
          <div>
            <span>
              {selectedStrategyGuide.version} · {selectedStrategyGuide.status}
            </span>
            <button type="button" onClick={scrollToSelectedStrategy}>
              성과 구간 보기
            </button>
          </div>
        </div>

        <details className="strategy-guide-description" open>
          <summary>선택한 전략 설명</summary>
          <div className="strategy-guide-heading">
            <div>
              <span>{selectedStrategyGuide.label}</span>
              <h3>{selectedStrategyGuide.title}</h3>
              <p>{selectedStrategyGuide.summary}</p>
            </div>
            <strong>{selectedStrategyGuide.status}</strong>
          </div>
          <div className="strategy-guide-columns">
            <section>
              <h4>진입 조건</h4>
              <ul>
                {selectedStrategyGuide.entry.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </section>
            <section>
              <h4>청산 조건</h4>
              <ul>
                {selectedStrategyGuide.exit.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </section>
            <section>
              <h4>자금·위험관리</h4>
              <ul>
                {selectedStrategyGuide.risk.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </section>
          </div>
        </details>

        <section className="strategy-paper-metrics" aria-live="polite">
          <div className="strategy-paper-metrics-heading">
            <div>
              <span>논문 31쪽 이후 성과분석 기준</span>
              <h3>선택 전략 성과지표</h3>
              <p>
                {selectedStrategyGuide.performanceVersion}의 계좌곡선을
                평일 기준 일별 수익률로 변환해 계산합니다.
              </p>
            </div>
            {performanceMetrics && (
              <strong>
                {dateLabel(performanceMetrics.period.start)}~
                {dateLabel(performanceMetrics.period.end)}
              </strong>
            )}
          </div>

          {performanceMetricsLoading && (
            <div className="strategy-paper-metrics-status">
              성과지표를 계산하는 중입니다.
            </div>
          )}
          {performanceMetricsError && (
            <div className="strategy-paper-metrics-status error">
              {performanceMetricsError}
            </div>
          )}
          {performanceMetrics && (
            <>
              <div className="strategy-paper-metrics-grid">
                {[
                  {
                    label: '연평균 수익률',
                    value: metricValue(
                      performanceMetrics.metrics.annualizedReturnPct,
                      2,
                      '%',
                    ),
                    formula: '실제 보유기간 기준 CAGR',
                  },
                  {
                    label: '일별 수익률 편차',
                    value: metricValue(
                      performanceMetrics.metrics.dailyReturnDeviationPct,
                      3,
                      '%',
                    ),
                    formula: '모집단 표준편차 · 분모 n',
                  },
                  {
                    label: '연환산 변동성',
                    value: metricValue(
                      performanceMetrics.metrics.annualizedVolatilityPct,
                      2,
                      '%',
                    ),
                    formula: '일별 편차 × √252',
                  },
                  {
                    label: '샤프 비율',
                    value: metricValue(
                      performanceMetrics.metrics.sharpeRatio,
                    ),
                    formula: '(연수익률 − Rf) ÷ 연변동성',
                  },
                  {
                    label: 'LPM1',
                    value: metricValue(
                      performanceMetrics.metrics.lpm1,
                      6,
                    ),
                    formula: '평균 max(0, τ − r)',
                  },
                  {
                    label: 'LPM2',
                    value: metricValue(
                      performanceMetrics.metrics.lpm2,
                      8,
                    ),
                    formula: '평균 max(0, τ − r)²',
                  },
                  {
                    label: '오메가 비율',
                    value: metricValue(
                      performanceMetrics.metrics.omegaRatio,
                    ),
                    formula: '목표 초과합 ÷ 목표 미달합',
                  },
                  {
                    label: '소르티노 비율',
                    value: metricValue(
                      performanceMetrics.metrics.sortinoRatio,
                    ),
                    formula: '초과수익 ÷ 연환산 하방편차',
                  },
                  {
                    label: '베타',
                    value: metricValue(
                      performanceMetrics.metrics.beta,
                    ),
                    formula: '코스피200 선물 대용치 기준',
                  },
                  {
                    label: '최대 낙폭',
                    value: metricValue(
                      performanceMetrics.metrics.maximumDrawdownPct,
                      2,
                      '%',
                    ),
                    formula: '(저점 − 고점) ÷ 고점',
                  },
                ].map((metric) => (
                  <article key={metric.label}>
                    <span>{metric.label}</span>
                    <strong>{metric.value}</strong>
                    <small>{metric.formula}</small>
                  </article>
                ))}
              </div>

              <div className="strategy-paper-metrics-notes">
                <p>
                  <strong>계산 기준</strong>
                  {' · '}
                  거래일 {performanceMetrics.coverage.observations}일
                  {' · '}
                  옵션 만기 관측{' '}
                  {performanceMetrics.period.strategyEventDays}일
                  {' · '}
                  무위험 연{' '}
                  {performanceMetrics.assumptions.riskFreeAnnualPct}%
                  {' · '}
                  목표 연{' '}
                  {performanceMetrics.assumptions.targetAnnualPct}%
                </p>
                <p>
                  {performanceMetrics.assumptions.returnCalendar}
                  {' · '}
                  {performanceMetrics.assumptions.benchmark}
                </p>
                {performanceMetrics.warnings.map((warning, index) => (
                  <p className="warning" key={warning}>
                    {warning}
                    {index === 0 &&
                      performanceMetrics.coverage.missingBenchmarkDates
                        .length > 0 &&
                      ` 벤치마크가 없는 전략일 ${performanceMetrics.coverage.missingBenchmarkDates.length}일은 베타 계산에서 제외했습니다.`}
                  </p>
                ))}
              </div>
            </>
          )}
        </section>
      </section>

      <StrategyTradeInspector selection={tradeSelection} />

      <section
        id="strategy-2-section"
        className="strategy-comparison strategy-anchor"
      >
        <article className="strategy-result loss-card">
          <span>{data.strategyVersion}</span>
          <h3>기존 분할매수</h3>
          <strong>{money(summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>최대 낙폭</dt>
              <dd>{money(summary.maxDrawdown)}</dd>
            </div>
            <div>
              <dt>최고 5일 제외</dt>
              <dd>{money(summary.pnlExcludingBest5Days)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>핵심 변경</strong>
          <span>1.00~1.49 → 2.50~5.00</span>
          <span>이른 분할매수 → 250만원 탐색</span>
          <span>20분 내 1.5배일 때만 증액</span>
          <span>-30% 손절 → 최초가 2배 청산</span>
        </div>
        <article className="strategy-result gain-card">
          <span>{strategyTwo.strategyVersion} · 실험 후보</span>
          <h3>탐색·확인 증액</h3>
          <strong>{money(strategyTwo.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>최대 낙폭</dt>
              <dd>{money(strategyTwo.summary.maxDrawdown)}</dd>
            </div>
            <div>
              <dt>최고 5일 제외</dt>
              <dd>{money(strategyTwo.summary.pnlExcludingBest5Days)}</dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="strategy-comparison">
        <article className="strategy-result gain-card">
          <span>{strategyTwo.strategyVersion} · 변경 전</span>
          <h3>기본 AND 신호</h3>
          <strong>{money(strategyTwo.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>후반 손익</dt>
              <dd>{money(strategyTwo.validation.totalPnl, true)}</dd>
            </div>
            <div>
              <dt>후반 최고 3일 제외</dt>
              <dd>{money(strategyTwo.validation.pnlExcludingBest3Days)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>v0.2의 유일한 규칙 변경</strong>
          <span>MA10·40·60 포함 10개 진입 후보 비교</span>
          <span>현재 MA20 &gt; 5분 전 MA20 추가</span>
          <span>탐색·증액·2배 청산은 그대로 유지</span>
          <span>정배열 강제와 조기 실패청산은 미채택</span>
        </div>
        <article className="strategy-result gain-card">
          <span>{strategyTwoImproved.strategyVersion} · 현재 개선 후보</span>
          <h3>MA20 상승 확인</h3>
          <strong>{money(strategyTwoImproved.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>후반 손익</dt>
              <dd>
                {money(strategyTwoImproved.validation.totalPnl, true)}
              </dd>
            </div>
            <div>
              <dt>후반 최고 3일 제외</dt>
              <dd>
                {money(
                  strategyTwoImproved.validation.pnlExcludingBest3Days,
                  true,
                )}
              </dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="strategy-comparison">
        <article className="strategy-result gain-card">
          <span>{strategyTwoImproved.strategyVersion} · 비교 기준</span>
          <h3>미확인 거래도 2배 대기</h3>
          <strong>{money(strategyTwoImproved.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>수익/손실일 · 승률</dt>
              <dd>
                {strategyTwoImproved.summary.profitableDays}/
                {strategyTwoImproved.summary.losingDays} ·{' '}
                {winRate(
                  strategyTwoImproved.summary.profitableDays,
                  strategyTwoImproved.summary.tradeDays,
                )}
              </dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>{money(strategyTwoImproved.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>S2-v0.3 확인 여부별 목표</strong>
          <span>20분 내 1.5배 확인 거래는 기존 2배 목표 유지</span>
          <span>미확인 거래는 이후 1.5배에서 전량청산</span>
          <span>승률은 올랐지만 개발·후반·전체 손익 모두 하락</span>
          <span>버전은 기록하되 v0.2를 대체하지 않음</span>
        </div>
        <article className="strategy-result loss-card">
          <span>{strategyTwoAdaptive.strategyVersion} · 미승격</span>
          <h3>미확인 1.5배 전량청산</h3>
          <strong>{money(strategyTwoAdaptive.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>v0.2 대비</dt>
              <dd>
                {money(
                  strategyTwoAdaptive.summary.totalPnl -
                    strategyTwoImproved.summary.totalPnl,
                  true,
                )}
              </dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>{money(strategyTwoAdaptive.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
      </section>

      <div
        id="strategy-3-section"
        className="analysis-divider strategy-anchor"
      >
        <span>{strategyThree.strategyVersion}</span>
        5배·10배 공통점에서 만든 진입·청산 분리 전략
      </div>

      <section className="finding-strip s3-finding-strip">
        <article>
          <small>분석 가능한 저점 사례</small>
          <strong>
            {strategyThree.eventStudy.scope.eligible_contracts.toLocaleString(
              'ko-KR',
            )}
            건
          </strong>
          <span>
            원본 1.00~5.00 저점 · 2025-10~2026-08
          </span>
        </article>
        <article>
          <small>1.2배 회복·5분 돌파·MA20 상승</small>
          <strong>
            5배 {breakoutPattern?.fiveXWithPattern ?? 0}/
            {breakoutPattern?.fiveXCount ?? 0}건
          </strong>
          <span>
            10배 {breakoutPattern?.tenXWithPattern ?? 0}/
            {breakoutPattern?.tenXCount ?? 0}건 · 비5배에도{' '}
            {breakoutPattern?.nonFiveXPatternPct ?? 0}%
          </span>
        </article>
        <article>
          <small>위 조건 + 직전 20분 평균 초과 거래량</small>
          <strong>
            5배 {volumeBreakoutPattern?.fiveXCommonalityPct ?? 0}%
          </strong>
          <span>
            10배 {volumeBreakoutPattern?.tenXCommonalityPct ?? 0}% · 패턴 후
            5배 확률 {volumeBreakoutPattern?.fiveXRateWhenPatternPct ?? 0}%
          </span>
        </article>
      </section>

      <section className="analysis-summary strategy-two-summary">
        <div className="positive">
          <small>S3 누적 순손익</small>
          <strong>{money(strategyThree.summary.totalPnl, true)}</strong>
          <span>
            승률{' '}
            {winRate(
              strategyThree.summary.profitableDays,
              strategyThree.summary.tradeDays,
            )}{' '}
            · 거래 {strategyThree.summary.tradeDays}일
          </span>
          <span>
            S2-v0.2 대비{' '}
            {money(
              strategyThree.summary.totalPnl -
                strategyTwoImproved.summary.totalPnl,
              true,
            )}
          </span>
        </div>
        <div>
          <small>개발 2025-10~2026-04</small>
          <strong>{money(strategyThree.development.totalPnl, true)}</strong>
          <span>
            최고 3일 제외{' '}
            {money(strategyThree.development.pnlExcludingBest3Days, true)}
          </span>
        </div>
        <div className={strategyThree.validation.totalPnl >= 0 ? 'positive' : 'negative'}>
          <small>후반 2026-05~08</small>
          <strong>{money(strategyThree.validation.totalPnl, true)}</strong>
          <span>
            최고 3일 제외{' '}
            {money(strategyThree.validation.pnlExcludingBest3Days, true)}
          </span>
        </div>
        <div>
          <small>진입 후 장중 도달</small>
          <strong>
            {strategyThree.summary.reached2xDays}/
            {strategyThree.summary.reached5xDays}/
            {strategyThree.summary.reached10xDays}일
          </strong>
          <span>2배 / 5배 / 10배</span>
        </div>
        <div>
          <small>선택 진입</small>
          <strong>{strategyThree.rules.selected_entry.name}</strong>
          <span>
            저점 {strategyThree.rules.selected_entry.low_lookback}분 ·{' '}
            {strategyThree.rules.selected_entry.rebound}배 회복
          </span>
        </div>
        <div>
          <small>선택 청산</small>
          <strong>
            {S3_EXIT_LABELS[strategyThree.rules.selected_exit] ??
              strategyThree.rules.selected_exit}
          </strong>
          <span>개발 구간 총손익으로만 선택</span>
        </div>
      </section>

      <section className="exit-overview">
        <div className="analysis-section-header">
          <div>
            <h3>같은 S3 진입 목록의 청산 규칙 비교</h3>
            <p>
              후반 성과는 선택에 쓰지 않았습니다. 굵은 행이 개발 구간에서
              선택된 고정 S3입니다.
            </p>
          </div>
        </div>
        <div className="table-scroll">
          <table className="analysis-table">
            <thead>
              <tr>
                <th>청산 규칙</th>
                <th>개발 손익</th>
                <th>후반 손익</th>
                <th>전체 손익</th>
                <th>최대 낙폭</th>
                <th>개발 최고 3일 제외</th>
              </tr>
            </thead>
            <tbody>
              {strategyThree.exitCandidates.map((candidate) => (
                <tr
                  key={candidate.exitMode}
                  className={
                    candidate.exitMode === strategyThree.rules.selected_exit
                      ? 'selected-strategy-row'
                      : ''
                  }
                >
                  <td>
                    {S3_EXIT_LABELS[candidate.exitMode] ?? candidate.exitMode}
                  </td>
                  <td>{money(candidate.development.totalPnl, true)}</td>
                  <td>{money(candidate.validation.totalPnl, true)}</td>
                  <td>{money(candidate.all.totalPnl, true)}</td>
                  <td>{money(candidate.all.maxDrawdown)}</td>
                  <td>
                    {money(candidate.development.pnlExcludingBest3Days, true)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="analysis-equity strategy-two-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S3 고정 선택 계좌곡선</h3>
            <p>
              {selectedExit
                ? `동일 진입 ${selectedExit.all.tradeDays}일 중 5배 잠재 ${selectedExit.all.reached5xDays}일·10배 잠재 ${selectedExit.all.reached10xDays}일`
                : '선택 청산 결과'}
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyThree.daily}
          onLossDayClick={lossDayHandlers.strategyThree}
        />
      </section>

      <div className="analysis-divider">
        <span>{strategyThreeDouble.strategyVersion}</span>
        쌍바닥 3분할 진입·두 번째 데드크로스 청산
      </div>

      <section className="strategy-comparison">
        <article className="strategy-result gain-card">
          <span>{strategyThree.strategyVersion} · 이전 기준</span>
          <h3>단일진입·2배 전량청산</h3>
          <strong>{money(strategyThree.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>최대 낙폭</dt>
              <dd>{money(strategyThree.summary.maxDrawdown)}</dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>{money(strategyThree.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>S3-v0.2 규칙 변경</strong>
          <span>첫 확정 골든크로스에 1차 매수</span>
          <span>기존 저점을 0.01 이상 하향 돌파하면 2차 매수</span>
          <span>8분 이상 뒤 두 번째 확정 골든크로스에 3차 매수</span>
          <span>두 번째 확정 데드크로스에서 전량청산</span>
        </div>
        <article className="strategy-result loss-card">
          <span>{strategyThreeDouble.strategyVersion} · 실험 결과</span>
          <h3>쌍바닥·쌍고점 MA 교차</h3>
          <strong>{money(strategyThreeDouble.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>v0.1 대비</dt>
              <dd>
                {money(
                  strategyThreeDouble.comparisonToParent
                    .total_pnl_difference,
                  true,
                )}
              </dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>
                {money(strategyThreeDouble.validation.totalPnl, true)}
              </dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div className="negative">
          <small>S3-v0.2 누적 순손익</small>
          <strong>{money(strategyThreeDouble.summary.totalPnl, true)}</strong>
          <span>종료 {money(strategyThreeDouble.summary.endingCash)}</span>
        </div>
        <div>
          <small>수익/손실일 · 승률</small>
          <strong>
            {strategyThreeDouble.summary.profitableDays}/
            {strategyThreeDouble.summary.losingDays} ·{' '}
            {winRate(
              strategyThreeDouble.summary.profitableDays,
              strategyThreeDouble.summary.tradeDays,
            )}
          </strong>
          <span>거래 {strategyThreeDouble.summary.tradeDays}일</span>
        </div>
        <div>
          <small>1·2·3단계 진입</small>
          <strong>
            {strategyThreeDouble.summary.oneStageDays}/
            {strategyThreeDouble.summary.twoStageDays}/
            {strategyThreeDouble.summary.threeStageDays}일
          </strong>
          <span>누적 신규매수 최대 500만원</span>
        </div>
        <div>
          <small>더 낮은 두 번째 저점</small>
          <strong>{strategyThreeDouble.summary.lowerLowDays}일</strong>
          <span>
            두 번째 골든크로스{' '}
            {strategyThreeDouble.summary.secondGoldenCrossDays}일
          </span>
        </div>
        <div>
          <small>두 번째 데드크로스 청산</small>
          <strong>
            {strategyThreeDouble.summary.secondDeathCrossExitDays}일
          </strong>
          <span>나머지는 15:15 또는 미체결 0원</span>
        </div>
        <div>
          <small>최대 낙폭</small>
          <strong>{money(strategyThreeDouble.summary.maxDrawdown)}</strong>
          <span>
            최고 3일 제외{' '}
            {money(strategyThreeDouble.summary.pnlExcludingBest3Days)}
          </span>
        </div>
      </section>

      <section className="finding-strip">
        <article>
          <small>상승 후 다시 손실</small>
          <strong>
            2배 도달 후 손실{' '}
            {strategyThreeDouble.analysis.losingDaysMfeAtLeast2x}일
          </strong>
          <span>
            1.5배 도달 후 손실{' '}
            {strategyThreeDouble.analysis.losingDaysMfeAtLeast1_5x}일
          </span>
        </article>
        <article>
          <small>2단계까지만 매수</small>
          <strong>{money(s3DoubleTwoStage?.totalPnl ?? 0, true)}</strong>
          <span>
            {s3DoubleTwoStage?.count ?? 0}일 중 손실{' '}
            {s3DoubleTwoStage?.losingCount ?? 0}일
          </span>
        </article>
        <article>
          <small>두 번째 데드크로스 청산</small>
          <strong>{money(s3DoubleCrossExit?.totalPnl ?? 0, true)}</strong>
          <span>
            {s3DoubleCrossExit?.count ?? 0}일 중 손실{' '}
            {s3DoubleCrossExit?.losingCount ?? 0}일
          </span>
        </article>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S3-v0.2 계좌곡선</h3>
            <p>
              개발 {money(strategyThreeDouble.development.totalPnl, true)} ·
              후반 {money(strategyThreeDouble.validation.totalPnl, true)}
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyThreeDouble.daily}
          onLossDayClick={lossDayHandlers.strategyThreeDouble}
        />
      </section>

      <div className="analysis-divider">
        <span>{strategyThreeImproved.strategyVersion}</span>
        하락 중 매수 제거·확인 증액·2배 원금회수
      </div>

      <section className="strategy-comparison">
        <article className="strategy-result loss-card">
          <span>{strategyThreeDouble.strategyVersion} · 이전 실험</span>
          <h3>저점에서 바로 2차 매수</h3>
          <strong>{money(strategyThreeDouble.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>최대 낙폭</dt>
              <dd>{money(strategyThreeDouble.summary.maxDrawdown)}</dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>
                {money(strategyThreeDouble.validation.totalPnl, true)}
              </dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>S3-v0.3 개선</strong>
          <span>100만원 탐색매수, 더 낮은 저점에서는 관찰만</span>
          <span>두 번째 골든크로스 200만원 증액</span>
          <span>3분 유지·MA20 상승 확인 후 200만원 증액</span>
          <span>2배에서 원금회수 후 25%·20%·15% 추적</span>
        </div>
        <article className="strategy-result gain-card">
          <span>{strategyThreeImproved.strategyVersion} · 개선 결과</span>
          <h3>확인 후 증액·원금 보호</h3>
          <strong>
            {money(strategyThreeImproved.summary.totalPnl, true)}
          </strong>
          <dl>
            <div>
              <dt>v0.2 대비</dt>
              <dd>
                {money(
                  strategyThreeImproved.comparison
                    .to_s3_v02_total_pnl,
                  true,
                )}
              </dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>
                {money(strategyThreeImproved.validation.totalPnl, true)}
              </dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div className="positive">
          <small>S3-v0.3 누적 순손익</small>
          <strong>
            {money(strategyThreeImproved.summary.totalPnl, true)}
          </strong>
          <span>종료 {money(strategyThreeImproved.summary.endingCash)}</span>
        </div>
        <div>
          <small>수익/손실일 · 승률</small>
          <strong>
            {strategyThreeImproved.summary.profitableDays}/
            {strategyThreeImproved.summary.losingDays} ·{' '}
            {winRate(
              strategyThreeImproved.summary.profitableDays,
              strategyThreeImproved.summary.tradeDays,
            )}
          </strong>
          <span>거래 {strategyThreeImproved.summary.tradeDays}일</span>
        </div>
        <div>
          <small>확정 쌍바닥</small>
          <strong>
            {strategyThreeImproved.summary.qualifiedPatternDays}일
          </strong>
          <span>
            3단계 진입 {strategyThreeImproved.summary.threeStageDays}일
          </span>
        </div>
        <div>
          <small>2배 도달·원금회수</small>
          <strong>
            {strategyThreeImproved.summary.reached2xDays}/
            {strategyThreeImproved.summary.principalRecoveredDays}일
          </strong>
          <span>잔량만 단계별 추적</span>
        </div>
        <div>
          <small>최대 낙폭</small>
          <strong>
            {money(strategyThreeImproved.summary.maxDrawdown)}
          </strong>
          <span>
            v0.2 {money(strategyThreeDouble.summary.maxDrawdown)}
          </span>
        </div>
        <div>
          <small>개발·후반</small>
          <strong>
            {money(strategyThreeImproved.development.totalPnl, true)} /{' '}
            {money(strategyThreeImproved.validation.totalPnl, true)}
          </strong>
          <span>후반 손실로 정식 승격 보류</span>
        </div>
      </section>

      <section className="finding-strip">
        <article>
          <small>패턴 실패 청산</small>
          <strong>
            {money(s3ImprovedFailure?.totalPnl ?? 0, true)}
          </strong>
          <span>
            {s3ImprovedFailure?.count ?? 0}일 중 손실{' '}
            {s3ImprovedFailure?.losingCount ?? 0}일
          </span>
        </article>
        <article>
          <small>원금회수 후 25% 추적</small>
          <strong>{money(s3ImprovedTrail?.totalPnl ?? 0, true)}</strong>
          <span>
            {s3ImprovedTrail?.count ?? 0}일 중 수익{' '}
            {s3ImprovedTrail?.profitableCount ?? 0}일
          </span>
        </article>
        <article>
          <small>최고 3일 제외</small>
          <strong>
            {money(strategyThreeImproved.summary.pnlExcludingBest3Days)}
          </strong>
          <span>극단 수익일 의존성은 아직 남음</span>
        </article>
      </section>

      <section className="exit-overview">
        <div className="analysis-section-header">
          <div>
            <h3>진입·청산 개선 분리 비교</h3>
            <p>
              진입만, 청산만, 두 규칙 결합 결과를 같은 기간에 비교
            </p>
          </div>
        </div>
        <div className="analysis-table-wrap">
          <table className="analysis-table">
            <thead>
              <tr>
                <th>후보</th>
                <th>전체</th>
                <th>개발</th>
                <th>후반</th>
                <th>최대 낙폭</th>
                <th>수익/손실일 · 승률</th>
              </tr>
            </thead>
            <tbody>
              {strategyThreeImproved.researchCandidates.map((candidate) => (
                <tr
                  key={candidate.strategy}
                  className={
                    candidate.strategy ===
                    strategyThreeImproved.strategyVersion
                      ? 'selected-strategy-row'
                      : ''
                  }
                >
                  <td>{candidate.strategy}</td>
                  <td>{money(candidate.all.totalPnl, true)}</td>
                  <td>{money(candidate.development.totalPnl, true)}</td>
                  <td>{money(candidate.validation.totalPnl, true)}</td>
                  <td>{money(candidate.all.maxDrawdown)}</td>
                  <td>
                    {candidate.all.profitableDays}/
                    {candidate.all.losingDays} ·{' '}
                    {winRate(
                      candidate.all.profitableDays,
                      candidate.all.tradeDays,
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S3-v0.3 계좌곡선</h3>
            <p>
              전체 {money(strategyThreeImproved.summary.totalPnl, true)} ·
              최대 낙폭{' '}
              {money(strategyThreeImproved.summary.maxDrawdown)}
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyThreeImproved.daily}
          onLossDayClick={lossDayHandlers.strategyThreeImproved}
        />
      </section>

      <div className="analysis-divider">
        <span>{strategyThreeAveraging.strategyVersion}</span>
        저점 갱신 4분할·하루 평가손실 200만원 제한
      </div>

      <section className="strategy-comparison">
        <article className="strategy-result gain-card">
          <span>{strategyThree.strategyVersion} · 부모 전략</span>
          <h3>첫 신호 최대 500만원 단일진입</h3>
          <strong>{money(strategyThree.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>최대 낙폭</dt>
              <dd>{money(strategyThree.summary.maxDrawdown)}</dd>
            </div>
            <div>
              <dt>후반</dt>
              <dd>{money(strategyThree.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>S3-v0.4 변경</strong>
          <span>500만원 계획예산을 125만원씩 최대 4회 배분</span>
          <span>직전 매수 저점을 0.01 하향 갱신할 때 다음 봉 매수</span>
          <span>누적 평가손실 200만원이면 다음 실제 봉 전량손절</span>
          <span>가중평균가 2배 전량 또는 15:15 시간청산</span>
        </div>
        <article className="strategy-result gain-card">
          <span>{strategyThreeAveraging.strategyVersion} · 개발 구간 선택</span>
          <h3>저점 갱신 분할매수</h3>
          <strong>
            {money(strategyThreeAveraging.summary.totalPnl, true)}
          </strong>
          <dl>
            <div>
              <dt>v0.1 대비</dt>
              <dd>
                {money(
                  strategyThreeAveraging.comparisonToParent
                    .total_pnl_difference,
                  true,
                )}
              </dd>
            </div>
            <div>
              <dt>후반</dt>
              <dd>
                {money(strategyThreeAveraging.validation.totalPnl, true)}
              </dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div className="positive">
          <small>S3-v0.4 누적 순손익</small>
          <strong>
            {money(strategyThreeAveraging.summary.totalPnl, true)}
          </strong>
          <span>종료 {money(strategyThreeAveraging.summary.endingCash)}</span>
        </div>
        <div>
          <small>수익/손실일 · 승률</small>
          <strong>
            {strategyThreeAveraging.summary.profitableDays}/
            {strategyThreeAveraging.summary.losingDays} ·{' '}
            {winRate(
              strategyThreeAveraging.summary.profitableDays,
              strategyThreeAveraging.summary.tradeDays,
            )}
          </strong>
          <span>거래 {strategyThreeAveraging.summary.tradeDays}일</span>
        </div>
        <div>
          <small>실제 평균 투입액</small>
          <strong>
            {money(strategyThreeAveraging.summary.averageBuyPrincipal)}
          </strong>
          <span>
            계획 대비{' '}
            {percent(strategyThreeAveraging.summary.averageDeploymentPct)}
          </span>
        </div>
        <div>
          <small>1·2·3·4단계 진입</small>
          <strong>
            {strategyThreeAveraging.summary.oneStageDays}/
            {strategyThreeAveraging.summary.twoStageDays}/
            {strategyThreeAveraging.summary.threeStageDays}/
            {strategyThreeAveraging.summary.fourStageDays}일
          </strong>
          <span>
            95% 이상 투입{' '}
            {strategyThreeAveraging.summary.fullyDeployedDays}일
          </span>
        </div>
        <div>
          <small>손절·2배 청산</small>
          <strong>
            {strategyThreeAveraging.summary.stopExitDays}/
            {strategyThreeAveraging.summary.targetExitDays}일
          </strong>
          <span>손절 한도 200만원</span>
        </div>
        <div>
          <small>최대 낙폭</small>
          <strong>
            {money(strategyThreeAveraging.summary.maxDrawdown)}
          </strong>
          <span>
            최고 5일 제외{' '}
            {money(
              strategyThreeAveraging.summary.pnlExcludingBest5Days,
              true,
            )}
          </span>
        </div>
      </section>

      <section className="finding-strip">
        <article>
          <small>개발·후반 순손익</small>
          <strong>
            {money(strategyThreeAveraging.development.totalPnl, true)} /{' '}
            {money(strategyThreeAveraging.validation.totalPnl, true)}
          </strong>
          <span>후반은 후보 선택에 사용하지 않음</span>
        </article>
        <article>
          <small>S3-v0.1 대비</small>
          <strong>
            {money(
              strategyThreeAveraging.comparisonToParent
                .total_pnl_difference,
              true,
            )}
          </strong>
          <span>
            후반 차이{' '}
            {money(
              strategyThreeAveraging.comparisonToParent
                .validation_pnl_difference,
              true,
            )}
          </span>
        </article>
        <article>
          <small>후반 최고 3일 제외</small>
          <strong>
            {money(
              strategyThreeAveraging.validation.pnlExcludingBest3Days,
              true,
            )}
          </strong>
          <span>양수 후반 손익도 극단 수익일 의존</span>
        </article>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S3-v0.4 계좌곡선</h3>
            <p>
              파란 손실 막대를 클릭하면 저점별 BUY와 손절·청산 SELL을
              확인합니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyThreeAveraging.daily}
          onLossDayClick={lossDayHandlers.strategyThreeAveraging}
        />
      </section>

      <div
        id="strategy-4-section"
        className="analysis-divider strategy-anchor"
      >
        <span>{strategyFour.strategyVersion}</span>
        코스피200 선물 주봉 LSMA·옵션 방향 정렬
      </div>

      <section className="finding-strip s3-finding-strip">
        <article>
          <small>새 자료 LSMA 보정 적중</small>
          <strong>
            {percent((lsmaStudy?.shiftedTouchAccuracy ?? 0) * 100)}
          </strong>
          <span>기존 논문 자료 83.01%와 거의 동일</span>
        </article>
        <article>
          <small>고변동성 구간 LSMA 접촉</small>
          <strong>
            {percent((lsmaStudy?.highVolTouchAccuracy ?? 0) * 100)}
          </strong>
          <span>다음 주 범위가 LSMA 가격에 닿은 비율</span>
        </article>
        <article>
          <small>실제 종가 방향 정확도</small>
          <strong>
            {percent(
              (lsmaStudy?.highVolEndpointDirectionAccuracy ?? 0) * 100,
            )}
          </strong>
          <span>0.83은 방향 예측 정확도가 아님</span>
        </article>
      </section>

      <section className="strategy-comparison">
        <article className="strategy-result loss-card">
          <span>
            {strategyFour.paperHypothesisTest.strategyVersion} · 논문식 방향
          </span>
          <h3>LSMA를 향하는 평균회귀</h3>
          <strong>
            {money(strategyFour.paperHypothesisTest.all.totalPnl, true)}
          </strong>
          <dl>
            <div>
              <dt>개발</dt>
              <dd>
                {money(
                  strategyFour.paperHypothesisTest.development.totalPnl,
                  true,
                )}
              </dd>
            </div>
            <div>
              <dt>후반</dt>
              <dd>
                {money(
                  strategyFour.paperHypothesisTest.validation.totalPnl,
                  true,
                )}
              </dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>S4-v0.2 적용</strong>
          <span>당일 선물 시가 외 고가·저가·종가 사용 금지</span>
          <span>직전 완료 주까지의 shift(1) LSMA만 사용</span>
          <span>선물 시가&gt;LSMA면 CALL, 반대면 PUT</span>
          <span>같은 날짜 선물 자료가 없으면 거래하지 않음</span>
        </div>
        <article className="strategy-result gain-card">
          <span>{strategyFour.strategyVersion} · 개발 구간 선택</span>
          <h3>LSMA에서 멀어지는 추세 정렬</h3>
          <strong>{money(strategyFour.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>S3-v0.3 대비</dt>
              <dd>
                {money(
                  strategyFour.comparison.to_s3_v03_total_pnl,
                  true,
                )}
              </dd>
            </div>
            <div>
              <dt>후반</dt>
              <dd>{money(strategyFour.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div className="positive">
          <small>S4-v0.2 누적 순손익</small>
          <strong>{money(strategyFour.summary.totalPnl, true)}</strong>
          <span>종료 {money(strategyFour.summary.endingCash)}</span>
        </div>
        <div>
          <small>수익/손실일 · 승률</small>
          <strong>
            {strategyFour.summary.profitableDays}/
            {strategyFour.summary.losingDays} ·{' '}
            {winRate(
              strategyFour.summary.profitableDays,
              strategyFour.summary.tradeDays,
            )}
          </strong>
          <span>거래 {strategyFour.summary.tradeDays}일</span>
        </div>
        <div>
          <small>개발·후반</small>
          <strong>
            {money(strategyFour.development.totalPnl, true)} /{' '}
            {money(strategyFour.validation.totalPnl, true)}
          </strong>
          <span>후반 결과는 후보 선택에 사용하지 않음</span>
        </div>
        <div>
          <small>최대 낙폭</small>
          <strong>{money(strategyFour.summary.maxDrawdown)}</strong>
          <span>
            최고 3일 제외{' '}
            {money(strategyFour.summary.pnlExcludingBest3Days, true)}
          </span>
        </div>
        <div>
          <small>선물 방향</small>
          <strong>
            CALL {strategyFour.directionCounts.CALL} / PUT{' '}
            {strategyFour.directionCounts.PUT}
          </strong>
          <span>정렬 가능 {strategyFour.scope.futures_aligned_days}일</span>
        </div>
        <div>
          <small>데이터 제외·누락</small>
          <strong>
            OHLC {strategyFour.futuresStudy.dataProfile.excluded_ohlc_rows.length}
            행 / 옵션일 {strategyFour.scope.futures_missing_dates.length}일
          </strong>
          <span>대체·보간하지 않고 보수적으로 제외</span>
        </div>
      </section>

      <section className="exit-overview">
        <div className="analysis-section-header">
          <div>
            <h3>S3-v0.3 + LSMA 방향 후보</h3>
            <p>
              개발 구간 총손익으로 추세 방향 후보를 고정하고 후반을
              별도 확인
            </p>
          </div>
        </div>
        <div className="analysis-table-wrap">
          <table className="analysis-table">
            <thead>
              <tr>
                <th>방향 규칙</th>
                <th>전체</th>
                <th>개발</th>
                <th>후반</th>
                <th>최대 낙폭</th>
                <th>거래일</th>
              </tr>
            </thead>
            <tbody>
              {strategyFour.candidates
                .filter((candidate) => candidate.baseStrategy === 'S3-v0.3')
                .map((candidate) => (
                  <tr
                    key={candidate.strategy}
                    className={
                      candidate.strategy === strategyFour.strategyVersion
                        ? 'selected-strategy-row'
                        : ''
                    }
                  >
                    <td>
                      {S4_DIRECTION_LABELS[candidate.directionMode] ??
                        candidate.directionMode}
                    </td>
                    <td>{money(candidate.all.totalPnl, true)}</td>
                    <td>
                      {money(candidate.development.totalPnl, true)}
                    </td>
                    <td>{money(candidate.validation.totalPnl, true)}</td>
                    <td>{money(candidate.all.maxDrawdown)}</td>
                    <td>{candidate.all.tradeDays}일</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S4-v0.2 계좌곡선</h3>
            <p>
              선물 LSMA 입력 주차는 옵션 거래일보다 항상 이전이며 당일
              시가만 사용
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyFour.daily}
          onLossDayClick={lossDayHandlers.strategyFour}
        />
      </section>

      <div
        id="strategy-5-section"
        className="analysis-divider strategy-anchor"
      >
        <span>{strategyFive.strategyVersion}</span>
        PPT만 사용한 오전 30분 1.5배 확인 후 매수 전략
      </div>

      <section className="finding-strip s3-finding-strip">
        <article>
          <small>PPT 미상승군 0.03 도달</small>
          <strong>94.03%</strong>
          <span>30분 안에 최초가격 1.5배 미도달 687건 기준</span>
        </article>
        <article>
          <small>S5 실제 1.5배 확인</small>
          <strong>
            {strategyFive.summary.signalDays}/
            {strategyFive.summary.days}일
          </strong>
          <span>
            {percent(
              strategyFive.summary.days > 0
                ? (strategyFive.summary.signalDays /
                    strategyFive.summary.days) *
                    100
                : 0,
            )}
          </span>
        </article>
        <article>
          <small>실제 2배·5배·10배 도달</small>
          <strong>
            {strategyFive.summary.reached2xDays}/
            {strategyFive.summary.reached5xDays}/
            {strategyFive.summary.reached10xDays}일
          </strong>
          <span>고가 터치 신호 다음 실제 거래봉에서 청산</span>
        </article>
      </section>

      <section className="strategy-comparison">
        <article className="strategy-result">
          <span>PPT 관측 경로 · 전략 손익 아님</span>
          <h3>오전 최초가격 0.40~1.20</h3>
          <strong>1,320건</strong>
          <dl>
            <div>
              <dt>관측 시간</dt>
              <dd>09:00~09:10</dd>
            </div>
            <div>
              <dt>1.5배 판정</dt>
              <dd>다음 봉부터 30분</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>S5-v0.2 실행 규칙</strong>
          <span>09:00~09:10에 0.40~1.20을 관측한 계약 추적</span>
          <span>30분 안에 가장 먼저 1.5배 확인된 한 계약만 선택</span>
          <span>확인 완료 봉 다음 실제 거래봉에 최대 500만원 매수</span>
          <span>미확인 계약은 매수하지 않음</span>
          <span>확인 시 2배 절반·5배 잔량 절반·10배 전량</span>
        </div>
        <article
          className={`strategy-result ${
            strategyFive.summary.totalPnl >= 0
              ? 'gain-card'
              : 'loss-card'
          }`}
        >
          <span>{strategyFive.strategyVersion} · 고정 규칙</span>
          <h3>PPT 오전 모멘텀</h3>
          <strong>{money(strategyFive.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>승률</dt>
              <dd>
                {winRate(
                  strategyFive.summary.profitableDays,
                  strategyFive.summary.tradeDays,
                )}
              </dd>
            </div>
            <div>
              <dt>최대 낙폭</dt>
              <dd>{money(strategyFive.summary.maxDrawdown)}</dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div
          className={
            strategyFive.summary.totalPnl >= 0 ? 'positive' : 'negative'
          }
        >
          <small>S5-v0.2 누적 순손익</small>
          <strong>{money(strategyFive.summary.totalPnl, true)}</strong>
          <span>종료 {money(strategyFive.summary.endingCash)}</span>
        </div>
        <div>
          <small>수익/손실/보합 · 승률</small>
          <strong>
            {strategyFive.summary.profitableDays}/
            {strategyFive.summary.losingDays}/
            {strategyFive.summary.breakEvenDays} ·{' '}
            {winRate(
              strategyFive.summary.profitableDays,
              strategyFive.summary.tradeDays,
            )}
          </strong>
          <span>거래 {strategyFive.summary.tradeDays}일</span>
        </div>
        <div>
          <small>1.5배 확인·미확인</small>
          <strong>
            {strategyFive.summary.signalDays}/
            {strategyFive.summary.days - strategyFive.summary.signalDays}
            일
          </strong>
          <span>확인 후 실제 체결 {strategyFive.summary.tradeDays}일</span>
        </div>
        <div>
          <small>1~4월·5~8월</small>
          <strong>
            {money(strategyFive.development.totalPnl, true)} /{' '}
            {money(strategyFive.validation.totalPnl, true)}
          </strong>
          <span>PPT가 전체 기간을 사용해 독립 검증은 아님</span>
        </div>
        <div>
          <small>최대 낙폭</small>
          <strong>{money(strategyFive.summary.maxDrawdown)}</strong>
          <span>
            최고 3일 제외{' '}
            {money(strategyFive.summary.pnlExcludingBest3Days, true)}
          </span>
        </div>
        <div>
          <small>신호·체결</small>
          <strong>
            {strategyFive.summary.signalDays}/
            {strategyFive.summary.tradeDays}일
          </strong>
          <span>슬리피지·수수료·거래량 10% 반영</span>
        </div>
      </section>

      <section className="finding-strip">
        <article>
          <small>1.5배 확인 거래 손익</small>
          <strong>{money(s5Confirmed?.totalPnl ?? 0, true)}</strong>
          <span>
            {s5Confirmed?.count ?? 0}일 · 수익{' '}
            {s5Confirmed?.profitableCount ?? 0}일
          </span>
        </article>
        <article>
          <small>30분 미확인 신규매수</small>
          <strong>{s5Unconfirmed?.count ?? 0}일</strong>
          <span>
            PPT의 높은 소멸 빈도를 진입 회피 규칙으로 사용
          </span>
        </article>
        <article>
          <small>최고 5일 제외</small>
          <strong>
            {money(strategyFive.summary.pnlExcludingBest5Days, true)}
          </strong>
          <span>극단 상승일 의존성 확인</span>
        </article>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S5-v0.2 계좌곡선</h3>
            <p>
              LSMA·MA·VIX·선물 방향을 사용하지 않은 PPT 단독 규칙입니다.
              파란 손실 막대를 클릭하면 실제 BUY·SELL 체결을 확인합니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyFive.daily}
          onLossDayClick={lossDayHandlers.strategyFive}
        />
      </section>

      <div className="analysis-divider">
        <span>{strategyFiveV03.strategyVersion}</span>
        오전 미확인 계약의 지연 1.5배 재돌파를 독립 재선별
      </div>

      <section className="finding-strip s3-finding-strip">
        <article>
          <small>조기 확인 후 2배</small>
          <strong>
            {strategyFiveV03.eventStudy.early.reached2x}/
            {strategyFiveV03.eventStudy.early.count}
          </strong>
          <span>
            {percent(strategyFiveV03.eventStudy.early.reached2xPct)} ·
            09:30까지 1.5배 확인
          </span>
        </article>
        <article>
          <small>조기 미확인 후 0.03</small>
          <strong>
            {strategyFiveV03.eventStudy.earlyUnconfirmed.reached003}/
            {strategyFiveV03.eventStudy.earlyUnconfirmed.count}
          </strong>
          <span>
            {percent(
              strategyFiveV03.eventStudy.earlyUnconfirmed.reached003Pct,
            )}{' '}
            · 생존 계약만 고르지 않은 전체 분모
          </span>
        </article>
        <article>
          <small>지연 확인 후 2배·10배</small>
          <strong>
            {strategyFiveV03.eventStudy.late.reached2x}/
            {strategyFiveV03.eventStudy.late.reached10x}건
          </strong>
          <span>
            {percent(strategyFiveV03.eventStudy.late.reached2xPct)} /{' '}
            {percent(strategyFiveV03.eventStudy.late.reached10xPct)} ·
            지연 확인 186건 기준
          </span>
        </article>
      </section>

      <section className="strategy-comparison">
        <article
          className={`strategy-result ${
            s5V03Early.summary.totalPnl >= 0
              ? 'gain-card'
              : 'loss-card'
          }`}
        >
          <span>{s5V03Early.strategyVersion}</span>
          <h3>09:30 이전 조기 확인</h3>
          <strong>{money(s5V03Early.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>승률</dt>
              <dd>
                {winRate(
                  s5V03Early.summary.profitableDays,
                  s5V03Early.summary.tradeDays,
                )}
              </dd>
            </div>
            <div>
              <dt>최대 낙폭</dt>
              <dd>{money(s5V03Early.summary.maxDrawdown)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>동일 조건 독립 비교</strong>
          <span>각 분기마다 별도 8,000만원 계좌로 실행</span>
          <span>각각 하루 최대 신규매수 500만원</span>
          <span>확인 완료 후 다음 실제 거래봉에서만 매수</span>
          <span>P0 종가 이탈 손절·2×P0 종가 목표를 공통 적용</span>
          <span>두 계좌의 원금과 손익은 서로 합산하지 않음</span>
        </div>
        <article
          className={`strategy-result ${
            s5V03Late.summary.totalPnl >= 0
              ? 'gain-card'
              : 'loss-card'
          }`}
        >
          <span>{s5V03Late.strategyVersion}</span>
          <h3>09:31 이후 지연 재선별</h3>
          <strong>{money(s5V03Late.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>승률</dt>
              <dd>
                {winRate(
                  s5V03Late.summary.profitableDays,
                  s5V03Late.summary.tradeDays,
                )}
              </dd>
            </div>
            <div>
              <dt>최대 낙폭</dt>
              <dd>{money(s5V03Late.summary.maxDrawdown)}</dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div className="positive">
          <small>지연 재선별 누적 순손익</small>
          <strong>{money(s5V03Late.summary.totalPnl, true)}</strong>
          <span>종료 {money(s5V03Late.summary.endingCash)}</span>
        </div>
        <div>
          <small>지연 수익/손실/보합 · 승률</small>
          <strong>
            {s5V03Late.summary.profitableDays}/
            {s5V03Late.summary.losingDays}/
            {s5V03Late.summary.breakEvenDays} ·{' '}
            {winRate(
              s5V03Late.summary.profitableDays,
              s5V03Late.summary.tradeDays,
            )}
          </strong>
          <span>
            신호 {s5V03Late.summary.signalDays}일 · 실제 체결{' '}
            {s5V03Late.summary.tradeDays}일
          </span>
        </div>
        <div>
          <small>지연 PF · 최대 낙폭</small>
          <strong>
            {s5V03Late.summary.profitFactor.toFixed(2)} ·{' '}
            {money(s5V03Late.summary.maxDrawdown)}
          </strong>
          <span>
            조기 대비 순손익{' '}
            {money(
              strategyFiveV03.branchComparison.lateMinusEarlyTotalPnl,
              true,
            )}
          </span>
        </div>
        <div>
          <small>지연 최고 3일·5일 제외</small>
          <strong>
            {money(s5V03Late.summary.pnlExcludingBest3Days, true)} /{' '}
            {money(s5V03Late.summary.pnlExcludingBest5Days, true)}
          </strong>
          <span>극단 수익일을 제거해도 모두 양수</span>
        </div>
        <div>
          <small>지연 실제 진입가 / P0</small>
          <strong>
            {s5V03Late.analysis.entryExecution.averageEntryToP0Multiple.toFixed(
              3,
            )}
            배
          </strong>
          <span>
            1.5배 확인선 대비 평균{' '}
            {percent(
              s5V03Late.analysis.entryExecution
                .averagePremiumOver1_5xPct,
            )}
          </span>
        </div>
        <div>
          <small>통계 해석 경계</small>
          <strong>
            10배 {strategyFiveV03.eventStudy.late.reached10x}/
            {strategyFiveV03.eventStudy.late.count} ·{' '}
            {percent(strategyFiveV03.eventStudy.late.reached10xPct)}
          </strong>
          <span>회의 자료의 80%는 전체 지연 확인 분모에서 재현되지 않음</span>
        </div>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S5-v0.3 조기 확인 계좌곡선</h3>
            <p>
              파란 손실 막대를 클릭하면 조기 분기의 실제 BUY·SELL
              체결 위치를 확인합니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={s5V03Early.daily}
          onLossDayClick={lossDayHandlers.strategyFiveV03Early}
        />
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S5-v0.3 지연 재선별 계좌곡선</h3>
            <p>
              09:30까지 미확인된 계약 중 09:31~14:30에 처음 1.5배를
              확인한 계약만 다시 선택합니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={s5V03Late.daily}
          onLossDayClick={lossDayHandlers.strategyFiveV03Late}
        />
      </section>

      <div className="analysis-divider">
        <span>{strategyFiveV04.strategyVersion}</span>
        09:10 실제 0.40~1.20 바스켓 선매수와 실패대금 재진입
      </div>

      <section className="finding-strip s3-finding-strip">
        <article>
          <small>PPT 성공군 최고배수 하단 기대값</small>
          <strong>
            {strategyFiveV04.expectation.conditionalEarlyPeakFloorMultiple.toFixed(
              4,
            )}
            배
          </strong>
          <span>153·262·92·126건의 구간 하단 가중값</span>
        </article>
        <article>
          <small>단일 목표 전량청산 보수 기대배수</small>
          <strong>
            10배 목표{' '}
            {strategyFiveV04.expectation.allOrZeroTargets.target10x.toFixed(
              3,
            )}
            배
          </strong>
          <span>1.5·2·5·10배 어느 목표도 1.0배를 넘지 못함</span>
        </article>
        <article>
          <small>현 코드 규칙 재집계</small>
          <strong>
            {strategyFiveV04.rawValidation.eligible}/
            {strategyFiveV04.rawValidation.orderedConfirmed}/
            {strategyFiveV04.rawValidation.sameBarAmbiguous}/
            {strategyFiveV04.rawValidation.orderedFailed}
          </strong>
          <span>
            적격/성공/순서불명/실패 · 현 코드 결과일 뿐 확정 정답 아님
          </span>
        </article>
      </section>

      <section className="strategy-comparison">
        <article
          className={`strategy-result ${
            s5V04Ev.summary.totalPnl >= 0 ? 'gain-card' : 'loss-card'
          }`}
        >
          <span>{s5V04Ev.strategyVersion}</span>
          <h3>3.9076배 기대값 목표</h3>
          <strong>{money(s5V04Ev.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>승률</dt>
              <dd>{percent(s5V04Ev.summary.winRatePct)}</dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>{money(s5V04Ev.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>09:10 공통 진입</strong>
          <span>실제 다음 봉 시가도 0.40~1.20인 계약만 매수</span>
          <span>0.1 프리미엄 구간별로 500만원 균등 배분</span>
          <span>
            정수·거래량 반영 실제 평균{' '}
            {money(s5V04Staged.summary.averageInitialBuyPrincipal)}
          </span>
          <span>
            진입 후 1.5배 확인 {s5V04Staged.summary.earlyConfirmedPositions}건
            · 미확인 {s5V04Staged.summary.earlyFailedPositions}건
          </span>
          <span>09:30 미확인 잔량은 다음 실제 거래봉 전량청산</span>
          <span>실패 포지션 순매도대금만 지연 1.5배 재진입</span>
          <span>동시 투입원금은 항상 500만원 이하</span>
        </div>
        <article
          className={`strategy-result ${
            s5V04Staged.summary.totalPnl >= 0
              ? 'gain-card'
              : 'loss-card'
          }`}
        >
          <span>{s5V04Staged.strategyVersion}</span>
          <h3>1.5·2·5·10배 점진 청산</h3>
          <strong>{money(s5V04Staged.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>승률</dt>
              <dd>{percent(s5V04Staged.summary.winRatePct)}</dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>{money(s5V04Staged.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div
          className={
            s5V04Staged.summary.totalPnl >= 0 ? 'positive' : 'negative'
          }
        >
          <small>점진 청산 전체 순손익</small>
          <strong>{money(s5V04Staged.summary.totalPnl, true)}</strong>
          <span>종료 {money(s5V04Staged.summary.endingCash)}</span>
        </div>
        <div
          className={
            s5V04Staged.validation.totalPnl >= 0
              ? 'positive'
              : 'negative'
          }
        >
          <small>후반 5~8월 손익</small>
          <strong>{money(s5V04Staged.validation.totalPnl, true)}</strong>
          <span>같은 PPT 전체기간을 본 뒤 만든 비독립 진단 구간</span>
        </div>
        <div
          className={
            (s5V04StagedLate?.expectedNetReturnPct ?? 0) >= 0
              ? 'positive'
              : 'negative'
          }
        >
          <small>최고 5일 제외</small>
          <strong>
            {money(s5V04Staged.summary.pnlExcludingBest5Days, true)}
          </strong>
          <span>극단 수익일 의존성이 매우 큼</span>
        </div>
        <div>
          <small>조기 확인 포지션 실제 기대수익</small>
          <strong>
            {percent(
              s5V04StagedConfirmed?.expectedNetReturnPct ?? 0,
            )}
          </strong>
          <span>
            {s5V04StagedConfirmed?.count ?? 0}건 ·{' '}
            {money(s5V04StagedConfirmed?.totalPnl ?? 0, true)}
          </span>
        </div>
        <div className="negative">
          <small>09:30 미확인 포지션 실제 기대수익</small>
          <strong>
            {percent(s5V04StagedFailed?.expectedNetReturnPct ?? 0)}
          </strong>
          <span>
            {s5V04StagedFailed?.count ?? 0}건 ·{' '}
            {money(s5V04StagedFailed?.totalPnl ?? 0, true)}
          </span>
        </div>
        <div className="negative">
          <small>실패대금 지연 재진입 기대수익</small>
          <strong>
            {percent(s5V04StagedLate?.expectedNetReturnPct ?? 0)}
          </strong>
          <span>
            {s5V04StagedLate?.count ?? 0}건 ·{' '}
            {money(s5V04StagedLate?.totalPnl ?? 0, true)}
          </span>
        </div>
      </section>

      <section className="finding-strip">
        <article>
          <small>점진 익절 비중</small>
          <strong>10% → 20% → 30% → 40%</strong>
          <span>1.5·2·5·10배에서 누적 10·30·60·100%</span>
        </article>
        <article>
          <small>실패 중간 감축</small>
          <strong>0.15/0.20에서 절반</strong>
          <span>0.03/0.04 또는 09:30에 남은 수량 전량</span>
        </article>
        <article>
          <small>판정</small>
          <strong>기존 S5-v0.2 유지</strong>
          <span>원자료 불일치·비독립 설계·극단일 의존으로 미승격</span>
        </article>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S5-v0.4 기대값 목표 계좌곡선</h3>
            <p>
              손실 막대를 클릭하면 바스켓 안에서 가장 손실이 큰 실제
              BUY·SELL 캠페인을 표시합니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={s5V04Ev.daily}
          onLossDayClick={lossDayHandlers.strategyFiveV04Ev}
        />
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S5-v0.4 점진 청산 계좌곡선</h3>
            <p>
              전체·후반 손익과 함께 최고 수익일 제외 성과를 확인해야
              합니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={s5V04Staged.daily}
          onLossDayClick={lossDayHandlers.strategyFiveV04Staged}
        />
      </section>

      <div className="analysis-divider">
        <span>{strategyFiveV05.strategyVersion}</span>
        09:30 미확인 전량청산 · 재진입 완전 제거
      </div>

      <section className="strategy-comparison">
        <article className="strategy-result loss-card">
          <span>{strategyFiveV05.strategyVersion}</span>
          <h3>단순 무재진입</h3>
          <strong>{money(strategyFiveV05.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>승률</dt>
              <dd>{percent(strategyFiveV05.summary.winRatePct)}</dd>
            </div>
            <div>
              <dt>후반 손익</dt>
              <dd>{money(strategyFiveV05.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>요청 규칙만 적용</strong>
          <span>09:10 뒤 실제 0.40~1.20 바스켓 매수</span>
          <span>0.1 구간별 최대 500만원 균등 배분</span>
          <span>체결 후 09:29 완료봉까지 1.5×P0 확인</span>
          <span>미확인 잔량은 09:30 시가에 전량청산</span>
          <span>09:30 강제청산은 거래량 10% 제한 제외</span>
          <span>확인 계약은 3.907583×P0 기대값 목표</span>
          <span>실패대금·동일 계약 모두 재진입 없음</span>
        </div>
        <article className="strategy-result">
          <span>S5-v0.4-EV 대비</span>
          <h3>재진입 제거 효과</h3>
          <strong>
            {money(
              strategyFiveV05.summary.totalPnl -
                s5V04Ev.summary.totalPnl,
              true,
            )}
          </strong>
          <dl>
            <div>
              <dt>v0.4-EV</dt>
              <dd>{money(s5V04Ev.summary.totalPnl, true)}</dd>
            </div>
            <div>
              <dt>v0.5</dt>
              <dd>{money(strategyFiveV05.summary.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div className="negative">
          <small>전체 순손익</small>
          <strong>{money(strategyFiveV05.summary.totalPnl, true)}</strong>
          <span>종료 {money(strategyFiveV05.summary.endingCash)}</span>
        </div>
        <div>
          <small>수익 / 손실 / 승률</small>
          <strong>
            {strategyFiveV05.summary.profitableDays} /{' '}
            {strategyFiveV05.summary.losingDays} ·{' '}
            {percent(strategyFiveV05.summary.winRatePct)}
          </strong>
          <span>거래 {strategyFiveV05.summary.tradeDays}일</span>
        </div>
        <div
          className={
            strategyFiveV05.development.totalPnl >= 0
              ? 'positive'
              : 'negative'
          }
        >
          <small>1~4월 손익</small>
          <strong>
            {money(strategyFiveV05.development.totalPnl, true)}
          </strong>
          <span>독립 검증이 아닌 진단 구간</span>
        </div>
        <div className="negative">
          <small>5~8월 손익</small>
          <strong>
            {money(strategyFiveV05.validation.totalPnl, true)}
          </strong>
          <span>MDD {money(strategyFiveV05.summary.maxDrawdown)}</span>
        </div>
        <div className="positive">
          <small>1.5배 확인 포지션 순수익률</small>
          <strong>
            {percent(s5V05Confirmed?.expectedNetReturnPct ?? 0)}
          </strong>
          <span>
            {s5V05Confirmed?.count ?? 0}건 ·{' '}
            {money(s5V05Confirmed?.totalPnl ?? 0, true)}
          </span>
        </div>
        <div className="negative">
          <small>09:30 미확인 포지션 순수익률</small>
          <strong>{percent(s5V05Failed?.expectedNetReturnPct ?? 0)}</strong>
          <span>
            수익 {s5V05Failed?.profitableCount ?? 0}건 · 손실{' '}
            {s5V05Failed?.losingCount ?? 0}건
          </span>
        </div>
      </section>

      <section className="finding-strip">
        <article>
          <small>09:30 정확시각 강제청산</small>
          <strong>
            {strategyFiveV05.forcedExit.fullFillPositions +
              strategyFiveV05.forcedExit.noTradeZeroPositions}
            건
          </strong>
          <span>
            실제 체결 {strategyFiveV05.forcedExit.fullFillPositions}건 ·
            무거래 0원 {strategyFiveV05.forcedExit.noTradeZeroPositions}건
          </span>
        </article>
        <article>
          <small>극단일 의존</small>
          <strong>
            최고 5일 제외{' '}
            {money(strategyFiveV05.summary.pnlExcludingBest5Days, true)}
          </strong>
          <span>3.907583배는 사후 최고가 기반 기대값</span>
        </article>
        <article>
          <small>판정</small>
          <strong>단순형도 기각</strong>
          <span>전체·후반 음수, 재진입 제거로 손익 악화</span>
        </article>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S5-v0.5 무재진입 계좌곡선</h3>
            <p>
              파란 손실 막대를 클릭하면 P0·1.5배·3.907583배선과
              실제 BUY·SELL을 표시합니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyFiveV05.daily}
          onLossDayClick={lossDayHandlers.strategyFiveV05}
        />
      </section>

      <div className="analysis-divider">
        <span>{strategyFiveV06.strategyVersion}</span>
        1.5배 확인 계약 · 10배까지 전량 보유 로직 체크
      </div>

      <section className="strategy-comparison">
        <article className="strategy-result">
          <span>{strategyFiveV06.strategyVersion}</span>
          <h3>10배 전량 보유</h3>
          <strong>{money(strategyFiveV06.summary.totalPnl, true)}</strong>
          <dl>
            <div>
              <dt>승률</dt>
              <dd>{percent(strategyFiveV06.summary.winRatePct)}</dd>
            </div>
            <div>
              <dt>MDD</dt>
              <dd>{money(strategyFiveV06.summary.maxDrawdown)}</dd>
            </div>
          </dl>
        </article>
        <div className="strategy-change">
          <strong>v0.5에서 청산 목표만 변경</strong>
          <span>09:10 뒤 0.40~1.20 바스켓에 최대 500만원</span>
          <span>09:29까지 1.5×P0 미확인 시 09:30 전량청산</span>
          <span>1.5배 확인 시 중간매도 없이 10×P0까지 전량보유</span>
          <span>10배 미도달 잔량은 15:15 시간청산</span>
          <span>추가매수·재진입 없음</span>
        </div>
        <article className="strategy-result loss-card">
          <span>극단일 의존</span>
          <h3>최고 5일 제외</h3>
          <strong>
            {money(strategyFiveV06.summary.pnlExcludingBest5Days, true)}
          </strong>
          <dl>
            <div>
              <dt>최고 3일 제외</dt>
              <dd>
                {money(
                  strategyFiveV06.summary.pnlExcludingBest3Days,
                  true,
                )}
              </dd>
            </div>
            <div>
              <dt>5~8월</dt>
              <dd>{money(strategyFiveV06.validation.totalPnl, true)}</dd>
            </div>
          </dl>
        </article>
      </section>

      <section className="analysis-summary">
        <div className="positive">
          <small>전체 순손익</small>
          <strong>{money(strategyFiveV06.summary.totalPnl, true)}</strong>
          <span>종료 {money(strategyFiveV06.summary.endingCash)}</span>
        </div>
        <div>
          <small>수익 / 손실 / 승률</small>
          <strong>
            {strategyFiveV06.summary.profitableDays} /{' '}
            {strategyFiveV06.summary.losingDays} ·{' '}
            {percent(strategyFiveV06.summary.winRatePct)}
          </strong>
          <span>거래 {strategyFiveV06.summary.tradeDays}일</span>
        </div>
        <div className="positive">
          <small>1.5배 확인 포지션</small>
          <strong>
            {strategyFiveV06.confirmedOutcomes.positions}건
          </strong>
          <span>
            순수익률{' '}
            {percent(s5V06Confirmed?.expectedNetReturnPct ?? 0)}
          </span>
        </div>
        <div>
          <small>실제 10배 신호</small>
          <strong>
            {strategyFiveV06.confirmedOutcomes.reached10xSignalPositions}건
          </strong>
          <span>
            확인군의{' '}
            {percent(
              (strategyFiveV06.confirmedOutcomes
                .reached10xSignalPositions /
                Math.max(
                  strategyFiveV06.confirmedOutcomes.positions,
                  1,
                )) *
                100,
            )}
          </span>
        </div>
        <div>
          <small>10배 실제 매도체결</small>
          <strong>
            {strategyFiveV06.confirmedOutcomes.targetSaleFilledPositions}건
          </strong>
          <span>
            잔량 만기평가{' '}
            {
              strategyFiveV06.confirmedOutcomes
                .positionsWithExpiredQuantity
            }
            건
          </span>
        </div>
        <div className="negative">
          <small>v0.5 대비 손익</small>
          <strong>
            {money(
              strategyFiveV06.summary.totalPnl -
                strategyFiveV05.summary.totalPnl,
              true,
            )}
          </strong>
          <span>청산 목표 변경 효과만 비교</span>
        </div>
      </section>

      <section className="finding-strip">
        <article>
          <small>PPT 엄격 미상승군</small>
          <strong>
            {strategyFiveV06.pptClaim.strictUnconfirmedReached003}/
            {strategyFiveV06.pptClaim.strictUnconfirmed30m} ·{' '}
            {percent(
              strategyFiveV06.pptClaim
                .strictUnconfirmedReached003Pct,
            )}
          </strong>
          <span>0.03 도달이며 종가 0원이라는 뜻은 아님</span>
        </article>
        <article>
          <small>순서불명 포함 미상승군</small>
          <strong>
            {strategyFiveV06.pptClaim.combinedReached003}/
            {
              strategyFiveV06.pptClaim
                .combinedUnconfirmedIncludingAmbiguous
            }{' '}
            · {percent(strategyFiveV06.pptClaim.combinedReached003Pct)}
          </strong>
          <span>여기서 남은 값이 41건 · 약 5.97%</span>
        </article>
        <article>
          <small>0.03 미도달 41건</small>
          <strong>
            10배 이상 {strategyFiveV06.pptClaim.non003Reached10x}건 ·{' '}
            {percent(strategyFiveV06.pptClaim.non003Reached10xPct)}
          </strong>
          <span>41건 전체가 10배가 아니라 33건</span>
        </article>
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S5-v0.6 10배 전량보유 계좌곡선</h3>
            <p>
              파란 손실 막대를 클릭하면 P0·1.5배·10배선과 실제
              BUY·SELL 체결을 표시합니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyFiveV06.daily}
          onLossDayClick={lossDayHandlers.strategyFiveV06}
        />
      </section>

      <section className="analysis-summary strategy-two-summary">
        <div className="positive">
          <small>S2-v0.2 누적 순손익</small>
          <strong>{money(strategyTwoImproved.summary.totalPnl, true)}</strong>
          <span>종료 {money(strategyTwoImproved.summary.endingCash)}</span>
        </div>
        <div>
          <small>수익/손실일 · 승률</small>
          <strong>
            {strategyTwoImproved.summary.profitableDays} /{' '}
            {strategyTwoImproved.summary.losingDays} ·{' '}
            {winRate(
              strategyTwoImproved.summary.profitableDays,
              strategyTwoImproved.summary.tradeDays,
            )}
          </strong>
          <span>거래 {strategyTwoImproved.summary.tradeDays}일</span>
        </div>
        <div>
          <small>개발 2025-10~2026-04</small>
          <strong>
            {money(strategyTwoImproved.development.totalPnl, true)}
          </strong>
          <span>
            최고 5일 제외{' '}
            {money(strategyTwoImproved.development.pnlExcludingBest5Days)}
          </span>
        </div>
        <div className="positive">
          <small>후반 2026-05~08</small>
          <strong>
            {money(strategyTwoImproved.validation.totalPnl, true)}
          </strong>
          <span>
            최고 3일 제외{' '}
            {money(
              strategyTwoImproved.validation.pnlExcludingBest3Days,
              true,
            )}
          </span>
        </div>
        <div>
          <small>탐색/최대 원금</small>
          <strong>
            {money(strategyTwoImproved.rules.probe_budget)} /{' '}
            {money(strategyTwoImproved.rules.daily_principal_limit)}
          </strong>
          <span>확인된 날만 증액</span>
        </div>
        <div>
          <small>미청산 잔량</small>
          <strong>{strategyTwoImproved.summary.expiryResidualDays}일</strong>
          <span>
            {strategyTwoImproved.summary.expiredContracts}계약 0원 평가
          </span>
        </div>
      </section>

      <section className="analysis-equity strategy-two-equity">
        <div className="analysis-section-header">
          <div>
            <h3>S2-v0.2 계좌곡선</h3>
            <p>
              후반 구간{' '}
              {money(strategyTwoImproved.validation.totalPnl, true)}, 최고
              수익 3일 제외 후에도{' '}
              {money(
                strategyTwoImproved.validation.pnlExcludingBest3Days,
                true,
              )}
              입니다. 다만 독립 신규 만기일 전진검증 전이라 최종 전략은
              아닙니다.
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={strategyTwoImproved.daily}
          onLossDayClick={lossDayHandlers.strategyTwo}
        />
      </section>

      <div
        id="strategy-1-section"
        className="analysis-divider strategy-anchor"
      >
        <span>{data.strategyVersion}</span>
        기존 전략의 손실 구조
      </div>

      <section className="analysis-summary">
        <div className={summary.totalPnl >= 0 ? 'positive' : 'negative'}>
          <small>누적 순손익</small>
          <strong>{money(summary.totalPnl, true)}</strong>
          <span>종료 {money(summary.endingCash)}</span>
        </div>
        <div>
          <small>수익/손실일 · 승률</small>
          <strong>
            {summary.profitableDays} / {summary.losingDays} ·{' '}
            {winRate(summary.profitableDays, summary.tradeDays)}
          </strong>
          <span>거래 {summary.tradeDays}일</span>
        </div>
        <div>
          <small>최대 낙폭</small>
          <strong>{money(summary.maxDrawdown)}</strong>
          <span>최악 하루 {money(summary.minimumDayPnl)}</span>
        </div>
        <div>
          <small>최고 5일 제외</small>
          <strong>{money(summary.pnlExcludingBest5Days)}</strong>
          <span>극단 수익일 의존 확인</span>
        </div>
        <div>
          <small>고변동성 거래</small>
          <strong>
            {summary.highVolatilityDays}/{summary.expiryDays}일
          </strong>
          <span>VIX 직전 종가 30 이상</span>
        </div>
        <div>
          <small>캠페인</small>
          <strong>{summary.totalCampaigns}회</strong>
          <span>수수료 {money(summary.totalFees)}</span>
        </div>
      </section>

      <section className="finding-strip">
        {findings.map((finding) => (
          <article key={finding.title}>
            <small>{finding.title}</small>
            <strong>{finding.value}</strong>
            <span>{finding.detail}</span>
          </article>
        ))}
      </section>

      <section className="analysis-equity">
        <div className="analysis-section-header">
          <div>
            <h3>전략 1 계좌곡선과 만기일 손익</h3>
            <p>
              손실 {summary.losingDays}일 · 무거래 {summary.noTradeDays}일 ·
              미청산 잔량 {summary.expiredContracts}계약
            </p>
          </div>
        </div>
        <BacktestEquityChart
          daily={data.daily}
          onLossDayClick={lossDayHandlers.strategyOne}
        />
      </section>

      <section className="loss-grid">
        <LossBreakdown
          title="손실 청산 사유"
          subtitle="손실 캠페인의 청산 사유별 합계"
          rows={lossAnalysis.byExitReason}
        />
        <LossBreakdown
          title="분할진입 단계"
          subtitle="최종 진입 단계별 손실 규모"
          rows={lossAnalysis.byTrancheCount}
        />
        <LossBreakdown
          title="진입 시각"
          subtitle="첫 체결 시각별 손실 규모"
          rows={lossAnalysis.byEntryTime}
        />
        <LossBreakdown
          title="변동성 구간"
          subtitle="직전 변동성지수 종가 구간"
          rows={lossAnalysis.byVix}
        />
        <LossBreakdown
          title="콜·풋 방향"
          subtitle="손실 캠페인의 방향별 합계"
          rows={lossAnalysis.byCallPut}
        />
        <LossBreakdown
          title="월별 손실"
          subtitle="손실 캠페인만 합산한 월별 분포"
          rows={lossAnalysis.byMonth}
        />
      </section>

      <section className="exit-overview">
        <div className="analysis-section-header">
          <div>
            <h3>전체 청산 사유</h3>
            <p>수익 캠페인을 포함해 어떤 조건이 자주 포지션을 끝냈는지 확인</p>
          </div>
        </div>
        <div className="table-scroll">
          <table className="analysis-table">
            <thead>
              <tr>
                <th>청산 사유</th>
                <th>횟수</th>
                <th>수익/손실</th>
                <th>합계손익</th>
                <th>평균손익</th>
              </tr>
            </thead>
            <tbody>
              {data.exitReasonOverview.map((row) => (
                <tr key={row.reason}>
                  <td>{labelForGroup(row.reason)}</td>
                  <td>{row.count}</td>
                  <td>
                    {row.profitableCount}/{row.losingCount}
                  </td>
                  <td className={row.totalPnl >= 0 ? 'gain' : 'loss'}>
                    {money(row.totalPnl, true)}
                  </td>
                  <td>{money(row.averagePnl, true)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="worst-campaigns">
        <div className="analysis-section-header">
          <div>
            <h3>최악 손실 캠페인</h3>
            <p>손실이 큰 순서 15건 · MFE는 진입 후 최대 유리폭</p>
          </div>
        </div>
        <div className="table-scroll">
          <table className="analysis-table wide">
            <thead>
              <tr>
                <th>날짜</th>
                <th>방향</th>
                <th>진입/청산</th>
                <th>단계</th>
                <th>매수원금</th>
                <th>MFE/MAE</th>
                <th>청산</th>
                <th>손익</th>
              </tr>
            </thead>
            <tbody>
              {data.worstCampaigns.map((row) => (
                <tr key={`${row.date}-${row.campaign}`}>
                  <td>
                    <button
                      type="button"
                      className="loss-date-link"
                      onClick={() =>
                        inspectLossDate(
                          'S1-v0.1',
                          row.date,
                          row.code,
                          row.campaign,
                        )
                      }
                    >
                      {dateLabel(row.date)}
                    </button>
                  </td>
                  <td>{row.callPut}</td>
                  <td>
                    {minuteLabel(row.entryMinute)} /{' '}
                    {minuteLabel(row.exitMinute)}
                  </td>
                  <td>{row.trancheCount}</td>
                  <td>{money(row.buyPrincipal)}</td>
                  <td>
                    {row.mfePct.toFixed(1)}% / {row.maePct.toFixed(1)}%
                  </td>
                  <td>{labelForGroup(row.exitReason)}</td>
                  <td className="loss">{money(row.pnl)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="next-strategies">
        <div className="analysis-section-header">
          <div>
            <h3>다음 비교 전략</h3>
            <p>전략 1의 손실 원인을 한 요소씩 분리해서 확인</p>
          </div>
        </div>
        <div>
          {data.nextStrategies.map((strategy) => (
            <article key={strategy.id}>
              <span>{strategy.id}</span>
              <h4>{strategy.name}</h4>
              <p>{strategy.purpose}</p>
            </article>
          ))}
        </div>
        <small>{data.limitations.join(' ')}</small>
      </section>
    </div>
  )
}
