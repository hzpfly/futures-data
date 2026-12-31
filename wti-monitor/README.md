# WTI 原油 · 15 分钟监控（中国交易所关键时点）

每 15 分钟抓取一次 NYMEX WTI 原油（主力连续 `CL00Y`）价格，并在看板上高亮**中国期货交易所**关键交易时点（日盘/夜盘开盘与收盘、小节休市、集合竞价、中金所股指与国债时点）对应的 WTI 价格。

![看板预览](docs/preview.png)

## 功能

- **15 分钟 K 线**：东方财富 `CL00Y`（北京时间，K 线结束时间），每次抓取合并最近约 7 天，本地保留 60 天到 `data/wti_15m.csv`。
- **关键时点标注**：
  - 图表：日盘（09:00–15:00）蓝色阴影、夜盘（21:00–02:30）金色阴影；金色竖线 + 圆点 + 价格标签标出 09:00 日盘开盘、15:00 日盘收盘、21:00 夜盘开盘、02:30 夜盘收盘（贵金属/原油）。
  - 表格：按交易日列出 15 个关键时点的 WTI 价格、相对上一时点的涨跌、状态（已记录 / 待观察），重点行金色高亮。
- **交易日历规则**：周末与法定节假日休市；节前最后一个交易日**无夜盘**；周五夜盘照常（延续到周六 02:30）；周一到周四凌晨 01:00/02:30 的时点归属前一日夜盘。
- **自包含看板**：`dashboard.html` 内嵌数据，双击即开，每 60 秒自动刷新（切回标签页时立即刷新）；顶部有“今晚无夜盘 / 今日休市 / 数据超过 45 分钟未更新”提示与“下一关键时点”。
- **稳健抓取**：实时快照多数据源回退（新浪 → 腾讯 → 东方财富 → 东方财富延时），失败写日志不破坏已有看板。

## 快速开始

环境：Python 3.9+（**仅标准库，无第三方依赖**）、Windows（使用系统自带 `curl.exe`；无 curl 时回退 `urllib`）。

```powershell
# 抓取一次 + 生成 dashboard.html
python wti_watch.py

# 打开看板
start dashboard.html

# 单元测试（14 个）
python -m unittest discover -s tests -v
```

可选安装为命令：`pip install -e .` → `wti-watch`

## 目录结构

```
wti-monitor/
├── wti_watch.py               # 抓取 → 合并 → 关键时点计算 → 生成看板（单文件）
├── templates/
│   └── dashboard.html         # 看板模板（__PAYLOAD_JSON__ 为数据占位符）
├── calendar/
│   └── cn_holidays.json       # 中国法定节假日（当前覆盖 2027 年）
├── tests/
│   └── test_wti_watch.py      # 单元测试（unittest，无依赖）
├── docs/
│   └── preview.png            # 看板截图
├── pyproject.toml             # 项目元数据 / 入口 wti-watch
├── .gitignore
└── README.md
```

运行后生成（已 gitignore）：

```
dashboard.html                 # 看板（内嵌数据，每次抓取重写）
data/wti_15m.csv               # 合并后的 15 分钟 K 线（60 天）
data/latest.json               # 最近一次快照摘要
data/fetch_log.csv             # 每次抓取日志（成功/失败、报价时间、价格、来源）
data/dashboard_data.json       # 看板完整数据（bars / keypoints / sessions / meta）
```

## 关键时点（北京时间）

| 时点 | 事件 | 分组 |
| --- | --- | --- |
| 01:00 | 夜盘收盘 · 有色 | 夜盘（前一日延续） |
| 02:30 | 夜盘收盘 · 贵金属/原油（SC 原油、黄金白银等） | 夜盘（前一日延续） |
| 08:55 | 日盘集合竞价 | 日盘 |
| 09:00 | 日盘开盘 | 日盘 |
| 09:30 | 股指期货开盘 | 中金所 |
| 10:15 / 10:30 | 上午小节休市 / 恢复交易 | 日盘 |
| 11:30 | 上午收盘 | 日盘 |
| 13:00 | 股指期货午盘开盘 | 中金所 |
| 13:30 | 商品午盘开盘 | 日盘 |
| 15:00 | 日盘收盘 · 商品/股指 | 日盘 |
| 15:15 | 国债期货收盘 | 中金所 |
| 20:55 | 夜盘集合竞价 | 夜盘 |
| 21:00 | 夜盘开盘 | 夜盘 |
| 23:00 | 夜盘收盘 · 多数品种 | 夜盘 |

取价规则：

- 15 分钟 K 线时间戳为**结束时间**，`09:00`、`15:00`、`21:00`、`02:30` 等整点/15 分时点直接取对应 K 线收盘价，即该时点价。
- `08:55`、`20:55` 集合竞价没有对齐的 K 线，取紧邻的上一根（08:45 / 20:45）收盘价，页面标 `≈`；其它时点若缺 K 线，最多向前回退 60 分钟。
- 交易日 = 周一至周五且不在 `calendar/cn_holidays.json` 的 `weekday_holidays` 中（周末调休上班日交易所不开市，不算交易日）。
- 夜盘：`n` 日晚有夜盘 ⇔ `n` 是交易日且次日不是法定节假日。

