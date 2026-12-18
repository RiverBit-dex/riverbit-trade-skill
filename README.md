# RiverBit trading skill

Lets an AI that runs commands on your own computer (Claude Code, Codex, Cursor and similar) read RiverBit DEX prices, positions and vaults, and place or cancel orders with **your own API wallet**.

- The private key is generated on your computer and stored only in `~/.riverbit/agent-key`, encrypted with a passphrase you choose. It never passes through RiverBit's servers and never appears in your conversation with the AI.
- **RiverBit testnet only** for now (`https://pre.riverbit.io`, test funds).
- Web-based AIs (ChatGPT, Claude on the web) cannot run local commands, so they cannot use this skill.
- Works on macOS and Linux.

## Security: what you hand over

An API wallet is a **trading-only key** that your main wallet authorizes. The chain enforces that it:

- can only place, cancel and modify orders and set leverage; it **cannot transfer, withdraw or deposit into vaults**;
- can only act on the one account it was bound to (your main account or one sub-account).

If the key leaks, the worst case is losing what is in the bound account, through bad trades or someone trading against it in an illiquid market. So:

1. **Bind a sub-account that holds only what you are willing to lose**, not your main account.
2. **Use a short validity**, for example 7 to 30 days, and renew it.
3. When you stop using it, remove it on the API page and delete `~/.riverbit/agent-key`.

On top of that, the skill keeps the AI from trading without you:

- **Every order needs your passphrase.** Orders, closes, cancels and leverage changes only preview by default. With `--confirm`, the script shows you what it is about to sign and asks for your passphrase, in a dialog on a Mac or in your own terminal. The key cannot be used without it, so the AI cannot approve its own orders. Never type the passphrase into the chat. The one exception is [unattended trading](#unattended-agents-testnet-only), which you have to turn on and which only works on testnet.
- **Local limits need it too**: max order size (default 100 USDC), max leverage (default 5x; an order is refused while the market's leverage is above it), allowed coins, max market-order slippage. They are in `~/.riverbit/config.json`. If that file is edited directly, the script refuses to sign.
- **Dependencies are locked** to exact versions and hashes, and the chain ID is fixed in the script instead of being taken from the server.

This does **not** stop a program on your computer that rewrites the skill's own files, for example to record your passphrase. Against that, the real limits are the chain rules and the sub-account balance.

## Install

Install [uv](https://docs.astral.sh/uv/); it installs the locked dependencies automatically. Without uv, use Python 3.10 or newer in a virtual environment and run `python -m pip install --require-hashes -r skills/riverbit-trade/scripts/requirements.txt`.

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

1. Ask the AI to "create a RiverBit API wallet". It runs `rb.py keygen`, which asks you to choose a passphrase, and shows you only an address. If no dialog can appear, it gives you the command to run in your own terminal.
2. Open <https://pre.riverbit.io/API>, connect your main wallet, **paste that address** (do not use the page's generate button), bind it to a sub-account, choose a validity, and sign with your main wallet.
3. Ask the AI for "RiverBit status". It runs `rb.py status` and tells you which account the key trades and when it expires.

Then just ask, for example:

- "What is BTC trading at? How deep is the order book?"
- "Show my positions and open orders."
- "List vaults with more than 10,000 USDC, sorted by APR, and explain the risks of each."
- "Place a 50 USDC BTC long at 54000." (The AI shows you a preview first; the order is sent only after you enter your passphrase.)
- "Close my ETH position."

## Unattended agents (testnet only)

For a bot or an autonomous agent that has to trade with nobody at the keyboard, for example a [uAgents](https://github.com/fetchai/uAgents) agent, set `RIVERBIT_PASSPHRASE` in its environment. `rb.py` then takes the passphrase from there instead of asking you, and **every `--confirm` sends at once**. The local limits and the chain's trading-only rule still apply. On a network with real funds the variable is ignored and a person has to approve.

Whoever can read the environment can trade with that key, so give the agent its own key, its own passphrase and a sub-account with test funds only. `RIVERBIT_HOME` keeps that key apart from the one you use yourself.

**1. Set up once**, in the terminal that will start the agent:

```bash
rb() { uv run --locked --script skills/riverbit-trade/scripts/rb.py "$@"; }

export RIVERBIT_HOME=~/.riverbit-bot
read -rs RIVERBIT_PASSPHRASE && export RIVERBIT_PASSPHRASE   # type a new passphrase, at least 8 characters

rb keygen                            # prints the address to authorize on https://pre.riverbit.io/API
rb status                            # continue when "authorized" is true
rb leverage BTC 3 --confirm          # orders are refused while a market is above max_leverage (5), as most are at first
rb config set max_order_usd 200      # optional; the default limit is 100 USDC per order
```

**2. Call it from your agent.** Every command prints JSON:

```python
import json, subprocess

RB = ["uv", "run", "--locked", "--script", "skills/riverbit-trade/scripts/rb.py"]

def rb(*args):
    run = subprocess.run([*RB, *map(str, args)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    result = json.loads(run.stdout)
    if not result["ok"]:
        raise RuntimeError(result.get("error") or result.get("statuses"))
    return result

rb("order", "BTC", "buy", "--usd", 50, "--market", "--confirm")
print(rb("account"))
rb("close", "BTC", "--confirm")
```

Inside an async handler, such as a uAgents `on_interval`, use `await asyncio.to_thread(rb, "account")` so the call does not block the agent.

If an order call fails without a clear answer (a timeout, for example), check `orders` and `fills` before sending it again, or pass your own `--cloid` so you can find the order. `keygen` never replaces an existing key while `RIVERBIT_PASSPHRASE` is set.

## Revoke

- Remove the API wallet on <https://pre.riverbit.io/API>; it stops working right away.
- Delete the local key: `rm ~/.riverbit/agent-key`.
- New key, or forgotten passphrase: `rb.py keygen --force`, then authorize the new address and remove the old one.
- Keys from the first version had no passphrase and are no longer accepted. Replace them the same way.

## Not included yet

- Mainnet.
- Builder fees.
- Transfers, withdrawals and vault deposits: API wallets cannot do them; use the website.

## Development

```bash
uv run --no-project --python '>=3.10' --with-requirements skills/riverbit-trade/scripts/requirements.txt python -m unittest discover -s tests
```

Tests run offline. Signing is checked against the public vectors of [riverbit-mm-sdk](https://github.com/RiverBit-dex/riverbit-mm-sdk) for the current testnet.

To update a dependency, change its version and `exclude-newer` at the top of `rb.py`, then run in `skills/riverbit-trade/scripts`:

```bash
uv lock --script rb.py
uv export --locked --script rb.py --format requirements-txt --no-header -o requirements.txt
```
