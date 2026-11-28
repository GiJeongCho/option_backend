import { useEffect, useMemo, useState } from 'react'
import type { OptionContract } from '../types'

export type ContractView = 'chain' | 'low-put'

interface OptionChainPickerProps {
  contracts: OptionContract[]
  selectedCode: string
  loading: boolean
  view: ContractView
  onSelect: (code: string) => void
}

function premium(value: number) {
  return value.toLocaleString('ko-KR', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

function groupKey(contract: OptionContract) {
  return `${contract.productKind}|${contract.series}`
}

function groupLabel(contract: OptionContract) {
  return `${contract.productKind === 'MONDAY' ? '월요일' : '목요일'} · ${contract.series}`
}

export function OptionChainPicker({
  contracts,
  selectedCode,
  loading,
  view,
  onSelect,
}: OptionChainPickerProps) {
  const groups = useMemo(() => {
    const result = new Map<
      string,
      { label: string; contracts: OptionContract[] }
    >()
    for (const contract of contracts) {
      const key = groupKey(contract)
      const current = result.get(key) ?? {
        label: groupLabel(contract),
        contracts: [],
      }
      current.contracts.push(contract)
      result.set(key, current)
    }
    return [...result.entries()].sort((left, right) =>
      left[0].localeCompare(right[0]),
    )
  }, [contracts])

  const selectedContract = contracts.find(
    (contract) => contract.code === selectedCode,
  )
  const preferredGroup = selectedContract
    ? groupKey(selectedContract)
    : groups[0]?.[0] ?? ''
  const [selectedGroup, setSelectedGroup] = useState(preferredGroup)

  useEffect(() => {
    if (groups.some(([key]) => key === selectedGroup)) return
    // 날짜·필터 변경 후 유효한 첫 만기 그룹으로 동기화한다.
    // oxlint-disable-next-line react/set-state-in-effect
    setSelectedGroup(preferredGroup)
  }, [groups, preferredGroup, selectedGroup])

  const chainRows = useMemo(() => {
    const selected = groups.find(([key]) => key === selectedGroup)
    const byStrike = new Map<
      number,
      { call?: OptionContract; put?: OptionContract }
    >()
    for (const contract of selected?.[1].contracts ?? []) {
      const row = byStrike.get(contract.strike) ?? {}
      if (contract.callPut === 'CALL') row.call = contract
      else row.put = contract
      byStrike.set(contract.strike, row)
    }
    return [...byStrike.entries()].sort(
      ([leftStrike], [rightStrike]) => leftStrike - rightStrike,
    )
  }, [groups, selectedGroup])

  const lowPuts = useMemo(
    () =>
      contracts
        .filter((contract) => contract.callPut === 'PUT')
        .sort(
          (left, right) =>
            Math.abs(left.firstOpen) - Math.abs(right.firstOpen) ||
            right.totalVolume - left.totalVolume ||
            left.strike - right.strike,
        )
        .slice(0, 40),
    [contracts],
  )

  if (loading) {
    return <section className="option-chain-card loading">옵션 체인 조회 중…</section>
  }
  if (contracts.length === 0) {
    return (
      <section className="option-chain-card empty">
        현재 필터에 맞는 옵션 종목이 없습니다.
      </section>
    )
  }

  if (view === 'low-put') {
    return (
      <section className="option-chain-card">
        <div className="option-chain-header">
          <div>
            <span className="card-kicker">LOW PREMIUM PUT FINDER</span>
            <h2>첫 거래 시가가 0에 가까운 풋옵션</h2>
            <p>
              원본의 첫 거래 분봉 시가가 낮은 순 · 실제 매수타점은 차트
              신호 시각에서 확인합니다.
            </p>
          </div>
          <div className="chain-legend">
            <span>첫 시가·시각</span>
            <span>장중 저가</span>
            <span>거래량</span>
          </div>
        </div>
        <div className="low-put-grid">
          {lowPuts.map((contract) => (
            <button
              className={selectedCode === contract.code ? 'selected' : ''}
              key={contract.code}
              onClick={() => onSelect(contract.code)}
              type="button"
            >
              <span>
                {contract.productKind === 'MONDAY' ? '월' : '목'} ·{' '}
                {contract.series}
              </span>
              <strong>{contract.strike.toLocaleString('ko-KR')} 풋</strong>
              <div>
                <b>{premium(contract.firstOpen)}</b>
                <small>{contract.firstTime}</small>
                <small>저 {premium(contract.minLow)}</small>
                <small>량 {contract.totalVolume.toLocaleString('ko-KR')}</small>
              </div>
            </button>
          ))}
        </div>
      </section>
    )
  }

  return (
    <section className="option-chain-card">
      <div className="option-chain-header">
        <div>
          <span className="card-kicker">HTS OPTION CHAIN</span>
          <h2>콜 · 행사가 · 풋</h2>
          <p>양쪽 첫 거래 시가·시각과 거래량을 같은 행에서 비교합니다.</p>
        </div>
        <label>
          <span>만기 시리즈</span>
          <select
            value={selectedGroup}
            onChange={(event) => setSelectedGroup(event.target.value)}
          >
            {groups.map(([key, group]) => (
              <option key={key} value={key}>
                {group.label}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="chain-table-scroll">
        <div className="option-chain-table">
          <div className="chain-table-head">
            <span>콜 첫 시가 · 시각 · 저가 · 거래량</span>
            <strong>행사가</strong>
            <span>풋 첫 시가 · 시각 · 저가 · 거래량</span>
          </div>
          {chainRows.map(([strike, row]) => (
            <div className="chain-row" key={strike}>
              {row.call ? (
                <button
                  className={selectedCode === row.call.code ? 'selected' : ''}
                  onClick={() => onSelect(row.call!.code)}
                  type="button"
                >
                  <b>{premium(row.call.firstOpen)}</b>
                  <small>{row.call.firstTime}</small>
                  <small>저 {premium(row.call.minLow)}</small>
                  <small>
                    {row.call.totalVolume.toLocaleString('ko-KR')}
                  </small>
                </button>
              ) : (
                <span className="empty-side">—</span>
              )}
              <strong>{strike.toLocaleString('ko-KR')}</strong>
              {row.put ? (
                <button
                  className={selectedCode === row.put.code ? 'selected' : ''}
                  onClick={() => onSelect(row.put!.code)}
                  type="button"
                >
                  <b>{premium(row.put.firstOpen)}</b>
                  <small>{row.put.firstTime}</small>
                  <small>저 {premium(row.put.minLow)}</small>
                  <small>{row.put.totalVolume.toLocaleString('ko-KR')}</small>
                </button>
              ) : (
                <span className="empty-side">—</span>
              )}
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}
