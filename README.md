# USDC allocation with redemption and liquidation risk

Dong Xin Rui · Blockchain and Decentralized Finance final project

[Five-page report](report/whitepaper.pdf) · [Data sources](data/README.md)

This is an unlevered allocator for USDC across cash, the Aave V3 Ethereum Core USDC reserve and the Morpho Blue WETH/USDC market with an 86% liquidation LTV. The allocation accounts for deposit-size effects on rates and limits the modeled shortfall on a one-day redemption. Passive Aave, passive Morpho and the rate-only optimizer are comparison rules for the same experiment.

## Reproduce

Tested with Python 3.13, NumPy 2.5.5, pandas 3.1.2, Matplotlib 3.11.2 and the Fractal DeFi commit pinned in the requirements file. Git and internet access are required to install dependencies. Replay and plotting then use the supplied snapshots offline. Building the report also requires XeLaTeX.

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
(cd data && shasum -a 256 -c SHA256SUMS)
python check_backtest.py
python backtest.py
python render_results.py
xelatex -halt-on-error -interaction=nonstopmode -output-directory=report report/whitepaper.tex
xelatex -halt-on-error -interaction=nonstopmode -output-directory=report report/whitepaper.tex
```

The code simulates positions and sends no orders. The optional archive collector refreshes historical chain observations. Its checkpoint option resumes interrupted scans.

## Outputs

| File | Contents |
|---|---|
| calibration.csv and selected.csv | Calibration objectives, risk metrics and frozen parameters |
| summary.csv and test-paths.csv | Test metrics at each size and daily portfolio paths at 10,000 USDC |
| liquidity-regimes.csv | Test attribution on tight-liquidity and ordinary dates |
| capacity.csv | Profit and redemption tests across seven capital sizes |
| liquidation-stress.csv | Conditional supplier losses across ETH shocks and Aave recovery assumptions |
| gas-recovery-sensitivity.csv | Replays with half, base and double gas costs and three recovery assumptions |

The test compares retained holdings on a NAV basis. Liquidation scenarios apply shocks to borrowers' collateral and allocate any residual loss to suppliers. The allocator itself has no debt. The redemption model measures the amount that can be withdrawn over a one-day liquidity shock.
