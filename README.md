# RiverBit trading skill

Lets an AI that runs commands on your own computer (Claude Code, Codex, Cursor and similar) read RiverBit DEX prices, positions and vaults, and place or cancel orders with **your own API wallet**.

- The private key is generated on your computer and stored only in `~/.riverbit/agent-key`. It never passes through RiverBit's servers and never appears in your conversation with the AI.
- **RiverBit testnet only** for now (`https://pre.riverbit.io`, test funds).
- Web-based AIs (ChatGPT, Claude on the web) cannot run local commands, so they cannot use this skill.

## Security: what you hand over

An API wallet is a **trading-only key** that your main wallet authorizes. The chain enforces that it:

- can only place, cancel and modify orders and set leverage; it **cannot transfer, withdraw or deposit into vaults**;
- can only act on the one account it was bound to (your main account or one sub-account).

If the key leaks, the worst case is losing what is in the bound account, through bad trades or someone trading against it in an illiquid market. So:

1. **Bind a sub-account that holds only what you are willing to lose**, not your main account.
2. **Use a short validity**, for example 7 to 30 days, and renew it.
3. When you stop using it, remove it on the API page and delete `~/.riverbit/agent-key`.

The skill adds two guards against mistakes. They **do not stop an AI that was manipulated by a web page and edits files itself**; the real limits are the chain rules and the sub-account balance:

- Orders, closes, cancels and leverage changes only preview by default. The AI must show you the preview and get your approval before re-running with `--confirm`.
- Local limits in `~/.riverbit/config.json`: max order size (default 100 USDC), max leverage (default 5x; an order is refused while the market's leverage is above it), allowed coins, max market-order slippage.

## Install

Install [uv](https://docs.astral.sh/uv/); it installs the two dependencies (eth-account, msgpack) automatically. Without uv, run `python3 -m pip install eth-account msgpack` (Python 3.9+).

Copy `skills/riverbit-trade` to where your AI loads skills:

| AI | Location |
| --- | --- |
| Claude Code | `~/.claude/skills/riverbit-trade/` |
| Codex | `~/.agents/skills/riverbit-trade/` |
| Cursor | reads `~/.claude/skills/` and `~/.codex/skills/` |

```bash
mkdir -p ~/.claude/skills && cp -R skills/riverbit-trade ~/.claude/skills/
```

These locations change; check each product's current docs. Any other AI can be pointed at `skills/riverbit-trade/SKILL.md` directly.

## Get started

1. Ask the AI to "create a RiverBit API wallet". It runs `rb.py keygen` and shows you only an address.
2. Open <https://pre.riverbit.io/API>, connect your main wallet, **paste that address** (do not use the page's generate button), bind it to a sub-account, choose a validity, and sign with your main wallet.
3. Ask the AI for "RiverBit status". It runs `rb.py status` and tells you which account the key trades and when it expires.

Then just ask, for example:

- "What is BTC trading at? How deep is the order book?"
- "Show my positions and open orders."
- "List vaults with more than 10,000 USDC, sorted by APR, and explain the risks of each."
- "Place a 50 USDC BTC long at 54000." (The AI shows you a preview first and sends only after you approve.)
- "Close my ETH position."

## Revoke

- Remove the API wallet on <https://pre.riverbit.io/API>; it stops working right away.
- Delete the local key: `rm ~/.riverbit/agent-key`.
- New key: `rb.py keygen --force`, then authorize the new address and remove the old one.

## Not included yet

- Mainnet.
- Builder fees.
- Transfers, withdrawals and vault deposits: API wallets cannot do them; use the website.

## Development

```bash
uv run --with eth-account --with msgpack python -m unittest discover -s tests
```

Tests run offline. Signing is checked against the chain's own reference signature vector.
