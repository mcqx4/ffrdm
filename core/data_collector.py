"""Data Collector — Bybit market data, indicators, news, sentiment.

Collects and caches all data needed for LLM analysis.
"""

import asyncio
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field

import httpx
import pandas as pd
import pandas_ta as ta
from pybit.unified_trading import HTTP as BybitHTTP

import config

logger = logging.getLogger(__name__)


@dataclass
class OHLCV:
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class Indicators:
    rsi_14: float | None = None
    macd_value: float | None = None
    macd_signal: float | None = None
    macd_hist: float | None = None
    macd_cross: str | None = None  # bullish_cross / bearish_cross / none
    bb_upper: float | None = None
    bb_middle: float | None = None
    bb_lower: float | None = None
    bb_position: str | None = None  # above_upper / upper_band / middle / lower_band / below_lower
    vwap: float | None = None
    vwap_relation: str | None = None  # above / below / reclaimed
    atr_14: float | None = None
    volume_ratio: float | None = None  # current vol / avg vol
    ema_20: float | None = None
    ema_50: float | None = None
    ema_200: float | None = None


@dataclass
class OrderBookData:
    bid_volume: float = 0.0
    ask_volume: float = 0.0
    imbalance: float = 0.0  # bid / (bid + ask), >0.5 = more buyers
    spread_pct: float = 0.0


@dataclass
class FundingData:
    funding_rate: float | None = None
    predicted_rate: float | None = None
    open_interest: float | None = None
    oi_change_pct: float | None = None


@dataclass
class NewsItem:
    title: str
    source: str
    sentiment: str  # positive / negative / neutral
    published_at: str


@dataclass
class MarketData:
    """All data for a single trading pair at a point in time."""
    pair: str
    timestamp: str
    price: float
    candles: list[OHLCV] = field(default_factory=list)
    indicators: Indicators = field(default_factory=Indicators)
    order_book: OrderBookData = field(default_factory=OrderBookData)
    funding: FundingData = field(default_factory=FundingData)
    news: list[NewsItem] = field(default_factory=list)
    fear_greed_index: int | None = None


