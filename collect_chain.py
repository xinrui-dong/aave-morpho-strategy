"""Refresh the archived Ethereum block observations used by the offline replay."""
import argparse
import csv
import json
import subprocess
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
RPC = "https://eth.drpc.org"
USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
AUSDC = "0x98c23e9d8f34fefb1b7bd6a91b7ff122f4e16f5c"
POOL = "0x87870bca3f3fd6335c3f4ce8392d69350b4fa4e2"
MORPHO = "0xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb"
ETH_USD = "0x5f4ec3df9cbd43714fe2740f5e3616155c5b8419"


def post(url, body):
    if len(body) > 3:
        return [entry for start in range(0, len(body), 3)
                for entry in post(url, body[start:start + 3])]
    time.sleep(0.20)
    result = subprocess.run(
        ["curl", "--fail", "--silent", "--show-error", "--max-time", "22",
         "--retry", "6", "--retry-delay", "3", "-H", "content-type: application/json",
         "--data-binary", "@-", url],
        input=json.dumps(body if len(body) > 1 else body[0]), capture_output=True, text=True, check=False,
    )
    if result.returncode:
        if len(body) > 1:
            return [entry for item in body for entry in post(url, [item])]
        raise RuntimeError(result.stderr)
    response = json.loads(result.stdout)
    return response if isinstance(response, list) else [response]


def chain_batch(blocks):
    payload = []
    fields = ("aave_cash", "morpho_contract_cash", "configuration", "aave_deficit",
              "price", "block_header")
    for block in blocks:
        tag = hex(block)
        methods = [
            ("eth_call", [{"to": USDC, "data": "0x70a08231" + AUSDC[2:].zfill(64)}, tag]),
            ("eth_call", [{"to": USDC, "data": "0x70a08231" + MORPHO[2:].zfill(64)}, tag]),
            ("eth_call", [{"to": POOL, "data": "0xc44b11f7" + USDC[2:].zfill(64)}, tag]),
            ("eth_call", [{"to": POOL, "data": "0xc952485d" + USDC[2:].zfill(64)}, tag]),
            ("eth_call", [{"to": ETH_USD, "data": "0xfeaf968c"}, tag]),
            ("eth_getBlockByNumber", [tag, False]),
        ]
        for field, (method, params) in zip(fields, methods, strict=True):
            payload.append({"jsonrpc": "2.0", "method": method, "params": params,
                            "id": f"{block}:{field}"})
    headers = [item for item in payload if item["method"] == "eth_getBlockByNumber"]
    calls = [item for item in payload if item["method"] == "eth_call"]
    response = post(RPC, calls)
    response.extend(post("https://ethereum-rpc.publicnode.com", headers))
    values = {item["id"]: item["result"] for item in response if item.get("result")}
    for request in payload:
        if request["id"] not in values:
            value, = post(RPC, [request])
            if not value.get("result"):
                raise RuntimeError(f"Missing result: {value}")
            values[request["id"]] = value["result"]
    rows = []
    for block in blocks:
        def get(name):
            return values[f"{block}:{name}"]

        config = int(get("configuration"), 16)
        header = get("block_header")
        if int(header["number"], 16) != block:
            raise ValueError("Remote returned the wrong block")
        price = get("price")
        rows.append({
            "block": block, "block_hash": header["hash"],
            "aave_cash": int(get("aave_cash"), 16) / 1e6,
            "morpho_contract_cash": int(get("morpho_contract_cash"), 16) / 1e6,
            "supply_cap": (config >> 116) & ((1 << 36) - 1),
            "aave_active": int(bool(config & (1 << 56))),
            "aave_frozen": int(bool(config & (1 << 57))),
            "aave_paused": int(bool(config & (1 << 60))),
            "aave_deficit": int(get("aave_deficit"), 16) / 1e6,
            "eth_usd": int(price[66:130], 16) / 1e8,
            "eth_price_updated": int(price[194:258], 16),
            "base_fee_wei": int(header["baseFeePerGas"], 16),
        })
    return rows


def main():
    with (DATA / "aave-usdc.csv").open(newline="") as stream:
        blocks = [int(row["block"]) for row in csv.DictReader(stream)]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path)
    args = parser.parse_args()
    done = {}
    if args.checkpoint and args.checkpoint.exists():
        for line in args.checkpoint.read_text().splitlines():
            row = json.loads(line)
            done[row["block"]] = row
    for block in blocks:
        if block in done:
            continue
        row, = chain_batch([block])
        done[block] = row
        if args.checkpoint:
            with args.checkpoint.open("a") as checkpoint:
                checkpoint.write(json.dumps(row) + "\n")
        if len(done) % 25 == 0:
            print(f"Archived {len(done)} / {len(blocks)} blocks", flush=True)
    rows = [done[block] for block in blocks]
    output = DATA / "archived-chain.csv"
    temporary = output.with_suffix(".tmp")
    with temporary.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(output)
    print(f"Collected chain state for {len(rows)} historical blocks")


if __name__ == "__main__":
    main()
