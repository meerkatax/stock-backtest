from dataclasses import dataclass
from datetime import date, timedelta
import hmac
from typing import Optional

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import yfinance as yf


st.set_page_config(
    page_title="한·미 주식 백테스트",
    page_icon="📈",
    layout="centered",
)

# 비밀번호 잠금을 쓰려면 True로 변경 후 Streamlit Secrets에 APP_PASSWORD 등록
ENABLE_PASSWORD = False


def require_password() -> None:
    if not ENABLE_PASSWORD or st.session_state.get("authenticated", False):
        return

    try:
        expected_pw = str(st.secrets["APP_PASSWORD"])
    except Exception:
        st.error("Secrets에 APP_PASSWORD가 설정되지 않았습니다. Settings → Secrets에 등록해 주세요.")
        st.stop()

    st.title("🔒 백테스트 앱 로그인")
    with st.form("login_form"):
        entered_pw = st.text_input("비밀번호", type="password", placeholder="비밀번호 입력")
        submitted = st.form_submit_button("접속하기", type="primary", use_container_width=True)

    if submitted:
        if hmac.compare_digest(entered_pw, expected_pw):
            st.session_state["authenticated"] = True
            st.rerun()
        else:
            st.error("비밀번호가 올바르지 않습니다.")
    st.stop()


require_password()

KR_ETF_PREFIXES = (
    "KODEX ", "TIGER ", "ACE ", "RISE ", "KBSTAR ", "SOL ",
    "HANARO ", "PLUS ", "ARIRANG ", "KOSEF ", "KIWOOM ",
    "TIMEFOLIO ", "WON ", "KOACT ", "1Q ", "UNICORN ",
    "VITA ", "FOCUS ", "TREX ", "마이티 ", "히어로즈 ", "파워 ", "에셋플러스 ",
)

US_EXCHANGE_CODES = {
    "NMS", "NYQ", "NGM", "NCM", "PCX", "ASE", "BTS", "NAS", "NYS", "BATS", "CBO",
}


@dataclass
class StockCandidate:
    name: str
    yf_symbol: str
    market: str          # "KR_KOSPI", "KR_KOSDAQ", "US"
    display_market: str
    is_etf: bool = False

    @property
    def currency(self) -> str:
        return "KRW" if self.market.startswith("KR") else "USD"

    @property
    def display_label(self) -> str:
        etf_tag = " · ETF" if self.is_etf else ""
        return f"{self.name} | {self.yf_symbol} ({self.display_market}{etf_tag})"


@dataclass
class PriceCheck:
    target_date: date
    input_price: float
    open_price: float
    high_price: float
    low_price: float
    close_price: float
    is_valid: bool
    range_position_pct: Optional[float]


@dataclass
class BacktestResult:
    name: str
    symbol: str
    market: str
    currency: str
    quantity: float
    buy_check: PriceCheck
    sell_check: PriceCheck
    holding_days: int
    buy_gross: float
    buy_fee: float
    total_cost: float
    sell_gross: float
    sell_fee: float
    sell_tax: float
    sell_tax_rate: float
    net_proceeds: float
    gross_profit: float
    gross_return_pct: float
    net_profit: float
    net_return_pct: float
    warnings: list[str]
    history_df: pd.DataFrame
    strict_mode: bool


# ---------------- 숫자 쉼표 파싱/포맷 유틸 ----------------
def parse_number_text(raw: str) -> Optional[float]:
    cleaned = str(raw).replace(",", "").replace(" ", "").strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def format_price_text(val: float, currency: str) -> str:
    if currency == "KRW":
        return f"{val:,.0f}" if float(val).is_integer() else f"{val:,.2f}"
    return f"{val:,.2f}"


def format_qty_text(val: float) -> str:
    if float(val).is_integer():
        return f"{val:,.0f}"
    return f"{val:,.4f}".rstrip("0").rstrip(".")


def on_price_change(state_key: str) -> None:
    currency = st.session_state["selected_stock"].currency
    val = parse_number_text(st.session_state.get(state_key, ""))
    if val is not None and val > 0:
        st.session_state[state_key] = format_price_text(val, currency)


def on_qty_change(state_key: str) -> None:
    val = parse_number_text(st.session_state.get(state_key, ""))
    if val is not None and val > 0:
        st.session_state[state_key] = format_qty_text(val)


def is_korean_etf_name(name: str) -> bool:
    upper = name.strip().upper()
    return upper.startswith(KR_ETF_PREFIXES) or "ETF" in upper or "ETN" in upper


