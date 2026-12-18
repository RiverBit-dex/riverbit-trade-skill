# RiverBit 交易 skill

[English](README.en.md)

让你在自己电脑上的 AI（Claude Code、Codex、Cursor 这类能跑命令的）里查 RiverBit DEX 的行情、持仓、金库，并用**你自己的 API 钱包**下单、撤单。

- 私钥在你的电脑上生成，只存在 `~/.riverbit/agent-key`，不经过 RiverBit 的服务器，也不会出现在和 AI 的对话里。
- 现在只支持 **RiverBit 测试网**（`https://pre.riverbit.io`），用的是测试币。
- 网页版的 AI（ChatGPT、Claude 网页版）跑不了本机命令，用不了这个 skill。

## 安全：交出去的是什么

API 钱包是你用主钱包授权的一把**只能下单的钥匙**。链上规定它：

- 只能下单、撤单、改单、调杠杆，**不能转账、提现、存金库**；
- 只能操作授权时绑定的那一个账户（主账户或一个子账户）。

所以这把钥匙万一泄露，最坏的情况是绑定账户里的钱亏掉：可能是乱下单，也可能是被人在冷门市场上对敲转走。因此建议：

1. **绑一个子账户，里面只放你愿意亏掉的钱**，不要绑主账户。
2. **有效期设短**，比如 7 到 30 天，到期再续。
3. 不用了就去 API 页面删掉授权，再删掉本机的 `~/.riverbit/agent-key`。

skill 还有两道防手误的措施，但它们**挡不住被网页诱导、会自己改文件的 AI**，真正兜底的是上面的链上限制和子账户余额：

- 下单、平仓、撤单、调杠杆默认只预览，AI 要先给你看、你同意后才会加 `--confirm` 真正发出。
- 本地上限（`~/.riverbit/config.json`）：单笔最大金额（默认 100 USDC）、最高杠杆（默认 5 倍）、允许交易的币、市价单最大滑点。

## 安装

要先装好 [uv](https://docs.astral.sh/uv/)（它会自动装好两个依赖 eth-account 和 msgpack）。没有 uv 的话，用 `python3 -m pip install eth-account msgpack` 自己装，Python 3.9 以上。

把 `skills/riverbit-trade` 这个目录复制到你的 AI 读取 skill 的位置：

| AI | 放到哪 |
| --- | --- |
| Claude Code | `~/.claude/skills/riverbit-trade/` |
| Codex | `~/.agents/skills/riverbit-trade/` |
| Cursor | `~/.claude/skills/` 或 `~/.codex/skills/` 下都会读 |

```bash
mkdir -p ~/.claude/skills && cp -R skills/riverbit-trade ~/.claude/skills/
```

各家放 skill 的位置会变，以它们当时的官方文档为准。其他 AI 可以让它直接读 `skills/riverbit-trade/SKILL.md`。

## 开始用

1. 对 AI 说「帮我生成 RiverBit 的 API 钱包」。它会运行 `rb.py keygen`，只给你一个地址。
2. 打开 <https://pre.riverbit.io/API>，连主钱包，**粘贴这个地址**（不要用页面上的「生成」），绑定一个子账户、选有效期，用主钱包签名。
3. 对 AI 说「看一下 RiverBit 的状态」。它会运行 `rb.py status`，告诉你这把钥匙在操作哪个账户、什么时候到期。

然后就可以这样用：

- 「BTC 现在多少？盘口怎么样？」
- 「看一下我的持仓和挂单」
- 「按年化排，列出规模超过 1 万的金库，说说各自的风险」
- 「用 50 USDC 在 54000 挂一个 BTC 多单」（AI 会先给你看预览，你同意后才发）
- 「把 ETH 的仓位平掉」

## 撤销

- 在 <https://pre.riverbit.io/API> 删除这个 API 钱包，立即失效。
- 删除本机的钥匙：`rm ~/.riverbit/agent-key`。
- 换一把新钥匙：`rb.py keygen --force`，再去 API 页面授权新地址、删掉旧地址。

## 现在不做的

- 主网：等主网开放后再加。
- builder 费：现在下单不带。
- 转账、提现、存金库：API 钱包本来就不能做，请在网站上操作。

## 开发

```bash
uv run --with eth-account --with msgpack python -m unittest discover -s tests
```

测试不联网。签名用的是链仓库自己的参考签名向量，和链上实际接受的签名逐字节一致。
