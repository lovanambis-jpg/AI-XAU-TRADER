import MetaTrader5 as mt5

from config import SYMBOL
from trade_manager import (
    get_active_trade,
    summarize_trade,
    evaluate_trade,
    trade_health,
)

mt5.initialize()

trade = get_active_trade(SYMBOL)

if trade is None:
    print("Tidak ada posisi.")
else:
    print(trade)

    ticket = trade["ticket"]

    print(summarize_trade(ticket))
    print(evaluate_trade(ticket))
    print(trade_health(ticket))

mt5.shutdown()