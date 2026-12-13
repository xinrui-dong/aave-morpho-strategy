"""Chronological USDC allocation replay with Fractal DeFi lending entities."""
import argparse
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from fractal.core.base import Action, ActionToTake, BaseStrategy, Observation
from fractal.core.base.strategy import NamedEntity
from fractal.core.entities.simple.lending import SimpleLendingEntity, SimpleLendingGlobalState

from market_data import ROOT, load_market

VENUES = ("Aave", "Morpho")
SPLIT = pd.Timestamp("2026-09-01")
SIZES = (10_000, 25_000, 50_000, 100_000, 250_000, 500_000, 1_000_000)
LOOKBACKS = (30, 60, 90)
INTERVALS = (1, 3, 7, 14)
REDEMPTION = 0.25
BUDGET = 0.01
GRID = np.array([(a / 10, m / 10) for a in range(11) for m in range(11 - a)])
MODES = ("risk_aware", "rate_only", "passive_aave", "passive_morpho")
DUST = 0.10
EPS = 1e-8


def tail_mean(values, axis=-1):
    """Mean of the largest ceil(5% * n) observations, with equal scenario weights."""
    n = values.shape[axis]
    k = max(1, math.ceil(n * 0.05))
    return np.sort(values, axis=axis).take(range(n - k, n), axis=axis).mean(axis=axis)


def supply_shape(util):
    a, m = np.moveaxis(util, -1, 0)
    aave = np.where(a <= 0.92, 0.04 * a / 0.92, 0.04 + 0.10 * (a - 0.92) / 0.08)
    error = np.where(m <= 0.90, (m - 0.90) / 0.90, (m - 0.90) / 0.10)
    morpho = 1 + np.where(error <= 0, 0.75 * error, 3 * error)
    return util * np.stack((aave, morpho), axis=-1)


def daily_rates(supply, debt, base_apr, allocation):
    """Apply the local IRM response to a historical rate anchor."""
    before = supply_shape(np.clip(debt / supply, 0, 1))
    after = supply_shape(np.clip(debt / (supply + allocation), 0, 1))
    scale = np.divide(after, before, out=np.ones_like(after), where=before > 1e-12)
    return np.maximum(0, base_apr * scale) / 365


def borrower_stress(drop, utilization, recovery):
    """Supply loss in collateral-gap scenarios for three illustrative debt cohorts."""
    thresholds = np.array([0.83, 0.86])
    initial_ltv = thresholds[:, None] * np.array([0.65, 0.80, 0.95])
    debt_weights = np.array([0.50, 0.35, 0.15])
    incentives = np.array([1.05, min(1.15, 1 / (1 - 0.30 * (1 - 0.86)))])
    post_value = np.asarray(1 - drop)[..., None, None] / initial_ltv
    liquidatable = post_value * thresholds[:, None] < 1
    collateral_recovery = post_value * 0.97 / incentives[:, None]
    gap = np.maximum(0, 1 - collateral_recovery) * liquidatable
    exposed_debt = np.array([0.25 * (1 - recovery), 1])
    return (gap @ debt_weights) * utilization * exposed_debt


@dataclass
class Tape:
    frame: pd.DataFrame

    def __post_init__(self):
        f = self.frame
        self.supply = f[["supplied_tokens", "morpho_supply"]].to_numpy(float)
        self.debt = f[["borrowed_tokens", "morpho_debt"]].to_numpy(float)
        self.apr = np.column_stack([f.supply_apr, 365 * np.expm1(np.log1p(f.morpho_apy) / 365)])
        self.cash = f[["aave_available", "morpho_available"]].to_numpy(float)
        self.headroom = np.column_stack([f.aave_headroom, np.full(len(f), np.inf)])
        self.gas = f[["gas_withdraw", "gas_deposit"]].to_numpy(float)
        self.losses = f[["aave_deficit_increase", "morpho_bad_debt"]].to_numpy(float)
        self.day = f.date.to_numpy()

    def scenarios(self, i, window):
        start = max(1, i - window + 1)
        previous = self.cash[start - 1:i]
        following = self.cash[start:i + 1]
        ratios = np.ones_like(previous)
        np.divide(following, previous, out=ratios, where=previous > 0)
        return np.clip(ratios, 0, 1) * self.cash[i]

    def expected_losses(self, i, window, recovery):
        start = max(1, i - window + 1)
        hist_loss = self.losses[start:i + 1] / self.supply[start - 1:i]
        hist_loss = hist_loss.mean(axis=0) * np.array([1 - recovery, 1])
        utilization = np.clip(self.debt[i] / self.supply[i], 0, 1)
        hist_shocks = self.frame.weth_drop.iloc[start:i + 1].to_numpy()
        modeled = borrower_stress(hist_shocks, utilization, recovery).mean(axis=0)
        severe = borrower_stress(0.40, utilization, recovery) / 365
        return np.maximum(hist_loss, modeled) + severe


