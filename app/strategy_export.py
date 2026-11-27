"""Create filtered research workbooks from the same records served to charts."""
from collections import defaultdict
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .strategy_analysis_service import StrategyAnalysisService


def time_label(value):
    return f"{int(value)//100:02d}:{int(value)%100:02d}" if value else ""


def reason(trade, record):
    signal = record.get("pairSignal") or {}
    label = trade["reason"]
    if trade["side"] == "BUY":
        branch = "P0 아래 진입" if label == "PAIR_ENTRY_BELOW_P0" else "갭보정 MA120 돌파 진입"
        detail = (f"반대 짝 {signal.get('code')}의 {time_label(signal.get('minute'))} 종가가 "
                  f"P0 {signal.get('p0')}의 절반 이하로 내려와 방향 신호 발생. "
                  f"매수 후보 P0 {signal.get('ownP0')}, 신호 당시 종가 {signal.get('decisionClose')}. ")
        detail += "P0 아래이므로 다음 실제 분봉부터 주문." if label == "PAIR_ENTRY_BELOW_P0" else f"갭보정 MA120 돌파 {time_label(signal.get('ma120CrossMinute'))} 확인 후 다음 실제 분봉부터 주문."
        detail += " 거래량 최대 10%, 시가에 한 틱을 더해 분할 매수. 수량은 원금 기준, 체결 뒤 수수료 차감."
        return branch, detail
    if label.startswith("TARGET_"):
        multiple = int(label.split('_')[1].removesuffix('X'))
        return f"{multiple}배 익절", f"실제 매수가의 {multiple}배 목표보다 고가가 한 틱 더 높아 발동. 목표가와 발동 봉 시가 중 높은 가격으로 청산."
    if label == "STOP_P0_0991":
        return "P0×9.91% 손절", "실제 매수가가 P0 이상인 체결. 저가가 손절선에 닿아 손절선·시가·고가 중 최솟값으로 청산."
    return "마지막 실제 종가 청산", "익절 또는 적용 가능한 손절이 발생하지 않아 마지막 실제 거래 분봉 종가로 청산."


