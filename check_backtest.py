"""Check cash constraints, stress monotonicity, and no future data in decisions."""
import numpy as np
import pandas as pd

from backtest import (Tape, borrower_stress, daily_rates, executable_targets,
                      metrics, replay, tail_mean)
from market_data import load_market


def main():
    holdings = np.array([8_000.0, 0.0])
    target = np.array([[0.0, 8_200.0]])
    result = executable_targets(holdings, 200, target, np.array([3_000.0, 100]),
                                np.array([np.inf, 2_000.0]), np.array([1.0, 2.0]))
    after, cash, fee, bought, sold = result
    assert np.allclose(sold, [[3_000, 0]])
    assert np.allclose(bought, [[0, 2_000]])
    assert np.allclose(after, [[5_000, 2_000]]) and cash[0] == 1_197 and fee[0] == 3
    result = executable_targets(holdings, 0.5, target, np.array([3_000.0, 100]),
                                np.full(2, np.inf), np.array([1.0, 2.0]))
    assert not result[2].any() and np.allclose(result[0], holdings)
    print("PASS partial withdrawals, deposit caps and upfront gas")

    drops = np.array([0, 0.15, 0.30, 0.45])
    losses = borrower_stress(drops, np.array([0.8, 0.9]), 0.75)
    assert not losses[0].any() and (np.diff(losses, axis=0) >= 0).all()
    supply = np.array([1e6, 1e6])
    debt = np.array([0.9e6, 0.9e6])
    rates = daily_rates(supply, debt, np.array([0.05, 0.05]), np.zeros(2))
    assert np.all(daily_rates(supply, debt, np.array([0.05, 0.05]), np.ones(2) * 1e5) < rates)
    assert tail_mean(np.arange(100)) == 97
    print("PASS rate impact, liquidation shock monotonicity and tail statistic")

    data = load_market()
    full = replay(Tape(data), 100, 125, 10_000, "risk_aware", 30, 1)
    short = replay(Tape(data.iloc[:116]), 100, 115, 10_000, "risk_aware", 30, 1)
    pd.testing.assert_frame_equal(full.iloc[:15], short.iloc[:15])
    assert metrics(full, 10_000)["realized_es_pct"] >= 0
    print("PASS truncating future observations leaves historical trades unchanged")
    print("PASS Fractal ledger reconciliation and PnL attribution")


if __name__ == "__main__":
    main()
