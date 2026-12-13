"""Align public Ethereum and Morpho observations to a daily UTC series."""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"


def load_market():
    aave = pd.read_csv(DATA / "aave-usdc.csv", parse_dates=["date", "block_time_utc"])
    chain = pd.read_csv(DATA / "archived-chain.csv")
    aave = aave.merge(chain, on=["block", "block_hash"], validate="one_to_one")
    history = json.loads((DATA / "morpho-history.json").read_text())
    history = history["data"]["marketById"]["historicalState"]
    series = {}
    for name, key in (("morpho_supply", "supplyAssets"), ("morpho_debt", "borrowAssets"),
                      ("morpho_apy", "supplyApy"), ("morpho_target", "apyAtTarget")):
        series[name] = pd.Series(
            [float(point["y"]) for point in history[key]],
            index=pd.to_datetime([point["x"] for point in history[key]], unit="s", utc=True),
        )
    morpho = pd.DataFrame(series).sort_index()
    for name in ("morpho_supply", "morpho_debt"):
        morpho[name] /= 1e6
    market = pd.merge_asof(aave.sort_values("block_time_utc"), morpho,
                           left_on="block_time_utc", right_index=True,
                           tolerance=pd.Timedelta(minutes=2))
    dates = pd.date_range(market.date.iloc[0], market.date.iloc[-1], freq="D")
    if len(market) != 255 or not market.date.equals(pd.Series(dates, name="date")):
        raise ValueError("Missing, duplicate or shifted date in the 255-day snapshot")
    required = ["morpho_supply", "morpho_debt", "morpho_apy", "eth_usd", "supply_apr"]
    if not np.isfinite(market[required]).all().all() or (market.eth_usd <= 0).any():
        raise ValueError("Missing rate or price")
    timestamp = pd.to_datetime(market.eth_price_updated, unit="s", utc=True)
    if (timestamp > market.block_time_utc).any():
        raise ValueError("An oracle update is later than its observation")
    if (market[["supplied_tokens", "morpho_supply"]] <= 0).any().any():
        raise ValueError("Nonpositive market supply")
    if (market[["aave_cash", "morpho_contract_cash", "base_fee_wei"]] < 0).any().any():
        raise ValueError("Negative balance or block fee")
    if (market.morpho_supply < market.morpho_debt).any():
        raise ValueError("Negative Morpho market cash")
    market["aave_available"] = np.minimum(market.aave_cash, market.virtual_cash_tokens)
    market["aave_available"] *= market.aave_active * (1 - market.aave_paused)
    market["morpho_available"] = np.minimum(market.morpho_supply - market.morpho_debt,
                                            market.morpho_contract_cash)
    market["aave_headroom"] = np.where(
        market.supply_cap > 0, (market.supply_cap - market.supplied_tokens).clip(lower=0),
        np.inf,
    )
    market.loc[(market.aave_active == 0) | (market.aave_frozen == 1)
               | (market.aave_paused == 1), "aave_headroom"] = 0.0
    market["gas_deposit"] = (market.base_fee_wei + 1e9) * 160_000 * market.eth_usd / 1e18
    market["gas_withdraw"] = (market.base_fee_wei + 1e9) * 120_000 * market.eth_usd / 1e18
    market["weth_drop"] = (-market.eth_usd.pct_change()).clip(lower=0).fillna(0)
    market["aave_deficit_increase"] = market.aave_deficit.diff().clip(lower=0).fillna(0)
    market["morpho_bad_debt"] = 0.0
    market["morpho_liquidations"] = 0
    raw = json.loads((DATA / "morpho-liquidations.json").read_text())
    page = raw["data"]["marketTransactions"]
    events = page["items"]
    unique_events = {(item["txHash"], item["logIndex"]) for item in events}
    if len(events) != len(unique_events) or len(events) != page["pageInfo"]["countTotal"]:
        raise ValueError("Morpho liquidation data contain duplicates or missing pages")
    stamps = pd.to_datetime([int(item["timestamp"]) for item in events], unit="s", utc=True)
    indices = market.block_time_utc.searchsorted(stamps, side="left")
    for i, event in zip(indices, events, strict=True):
        if 0 < i < len(market):
            market.loc[i, "morpho_bad_debt"] += int(event["data"]["badDebtAssets"]) / 1e6
            market.loc[i, "morpho_liquidations"] += 1
    return market
