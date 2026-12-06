from backtesting.engine import BacktestEngine
from backtesting.metrics import PerformanceMetrics
from optimization.result import OptimizationResult
from risk.portfolio import Portfolio
from strategies.momentum import MomentumStrategy
from config import (
    FAST_EMAS,
    SLOW_EMAS,
    RSI_PERIODS,
    BUY_RSI_LEVELS,
    SELL_RSI_LEVELS,
)


class StrategyOptimizer:

    def __init__(self, taker_fee_rate: float | None = None, slippage_rate: float = 0.0):
        self.taker_fee_rate = taker_fee_rate
        self.slippage_rate = slippage_rate

    def search_space(self) -> dict:
        return {
            "fast_emas": list(FAST_EMAS),
            "slow_emas": list(SLOW_EMAS),
            "rsi_periods": list(RSI_PERIODS),
            "buy_rsi_levels": list(BUY_RSI_LEVELS),
            "sell_rsi_levels": list(SELL_RSI_LEVELS),
        }

    def optimize(self, df):

        results = []

        for fast in FAST_EMAS:

            for slow in SLOW_EMAS:

                if fast >= slow:
                    continue

                for rsi in RSI_PERIODS:

                    for buy_rsi in BUY_RSI_LEVELS:

                        for sell_rsi in SELL_RSI_LEVELS:

                            strategy = MomentumStrategy(
                                fast_ema=fast,
                                slow_ema=slow,
                                rsi_period=rsi,
                                buy_rsi=buy_rsi,
                                sell_rsi=sell_rsi
                            )

                            portfolio = Portfolio(
                                taker_fee_rate=self.taker_fee_rate,
                                slippage_rate=self.slippage_rate,
                            )

                            engine = BacktestEngine(
                                strategy,
                                portfolio,
                            )

                            portfolio = engine.run(df)

                            metrics = PerformanceMetrics(
                                portfolio
                            )

                            results.append(
                                OptimizationResult(
                                    fast_ema=fast,
                                    slow_ema=slow,
                                    rsi_period=rsi,
                                    buy_rsi=buy_rsi,
                                    sell_rsi=sell_rsi,
                                    trades=portfolio.total_trades(),
                                    win_rate=metrics.win_rate(),
                                    net_profit=metrics.total_profit(),
                                    drawdown=metrics.max_drawdown(),
                                )
                            )

        return results
