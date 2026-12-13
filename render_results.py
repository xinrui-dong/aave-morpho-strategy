"""Produce the figures and LaTeX tables used by the report."""
import math

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd

from market_data import ROOT, load_market

RESULTS = ROOT / "results"
LABELS = {
    "risk_aware": "Risk-aware",
    "rate_only": "Rate-only",
    "passive_aave": "Passive Aave",
    "passive_morpho": "Passive Morpho",
}
RAW = r"\\"
STYLES = ("-", "--", "-.", ":")


def table_row(*values):
    return " & ".join(map(str, values)) + " " + RAW


def format_metric(value, digits=2):
    return f"{value:.{digits}f}" if math.isfinite(value) else "--"


def figure_paths(paths):
    fig, axes = plt.subplots(2, 1, figsize=(7.15, 3.2), sharex=True, layout="constrained")
    for (mode, label), style in zip(LABELS.items(), STYLES, strict=True):
        group = paths.loc[paths["mode"] == mode]
        axes[0].plot(group.date, group.equity - 10_000, label=label, linestyle=style)
        axes[1].plot(group.date, 100 * group.morpho / group.equity, linestyle=style)
    axes[0].set_ylabel("Net PnL (USDC)")
    axes[0].legend(ncol=2, frameon=False, fontsize=8)
    axes[1].set_ylabel("NAV supplied to Morpho (%)")
    axes[1].xaxis.set_major_locator(mdates.WeekdayLocator(interval=2))
    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    for axis in axes:
        axis.grid(axis="y", alpha=0.2)
    fig.savefig(RESULTS / "historical-path.pdf")
    plt.close(fig)


def figure_capacity(capacity, summary):
    fig, axes = plt.subplots(1, 2, figsize=(7.15, 2.35), layout="constrained")
    axes[0].plot(capacity.capital, 100 * capacity.excess_pnl / capacity.capital, "o-")
    axes[0].axhline(0, color="0.45", lw=0.8)
    axes[0].set_ylabel("Excess PnL vs Aave (% of capital)")
    for (mode, label), style in zip(LABELS.items(), STYLES, strict=True):
        rows = summary.loc[summary["mode"] == mode]
        axes[1].plot(rows.capital, rows.realized_es_pct, marker="o", ms=3,
                     linestyle=style, label=label)
    axes[1].legend(frameon=False, fontsize=7)
    axes[1].axhline(1, color="0.45", lw=0.8, linestyle="--")
    axes[1].set_ylabel("Worst 5% mean shortfall (% NAV)")
    for axis in axes:
        axis.set_xscale("log")
        axis.set_xticks([10_000, 100_000, 1_000_000], labels=["10k", "100k", "1m"])
        axis.set_xlabel("Starting capital (USDC)")
        axis.grid(axis="y", alpha=0.2)
    fig.savefig(RESULTS / "capacity.pdf")
    plt.close(fig)