def build_strategy_workbook(service: StrategyAnalysisService, versions, year=None, start_date=None, end_date=None):
    versions = list(dict.fromkeys(versions))
    if not versions or len(versions) > 50:
        raise ValueError("다운로드할 전략을 선택하세요.")
    # Validate every version before building a partial workbook.
    if any(version not in service._trade_sources() for version in versions):
        raise ValueError("등록되지 않은 전략은 다운로드할 수 없습니다.")
    book = Workbook()
    summary = book.active
    summary.title = "성과 요약"
    summary.append(["전략", "전략명", "시작일", "종료일", "기준금(원)", "순손익(원)", "수익률(%)", "일별 승률(%)", "MDD(%)", "평균 거래일 손익(원)", "거래일", "평가일", "제외일"])
    annual = book.create_sheet("연도별 성과")
    annual.append(["전략", "연도", "순손익(원)", "수익률(%)", "거래일", "승리일", "일별 승률(%)"])
    daily_sheet = book.create_sheet("일별 손익")
    daily_sheet.append(["전략", "거래일", "일초 잔액(원)", "일말 잔액(원)", "순손익(원)", "거래 여부"])
    trades = book.create_sheet("진입 청산 내역")
    trades.append(["전략", "거래일", "종목코드", "콜풋", "구분", "실제 시각", "가격", "수량", "원금(원)", "수수료(원)", "현금흐름(원)", "실현손익(원)", "실현수익률(%)", "사유", "자세히", "체결연결ID", "본종목P0", "본종목P0확정시각", "반대 짝", "반대P0", "반토막신호시각", "신호 당시 반대 종가", "신호 당시 본종목 종가", "MA120돌파시각", "돌파 당시 종가", "갭보정MA120", "주문가능시각", "손절정책", "손절가격", "원본매수파일", "원본매수행", "원본매도파일", "원본매도행", "당일주문순서", "주문전예산", "주문후예산"])
    excluded = book.create_sheet("계산 제외일")
    excluded.append(["전략", "거래일", "사유"])
    for version in versions:
        detail = service.strategy_version_detail(version, year, start_date, end_date)
        s = detail["summary"]
        availability = detail.get("dataAvailability") or {}
        summary.append([version, detail["strategyLabel"], s["period"]["start"], s["period"]["end"], s["initialCash"], s["totalPnl"], s["totalReturnPct"], s["winRatePct"], s["maxDrawdownPct"], s["averageTradeDayPnl"], s["tradeDays"], s["expiryDays"], availability.get("excludedDays", 0)])
        dates = {row["date"] for row in detail["daily"]}
        years = defaultdict(list)
        for row in detail["daily"]:
            years[row["date"][:4]].append(row)
            daily_sheet.append([version, datetime.strptime(row["date"], "%Y%m%d"), row["startCash"], row["endCash"], row["pnl"], "매매" if row["tradeDay"] else "무거래"])
        for y, rows in sorted(years.items(), reverse=True):
            pnl = sum(row["pnl"] for row in rows)
            n = sum(row["tradeDay"] for row in rows)
            wins = sum(row["tradeDay"] and row["pnl"] > 0 for row in rows)
            annual.append([version, int(y), pnl, pnl/s["initialCash"]*100, n, wins, wins/n*100 if n else None])
        for row in availability.get("excluded", []):
            excluded.append([version, datetime.strptime(row["date"], "%Y%m%d"), "직전 거래일 동일 종목 MA120 자료 부족" if row["reason"] == "missing_prior_for_ma" else row["reason"]])
        for record in sorted(service.strategy_trade_records(version, False)["records"], key=lambda r:(r["date"],r["code"])):
            if record["date"] not in dates: continue
            p = record.get("pairSignal") or {}
            for trade in record["trades"]:
                x = trade.get("executionContext") or {}
                short, detail_text = reason(trade, record)
                trades.append([version, datetime.strptime(record["date"], "%Y%m%d"), record["code"], record["callPut"], "진입(매수)" if trade["side"] == "BUY" else "청산(매도)", time_label(trade["minute"]), trade["price"], trade["quantity"], trade["principal"], trade["fee"], trade["cashFlow"], trade.get("realizedPnl"), trade.get("realizedReturnPct"), short, detail_text, trade.get("executionId"), p.get("ownP0"), time_label(p.get("ownP0Minute")), p.get("code"), p.get("p0"), time_label(p.get("minute")), p.get("close"), p.get("decisionClose"), time_label(p.get("ma120CrossMinute")), p.get("ma120CrossClose"), p.get("ma120CrossValue"), time_label(p.get("orderReadyMinute")), "가격 손절 없음" if trade.get("stopPolicy") == "NO_PRICE_STOP" else "P0×9.91%", trade.get("stopPrice"), x.get("sourceBuyFile"), x.get("sourceBuyRow"), x.get("sourceSellFile"), x.get("sourceSellRow"), x.get("orderSequence"), x.get("budgetBefore"), x.get("budgetAfter")])
    for sheet in book:
        sheet.freeze_panes = "C2" if sheet == trades else "A2"
        sheet.auto_filter.ref = sheet.dimensions
        sheet.row_dimensions[1].height = 30
        for cell in sheet[1]:
            cell.fill = PatternFill("solid", fgColor="243B53")
            cell.font = Font(color="FFFFFF", bold=True)
            cell.alignment = Alignment(vertical="center")
        for index, column in enumerate(sheet.columns, 1):
            title = str(sheet.cell(1,index).value)
            sheet.column_dimensions[get_column_letter(index)].width = 68 if title == "자세히" else 34 if "파일" in title or title == "체결연결ID" else 21 if "종목" in title or "전략명" == title else 18
            for cell in list(column)[1:]:
                if isinstance(cell.value, datetime): cell.number_format = "yyyy-mm-dd"
                elif isinstance(cell.value, (int, float)):
                    cell.number_format = '#,##0.00;[Red]-#,##0.00' if '(%)' in title else '#,##0.####;[Red]-#,##0.####'
                if title == "자세히": cell.alignment = Alignment(wrap_text=True, vertical="top")
    note = book.create_sheet("계산 안내")
    note.append(["항목", "설명"])
    note.append(["수익률", "순손익 ÷ 기준금 2,000만원 × 100. 매일 500만원 매수 예산을 공급하는 규칙 비교이며 계좌 잔고 제약과 다릅니다."])
    note.append(["실현손익", "진입 행은 공란, 청산 행에 해당 매수 건의 왕복 수수료 포함 순손익을 기록합니다."])
    note.append(["기간", "화면에서 선택한 연도·시작일·종료일의 교집합. 연도별 수익률의 분모도 동일한 기준금입니다."])
    note.append(["원자료", "확인된 기존 만기표 사용. 계산 제외일은 무거래일로 처리하지 않습니다."])
    note.column_dimensions['A'].width = 18
    note.column_dimensions['B'].width = 115
    for row in note:
        row[1].alignment = Alignment(wrap_text=True)
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()
