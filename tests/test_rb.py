"""Offline tests for rb.py: signing, price and size rules, request shapes.

Run: uv run --no-project --python '>=3.10' --with-requirements skills/riverbit-trade/scripts/requirements.txt python -m unittest discover -s tests
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import pty
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "riverbit-trade" / "scripts" / "rb.py"


def load_rb(home: str | None = None):
    if home is not None:
        os.environ["RIVERBIT_HOME"] = home
    spec = importlib.util.spec_from_file_location("rb", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["rb"] = module
    spec.loader.exec_module(module)
    return module


os.environ.pop("RIVERBIT_PASSPHRASE", None)  # the tests decide when trading is unattended
rb = load_rb()


# Signatures for the current testnet (chain ID 12589) from testdata/vectors.json of the public
# RiverBit-dex/riverbit-mm-sdk, an independent implementation. The key is that file's public test key.
VECTOR_KEY = "0x" + "01" * 32
VECTORS = [
    (1792168694973, '{"type":"order","orders":[{"a":1,"b":true,"p":"80000","s":"0.001","r":false,"t":{"limit":{"tif":"Alo"}},"c":"0x00000000000000000000000000000001"}],"grouping":"na"}',
     "0xedf4230b95de2814742b82691662b161d5dda8d707de3fac3156f1a999476e6d",
     "0x7fed5aab0e5ffd16c9404b132d6df5381c767c71c052914c55549b8dc1c9dc4c", 28),
    (1792168694973, '{"type":"order","orders":[{"a":2,"b":false,"p":"3500.5","s":"0.25","r":true,"t":{"limit":{"tif":"Gtc"}}}],"grouping":"na"}',
     "0x0a2f3d5e63c9daa810a826d5892a31317338e5ea2ccfbc142485d544f2a3d4c7",
     "0x00cfdb4daba2be8a14a828a70dc9f71dc61087594bb40871b9386bdf6f6cd506", 27),
    (1792168694973, '{"type":"cancel","cancels":[{"a":1,"o":123456789}]}',
     "0x13d1c1a3ab0a398e44a55b09a5695dfa2133640652b766655ee4c27e5722d190",
     "0x060cb81d6f99cb979caf5e769eb821532001005c369c264f53b8e00c643481a5", 28),
    (1792168694973, '{"type":"cancelByCloid","cancels":[{"asset":1,"cloid":"0x00000000000000000000000000000001"}]}',
     "0x86644c4c7a55ca650b8630580709b0abef174304904d5a73d8bf0ca64cf5eb21",
     "0x59b665024344fee04284b7cc522ee67157fffb385fc8fcfecb198acd0e7a0aa4", 28),
]
PASSPHRASE = "correct horse"


def make_home(module) -> str:
    """Write a key protected with a fast KDF, and approved default limits. Returns the private key."""
    from eth_account import Account

    account = Account.create()
    key = "0x" + bytes(account.key).hex()
    module.write_private(module.KEY_FILE, json.dumps(Account.encrypt(key, PASSPHRASE, kdf="pbkdf2", iterations=10)))
    module.save_config(dict(module.DEFAULT_CONFIG), key)
    return key


class SigningTest(unittest.TestCase):
    def test_matches_public_sdk_vectors_for_the_pinned_chain(self):
        pinned = rb.NETWORKS["testnet"]
        for nonce, action, r, s, v in VECTORS:
            signed = rb.sign_l1_action(VECTOR_KEY, json.loads(action), nonce, pinned["agent_chain_id"], pinned["source"])
            self.assertEqual(signed, {"r": r, "s": s, "v": v}, action)

    def test_server_cannot_choose_the_chain_id(self):
        class Server:
            reply: object = {"agentChainId": 12589, "userSignatureNetwork": "Testnet"}

            def info(self, body):
                return self.reply

        server = Server()
        self.assertEqual(rb.chain_signing(server, "testnet"), (12589, "b"))
        for reply in ({"agentChainId": 12588}, {"agentChainId": "12589"}, {}, None):
            server.reply = reply
            with self.assertRaisesRegex(rb.RbError, "12589"):
                rb.chain_signing(server, "testnet")

    def test_hash_commits_to_nonce_vault_and_expiry(self):
        action = {"type": "noop"}
        base = rb.action_hash(action, 1)
        self.assertNotEqual(base, rb.action_hash(action, 2))
        self.assertNotEqual(base, rb.action_hash(action, 1, "0x" + "11" * 20))
        self.assertNotEqual(base, rb.action_hash(action, 1, None, 5))

    def test_chain_id_changes_signature(self):
        action = {"type": "cancel", "cancels": [{"a": 1, "o": 7}]}
        key = VECTOR_KEY
        a = rb.sign_l1_action(key, action, 1, chain_id=12589, source="b")
        b = rb.sign_l1_action(key, action, 1, chain_id=1337, source="b")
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


class HomeTest(unittest.TestCase):
    """Each test gets its own RIVERBIT_HOME and a scripted person at the passphrase prompt."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.environ.pop, "RIVERBIT_HOME", None)
        self.rb = load_rb(directory.name)
        self.asked = []
        self.answers = []

        def ask(text):
            self.asked.append(text)
            return self.answers.pop(0) if self.answers else None

        self.rb.ask_dialog = ask
        self.rb.ask_terminal = lambda text: None