# ---------------- 종목 검색 ----------------
@st.cache_data(ttl=3600, show_spinner=False)
def search_naver_stocks(query: str) -> list[StockCandidate]:
    results: list[StockCandidate] = []
    try:
        resp = requests.get(
            "https://ac.stock.naver.com/ac",
            params={"q": query, "target": "stock"},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5,
        )
        resp.raise_for_status()
        items = resp.json().get("items", [])
    except Exception:
        return results

    for item in items:
        code = str(item.get("code", "")).strip().upper()
        name = str(item.get("name", "")).strip()
        type_code = str(item.get("typeCode", "")).strip().upper()
        nation = str(item.get("nationCode", "")).strip().upper()
        if not code or not name:
            continue

        if (nation == "KOR" or type_code in ("KOSPI", "KOSDAQ")) and code.isdigit() and len(code) == 6:
            if type_code == "KOSPI":
                yf_sym, market, disp_mkt = f"{code}.KS", "KR_KOSPI", "코스피"
            elif type_code == "KOSDAQ":
                yf_sym, market, disp_mkt = f"{code}.KQ", "KR_KOSDAQ", "코스닥"
            else:
                continue
            results.append(
                StockCandidate(
                    name=name,
                    yf_symbol=yf_sym,
                    market=market,
                    display_market=disp_mkt,
                    is_etf=is_korean_etf_name(name),
                )
            )
        elif nation == "USA" or type_code in ("NASDAQ", "NYSE", "AMEX"):
            yf_sym = code.replace(".", "-")
            results.append(
                StockCandidate(
                    name=name,
                    yf_symbol=yf_sym,
                    market="US",
                    display_market=type_code or "US",
                    is_etf=False,
                )
            )
    return results


@st.cache_data(ttl=3600, show_spinner=False)
def search_yahoo_stocks(query: str) -> list[StockCandidate]:
    results: list[StockCandidate] = []
    try:
        search_obj = yf.Search(query, max_results=10)
        quotes = getattr(search_obj, "quotes", []) or []
    except Exception:
        return results

    for q in quotes:
        quote_type = str(q.get("quoteType", "")).upper()
        if quote_type not in ("EQUITY", "ETF"):
            continue
        symbol = str(q.get("symbol", "")).strip().upper()
        exchange = str(q.get("exchange", "")).strip().upper()
        name = str(q.get("shortname") or q.get("longname") or symbol).strip()
        if not symbol:
            continue
        is_etf = quote_type == "ETF"

        if symbol.endswith(".KS") or exchange == "KSC":
            yf_sym = symbol if symbol.endswith(".KS") else f"{symbol}.KS"
            results.append(
                StockCandidate(name, yf_sym, "KR_KOSPI", "코스피", is_etf or is_korean_etf_name(name))
            )
        elif symbol.endswith(".KQ") or exchange == "KOE":
            yf_sym = symbol if symbol.endswith(".KQ") else f"{symbol}.KQ"
            results.append(
                StockCandidate(name, yf_sym, "KR_KOSDAQ", "코스닥", is_etf or is_korean_etf_name(name))
            )
        elif exchange in US_EXCHANGE_CODES or "." not in symbol:
            results.append(StockCandidate(name, symbol, "US", exchange or "US", is_etf))
    return results


@st.cache_data(ttl=3600, show_spinner=False)
def search_stocks(query: str) -> list[StockCandidate]:
    q = query.strip()
    if not q:
        return []
    merged: list[StockCandidate] = []
    seen: set[str] = set()
    for c in search_naver_stocks(q) + search_yahoo_stocks(q):
        if c.yf_symbol not in seen:
            seen.add(c.yf_symbol)
            merged.append(c)
    return merged[:15]


@st.cache_data(ttl=86400, show_spinner=False)
def resolve_manual_ticker(ticker: str, ref_date: date) -> StockCandidate:
    t = ticker.strip().upper()
    if t.endswith(".KS"):
        return StockCandidate(t, t, "KR_KOSPI", "코스피")
    if t.endswith(".KQ"):
        return StockCandidate(t, t, "KR_KOSDAQ", "코스닥")
    if t.isdigit() and len(t) == 6:
        start = (ref_date - timedelta(days=15)).strftime("%Y-%m-%d")
        end = (ref_date + timedelta(days=15)).strftime("%Y-%m-%d")
        for suffix, market, disp in [(".KS", "KR_KOSPI", "코스피"), (".KQ", "KR_KOSDAQ", "코스닥")]:
            candidate = f"{t}{suffix}"
            df = yf.Ticker(candidate).history(start=start, end=end, auto_adjust=False)
            if not df.empty or not yf.Ticker(candidate).history(period="1mo", auto_adjust=False).empty:
                return StockCandidate(candidate, candidate, market, disp)
        raise ValueError(f"종목코드 '{ticker}'를 코스피(.KS)·코스닥(.KQ)에서 찾지 못했습니다.")
    yf_sym = t.replace(".", "-")
    return StockCandidate(yf_sym, yf_sym, "US", "US")