class DataCollector:
    """Collects market data from Bybit and external sources."""

    def __init__(self):
        self._bybit = BybitHTTP(
            testnet=config.BYBIT_TESTNET,
            api_key=config.BYBIT_API_KEY,
            api_secret=config.BYBIT_API_SECRET,
            demo=config.BYBIT_DEMO,
            recv_window=10000,
        )
        self._http = httpx.AsyncClient(timeout=10)
        self._cache: dict[str, MarketData] = {}

    async def collect(self, pair: str) -> MarketData:
        """Collect all data for a trading pair."""
        symbol = pair.replace("/", "")  # BTC/USDT → BTCUSDT

        # Collect data in parallel
        candles_task = asyncio.to_thread(self._get_candles, symbol)
        book_task = asyncio.to_thread(self._get_order_book, symbol)
        funding_task = asyncio.to_thread(self._get_funding, symbol)
        news_task = self._get_news(pair.split("/")[0])  # BTC
        fgi_task = self._get_fear_greed()

        candles, book, funding, news, fgi = await asyncio.gather(
            candles_task, book_task, funding_task, news_task, fgi_task,
            return_exceptions=True,
        )

        # Handle exceptions gracefully
        if isinstance(candles, Exception):
            logger.error("Candles fetch failed: %s", candles)
            candles = []
        if isinstance(book, Exception):
            logger.error("Order book fetch failed: %s", book)
            book = OrderBookData()
        if isinstance(funding, Exception):
            logger.error("Funding fetch failed: %s", funding)
            funding = FundingData()
        if isinstance(news, Exception):
            logger.error("News fetch failed: %s", news)
            news = []
        if isinstance(fgi, Exception):
            logger.error("Fear & Greed fetch failed: %s", fgi)
            fgi = None

        # Calculate indicators from candles
        indicators = self._calculate_indicators(candles) if candles else Indicators()
        current_price = candles[-1].close if candles else 0.0

        data = MarketData(
            pair=pair,
            timestamp=datetime.now(timezone.utc).isoformat(),
            price=current_price,
            candles=candles,
            indicators=indicators,
            order_book=book,
            funding=funding,
            news=news,
            fear_greed_index=fgi,
        )

        self._cache[pair] = data
        return data

    def get_cached(self, pair: str) -> MarketData | None:
        return self._cache.get(pair)

    # --- Bybit Data ---

    def _get_candles(self, symbol: str, interval: str = "5", limit: int = 200) -> list[OHLCV]:
        """Fetch OHLCV candles from Bybit."""
        resp = self._bybit.get_kline(category="linear", symbol=symbol, interval=interval, limit=limit)
        rows = resp.get("result", {}).get("list", [])

        candles = []
        for r in reversed(rows):  # Bybit returns newest first
            candles.append(OHLCV(
                timestamp=r[0],
                open=float(r[1]),
                high=float(r[2]),
                low=float(r[3]),
                close=float(r[4]),
                volume=float(r[5]),
            ))
        return candles

    def _get_order_book(self, symbol: str, depth: int = 25) -> OrderBookData:
        """Fetch order book and calculate imbalance."""
        resp = self._bybit.get_orderbook(category="linear", symbol=symbol, limit=depth)
        result = resp.get("result", {})

        bids = result.get("b", [])
        asks = result.get("a", [])

        bid_vol = sum(float(b[1]) for b in bids)
        ask_vol = sum(float(a[1]) for a in asks)
        total = bid_vol + ask_vol

        spread = 0.0
        if bids and asks:
            best_bid = float(bids[0][0])
            best_ask = float(asks[0][0])
            spread = (best_ask - best_bid) / best_bid * 100

        return OrderBookData(
            bid_volume=bid_vol,
            ask_volume=ask_vol,
            imbalance=bid_vol / total if total > 0 else 0.5,
            spread_pct=spread,
        )

    def _get_funding(self, symbol: str) -> FundingData:
        """Fetch funding rate and open interest."""
        # Funding rate
        fr_resp = self._bybit.get_tickers(category="linear", symbol=symbol)
        ticker = fr_resp.get("result", {}).get("list", [{}])[0]

        funding_rate = float(ticker.get("fundingRate", 0))

        # Open interest
        oi_resp = self._bybit.get_open_interest(category="linear", symbol=symbol, intervalTime="5min", limit=2)
        oi_list = oi_resp.get("result", {}).get("list", [])

        oi = float(oi_list[0].get("openInterest", 0)) if oi_list else None
        oi_prev = float(oi_list[1].get("openInterest", 0)) if len(oi_list) > 1 else None
        oi_change = ((oi - oi_prev) / oi_prev * 100) if oi and oi_prev and oi_prev > 0 else None

        return FundingData(
            funding_rate=funding_rate,
            open_interest=oi,
            oi_change_pct=oi_change,
        )

    # --- External Data ---

    async def _get_news(self, currency: str) -> list[NewsItem]:
        """Fetch recent crypto news from CryptoPanic."""
        if not config.CRYPTOPANIC_API_KEY:
            return []

        url = "https://cryptopanic.com/api/free/v1/posts/"
        params = {
            "auth_token": config.CRYPTOPANIC_API_KEY,
            "currencies": currency,
            "kind": "news",
            "filter": "important",
        }

        try:
            resp = await self._http.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()

            items = []
            for post in data.get("results", [])[:5]:
                votes = post.get("votes", {})
                pos = votes.get("positive", 0)
                neg = votes.get("negative", 0)
                sentiment = "positive" if pos > neg else "negative" if neg > pos else "neutral"

                items.append(NewsItem(
                    title=post.get("title", ""),
                    source=post.get("source", {}).get("title", ""),
                    sentiment=sentiment,
                    published_at=post.get("published_at", ""),
                ))
            return items
        except Exception as e:
            logger.warning("CryptoPanic error: %s", e)
            return []

    async def _get_fear_greed(self) -> int | None:
        """Fetch Fear & Greed Index."""
        try:
            resp = await self._http.get("https://api.alternative.me/fng/?limit=1")
            resp.raise_for_status()
            data = resp.json()
            return int(data["data"][0]["value"])
        except Exception as e:
            logger.warning("Fear & Greed error: %s", e)
            return None

    # --- Indicators ---

    def _calculate_indicators(self, candles: list[OHLCV]) -> Indicators:
        """Calculate technical indicators from OHLCV data using pandas-ta."""
        if len(candles) < 50:
            logger.warning("Not enough candles for indicators: %d", len(candles))
            return Indicators()

        df = pd.DataFrame([
            {"timestamp": c.timestamp, "open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume}
            for c in candles
        ])
        # VWAP requires DatetimeIndex
        df.index = pd.to_datetime(df["timestamp"].astype(int), unit="ms")
        df.index.name = "datetime"

        ind = Indicators()
        close = df["close"]
        current_price = close.iloc[-1]

        # RSI
        rsi = ta.rsi(close, length=14)
        if rsi is not None and len(rsi) > 0:
            ind.rsi_14 = round(rsi.iloc[-1], 2) if pd.notna(rsi.iloc[-1]) else None

        # MACD
        macd_df = ta.macd(close)
        if macd_df is not None and len(macd_df) > 0:
            ind.macd_value = round(macd_df.iloc[-1, 0], 4) if pd.notna(macd_df.iloc[-1, 0]) else None
            ind.macd_signal = round(macd_df.iloc[-1, 2], 4) if pd.notna(macd_df.iloc[-1, 2]) else None
            ind.macd_hist = round(macd_df.iloc[-1, 1], 4) if pd.notna(macd_df.iloc[-1, 1]) else None

            if len(macd_df) >= 2 and ind.macd_hist is not None:
                prev_hist = macd_df.iloc[-2, 1]
                if pd.notna(prev_hist):
                    if prev_hist < 0 and ind.macd_hist > 0:
                        ind.macd_cross = "bullish_cross"
                    elif prev_hist > 0 and ind.macd_hist < 0:
                        ind.macd_cross = "bearish_cross"
                    else:
                        ind.macd_cross = "none"

        # Bollinger Bands
        bb = ta.bbands(close, length=20)
        if bb is not None and len(bb) > 0:
            ind.bb_upper = round(bb.iloc[-1, 0], 2) if pd.notna(bb.iloc[-1, 0]) else None
            ind.bb_middle = round(bb.iloc[-1, 1], 2) if pd.notna(bb.iloc[-1, 1]) else None
            ind.bb_lower = round(bb.iloc[-1, 2], 2) if pd.notna(bb.iloc[-1, 2]) else None

            if ind.bb_upper and ind.bb_lower:
                if current_price > ind.bb_upper:
                    ind.bb_position = "above_upper"
                elif current_price > ind.bb_middle:
                    ind.bb_position = "upper_band"
                elif current_price > ind.bb_lower:
                    ind.bb_position = "lower_band"
                else:
                    ind.bb_position = "below_lower"

        # ATR
        atr = ta.atr(df["high"], df["low"], close, length=14)
        if atr is not None and len(atr) > 0:
            ind.atr_14 = round(atr.iloc[-1], 2) if pd.notna(atr.iloc[-1]) else None

        # VWAP (approximation for futures)
        vwap = ta.vwap(df["high"], df["low"], close, df["volume"])
        if vwap is not None and len(vwap) > 0:
            ind.vwap = round(vwap.iloc[-1], 2) if pd.notna(vwap.iloc[-1]) else None
            if ind.vwap:
                diff = (current_price - ind.vwap) / ind.vwap * 100
                if diff > 0.1:
                    ind.vwap_relation = "above"
                elif diff < -0.1:
                    ind.vwap_relation = "below"
                else:
                    ind.vwap_relation = "reclaimed"

        # Volume ratio
        vol = df["volume"]
        avg_vol = vol.rolling(20).mean().iloc[-1]
        if pd.notna(avg_vol) and avg_vol > 0:
            ind.volume_ratio = round(vol.iloc[-1] / avg_vol, 2)

        # EMAs
        for length, attr in [(20, "ema_20"), (50, "ema_50"), (200, "ema_200")]:
            ema = ta.ema(close, length=length)
            if ema is not None and len(ema) > 0 and pd.notna(ema.iloc[-1]):
                setattr(ind, attr, round(ema.iloc[-1], 2))

        return ind

    async def close(self):
        await self._http.aclose()