class KeyFileTest(HomeTest):
    def test_keygen_protects_the_key_and_never_prints_it(self):
        from eth_account import Account

        args = type("A", (), {"force": False})()
        self.answers = [PASSPHRASE, PASSPHRASE]
        result = self.rb.cmd_keygen(args, {})
        self.assertEqual(stat.S_IMODE(self.rb.KEY_FILE.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.rb.CONFIG_FILE.stat().st_mode), 0o600)
        self.assertEqual(result["api_wallet_address"], self.rb.agent_address())
        key = bytes(Account.decrypt(json.loads(self.rb.KEY_FILE.read_text()), PASSPHRASE)).hex()
        on_disk = "".join(p.read_text() for p in self.rb.HOME.iterdir())
        for text in (json.dumps(result), on_disk):
            self.assertNotIn(key, text)
            self.assertNotIn(PASSPHRASE, text)
        self.rb.check_config_approved(self.rb.load_config(), "0x" + key)
        with self.assertRaisesRegex(self.rb.RbError, "--force"):
            self.rb.cmd_keygen(args, {})
        self.rb.KEY_FILE.chmod(0o644)
        with self.assertRaisesRegex(self.rb.RbError, "chmod 600"):
            self.rb.read_keystore()

    def test_keygen_refuses_short_or_mistyped_passphrases_and_keeps_the_old_key(self):
        make_home(self.rb)
        before = self.rb.KEY_FILE.read_text()
        for answers in (["short"], [PASSPHRASE, "something else"], [PASSPHRASE, ""], []):
            self.answers = list(answers)
            with self.assertRaises(self.rb.RbError):
                self.rb.cmd_keygen(type("A", (), {"force": True})(), {})
            self.assertEqual(self.rb.KEY_FILE.read_text(), before)

    def test_unprotected_key_from_older_versions_is_not_used(self):
        self.rb.write_private(self.rb.KEY_FILE, VECTOR_KEY + "\n")
        with self.assertRaisesRegex(self.rb.RbError, "keygen --force"):
            self.rb.agent_address()
        self.answers = [PASSPHRASE, PASSPHRASE]
        result = self.rb.cmd_keygen(type("A", (), {"force": True})(), {})
        self.assertEqual(result["replaced_address"], "0x1a642f0e3c3af545e7acbd38b07251b3990914f1")
        self.assertNotIn(VECTOR_KEY, self.rb.KEY_FILE.read_text())


class PromptTest(unittest.TestCase):
    def test_dialog_answers(self):
        replies = iter([(0, "ok:ok:pass\n", ""), (0, "timeout\n", ""), (1, "", "User canceled. (-128)"), (1, "", "no window server")])
        calls = []

        def run(command, **options):
            calls.append(command)
            return subprocess.CompletedProcess(command, *next(replies))

        with mock.patch.object(rb.sys, "platform", "darwin"), mock.patch.object(rb.subprocess, "run", run):
            self.assertEqual(rb.ask_dialog("-e text"), "ok:pass")
            for message in ("nobody answered", "declined"):
                with self.assertRaisesRegex(rb.RbError, message):
                    rb.ask_dialog("text")
            self.assertIsNone(rb.ask_dialog("text"))
        self.assertEqual(calls[0][:2], ["/usr/bin/osascript", "-e"])

    def test_terminal_prompt_reads_without_echo(self):
        pid, fd = pty.fork()
        if pid == 0:  # the child has its own controlling terminal
            answer = rb.ask_terminal("Say it")
            os.write(1, b"MATCH" if answer == PASSPHRASE else b"DIFFERENT")
            os._exit(0)
        seen = b""
        while b"Say it: " not in seen:
            seen += os.read(fd, 1024)
        os.write(fd, PASSPHRASE.encode() + b"\n")
        while True:
            try:
                chunk = os.read(fd, 1024)
            except OSError:
                break
            if not chunk:
                break
            seen += chunk
        os.waitpid(pid, 0)
        os.close(fd)
        self.assertIn(b"MATCH", seen)
        self.assertNotIn(PASSPHRASE.encode(), seen)


