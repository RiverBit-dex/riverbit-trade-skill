"""Offline tests for rb.py: signing, price and size rules, request shapes.

Run: uv run --with eth-account --with msgpack python -m unittest discover -s tests
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "riverbit-trade" / "scripts" / "rb.py"


def load_rb(home: str | None = None):
    if home is not None:
        os.environ["RIVERBIT_HOME"] = home
    spec = importlib.util.spec_from_file_location("rb", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["rb"] = module
    spec.loader.exec_module(module)
    return module


rb = load_rb()


class SigningTest(unittest.TestCase):
    def test_matches_chain_cross_implementation_vector(self):
        # Reference vector from the RiverBit chain's own signer: chainId 12580, testnet source "b".
        action = {"type": "cancel", "cancels": [{"a": 1, "o": 7}]}
        sig = rb.sign_l1_action(
            "0x4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a3f362318",
            action, 1791316850972, chain_id=12580, is_mainnet=False,
        )
        self.assertEqual(sig["r"], "0x4b16f228d09e7df4687edd2bc5532e2376674498eadaae8bd784901048dc99fd")
        self.assertEqual(sig["s"], "0x4bef4fe2f002e50ff44254eac1ac7a3f894a28ecffad0d86467268a4df10cb85")
        self.assertEqual(sig["v"], 27)

    def test_hash_commits_to_nonce_vault_and_expiry(self):
        action = {"type": "noop"}
        base = rb.action_hash(action, 1)
        self.assertNotEqual(base, rb.action_hash(action, 2))
        self.assertNotEqual(base, rb.action_hash(action, 1, "0x" + "11" * 20))
        self.assertNotEqual(base, rb.action_hash(action, 1, None, 5))

    def test_chain_id_changes_signature(self):
        action = {"type": "cancel", "cancels": [{"a": 1, "o": 7}]}
        key = "0x4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a3f362318"
        a = rb.sign_l1_action(key, action, 1, chain_id=12589, is_mainnet=False)
        b = rb.sign_l1_action(key, action, 1, chain_id=1337, is_mainnet=False)
        self.assertNotEqual(a["r"], b["r"])


class NumberRulesTest(unittest.TestCase):
    def test_wire_strips_zeros_and_exponents(self):
        self.assertEqual(rb.wire(Decimal("64123.000")), "64123")
        self.assertEqual(rb.wire(Decimal("1E+2")), "100")
        self.assertEqual(rb.wire(Decimal("0.00100")), "0.001")
        self.assertEqual(rb.wire(Decimal("-0")), "0")

    def test_price_rules(self):
        # BTC has szDecimals 5 on PRE: at most 1 decimal, 5 significant figures unless integer.
        self.assertIsNone(rb.price_problem(Decimal("123456"), 5))
        # The chain's price tick is the smaller of a 5-significant-figure step and 10^-(6-szDecimals): a 6-figure mark price
        # such as 54702.4 is not a valid order price, the integer 54702 is.
        self.assertIsNone(rb.price_problem(Decimal("54702"), 5))
        self.assertIsNone(rb.price_problem(Decimal("5470.2"), 5))
        self.assertIn("significant", rb.price_problem(Decimal("54702.4"), 5) or "")
        self.assertIsNone(rb.price_problem(Decimal("0.012346"), 0))
        self.assertIn("decimals", rb.price_problem(Decimal("0.0123456"), 0) or "")
        self.assertIn("positive", rb.price_problem(Decimal("0"), 2))

    def test_round_price(self):
        self.assertEqual(rb.round_price(Decimal("50000.5"), 5), Decimal("50001"))
        self.assertEqual(rb.round_price(Decimal("123456.7"), 5), Decimal("123457"))
        self.assertEqual(rb.round_price(Decimal("0.01234567"), 0), Decimal("0.012346"))
        self.assertEqual(rb.round_price(Decimal("1.234567"), 4), Decimal("1.23"))
        for value, sz in ((Decimal("54766.123"), 5), (Decimal("3.0629012"), 1), (Decimal("0.0570671"), 0)):
            self.assertIsNone(rb.price_problem(rb.round_price(value, sz), sz))

    def test_floor_size(self):
        self.assertEqual(rb.floor_size(Decimal("0.0019999"), 5), Decimal("0.00199"))
        self.assertEqual(rb.floor_size(Decimal("12.9"), 0), Decimal("12"))

    def test_coin_names(self):
        for text in ("btc", "BTC-PERP", "btc-usdc", "BTC/USDC", "BTCUSDC"):
            self.assertEqual(rb.normalize_coin(text), "BTC")


class KeyFileTest(unittest.TestCase):
    def test_keygen_writes_private_file_and_never_prints_key(self):
        with tempfile.TemporaryDirectory() as home:
            module = load_rb(home)
            result = module.cmd_keygen(type("A", (), {"force": False})(), dict(module.DEFAULT_CONFIG))
            key_file = Path(home) / "agent-key"
            self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)
            key = key_file.read_text().strip()
            self.assertNotIn(key[2:], json.dumps(result))
            self.assertEqual(result["api_wallet_address"], module.agent_address())
            with self.assertRaises(module.RbError):
                module.cmd_keygen(type("A", (), {"force": False})(), dict(module.DEFAULT_CONFIG))
            key_file.chmod(0o644)
            with self.assertRaises(module.RbError):
                module.load_key()
        os.environ.pop("RIVERBIT_HOME", None)


class FakeClient:
    """Answers the /info calls cmd_order makes; records nothing is sent without --confirm."""

    base_url = "https://example.invalid"

    def __init__(self):
        self.sent = []
        self.leverage = 3

    def meta(self):
        return [{"name": "RBT", "szDecimals": 2, "maxLeverage": 10}, {"name": "BTC", "szDecimals": 5, "maxLeverage": 20}]

    def market(self, coin):
        return rb.Client.market(self, coin)

    def reference_price(self, coin, asset):
        return Decimal("54702.4")

    def info(self, body):
        if body["type"] == "userRole":
            return {"role": "agent", "data": {"user": "0x" + "aa" * 20}}
        if body["type"] == "rbAgentScopes":
            return [{"address": body["_agent"], "name": "bot", "target": "0x" + "bb" * 20, "targetKind": "subAccount", "validUntil": 1999999999999}]
        if body["type"] == "activeAssetData":
            assert body["user"] == "0x" + "bb" * 20, body
            return {"coin": body["coin"], "leverage": {"type": "cross", "value": self.leverage}}
        raise AssertionError(body)

    def exchange(self, body):
        self.sent.append(body)
        return {"status": "ok", "response": {"type": "order", "data": {"statuses": [{"resting": {"oid": 1}}]}}}


class OrderShapeTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        original_info = self.client.info
        self.agent = "0x" + "cc" * 20
        self.client.info = lambda body: original_info({**body, "_agent": self.agent})
        rb.client_for = lambda config: self.client
        rb.agent_address = lambda: self.agent
        self.config = dict(rb.DEFAULT_CONFIG)

    def args(self, **overrides):
        base = {
            "coin": "btc", "side": "buy", "size": "0.001", "usd": None, "price": "50000", "market": False,
            "slippage_pct": "1", "tif": "gtc", "reduce_only": False, "cloid": "0x0123456789ABCDEF0123456789abcdef", "confirm": False,
        }
        base.update(overrides)
        return type("A", (), base)()

    def test_preview_sends_nothing_and_has_chain_key_order(self):
        result = rb.cmd_order(self.args(), self.config)
        self.assertTrue(result["preview"])
        self.assertEqual(self.client.sent, [])
        self.assertEqual(result["account"] if "account" in result else result["would_do"]["account"], "0x" + "bb" * 20)
        self.assertEqual(
            json.dumps(result["action"], separators=(",", ":")),
            '{"type":"order","orders":[{"a":1,"b":true,"p":"50000","s":"0.001","r":false,'
            '"t":{"limit":{"tif":"Gtc"}},"c":"0x0123456789abcdef0123456789abcdef"}],"grouping":"na"}',
        )

    def test_confirm_command_reuses_preview_cloid(self):
        args = self.args(cloid=None)
        args.argv = ["order", "btc", "buy", "--size", "0.001", "--price", "50000"]
        result = rb.cmd_order(args, self.config)
        cloid = result["would_do"]["cloid"]
        self.assertEqual(result["action"]["orders"][0]["c"], cloid)
        self.assertEqual(
            result["confirm_command"],
            f"rb.py order btc buy --size 0.001 --price 50000 --cloid {cloid} --confirm",
        )
        args.argv = ["order", "btc", "buy", "--size", "0.001", "--price", "50000", "--cloid", "0xold", "--confirm"]
        self.assertTrue(rb.confirm_command(args, cloid).endswith(f"--cloid {cloid} --confirm"))
        self.assertNotIn("0xold", rb.confirm_command(args, cloid))

    def test_cancel_confirm_command_keeps_target_cloid(self):
        args = self.args()
        args.argv = ["cancel", "XRP", "--cloid", "0xabc"]
        self.assertEqual(rb.confirm_command(args), "rb.py cancel XRP --cloid 0xabc --confirm")
        args.argv = ["cancel", "XRP", "--cloid=0xabc"]
        self.assertEqual(rb.confirm_command(args), "rb.py cancel XRP --cloid=0xabc --confirm")

    def test_local_limits(self):
        with self.assertRaises(rb.RbError):
            rb.cmd_order(self.args(size="0.01"), self.config)  # 500 USDC > 100
        self.assertTrue(rb.cmd_order(self.args(size="0.01", reduce_only=True), self.config)["preview"])
        with self.assertRaises(rb.RbError):
            rb.cmd_order(self.args(), {**self.config, "allowed_coins": ["ETH"]})
        with self.assertRaises(rb.RbError):
            rb.cmd_order(self.args(price="50000.55"), self.config)

    def test_order_blocked_when_market_leverage_above_local_max(self):
        self.client.leverage = 20  # exchange default before any leverage command
        with self.assertRaisesRegex(rb.RbError, "rb.py leverage BTC 5"):
            rb.cmd_order(self.args(), self.config)
        self.assertTrue(rb.cmd_order(self.args(reduce_only=True), self.config)["preview"])  # closing stays possible
        self.client.leverage = 5
        self.assertEqual(rb.cmd_order(self.args(), self.config)["would_do"]["leverage"], "5x cross")

    def test_market_order_uses_rounded_worst_price(self):
        result = rb.cmd_order(self.args(price=None, market=True, size=None, usd="50"), self.config)
        order = result["action"]["orders"][0]
        self.assertEqual(order["t"], {"limit": {"tif": "Ioc"}})
        self.assertEqual(order["p"], "55249")  # 54702.4 * 1.01 rounded to 5 significant figures
        self.assertEqual(order["s"], "0.00091")  # 50 / 54702.4 floored to 5 decimals


if __name__ == "__main__":
    unittest.main()