# ---------------- 시세 조회 (일봉 / 10분봉) ----------------
@st.cache_data(ttl=3600, show_spinner=False)
def fetch_daily_history(yf_symbol: str, start_dt: date, end_dt: date) -> pd.DataFrame:
    df = yf.Ticker(yf_symbol).history(
        start=start_dt.strftime("%Y-%m-%d"),
        end=end_dt.strftime("%Y-%m-%d"),
        auto_adjust=False,
        actions=True,
    )
    if df.empty:
        return df
    df = df.copy()
    df["trade_date"] = df.index.date
    return df


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_10m_history(yf_symbol: str, start_dt: date, end_dt: date) -> pd.DataFrame:
    """5분봉 시세를 조회한 뒤 10분봉(KRX 09:00~, US 09:30~ 정렬)으로 리샘플링합니다."""
    df_5m = yf.Ticker(yf_symbol).history(
        start=start_dt.strftime("%Y-%m-%d"),
        end=end_dt.strftime("%Y-%m-%d"),
        interval="5m",
        auto_adjust=False,
        prepost=False,
    )
    if df_5m.empty:
        return df_5m

    ohlcv = (
        df_5m.resample("10min", label="left", closed="left")
        .agg(
            {
                "Open": "first",
                "High": "max",
                "Low": "min",
                "Close": "last",
                "Volume": "sum",
            }
        )
        .dropna(subset=["Open", "High", "Low", "Close"])
    )
    if ohlcv.empty:
        return ohlcv
    ohlcv = ohlcv.copy()
    ohlcv["trade_date"] = ohlcv.index.date
    ohlcv["time_str"] = ohlcv.index.strftime("%m-%d %H:%M")
    return ohlcv


def get_kr_transaction_tax_rate(sell_date: date, market: str, is_etf: bool = False) -> float:
    if market == "US" or is_etf:
        return 0.0
    if sell_date >= date(2025, 12, 29):
        return 0.0020
    if sell_date >= date(2025, 1, 1):
        return 0.0015
    if sell_date >= date(2024, 1, 1):
        return 0.0018
    if sell_date >= date(2023, 1, 1):
        return 0.0020
    if sell_date >= date(2021, 1, 1):
        return 0.0023
    return 0.0025


def validate_bar(df: pd.DataFrame, target_date: date, input_price: float, yf_symbol: str) -> PriceCheck:
    row = df[df["trade_date"] == target_date]
    if row.empty:
        available_dates = sorted(df["trade_date"].unique())
        prev_dates = [d for d in available_dates if d < target_date]
        next_dates = [d for d in available_dates if d > target_date]
        prev_str = str(prev_dates[-1]) if prev_dates else "없음"
        next_str = str(next_dates[0]) if next_dates else "없음"
        raise ValueError(
            f"[{yf_symbol}] {target_date}은(는) 휴장일이거나 데이터가 없습니다. "
            f"(직전 거래일: {prev_str} / 직후 거래일: {next_str})"
        )

    bar = row.iloc[0]
    open_p, high_p, low_p, close_p = (
        float(bar["Open"]),
        float(bar["High"]),
        float(bar["Low"]),
        float(bar["Close"]),
    )
    eps = 1e-6
    is_valid = (low_p - eps) <= input_price <= (high_p + eps)
    range_pos = ((input_price - low_p) / (high_p - low_p) * 100.0) if high_p > low_p else None

    return PriceCheck(target_date, input_price, open_p, high_p, low_p, close_p, is_valid, range_pos)