class DependencyTest(unittest.TestCase):
    def test_every_dependency_is_pinned_with_hashes(self):
        direct = re.search(r"^# dependencies = \[(.*)\]$", SCRIPT.read_text(), re.M)[1]
        self.assertTrue(all("==" in item for item in direct.split(",")), direct)
        self.assertTrue(SCRIPT.with_name("rb.py.lock").exists())
        requirements = SCRIPT.with_name("requirements.txt").read_text().replace("\\\n", " ")
        rows = [line for line in requirements.splitlines() if re.match(r"[a-z]", line)]
        self.assertGreater(len(rows), 20)
        for row in rows:
            self.assertRegex(row, r"^[a-z0-9-]+==\S+ .*--hash=sha256:")
        for item in re.findall(r'"([^"]+)"', direct):
            self.assertTrue(any(row.startswith(item + " ") for row in rows), item)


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
        if body["type"] == "chainIdentity":
            return {"agentChainId": 12589}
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
        self.assertEqual(order["s"], "0.0009")  # 50 / 55249 floored to 5 decimals: never more than 50 USDC


    def test_sell_far_below_market_counts_at_the_market_price(self):
        # 0.009 BTC is 90 USDC at the 10000 limit, but it fills near 54702.4: about 492 USDC.
        with self.assertRaisesRegex(rb.RbError, "492.32 USDC is above max_order_usd 100"):
            rb.cmd_order(self.args(side="sell", size="0.009", price="10000"), self.config)
        result = rb.cmd_order(self.args(side="sell", size=None, usd="90", price="10000"), self.config)
        self.assertEqual(result["action"]["orders"][0]["s"], "0.00164")
        self.assertEqual(result["would_do"]["approx_notional_usd"], "89.71")
        self.assertIn("81.72% below the market price 54702.4", result["warnings"][0])
        reduce_only = rb.cmd_order(self.args(side="sell", size="0.009", price="10000", reduce_only=True), self.config)
        self.assertEqual(reduce_only["would_do"]["approx_notional_usd"], "492.32")

    def test_order_value_for_each_side_of_the_market(self):
        resting_sell = rb.cmd_order(self.args(side="sell", price="60000"), self.config)
        self.assertEqual(resting_sell["would_do"]["approx_notional_usd"], "60.00")
        self.assertEqual(resting_sell["warnings"], [])
        high_buy = rb.cmd_order(self.args(price="90000"), self.config)
        self.assertEqual(high_buy["would_do"]["approx_notional_usd"], "54.70")
        self.assertEqual(high_buy["would_do"]["max_notional_usd"], "90.00")
        self.assertIn("above the market price", high_buy["warnings"][0])
        with self.assertRaises(rb.RbError):
            rb.cmd_order(self.args(price="110000"), self.config)  # can cost up to 110 USDC
        market_buy = rb.cmd_order(self.args(price=None, market=True, size=None, usd="100"), self.config)
        self.assertLessEqual(Decimal(market_buy["would_do"]["max_notional_usd"]), 100)


