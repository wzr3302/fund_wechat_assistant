# 多账户基金微信投研助手

这是一个本地运行的小软件，用来按 11:35、14:20、22:00 自动生成基金持仓和市场分析报告，并推送到微信通道。

## 支持的能力

- 多账户持仓管理：按账户、基金、板块统计持仓占比、估算盈亏、止盈止损提醒。
- 市场监控：抓取 A 股指数、板块、涨跌家数、涨停跌停、基金估值、美股指数等数据；接口失败时会标注未获取。
- 投资分析：按持仓板块输出持有、加仓、减仓逻辑。
- 三段报告：11:35 午盘总结、14:20 12大板块尾盘看板、22:00 收盘复盘和次日预判。

> 说明：程序输出是投研辅助和仓位纪律提醒，不构成投资建议。

## 1. 准备配置

复制配置和持仓文件：

```powershell
cd C:\Users\wuzen\Documents\Codex\2026-06-29\ai-1-2-3-4\outputs\fund_wechat_assistant
Copy-Item config.example.json config.json
Copy-Item holdings.example.csv holdings.csv
```

然后编辑 `config.json`：

- 把 `paths.holdings_csv` 改成 `holdings.csv`。
- 把 `push.channel` 改成你要用的微信通道。
- 推荐个人微信通知使用 `pushplus` 或 `serverchan`；企业微信群机器人使用 `wecom`。

微信通道示例：

```json
"push": {
  "channel": "pushplus",
  "wecom_webhook_url": "",
  "pushplus_token": "你的PushPlus Token",
  "serverchan_send_key": ""
}
```

企业微信群机器人示例：

```json
"push": {
  "channel": "wecom",
  "wecom_webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxx",
  "pushplus_token": "",
  "serverchan_send_key": ""
}
```

## 2. 填写持仓

编辑 `holdings.csv`，每行一只基金。

字段含义：

- `账户`：比如支付宝、天天基金、证券账户。
- `基金代码`：6位基金代码。
- `基金名称`：基金简称，方便报告里阅读。
- `板块`：归属板块，需要尽量和 `config.json` 里的 `boards.name` 一致。
- `份额`：持有份额；不知道时可以留空，但需要填 `成本金额` 和 `成本净值`。
- `成本金额`：投入成本。
- `成本净值`：买入或持仓成本净值。
- `当前净值`：备用当前净值；接口取不到估值时用它兜底。
- `止损比例` / `止盈比例`：止损、止盈比例，填 `-8` 表示 -8%，填 `15` 表示 15%。

## 3. 先测试报告

离线测试，不访问网络、不推送：

```powershell
python fund_assistant.py run --config config.json --slot noon --dry-run --offline
```

联网生成但不推送：

```powershell
python fund_assistant.py run --config config.json --slot tail --dry-run
```

测试微信推送：

```powershell
python fund_assistant.py test-push --config config.json
```

## 4. 开启每天自动推送

方式 A：注册 Windows 定时任务，推荐。

```powershell
.\install_windows_tasks.ps1
```

它会注册三个任务：

- `FundWechatAssistant-Noon`：每天 11:35
- `FundWechatAssistant-Tail`：每天 14:20
- `FundWechatAssistant-Night`：每天 22:00

方式 B：常驻运行。

```powershell
.\start_daemon.ps1
```

## 5. 板块看板怎么更准

`config.json` 里每个板块可以填：

- `keywords`：新闻匹配关键词。
- `fund_codes`：这个板块对应的基金代码。
- `secid`：东方财富板块代码，可留空；留空时程序会用板块名称和关键词自动匹配行业/概念板块。

如果你发现某个板块自动匹配不准确，就手动填写 `secid`。例如指数里 `1.000001` 是上证指数，`0.399006` 是创业板指；东方财富行业/概念板块通常类似 `90.BKxxxx`。

## 6. 报告文件

每次运行都会在 `reports` 目录保存一份 Markdown 报告，方便回看和复盘。