def run_backtest(
    stock: StockCandidate,
    buy_dt: date,
    buy_price: float,
    sell_dt: date,
    sell_price: float,
    quantity: float,
    kr_fee_rate: float,
    us_fee_rate: float,
    is_etf: bool,
    strict_mode: bool,
) -> BacktestResult:
    if quantity <= 0 or buy_price <= 0 or sell_price <= 0:
        raise ValueError("수량, 매수가, 매도가는 모두 0보다 커야 합니다.")
    if sell_dt < buy_dt:
        raise ValueError(f"매도일({sell_dt})이 매수일({buy_dt})보다 빠를 수 없습니다.")

    currency = stock.currency
    fee_rate = kr_fee_rate if currency == "KRW" else us_fee_rate
    tax_rate = get_kr_transaction_tax_rate(sell_dt, stock.market, is_etf=is_etf)

    chart_start = buy_dt - timedelta(days=20)
    chart_end = min(sell_dt + timedelta(days=20), date.today() + timedelta(days=2))
    df = fetch_daily_history(stock.yf_symbol, chart_start, chart_end)
    if df.empty:
        raise ValueError(f"[{stock.yf_symbol}] 해당 기간의 시세 데이터를 불러오지 못했습니다.")

    buy_check = validate_bar(df, buy_dt, buy_price, stock.yf_symbol)
    sell_check = validate_bar(df, sell_dt, sell_price, stock.yf_symbol)

    warnings: list[str] = []
    if buy_dt == sell_dt:
        warnings.append("당일 매매(단타): 일봉 데이터 특성상 장중 매수→매도 체결 순서는 별도 확인이 필요합니다.")

    if "Stock Splits" in df.columns:
        split_rows = df[
            (df["trade_date"] > buy_dt)
            & (df["trade_date"] <= sell_dt)
            & (df["Stock Splits"] > 0)
        ]
        if not split_rows.empty:
            split_info = ", ".join(
                f"{d} ({r:g}:1)"
                for d, r in zip(split_rows["trade_date"], split_rows["Stock Splits"])
            )
            warnings.append(
                f"보유 기간 중 액면분할 이력이 있습니다 [{split_info}]. "
                "검증 기준은 분할 반영 수정주가이므로 매수·매도가 모두 수정주가 기준으로 입력해야 합니다."
            )

    buy_gross = buy_price * quantity
    buy_fee = buy_gross * fee_rate
    total_cost = buy_gross + buy_fee

    sell_gross = sell_price * quantity
    sell_fee = sell_gross * fee_rate
    sell_tax = sell_gross * tax_rate
    net_proceeds = sell_gross - sell_fee - sell_tax

    gross_profit = sell_gross - buy_gross
    gross_return_pct = (gross_profit / buy_gross) * 100.0
    net_profit = net_proceeds - total_cost
    net_return_pct = (net_profit / total_cost) * 100.0

    return BacktestResult(
        name=stock.name,
        symbol=stock.yf_symbol,
        market=stock.market,
        currency=currency,
        quantity=quantity,
        buy_check=buy_check,
        sell_check=sell_check,
        holding_days=(sell_dt - buy_dt).days,
        buy_gross=buy_gross,
        buy_fee=buy_fee,
        total_cost=total_cost,
        sell_gross=sell_gross,
        sell_fee=sell_fee,
        sell_tax=sell_tax,
        sell_tax_rate=tax_rate,
        net_proceeds=net_proceeds,
        gross_profit=gross_profit,
        gross_return_pct=gross_return_pct,
        net_profit=net_profit,
        net_return_pct=net_return_pct,
        warnings=warnings,
        history_df=df,
        strict_mode=strict_mode,
    )