def executable_targets(current, cash, targets, liquidity, headroom, gas):
    """Project target dollars to cash- and pool-feasible posttrade positions."""
    withdraw = np.minimum(np.maximum(current - targets, 0), liquidity)
    withdraw[withdraw < DUST] = 0
    deposit = np.minimum(np.maximum(targets - current, 0), headroom)
    deposit[deposit < DUST] = 0
    w_cost = (withdraw > 0).sum(axis=1) * gas[0]
    d_cost = (deposit > 0).sum(axis=1) * gas[1]
    required_gas = w_cost + d_cost
    usable = np.maximum(0, cash + withdraw.sum(axis=1) - required_gas)
    demand = deposit.sum(axis=1)
    factor = np.minimum(1, np.divide(usable, demand, out=np.ones_like(usable), where=demand > 0))
    deposit *= factor[:, None]
    deposit[deposit < DUST] = 0
    fee = w_cost + (deposit > 0).sum(axis=1) * gas[1]
    denied = cash + EPS < fee
    # Gas in ETH is pre-funded, counted in the cash allocation at its USDC value.
    withdraw[denied] = 0
    deposit[denied] = 0
    fee[denied] = 0
    net = current + deposit - withdraw
    balance = cash + withdraw.sum(axis=1) - deposit.sum(axis=1) - fee
    assert (net >= -EPS).all() and (balance >= -EPS).all()
    return net, np.maximum(balance, 0), fee, deposit, withdraw


def redemption_risk(positions, cash, scenario_cash):
    total = positions.sum(axis=1) + cash
    redeemable = np.minimum(positions[:, None, :], scenario_cash[None, :, :]).sum(axis=2)
    gaps = np.maximum(REDEMPTION * total[:, None] - cash[:, None] - redeemable, 0)
    return tail_mean(gaps / total[:, None])


class LendingBook(BaseStrategy):
    """Fractal holds the two lending positions and executes supply/withdraw actions."""

    def __init__(self, size, mode, window, interval, recovery, gas_scale):
        self.cash = size
        self.size = size
        self.mode = mode
        self.window = window
        self.interval = interval
        self.recovery = recovery
        self.gas_scale = gas_scale
        self.fee = 0.0
        self.turnover = 0.0
        self.switched = False
        self.constrained = False
        self.planned_positions = np.zeros(2)
        super().__init__(params={})

    def set_up(self):
        for name in VENUES:
            self.register_entity(NamedEntity(name, SimpleLendingEntity()))

    def positions(self):
        return np.array([self.get_entity(name).internal_state.collateral for name in VENUES])

    def predict(self):
        t, i, offset, terminal = self.context
        current = self.positions()
        total = current.sum() + self.cash
        self.fee = self.turnover = 0.0
        self.switched = self.constrained = False
        if terminal or offset % self.interval or (self.mode.startswith("passive") and offset):
            self.planned_positions = current
            return []
        if self.mode.startswith("passive"):
            weight = np.array([[1, 0]]) if self.mode == "passive_aave" else np.array([[0, 1]])
        else:
            weight = GRID
        gas_reserve = min(total * 0.005, 50) * self.gas_scale
        requested = weight * max(total - gas_reserve, 0)
        requested = np.vstack((current, requested))
        positions, cash, fees, deposits, withdrawals = executable_targets(
            current, self.cash, requested, t.cash[i], np.maximum(0, t.headroom[i] - current),
            t.gas[i] * self.gas_scale,
        )
        rates = daily_rates(t.supply[i], t.debt[i], t.apr[i], positions)
        if self.mode.startswith("passive"):
            best = 1
        else:
            score = self.interval * (positions * rates).sum(axis=1) - fees
            if self.mode == "risk_aware":
                forecast = t.expected_losses(i, self.window, self.recovery)
                score -= self.interval * (positions * forecast).sum(axis=1)
                risk = redemption_risk(positions, cash, t.scenarios(i, self.window))
                feasible = risk <= BUDGET
                if not feasible.any():
                    feasible = risk <= risk.min() + 1e-12
                best = int(np.argmax(np.where(feasible, score, -np.inf)))
            else:
                best = int(np.argmax(score))

        self.planned_positions = positions[best]
        self.fee = float(fees[best])
        self.cash = float(cash[best])
        self.turnover = float(deposits[best].sum() + withdrawals[best].sum())
        self.switched = bool(withdrawals[best].sum() > 0 and deposits[best].sum() > 0)
        self.constrained = bool(best and np.abs(positions[best] - requested[best]).sum() > 1)
        actions = []
        for name, amount in zip(VENUES, withdrawals[best], strict=True):
            if amount:
                actions.append(ActionToTake(name, Action("withdraw", {"amount_in_notional": float(amount)})))
        for name, amount in zip(VENUES, deposits[best], strict=True):
            if amount:
                actions.append(ActionToTake(name, Action("deposit", {"amount_in_notional": float(amount)})))
        return actions


