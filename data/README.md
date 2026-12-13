# Frozen inputs

All dates and blockchain timestamps use UTC. The paired replay covers 255 days from 12 March through 21 November 2026. USDC amounts are divided by 1,000,000 when the source gives integer token units. Reports value USDC at par.

| Input | Provenance |
|---|---|
| aave-usdc.csv | USDC rows from the Aave V3 reserve history collected in Homework 5. The file preserves the archive block, timestamp, hash, provider address, supply, borrow, virtual cash and rates. The source takes one block near each UTC midnight. |
| archived-chain.csv | The archive collector records historical aUSDC and Morpho contract USDC balances, Aave reserve configuration and deficit, ETH/USD and the Ethereum block base fee. It uses dRPC for calls and PublicNode for block headers. |
| morpho-history.json | Raw [Morpho market history](https://docs.morpho.org/developers/blue/tutorials/get-data/) response for the request in morpho-query.json. Snapshot timestamps precede or equal the Aave block. |
| morpho-liquidations.json | Raw market liquidation records from the request in morpho-liquidations-query.json. The loader checks the API's count and unique transaction/log pairs, then books write-offs at the next observable block. |
| aave-weth-usdc-liquidations.csv | Aave V3 Ethereum WETH-collateral and USDC-debt liquidation rows from the Homework 5 Etherscan export. This is contextual evidence. The historical loss model uses differences in the archived USDC deficit instead of treating debt repaid as a write-off. |

## Ethereum identifiers

- Aave V3 Ethereum Core Pool 0x87870bca3f3fd6335c3f4ce8392d69350b4fa4e2.
- USDC 0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48, aUSDC 0x98c23e9d8f34fefb1b7bd6a91b7ff122f4e16f5c.
- Morpho Blue 0xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb, market 0x94b823e6bd8ea533b4e33fbc307faea0b307301bc48763acc4d4aa4def7636cd.
- Chainlink ETH/USD 0x5f4ec3df9cbd43714fe2740f5e3616155c5b8419.

For the replay, the Aave liquidity cap uses the lower of physical USDC and virtual balance. The smaller of market supply less debt and shared contract cash limits Morpho. Other users' future demand is external to the simulator. Same-asset transfers have no swap slippage. The engine values gas using the observed base fee, a 1 gwei priority assumption, fixed per-operation gas and the archive ETH/USD price. Initial approval and bridge costs are excluded.