# ---------------- 차트 생성 (일봉 / 10분봉) ----------------
def build_daily_chart(res: BacktestResult) -> go.Figure:
    df = res.history_df.copy()
    df["date_str"] = df["trade_date"].astype(str)

    fig = go.Figure()
    fig.add_trace(
        go.Candlestick(
            x=df["date_str"],
            open=df["Open"],
            high=df["High"],
            low=df["Low"],
            close=df["Close"],
            name="일봉",
            increasing_line_color="#e74c3c",
            decreasing_line_color="#2980b9",
        )
    )

    buy_x = str(res.buy_check.target_date)
    sell_x = str(res.sell_check.target_date)

    fig.add_trace(
        go.Scatter(
            x=[buy_x, sell_x],
            y=[res.buy_check.input_price, res.sell_check.input_price],
            mode="lines",
            line=dict(color="#64748b", width=1.5, dash="dot"),
            showlegend=False,
        )
    )
    fig.add_trace(
        go.Scatter(
            x=[buy_x],
            y=[res.buy_check.input_price],
            mode="markers+text",
            name="매수",
            text=["매수"],
            textposition="bottom center",
            marker=dict(symbol="triangle-up", size=13, color="#10b981", line=dict(width=1.5, color="white")),
        )
    )
    fig.add_trace(
        go.Scatter(
            x=[sell_x],
            y=[res.sell_check.input_price],
            mode="markers+text",
            name="매도",
            text=["매도"],
            textposition="top center",
            marker=dict(symbol="triangle-down", size=13, color="#7c3aed", line=dict(width=1.5, color="white")),
        )
    )

    fig.update_layout(
        title=f"{res.name} ({res.symbol}) 일봉 차트 (KRX/미국 정규장 기준)",
        xaxis_type="category",
        xaxis_rangeslider_visible=False,
        xaxis=dict(nticks=8),
        hovermode="x unified",
        height=420,
        margin=dict(l=10, r=10, t=45, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    return fig


def _find_matching_10m_time(df_10m: pd.DataFrame, target_dt: date, price: float) -> Optional[str]:
    """해당 날짜의 10분봉 중 입력 가격이 실제 체결 범위(저가~고가)에 걸린 첫 봉을 찾습니다."""
    day_df = df_10m[df_10m["trade_date"] == target_dt]
    if day_df.empty:
        return None
    eps = 1e-6
    in_range = day_df[(day_df["Low"] - eps <= price) & (day_df["High"] + eps >= price)]
    if not in_range.empty:
        return str(in_range.iloc[0]["time_str"])
    # 범위 밖(엄격 검증 해제 또는 NXT 체결가)이면 종가가 가장 가까운 봉에 표시
    closest_idx = (day_df["Close"] - price).abs().idxmin()
    return str(day_df.loc[closest_idx, "time_str"])


def build_10m_chart(res: BacktestResult, df_10m: pd.DataFrame, scope_label: str) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(
        go.Candlestick(
            x=df_10m["time_str"],
            open=df_10m["Open"],
            high=df_10m["High"],
            low=df_10m["Low"],
            close=df_10m["Close"],
            name="10분봉",
            increasing_line_color="#e74c3c",
            decreasing_line_color="#2980b9",
        )
    )

    buy_x = _find_matching_10m_time(df_10m, res.buy_check.target_date, res.buy_check.input_price)
    sell_x = _find_matching_10m_time(df_10m, res.sell_check.target_date, res.sell_check.input_price)

    if buy_x:
        fig.add_trace(
            go.Scatter(
                x=[buy_x],
                y=[res.buy_check.input_price],
                mode="markers+text",
                name="매수가(참고)",
                text=["매수"],
                textposition="bottom center",
                marker=dict(symbol="triangle-up", size=13, color="#10b981", line=dict(width=1.5, color="white")),
            )
        )
        fig.add_hline(
            y=res.buy_check.input_price,
            line_dash="dot",
            line_color="#10b981",
            opacity=0.6,
        )

    if sell_x:
        fig.add_trace(
            go.Scatter(
                x=[sell_x],
                y=[res.sell_check.input_price],
                mode="markers+text",
                name="매도가(참고)",
                text=["매도"],
                textposition="top center",
                marker=dict(symbol="triangle-down", size=13, color="#7c3aed", line=dict(width=1.5, color="white")),
            )
        )
        fig.add_hline(
            y=res.sell_check.input_price,
            line_dash="dot",
            line_color="#7c3aed",
            opacity=0.6,
        )

    fig.update_layout(
        title=f"{res.name} ({res.symbol}) 10분봉 차트 — {scope_label}",
        xaxis_type="category",
        xaxis_rangeslider_visible=False,
        xaxis=dict(nticks=8),
        hovermode="x unified",
        height=420,
        margin=dict(l=10, r=10, t=45, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    return fig


def render_10m_section(res: BacktestResult) -> None:
    min_intraday_date = date.today() - timedelta(days=58)
    buy_dt = res.buy_check.target_date
    sell_dt = res.sell_check.target_date

    if sell_dt < min_intraday_date:
        st.info(
            f"야후 파이낸스 무료 시세 정책상 10분봉(5분봉 리샘플링) 데이터는 **최근 약 60일 이내({min_intraday_date} 이후)**만 조회할 수 있습니다. "
            f"선택하신 매매 기간({buy_dt} ~ {sell_dt})은 일봉 차트로 확인해 주세요."
        )
        return

    if buy_dt == sell_dt:
        scope = "당일"
        req_start = buy_dt - timedelta(days=1)
        req_end = sell_dt + timedelta(days=2)
    else:
        scope = st.radio(
            "10분봉 표시 구간",
            options=["전체 보유 구간", "매수일 전후", "매도일 전후"],
            horizontal=True,
            key="intraday_scope",
        )
        if scope == "매수일 전후":
            req_start = buy_dt - timedelta(days=1)
            req_end = buy_dt + timedelta(days=2)
        elif scope == "매도일 전후":
            req_start = sell_dt - timedelta(days=1)
            req_end = sell_dt + timedelta(days=2)
        else:
            req_start = buy_dt - timedelta(days=1)
            req_end = sell_dt + timedelta(days=2)

    if req_end < min_intraday_date:
        st.info(f"선택한 '{scope}' 구간은 최근 60일 이전이므로 10분봉 데이터를 불러올 수 없습니다.")
        return

    clamped_start = max(req_start, min_intraday_date)
    clamped_end = min(req_end, date.today() + timedelta(days=2))
    if clamped_start > req_start:
        st.caption(f"※ 60일 조회 제한으로 10분봉은 {clamped_start} 이후 구간부터 표시됩니다.")

    with st.spinner("10분봉 차트 데이터 생성 중..."):
        df_10m = fetch_10m_history(res.symbol, clamped_start, clamped_end)

    if df_10m.empty:
        st.warning("해당 구간의 10분봉 시세를 불러오지 못했습니다. (최근 60일 경계일이거나 휴장일 구간)")
        return

    st.plotly_chart(build_10m_chart(res, df_10m, scope), use_container_width=True)
    st.caption("※ 10분봉은 야후 파이낸스 5분봉 데이터를 정규장 기준으로 10분 단위 집계한 차트이며, 마커는 해당 가격대가 처음 체결된 10분봉에 표시됩니다.")


def fmt_money(val: float, currency: str, decimal_krw: bool = False) -> str:
    if currency == "KRW":
        return f"{val:,.1f}원" if decimal_krw else f"{val:,.0f}원"
    return f"${val:,.2f}"


def apply_stock_selection(chosen: StockCandidate) -> None:
    prev_currency = st.session_state["selected_stock"].currency
    st.session_state["selected_stock"] = chosen
    st.session_state["is_etf_input"] = chosen.is_etf if chosen.currency == "KRW" else False
    st.session_state["backtest_result"] = None  # 새 종목 선택 시 이전 결과 초기화

    if prev_currency != chosen.currency:
        if chosen.currency == "KRW":
            st.session_state["buy_price_text"] = "50,000"
            st.session_state["sell_price_text"] = "55,000"
        else:
            st.session_state["buy_price_text"] = "100.00"
            st.session_state["sell_price_text"] = "110.00"


# ---------------- 세션 상태 초기화 ----------------
if "selected_stock" not in st.session_state:
    st.session_state["selected_stock"] = StockCandidate("삼성전자", "005930.KS", "KR_KOSPI", "코스피", False)
if "search_results" not in st.session_state:
    st.session_state["search_results"] = []
if "last_query" not in st.session_state:
    st.session_state["last_query"] = ""
if "is_etf_input" not in st.session_state:
    st.session_state["is_etf_input"] = False
if "qty_text" not in st.session_state:
    st.session_state["qty_text"] = "100"
if "buy_price_text" not in st.session_state:
    st.session_state["buy_price_text"] = "53,000"
if "sell_price_text" not in st.session_state:
    st.session_state["sell_price_text"] = "58,000"
if "backtest_result" not in st.session_state:
    st.session_state["backtest_result"] = None


# ---------------- UI 구성 ----------------
st.title("📈 한·미 주식 백테스트 시뮬레이터")
st.caption("KRX·미국 정규장 시세 기준(NXT 미포함)으로 장중 체결 가능 여부와 수수료·거래세 반영 수익률을 계산합니다.")

# [1] 종목 검색
st.subheader("1. 종목 검색 및 선택")
with st.form("stock_search_form", border=False):
    col_q, col_btn = st.columns([3, 1])
    with col_q:
        search_query = st.text_input(
            "종목명 또는 티커 검색",
            placeholder="예: 삼성전자, TIGER 미국S&P500, 애플, NVDA, SCHD",
            label_visibility="collapsed",
        )
    with col_btn:
        search_clicked = st.form_submit_button("🔍 검색", use_container_width=True)

if search_clicked:
    if search_query.strip():
        with st.spinner("종목 검색 중..."):
            st.session_state["search_results"] = search_stocks(search_query)
            st.session_state["last_query"] = search_query.strip()
        if not st.session_state["search_results"]:
            st.warning(f"'{search_query}' 검색 결과가 없습니다. 아래 직접 입력을 이용해 주세요.")
    else:
        st.warning("검색할 종목명이나 티커를 입력해 주세요.")

if st.session_state["search_results"]:
    candidates: list[StockCandidate] = st.session_state["search_results"]
    col_sel, col_add = st.columns([3, 1])
    with col_sel:
        selected_idx = st.selectbox(
            f"'{st.session_state['last_query']}' 검색 결과 ({len(candidates)}건)",
            options=range(len(candidates)),
            format_func=lambda i: candidates[i].display_label,
        )
    with col_add:
        st.write("")
        if st.button("✅ 종목 적용", type="primary", use_container_width=True):
            apply_stock_selection(candidates[selected_idx])
            st.toast(f"'{candidates[selected_idx].name}' 적용 완료!")

with st.expander("검색되지 않는 종목코드/티커 직접 입력"):
    col_m1, col_m2 = st.columns([3, 1])
    with col_m1:
        manual_code = st.text_input(
            "직접 입력",
            placeholder="한국 6자리 코드(005930) 또는 미국 티커(AAPL)",
            label_visibility="collapsed",
        )
    with col_m2:
        if st.button("직접 적용", use_container_width=True):
            if manual_code.strip():
                try:
                    manual_stock = resolve_manual_ticker(manual_code, date.today())
                    apply_stock_selection(manual_stock)
                    st.toast(f"'{manual_stock.yf_symbol}' 적용 완료!")
                except Exception as e:
                    st.error(str(e))

current_stock: StockCandidate = st.session_state["selected_stock"]
st.info(f"**현재 선택된 종목:** {current_stock.display_label}")

# [2] 매매 조건 입력 (자동 쉼표 포맷 적용을 위해 st.form 외부 배치)
st.subheader("2. 매매 날짜 및 가격 입력")
unit_label = "원" if current_stock.currency == "KRW" else "$"
price_placeholder = "예: 53,000" if current_stock.currency == "KRW" else "예: 245.50"

col_qty, col_etf = st.columns([1, 2])
with col_qty:
    st.text_input(
        "수량 (주)",
        key="qty_text",
        on_change=on_qty_change,
        args=("qty_text",),
        help="숫자 입력 후 Enter 또는 다른 칸 터치 시 천 단위 쉼표가 자동 적용됩니다.",
    )
with col_etf:
    st.write("")
    is_etf = st.checkbox(
        "국내 상장 ETF (증권거래세 0% 면제)",
        key="is_etf_input",
        disabled=(current_stock.currency == "USD"),
    )

default_sell_dt = date.today() - timedelta(days=1)
default_buy_dt = date.today() - timedelta(days=14)

col_b1, col_b2 = st.columns(2)
with col_b1:
    buy_dt = st.date_input(
        "매수일",
        value=default_buy_dt,
        min_value=date(1990, 1, 1),
        max_value=date.today(),
    )
with col_b2:
    st.text_input(
        f"매수가 ({unit_label})",
        key="buy_price_text",
        placeholder=price_placeholder,
        on_change=on_price_change,
        args=("buy_price_text",),
    )

col_s1, col_s2 = st.columns(2)
with col_s1:
    sell_dt = st.date_input(
        "매도일",
        value=default_sell_dt,
        min_value=date(1990, 1, 1),
        max_value=date.today(),
    )
with col_s2:
    st.text_input(
        f"매도가 ({unit_label})",
        key="sell_price_text",
        placeholder=price_placeholder,
        on_change=on_price_change,
        args=("sell_price_text",),
    )

with st.expander("⚙️ 수수료 및 가격 검증 설정"):
    kr_fee_pct = st.number_input("한국 주식 매매 수수료 (%)", min_value=0.0, max_value=5.0, value=0.015, step=0.005, format="%.4f")
    us_fee_pct = st.number_input("미국 주식 매매 수수료 (%)", min_value=0.0, max_value=5.0, value=0.250, step=0.010, format="%.4f")
    strict_mode = st.checkbox(
        "입력 가격이 당일 [저가~고가] 범위를 벗어나면 수익률 계산 중단 (NXT 체결가 테스트 시 해제)",
        value=True,
    )

if st.button("백테스트 실행", type="primary", use_container_width=True):
    qty_val = parse_number_text(st.session_state["qty_text"])
    buy_val = parse_number_text(st.session_state["buy_price_text"])
    sell_val = parse_number_text(st.session_state["sell_price_text"])

    if qty_val is None or buy_val is None or sell_val is None:
        st.error("수량, 매수가, 매도가에는 올바른 숫자만 입력해 주세요.")
    else:
        try:
            with st.spinner("과거 시세 조회 및 검증 중..."):
                st.session_state["backtest_result"] = run_backtest(
                    stock=current_stock,
                    buy_dt=buy_dt,
                    buy_price=buy_val,
                    sell_dt=sell_dt,
                    sell_price=sell_val,
                    quantity=qty_val,
                    kr_fee_rate=kr_fee_pct / 100.0,
                    us_fee_rate=us_fee_pct / 100.0,
                    is_etf=is_etf,
                    strict_mode=strict_mode,
                )
        except Exception as e:
            st.session_state["backtest_result"] = None
            st.error(f"오류가 발생했습니다: {e}")

# [3] 백테스트 결과 렌더링 (세션 유지로 일봉↔10분봉 자유 전환)
res: Optional[BacktestResult] = st.session_state.get("backtest_result")
if res is not None:
    st.subheader("3. 장중 체결 가능 여부 검증")
    invalid_msgs: list[str] = []
    for label, chk in [("매수", res.buy_check), ("매도", res.sell_check)]:
        pos_txt = (
            f"당일 저가 대비 {chk.range_position_pct:.1f}% 위치"
            if chk.range_position_pct is not None
            else "단일가"
        )
        detail = (
            f"**[{label}] {chk.target_date}** | 입력가: **{fmt_money(chk.input_price, res.currency)}**  \n"
            f"실제 시세 → 시가 {fmt_money(chk.open_price, res.currency)} / "
            f"고가 {fmt_money(chk.high_price, res.currency)} / "
            f"저가 {fmt_money(chk.low_price, res.currency)} / "
            f"종가 {fmt_money(chk.close_price, res.currency)}"
        )
        if chk.is_valid:
            st.success(f"검증 통과 ({pos_txt}) — {detail}")
        else:
            invalid_msgs.append(label)
            st.error(f"범위 이탈 (KRX/미국 정규장 저가~고가 구간 밖) — {detail}")

    if invalid_msgs and res.strict_mode:
        st.warning(
            "엄격 검증 모드가 켜져 있어 수익률 계산을 중단했습니다. "
            "NXT(프리·애프터마켓) 체결가이거나 범위 밖 가격을 테스트하려면 위 설정에서 엄격 검증 체크를 해제한 뒤 다시 실행해 주세요."
        )
    else:
        for w in res.warnings:
            st.warning(w)

        st.subheader("4. 백테스트 결과 요약")
        m1, m2 = st.columns(2)
        m1.metric(
            label="최종 순수익률 (비용 차감 후)",
            value=f"{res.net_return_pct:+.2f}%",
            delta=f"단순 수익률 {res.gross_return_pct:+.2f}%",
        )
        m2.metric(
            label="최종 실현손익 (비용 차감 후)",
            value=fmt_money(res.net_profit, res.currency),
            delta=f"보유 기간 {res.holding_days}일",
        )

        # 일봉 / 10분봉 선택 차트
        chart_mode = st.radio(
            "차트 종류 선택",
            options=["일봉 차트", "10분봉 차트", "일봉 + 10분봉 함께 보기"],
            horizontal=True,
            key="chart_mode",
        )
        if chart_mode in ("일봉 차트", "일봉 + 10분봉 함께 보기"):
            st.plotly_chart(build_daily_chart(res), use_container_width=True)
        if chart_mode in ("10분봉 차트", "일봉 + 10분봉 함께 보기"):
            render_10m_section(res)

        st.subheader("5. 거래 금액 및 비용 상세")
        summary_df = pd.DataFrame(
            [
                ("종목 / 시장", f"{res.name} / {res.symbol} ({res.market})"),
                ("매수 체결금액", fmt_money(res.buy_gross, res.currency)),
                ("매수 수수료", fmt_money(res.buy_fee, res.currency, decimal_krw=True)),
                ("총 투자원금 (매수+수수료)", fmt_money(res.total_cost, res.currency)),
                ("매도 체결금액", fmt_money(res.sell_gross, res.currency)),
                ("매도 수수료", fmt_money(res.sell_fee, res.currency, decimal_krw=True)),
                (
                    f"한국 증권거래세 ({res.sell_tax_rate * 100:.2f}%)",
                    fmt_money(res.sell_tax, res.currency, decimal_krw=True),
                ),
                ("매도 순수령액", fmt_money(res.net_proceeds, res.currency)),
                (
                    "단순 매매손익 (비용 전)",
                    f"{fmt_money(res.gross_profit, res.currency)} ({res.gross_return_pct:+.2f}%)",
                ),
                (
                    "최종 실현손익 (비용 후)",
                    f"{fmt_money(res.net_profit, res.currency)} ({res.net_return_pct:+.2f}%)",
                ),
            ],
            columns=["항목", "금액 / 수치"],
        )
        st.dataframe(summary_df, use_container_width=True, hide_index=True)

if ENABLE_PASSWORD:
    st.divider()
    if st.button("🔓 로그아웃"):
        st.session_state["authenticated"] = False
        st.rerun()
