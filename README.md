# data-download

为 `data-dashboard` 提供离线数据的 Python 管道。

## 布局

```
<module>/
  download.py          # 拉取 API → cache/*.csv
  csv_to_json.py       # cache → output/json/*.json
  run_all.py           # 可选：串联上述步骤
  cache/               # CSV 中间缓存
  output/json/         # 发布前 JSON（与 dashboard public/json 子目录一致）
```

`coinglass-history/<子模块>/` 与 `public/json/<子模块>/` 一一对应。

## CSV 缺失时从 JSON 读断点（增量下载）

`coinglass-history/_common.py` 中 `read_ohlc_cache` / `read_wide_cache`：

- 先读 `cache/<stem>.csv`
- **若无 CSV**，自动读同模块 `output/json/<stem>.json`（只读，不写 dashboard）
- 环境变量 `DATA_DOWNLOAD_JSON_CACHE_FALLBACK=0` 可关闭

`cex-asset&vol/`（VPS 日更，经 `run_misc_daily.sh`）：

- 中间产物在 `cache/`：`major_vol_切勿删除.csv`、`btc_hourly_data.csv`、`btc_daily_vwap.csv`、`cex_total_assets_daily_wide.csv`、`cex_exchange_daily_balance_btc.csv`、`cex_dynamic_factors_daily.csv`、`cex_volume_pipeline_unified.xlsx`
- 发布面仅 `output/json/` → `copy_to_dashboard.py --only cex` → `public/json/cex-asset-vol/`
- `1.coingecko-vol.py`：无 `cache/major_vol_切勿删除.csv` 则新建近一年；生产只用 **`append`**（补洞 + 最近 2 个 UTC 日 tip）。**禁止日常 `update` 刷近一年**（须同时加 `--i-know-this-rewrites-history`）。`major_vol` 不从 JSON 恢复。
- **闭合月冻结**：存在 `monthly-report/monthly_report_YYYY-MM.xlsx` 的月份为 closed。step4 写 pipeline 前会备份到 `cache/backups/`，再保留 closed 月日度/月度旧值；`csv_to_json` 对 closed 月 prior JSON 优先。无正式月报时行为与从前相同（全量重算开放历史）。
- **月报**：`build_monthly_report.py` 成交量上月读上月报、本月读 pipeline；发布即关账。
- **采样探针（只举证，不改策略）**：`probe_volume_stability.py` 小时采样固定历史日 → `cache/probes/volume_chart_samples.jsonl`；`--summary` 看漂移。cron：`run_volume_probe_hourly.sh`。采样结果**不自动**切换冻结/refresh；若要改代码须人工下令。
- `3.fetch_cex_total_assets_merged.py`：同一次 DefiLlama `/protocol/{slug}` 写 USD wide + 币余额 wide：原生 BTC、ETH 聚合（ETH+WETH+STETH+WEETH+METH+CMETH）、稳定币白名单合计；缺数据为空白非 0。

因此 **不必** 为全部序列预先跑完 CSV 反推，只要有 `output/json` 即可增量更新（`major_vol` 除外）。

`stablecoin/` 使用 `download_defillama.py`（DefiLlama）拉取链级与全网市值，再经 `csv_to_json.py` 发布。

## 发布到 dashboard

```bash
python copy_to_dashboard.py --dry-run
python copy_to_dashboard.py
```

默认目标：`C:\code\data-dashboard\public\json`

## 环境

复制 `.env.example` 为 `.env`，设置 `COINGLASS_API_KEY` 等。

```bash
pip install -r requirements.txt
```

## Dune 额度与地址监控

- 贵查询已降频（Robinhood 7~14 天自跑；Hyperliquid 日常 `--no-execute`）。本地 14 天执行顶 **2100** credits（套餐约 2500，留缓冲）。
- 黑客地址监控见 [`wallet-watch/README.md`](wallet-watch/README.md)（Etherscan/Tronscan/mempool，**不占 Dune**）。

## 更换 Dune API key

key 会过期，需要定期更换。改动只有两处：

```bash
# 本机
D:\Code\data-download\.env      →  DUNE_API_KEY=xxxx

# VPS
/root/data-download/.env        →  DUNE_API_KEY=xxxx
```

改完**必须跑一次自检**：

```bash
python check_dune_keys.py            # 本机
# VPS: cd /root/data-download && .venv/bin/python check_dune_keys.py
```

只发 `GET /query/{id}`，不执行查询、不消耗 credits。退出码 0 表示代码里引用到的所有查询
当前 key 都能读到；1 表示有读不到的。

### 为什么必须自检：私有查询绑账号，不绑 key

Dune 的 `private=True` 查询**只对所属账号的 key 可见**。

- 同一个账号内重新生成 key → 账号没变，私有查询照旧可见，只改 `.env` 就行。
- 换成**另一个账号**的 key → 私有查询留在原账号，新 key 一律 404。

自检脚本会直接指出哪些 query 读不到、被哪些文件引用。典型修复方式：

1. 让原账号把查询共享/公开；或
2. 在当前账号下**重建为 public**（推荐，从此与账号解耦）。

已知案例：`robinhood-chain/stock_compare_download.py` 原用 `9273024`（别账号私有），
换账号后断链，已在当前账号重建为公开查询 **`9345707`**，口径核对重叠日一致。

### 已停用（代码里仍有引用，但不取数）

| query | 状态 |
|---|---|
| `9240982` | Base 上 Coinbase 股票代币 DEX 日成交，**已删除**。改由 `cb-base-stock-dex` 走 GeckoTerminal 免费接口，不占 Dune |
| `8958296` | 旧 Coinbase Base 股票代币查询，**已删除** |

这两条在 `check_dune_keys.py` 的 `RETIRED_QUERIES` 里登记，不算失败。
