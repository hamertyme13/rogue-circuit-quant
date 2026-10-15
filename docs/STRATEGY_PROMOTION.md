# Strategy Promotion Registry

Each Momentum configuration has a SHA-256 identity derived from its strategy
name, model version, and canonical parameter values. A parameter or model
revision creates a different identity. Circuit Alpha registers configurations
observed in a trading cycle at **Research** and never promotes them because
they ranked highly in an optimizer run.

New Shadow observations carry that identity. Older observations remain
unversioned; they are not attributed retroactively. Per-market candidate
checks count only resolved Shadow observations for the current configuration.
The command center shows registered versions, stage, and attributed resolved
Shadow sample count. Paper performance, Shadow results, and live positions
remain separate.

Stage changes are append-only. This sprint permits only explicit
Research-to-Backtested recording with structured backtest provenance and
metrics, or suspension. It does not expose a browser promotion control or
permit Out-of-Sample, Paper, Shadow, or Limited Live promotion. Backtested is a
record of reviewed evidence, not proof of future profit. The later validation
sprint must add chronological out-of-sample and walk-forward evidence before
higher stages can be considered.

Limited Live readiness requires a reviewed current strategy version in addition
to the existing market candidate gate. No version can reach that stage yet;
the separate missing daily-loss/drawdown baseline and all other live locks
remain in force. No real order is placed by this registry.