## 数据源

- **15 分钟 K 线**：东方财富 `https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=102.CL00Y&klt=15`（最近 700 根，合并进 CSV）。
- **实时快照**：新浪 `hq.sinajs.cn/list=hf_CL`（主）→ 腾讯 `qt.gtimg.cn/q=hf_CL` → 东方财富实时 → 东方财富延时。
  - 东方财富 `push2.eastmoney.com` 的实时接口会间歇性断开连接（`RemoteDisconnected`），因此不作主源。
  - 成交量字段依赖东方财富实时接口，不可用时页面不显示成交量、改为显示日内振幅。

## 定时抓取（FtAi 定时任务，推荐）

已在 FtAi 中创建定时任务 **「WTI 行情抓取（每15分钟）」**：

- 触发：cron `1,16,31,46 * * * *`（Asia/Shanghai），即每小时 **:01 / :16 / :31 / :46**，每次抓取在该 15 分钟 K 线收盘后 1 分钟；
- 每次在新的会话里执行：`C:\msys64\mingw64\bin\python.exe D:\Futures\wti\wti_watch.py`；
- 脚本抓取后自动重写 `dashboard.html`，并确保本地静态服务在跑（`http://127.0.0.1:8765/`，仅监听本机，未启动时由脚本后台拉起）；
- 看板地址：**<http://127.0.0.1:8765/dashboard.html>**（FtAi 内置浏览器请用这个地址——它对 `file://` 页面禁止页面内跳转/重载，http 地址才支持自动刷新）。页面每 60 秒带时间戳重载一次，切回标签页时若数据超过 30 秒也立即重载，所以**已打开的看板会自动更新**，无需手动刷新；
- 也可以直接双击本地 `dashboard.html`，在普通 Chrome / Edge 里同样会自动刷新；
- 每次运行只汇报一行结果，成功后自动归档，不占用主会话。

管理：在 FtAi 的定时任务面板里暂停 / 修改 / 删除即可（任务标题 `WTI 行情抓取（每15分钟）`）。手动启动静态服务：`python wti_watch.py --serve`。

说明：依赖 FtAi 处于运行状态；FtAi 未运行期间错过的运行不会补跑，下一次到点继续。脚本无状态，每次都会抓取最近约 700 根 15 分钟 K 线并合并进 `data/wti_15m.csv`，所以不会丢数据。

### 备选：Windows 计划任务（不想依赖 FtAi 时）

```powershell
# 在项目目录下执行；自动取当前 python 与 wti_watch.py 的绝对路径
$py = (Get-Command python).Source
$script = Join-Path $PWD "wti_watch.py"
schtasks /Create /TN "WTI_15min_Monitor" /TR "`"$py`" `"$script`"" /SC MINUTE /MO 15 /ST 00:01 /F
```

管理：

```powershell
schtasks /Query  /TN "WTI_15min_Monitor" /V /FO LIST   # 状态 / 上次结果 / 下次运行
schtasks /Run    /TN "WTI_15min_Monitor"               # 立即抓取一次
schtasks /Change /TN "WTI_15min_Monitor" /DISABLE      # 暂停
schtasks /Change /TN "WTI_15min_Monitor" /ENABLE       # 恢复
schtasks /Delete /TN "WTI_15min_Monitor" /F            # 删除
```

Windows 计划任务以当前用户身份、登录态运行；休眠期间不抓取，唤醒后下一次抓取会补齐最近约 700 根 15 分钟 K 线，不丢数据。

## 自定义

- **改关键时点**：改 `wti_watch.py` 的 `SCHEDULE`（time, 事件, 分组, 图表标注, 表格强调, 归属）与 `SHORT`；同步改 `templates/dashboard.html` 的图例文字。
- **改抓取频率**：修改 FtAi 定时任务的 cron（或删除重建）。脚本无状态，频率可随意调。
- **改样式/布局**：改 `templates/dashboard.html` 后重跑 `wti_watch.py` 重新生成 `dashboard.html`。
- **节假日日历**：`calendar/cn_holidays.json` 目前只覆盖 **2027 年**（国务院办公厅 2026-11-05 通知，只列工作日假期）。2028 年起需补充，否则节假日会被当成交易日、夜盘判断也会出错。

## 已知限制

- 关键时点价格为 15 分钟 K 线收盘价（非逐笔价）；集合竞价时点用前一根收盘价近似（标 `≈`）。
- WTI 电子盘北京时间约 06:00–次日 05:00（夏令时 05:00–次日 04:00），05:00–06:00 无 K 线属正常。
- 东方财富主连 `CL00Y` 换月时切换合约，长周期历史存在主力切换跳空，属主连数据正常现象。
- 若看板顶部提示“超过 45 分钟未更新”，查看 `data/fetch_log.csv` 末尾几行，或确认 FtAi 定时任务「WTI 行情抓取（每15分钟）」是否在运行。

## 说明

本工具仅用于行情观察与学习，不构成投资建议。
