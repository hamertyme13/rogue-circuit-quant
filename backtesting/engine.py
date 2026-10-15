from backtesting.execution import ExecutionEngine
from models.constants import SELL
from models.signal import Signal


class BacktestEngine:

    def __init__(
        self,
        strategy,
        portfolio,
    ):

        self.strategy = strategy

        self.execution = ExecutionEngine(
            portfolio,
        )

    def run(
        self, df, *, trade_start_index: int = 50,
        mark_to_market: bool = False, close_at_end: bool = False,
    ):

        if trade_start_index < 50 or trade_start_index > len(df):
            raise ValueError("Backtest trade start is outside the valid window.")

        for i in range(trade_start_index, len(df)):

            current = df.iloc[: i + 1].copy()

            signals = self.strategy.generate_signals(
                current
            )

            for signal in signals:

                self.execution.execute(signal)

            if mark_to_market:
                self.execution.portfolio.update_market_price("", float(df.iloc[i]["close"]))
                self.execution.portfolio.record_equity()

        if close_at_end and self.execution.portfolio.has_open_position():
            last = df.iloc[-1]
            closing_signal = Signal(
                timestamp=last["timestamp"], action=SELL,
                price=float(last["close"]), confidence=0.0,
                strategy=type(self.strategy).__name__,
            )
            while self.execution.portfolio.has_open_position():
                self.execution.execute(closing_signal)

        return self.execution.portfolio