class ApprovalTest(HomeTest):
    def setUp(self):
        super().setUp()
        self.key = make_home(self.rb)
        self.client = FakeClient()
        original_info = self.client.info
        self.client.info = lambda body: original_info({**body, "_agent": self.rb.agent_address()})
        self.rb.client_for = lambda config: self.client

    def run_main(self, *argv):
        """Run a command as the AI would. Returns the JSON it prints."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.suppress(SystemExit):
            self.rb.main(list(argv))
        return json.loads(output.getvalue())

    def confirm(self):
        return self.run_main("order", "BTC", "buy", "--size", "0.001", "--price", "50000", "--confirm")

    def test_confirm_alone_sends_nothing(self):
        result = self.confirm()  # nobody to ask
        self.assertFalse(result["ok"])
        self.assertIn("order BTC buy --size 0.001 --price 50000 --confirm", result["run_in_terminal"])
        for answer in ("wrong passphrase", ""):
            self.answers = [answer]
            self.assertFalse(self.confirm()["ok"])
        self.assertEqual(self.client.sent, [])

    def test_passphrase_sends_exactly_what_was_shown(self):
        from eth_account import Account
        from eth_account.messages import encode_typed_data

        self.answers = [PASSPHRASE]
        self.assertTrue(self.confirm()["sent"])
        self.assertIn("order: BUY 0.001 BTC limit 50000 (Gtc)", self.asked[0])
        self.assertIn("approx_notional_usd: 50.00", self.asked[0])
        sent = self.client.sent[0]
        self.assertEqual(sent["signature"], self.rb.sign_l1_action(self.key, sent["action"], sent["nonce"], 12589, "b"))

    def test_limits_edited_in_the_file_stop_the_next_order(self):
        approved = self.rb.CONFIG_FILE.read_text()
        edits = (
            lambda: self.rb.CONFIG_FILE.write_text(approved.replace('"100"', '"100000"')),
            lambda: self.rb.CONFIG_FILE.write_text(json.dumps({"max_order_usd": "100000"})),
            lambda: self.rb.CONFIG_FILE.unlink(),
        )
        for edit in edits:
            edit()
            self.answers = [PASSPHRASE]
            self.assertIn("were not set with", self.confirm()["error"])
        self.assertEqual(self.client.sent, [])

    def test_config_set_needs_the_passphrase(self):
        before = self.rb.CONFIG_FILE.read_text()
        self.assertIn("run_in_terminal", self.run_main("config", "set", "max_order_usd", "500"))
        self.answers = ["wrong passphrase"]
        self.assertFalse(self.run_main("config", "set", "max_order_usd", "500")["ok"])
        self.assertEqual(self.rb.CONFIG_FILE.read_text(), before)
        self.answers = [PASSPHRASE]
        self.assertEqual(self.run_main("config", "set", "max_order_usd", "500")["config"]["max_order_usd"], "500")
        self.assertIn("Change max_order_usd: 100 -> 500", self.asked[-1])
        self.answers = [PASSPHRASE]
        self.assertTrue(self.confirm()["sent"])

    def test_key_file_pointing_at_another_wallet_is_refused(self):
        store = json.loads(self.rb.KEY_FILE.read_text())
        self.rb.write_private(self.rb.KEY_FILE, json.dumps({**store, "address": "ab" * 20}))
        self.answers = [PASSPHRASE]
        self.assertIn("does not belong to", self.confirm()["error"])
        self.assertEqual(self.client.sent, [])

    def unattended(self, passphrase=PASSPHRASE):
        patch = mock.patch.dict(os.environ, {"RIVERBIT_PASSPHRASE": passphrase})
        patch.start()
        self.addCleanup(patch.stop)

    def test_unattended_testnet_trades_without_asking_but_keeps_the_limits(self):
        self.unattended()
        preview = self.run_main("order", "BTC", "buy", "--size", "0.001", "--price", "50000")
        self.assertTrue(preview["preview"])
        self.assertIn("asks nobody", preview["next"])
        self.assertIn("max_order_usd", self.run_main("order", "BTC", "buy", "--size", "0.01", "--price", "50000", "--confirm")["error"])
        self.assertEqual(self.client.sent, [])
        self.assertTrue(self.confirm()["sent"])
        self.assertTrue(self.run_main("leverage", "BTC", "3", "--confirm")["sent"])
        self.assertEqual(self.run_main("config", "set", "max_order_usd", "500")["config"]["max_order_usd"], "500")
        self.assertTrue(self.run_main("order", "BTC", "buy", "--size", "0.005", "--price", "50000", "--confirm")["sent"])
        self.assertEqual(self.asked, [])

    def test_unattended_with_the_wrong_passphrase_sends_nothing(self):
        self.unattended("not the passphrase")
        result = self.confirm()
        self.assertIn("RIVERBIT_PASSPHRASE", result["error"])
        self.assertNotIn("not the passphrase", json.dumps(result))
        self.assertEqual((self.client.sent, self.asked), ([], []))

    def test_network_not_marked_unattended_still_asks_the_person(self):
        self.unattended()
        real = {name: value for name, value in self.rb.NETWORKS["testnet"].items() if name != "unattended"}
        self.rb.NETWORKS["real-funds"] = real
        self.rb.save_config({**self.rb.DEFAULT_CONFIG, "network": "real-funds"}, self.key)
        self.assertIn("run_in_terminal", self.confirm())
        self.assertIn("run_in_terminal", self.run_main("config", "set", "max_order_usd", "500"))
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(self.client.sent, [])
        # Pointing the file back at testnet does not help: the approved limits include the network.
        self.rb.CONFIG_FILE.write_text(self.rb.CONFIG_FILE.read_text().replace("real-funds", "testnet"))
        self.assertIn("were not set with", self.confirm()["error"])
        self.assertEqual(self.client.sent, [])

    def test_unattended_keygen_creates_a_key_but_never_replaces_one(self):
        self.unattended()
        before = self.rb.KEY_FILE.read_text()
        self.assertIn("already exists", self.run_main("keygen", "--force")["error"])
        self.assertEqual(self.rb.KEY_FILE.read_text(), before)
        self.rb.KEY_FILE.unlink()
        result = self.run_main("keygen")
        self.assertEqual((result["ok"], result["unattended"], self.asked), (True, True, []))
        self.assertNotIn(PASSPHRASE, json.dumps(result) + "".join(f.read_text() for f in self.rb.HOME.iterdir()))
        self.assertTrue(self.confirm()["sent"])


if __name__ == "__main__":
    unittest.main()