def write_tables(summary, selected, capacity, stress, paths, market, robustness):
    base = summary.loc[summary.capital == 10_000].set_index("mode")
    results, attribution, risks, stresses = [], [], [], []
    for mode, label in LABELS.items():
        row = base.loc[mode]
        results.append(table_row(
            label, format_metric(row.pnl), format_metric(row.annualized_pct),
            format_metric(row.sharpe), format_metric(row.max_drawdown_pct, 3),
            format_metric(row.realized_es_pct, 3),
        ))
        attribution.append(table_row(
            label, format_metric(row.interest), format_metric(row.credit_loss),
            format_metric(row.gas), format_metric(row.turnover_x), int(row.switches),
        ))
        risks.append(table_row(
            label, int(row.shortfall_days), int(row.forecast_breach_days),
            int(row.constrained_orders), format_metric(row.terminal_redeemable_pct, 1),
        ))
        severe = stress.loc[(stress.capital == 10_000) & (stress["mode"] == mode)]
        stresses.append(table_row(label, *[format_metric(amount) for amount in
            severe.loc[severe.aave_recovery == 0.75].sort_values("price_drop").total_loss]))
    for name, rows in (("test-table", results), ("pnl-table", attribution),
                       ("liquidity-table", risks), ("stress-table", stresses)):
        (RESULTS / f"{name}.tex").write_text("\n".join(rows) + "\n")
    cap_rows = [table_row(f"{int(row.capital):,}", f"{row.excess_pnl:+,.2f}",
                          f"{row.realized_es_pct:.3f}", "Yes" if row.qualifies else "No")
                for row in capacity.itertuples()]
    (RESULTS / "capacity-table.tex").write_text("\n".join(cap_rows) + "\n")

    model = base.loc["risk_aware"]
    valid = capacity.loc[capacity.qualifies]
    if len(valid):
        cap_statement = f"The largest qualifying size is {int(valid.capital.max()):,} USDC."
    else:
        cap_statement = "No tested size satisfies both conditions."
    pess = robustness.loc[(robustness["mode"] == "risk_aware")
                          & (robustness.aave_recovery == 0.75)]
    largest = summary.loc[summary.capital == summary.capital.max()].set_index("mode")
    values = {
        "LargeRiskTail": f"{largest.loc['risk_aware', 'realized_es_pct']:.3f}",
        "LargeAaveTail": f"{largest.loc['passive_aave', 'realized_es_pct']:.3f}",
        "LargeExcess": f"{largest.loc['risk_aware', 'pnl'] - largest.loc['passive_aave', 'pnl']:+,.2f}",
        "RiskLookback": int(selected.loc["risk_aware", "lookback"]),
        "RiskInterval": int(selected.loc["risk_aware", "interval"]),
        "RateInterval": int(selected.loc["rate_only", "interval"]),
        "RiskPnl": f"{model.pnl:.2f}",
        "RiskVsAave": f"{model.pnl - base.loc['passive_aave', 'pnl']:+.2f}",
        "RiskVsRate": f"{model.pnl - base.loc['rate_only', 'pnl']:+.2f}",
        "RiskTail": f"{model.realized_es_pct:.3f}",
        "RiskShortfalls": int(model.shortfall_days),
        "CapacityFinding": cap_statement,
        "AaveDeficit": f"{market.aave_deficit_increase.sum():,.2f}",
        "MorphoDebt": f"{market.morpho_bad_debt.sum():,.2f}",
        "MorphoLiqCount": int(market.morpho_liquidations.sum()),
        "LowMorpho": int((market.morpho_available < 10_000).sum()),
        "LowAave": int((market.aave_available < 10_000).sum()),
        "TestDays": paths.date.nunique() - 1,
        "GasLow": f"{pess.loc[pess.gas_scale == 0.5, 'pnl'].iloc[0]:.2f}",
        "GasHigh": f"{pess.loc[pess.gas_scale == 2.0, 'pnl'].iloc[0]:.2f}",
    }
    (RESULTS / "values.tex").write_text("\n".join(
        f"\\newcommand{{\\{key}}}{{{value}}}" for key, value in values.items()) + "\n")


def main():
    plt.rcParams.update({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False,
                         "pdf.fonttype": 42})
    paths = pd.read_csv(RESULTS / "test-paths.csv", parse_dates=["date"])
    capacity = pd.read_csv(RESULTS / "capacity.csv")
    figure_paths(paths)
    summary = pd.read_csv(RESULTS / "summary.csv")
    figure_capacity(capacity, summary)
    write_tables(summary,
                 pd.read_csv(RESULTS / "selected.csv", index_col="mode"), capacity,
                 pd.read_csv(RESULTS / "liquidation-stress.csv"), paths, load_market(),
                 pd.read_csv(RESULTS / "gas-recovery-sensitivity.csv"))


if __name__ == "__main__":
    main()