def replay(tape, begin, end, size, mode, window=60, interval=7, recovery=0.75, gas_scale=1.0):
    book = LendingBook(size, mode, window, interval, recovery, gas_scale)
    rows = []
    for i in range(begin, end + 1):
        current = book.positions()
        rate = daily_rates(tape.supply[i - 1], tape.debt[i - 1], tape.apr[i - 1], current)
        fraction = tape.losses[i] / (tape.supply[i - 1] + current) * np.array([1 - recovery, 1])
        if not 0 <= fraction.min() <= fraction.max() < 1:
            raise ValueError("Invalid realized loss fraction")
        interest = current * rate
        loss = (current + interest) * fraction
        pretrade = current + interest - loss
        nav = book.cash + pretrade.sum()
        available = book.cash + np.minimum(pretrade, tape.cash[i]).sum()
        shortfall = max(REDEMPTION * nav - available, 0) / nav

        book.context = (tape, i, i - begin, i == end)
        book.step(Observation(pd.Timestamp(tape.day[i]), {
            name: SimpleLendingGlobalState(collateral_price=1, debt_price=1,
                                          lending_rate=float((1 + rate[j]) * (1 - fraction[j]) - 1))
            for j, name in enumerate(VENUES)
        }))
        positions = book.positions()
        if not np.allclose(positions, book.planned_positions, atol=1e-7, rtol=1e-10):
            raise ArithmeticError("Fractal execution disagrees with the order plan")
        equity = positions.sum() + book.cash
        if not math.isclose(equity, nav - book.fee, abs_tol=1e-7):
            raise ArithmeticError("Ledger failed the self-financing check")
        risk = redemption_risk(positions[None, :], np.array([book.cash]), tape.scenarios(i, window))[0]
        rows.append({
            "date": pd.Timestamp(tape.day[i]), "equity": equity, "cash": book.cash,
            "aave": positions[0], "morpho": positions[1],
            "redeemable": (book.cash + np.minimum(positions, tape.cash[i]).sum()) / equity,
            "shortfall": shortfall, "forecast_es": risk, "interest": interest.sum(),
            "credit_loss": loss.sum(), "gas": book.fee, "turnover": book.turnover,
            "switch": int(book.switched), "constrained_order": int(book.constrained),
        })
    return pd.DataFrame(rows)


def metrics(path, size):
    equity = np.r_[size, path.equity.to_numpy()]
    # Charge inception gas to the first daily return rather than adding a zero-day return.
    returns = equity[2:] / np.r_[size, equity[2:-1]] - 1
    days = len(path) - 1
    standard = returns.std(ddof=1)
    pnl = equity[-1] - size
    interest, losses, fees = path[["interest", "credit_loss", "gas"]].sum()
    if not math.isclose(pnl, interest - losses - fees, abs_tol=1e-6):
        raise ArithmeticError("PnL attribution does not reconcile")
    return {
        "pnl": pnl, "annualized_pct": 100 * ((equity[-1] / size) ** (365 / days) - 1),
        "sharpe": np.sqrt(365) * returns.mean() / standard if standard > 0 else np.nan,
        "max_drawdown_pct": 100 * (1 - equity / np.maximum.accumulate(equity)).max(),
        "interest": interest, "credit_loss": losses, "gas": fees,
        "turnover_x": path.turnover.sum() / size, "switches": int(path["switch"].sum()),
        "constrained_orders": int(path.constrained_order.sum()),
        "realized_es_pct": 100 * tail_mean(path.shortfall.iloc[1:].to_numpy()),
        "shortfall_days": int((path.shortfall > EPS).sum()),
        "forecast_breach_days": int((path.forecast_es > BUDGET + EPS).sum()),
        "terminal_redeemable_pct": 100 * path.redeemable.iloc[-1],
    }


