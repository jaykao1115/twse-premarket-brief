"""確定性量化選股模組（對齊 twse_quant 凍結策略規格，純 Python 標準函式庫實作）。"""

from src.quant.screener import (
    DEFAULT_WINNING_STRATEGY,
    compute_regime_state,
    is_common_stock,
    is_financial_stock,
    load_strategy_spec,
    rank_gaussian,
    screen_from_market_facts,
    screen_from_records,
)

__all__ = [
    "DEFAULT_WINNING_STRATEGY",
    "compute_regime_state",
    "is_common_stock",
    "is_financial_stock",
    "load_strategy_spec",
    "rank_gaussian",
    "screen_from_market_facts",
    "screen_from_records",
]