def run(output):
    tape = Tape(load_market())
    split = int(np.searchsorted(tape.day, SPLIT.to_datetime64()))
    begin, end = max(LOOKBACKS), len(tape.day) - 1
    calibration = []
    for mode in MODES[:2]:
        for window in (LOOKBACKS if mode == "risk_aware" else (60,)):
            for interval in INTERVALS:
                record = metrics(replay(tape, begin, split - 1, SIZES[0], mode, window, interval),
                                 SIZES[0])
                calibration.append({"mode": mode, "window": window, "interval": interval, **record})
    grid = pd.DataFrame(calibration)
    choices = {}
    for mode in MODES:
        subset = grid.loc[grid["mode"] == mode]
        if mode == "risk_aware":
            passed = subset.loc[subset.realized_es_pct <= 100 * BUDGET]
            subset = passed if len(passed) else subset.nsmallest(1, "realized_es_pct")
        if len(subset):
            winner = subset.sort_values(["pnl", "interval", "window"],
                                        ascending=[False, False, False]).iloc[0]
            choices[mode] = int(winner.window), int(winner.interval)
        else:
            choices[mode] = (60, 1)

    all_results, paths, stress = [], [], []
    for size in SIZES:
        for mode in MODES:
            path = replay(tape, split, end, size, mode, *choices[mode])
            all_results.append({"capital": size, "mode": mode, **metrics(path, size)})
            if size == SIZES[0]:
                paths.append(path.assign(mode=mode))
            positions = path[["aave", "morpho"]].iloc[-1].to_numpy()
            util = tape.debt[end] / (tape.supply[end] + positions)
            for recovery in (0.0, 0.75, 1.0):
                for drop in (0.15, 0.30, 0.45):
                    rates = borrower_stress(drop, util, recovery)
                    losses = positions * rates
                    stress.append({"capital": size, "mode": mode, "price_drop": drop,
                                   "aave_recovery": recovery, "aave_loss": losses[0],
                                   "morpho_loss": losses[1], "total_loss": losses.sum()})

    summary = pd.DataFrame(all_results)
    risk = summary.loc[summary["mode"] == "risk_aware"].set_index("capital")
    passive = summary.loc[summary["mode"] == "passive_aave"].set_index("capital")
    capacity = risk[["pnl", "realized_es_pct", "forecast_breach_days",
                     "terminal_redeemable_pct"]].copy()
    capacity["aave_pnl"] = passive.pnl
    capacity["excess_pnl"] = capacity.pnl - capacity.aave_pnl
    capacity["qualifies"] = (capacity.realized_es_pct <= 100 * BUDGET) & (capacity.excess_pnl > 0)
    sensitivity = []
    for scale in (0.5, 1.0, 2.0):
        for recovery in (0.0, 0.75, 1.0):
            for mode in MODES:
                path = replay(tape, split, end, SIZES[0], mode, *choices[mode],
                              recovery=recovery, gas_scale=scale)
                sensitivity.append({"mode": mode, "gas_scale": scale, "aave_recovery": recovery,
                                    **metrics(path, SIZES[0])})
    output.mkdir(parents=True, exist_ok=True)
    grid.to_csv(output / "calibration.csv", index=False)
    pd.DataFrame.from_dict(choices, orient="index", columns=["lookback", "interval"]).rename_axis(
        "mode").to_csv(output / "selected.csv")
    summary.to_csv(output / "summary.csv", index=False)
    test_paths = pd.concat(paths)
    test_paths.to_csv(output / "test-paths.csv", index=False)
    tight_dates = tape.frame.loc[(tape.cash < SIZES[0]).any(axis=1), "date"]
    regimes = test_paths.assign(
        regime=np.where(test_paths.date.isin(tight_dates), "cash below 10k", "both pools at least 10k"),
        pnl=test_paths.interest - test_paths.credit_loss - test_paths.gas,
    )
    regimes.groupby(["mode", "regime"]).agg(
        days=("date", "size"), net_pnl=("pnl", "sum"), shortfall_days=("shortfall", lambda x: (x > EPS).sum()),
    ).to_csv(output / "liquidity-regimes.csv")
    capacity.to_csv(output / "capacity.csv")
    pd.DataFrame(stress).to_csv(output / "liquidation-stress.csv", index=False)
    pd.DataFrame(sensitivity).to_csv(output / "gas-recovery-sensitivity.csv", index=False)
    print(summary.loc[summary.capital == SIZES[0], ["mode", "pnl", "gas", "realized_es_pct"]]
          .to_string(index=False))
    print(capacity.to_string())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "results")
    run(parser.parse_args().output)
