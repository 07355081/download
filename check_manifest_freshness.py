#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查 _manifest.json 各数据集的 last_day，超阈值推飞书。

在 gen_dashboard_meta.py 之后运行。历史上多个数据集静默停更而无人发现
（cex-asset-vol 停 10 天、crypto-treasuries 停 45 天、etf-premium-discount
停 105 天），本脚本补上缺失的那道闸门。

已知长期停更项在 THRESHOLDS / EXEMPT 里单列：告警一旦天天刷屏就会被当成
噪音忽略，等于没接。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_MANIFEST = Path("/root/dashboard/public/json/_manifest.json")
DEFAULT_ENV_FILE = Path("/root/dashboard/.env.live")
HTTP_TIMEOUT = 10

# 日更数据集的容忍天数。数据本身通常是"昨天"的，所以 2 天已含一天余量。
DEFAULT_MAX_LAG_DAYS = 2

# 只在交易日更新的数据集：周末与假日会自然滞后，4 天可覆盖周五到周一。
TRADING_DAY_LAG = 4

THRESHOLDS: dict[str, int] = {
    ".": TRADING_DAY_LAG,
    "etf-flow-history": TRADING_DAY_LAG,
    "etf-history": TRADING_DAY_LAG,
    # 已改为从 etf-history 现货 ticker 重建，跟美股交易日走。
    "etf-premium-discount-history": TRADING_DAY_LAG,
    "etf-net-assets-history": TRADING_DAY_LAG,
    "btc-etf-volume": TRADING_DAY_LAG,
    "btc-gold": TRADING_DAY_LAG,
    "strategy-mstr": TRADING_DAY_LAG,
    "tradfi-funding": TRADING_DAY_LAG,
    "tradfi-oi": TRADING_DAY_LAG,
    "tradfi-price": TRADING_DAY_LAG,
    # crypto-treasuries 走每周日 09:00 的全量刷新（run_treasuries_weekly.sh），
    # 正常节奏下最大滞后 7 天，10 天可容纳周更又能在连续两周失败时告警。
    "crypto-treasuries": 10,
    # 本机人工月报。RootData 人机检测绑定出口 IP，机房过不了。
    # 最新闭合月是上月；月中用 14 天会把「这个月还没结束」报成停更。
    "financing-news": 40,
    # 目录里是月度文件。日更最新值在 json 根上的 chain_app_revenue_latest.json。
    "chain-app-revenue": 40,
    # Aave 官方 GraphQL 的 protocolHistory 是每周一个点（周一），不是日频。
    # 正常滞后 6～8 天，10 天能放过一个周期，连续两周没写进来才报警。
    "aave-v4-spokes": 10,
    # 周日收盘到周日收盘，每周一个点。周日收周后要等下一轮日更才写入，
    # 正常滞后 7～8 天；9 天可容纳一周，两周没更新才报警。
    "btc-weekly-move": 9,
    # 公开周持仓 / 自然周占比。周日收周，超过 9 天说明下一周没写进来。
    "bitmine-eth": 9,
    "listed-cex-spot-share": 9,
    # xStocks 三个 Dune 查询 2026-12 起只按自然周出点（周一），
    # 和 Aave 一样按日更阈值必然在周中误报。9 天放过一周，两周没点才报警。
    "xstocks-dune": 9,
    # validatorqueue 的 historical_data 正常是 T-1，偶尔跳一天再回补。
    # 用 2 天会在上游正常回补前就报停更，4 天只抓真正的断更。
    "eth-staking": 4,
    # TON 机器人查询由 xrocket_tg 自己刷新缓存，缓存里最新完整日通常是 T-2。
    # 所有者偶尔漏跑一天就到 3 天，4 天能放过一次漏跑。
    "ton-trading-bots": 4,
    # 储备金证明按月公布。币安多在月初前后更新，40 天够用。
    # OKX 这一期的验证日是 11 月 1 日，下一次往往要到下月月初，
    # 40 天会在新证明还没公布时就报警。55 天只放过一整期。
    "binance-por": 40,
    "okx-por": 55,
    # 自然月序列，最新闭合月是 11 月；文件不会每天改日期。
    "crypto-card-programs": 40,
    "protocol-revenue-monthly": 40,
    # 季度序列，不按日更阈值。
    "solana-quarter": 100,
    "quarter-returns": 100,
    # 官方 IR 一季一份。Q3 财报已经在文件里，不能按日更来催。
    "spacex-ir": 100,
    # 本机生成 + 人工纠错后定期上传，季度级节奏。
    "tag": 120,
}

# 豁免：上游已冻结，或文件本身不含可识别日期字段。纳入告警只会制造噪音。
EXEMPT: dict[str, str] = {
    "etf-aum": "CoinGlass 上游冻结，待核对端点状态",
    "website-traffic": "SimilarWeb 月度，本机手动上传",
    "etf-list": "清单文件，无日期字段",
    "option-max-pain-history": "gen_dashboard_meta 未能解析其日期字段",
    # 查询 9240982 已 404。页面已不在顶栏。额度恢复也拉不回来。
    "cb-stock-dex": "Dune 查询已删除或改为私有",
}

# 事件流：最后一笔可能很久以前，文件里的 updated_at 才是「今天有没有去看」。
WATCH_FILES: dict[str, str] = {
    "ef-wallets": "ef-wallets/transfers.json",
    "multicoin-hype": "multicoin-hype/transfers.json",
    "wallet-watch": "wallet-watch/latest.json",
}


def _ensure_lark_copy() -> None:
    import sys as _sys
    from pathlib import Path as _Path
    folder = _Path(__file__).resolve().parent
    while folder != folder.parent and not (folder / "lark_copy.py").is_file():
        folder = folder.parent
    if str(folder) not in _sys.path:
        _sys.path.insert(0, str(folder))


_ensure_lark_copy()
from lark_copy import as_news

def load_env(path: Path) -> dict[str, str]:
    """读取 .env 风格文件。只取本脚本需要的键，不污染 os.environ。"""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        out[k.strip()] = v
    return out


def gen_lark_sign(secret: str, timestamp: str) -> str:
    """飞书自定义机器人签名：HMAC-SHA256(key=f"{ts}\\n{secret}", msg=""), Base64。"""
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_lark_text(webhook: str, secret: str | None, text: str) -> None:
    text = as_news(text)
    payload: dict[str, object] = {"msg_type": "text", "content": {"text": text}}
    if secret:
        ts = str(int(datetime.now().timestamp()))
        payload["timestamp"] = ts
        payload["sign"] = gen_lark_sign(secret, ts)

    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return  # 部分机器人成功时返回空体
    code = parsed.get("code", parsed.get("StatusCode"))
    if isinstance(code, int) and code != 0:
        msg = parsed.get("msg") or parsed.get("StatusMessage") or body[:200]
        raise RuntimeError(f"Lark rejected: code={code} msg={msg}")


def watch_day(manifest_path: Path, name: str) -> date | None:
    rel = WATCH_FILES.get(name)
    if not rel:
        return None
    path = manifest_path.parent / rel
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("updated_at", "fetched_at", "generated_at"):
        found = parse_day(payload.get(key))
        if found is not None:
            return found
    return None


def parse_day(value: object) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="按阈值检查 manifest 数据新鲜度并推飞书")
    p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    p.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    p.add_argument("--dry-run", action="store_true", help="只打印，不推送")
    p.add_argument(
        "--fail-on-stale",
        action="store_true",
        help="有超阈值项时以退出码 1 结束（默认 0，因为数据滞后是业务状态而非脚本失败）",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    if not args.manifest.is_file():
        raise SystemExit(f"manifest not found: {args.manifest}")

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    datasets = manifest.get("datasets") or {}
    if not datasets:
        raise SystemExit("manifest has no datasets")

    today = date.today()
    stale: list[tuple[str, date, int, int]] = []
    missing: list[str] = []
    exempted: list[str] = []
    ok_count = 0

    for name in sorted(datasets):
        if name in EXEMPT:
            exempted.append(name)
            continue
        limit = THRESHOLDS.get(name, DEFAULT_MAX_LAG_DAYS)
        last_day = watch_day(args.manifest, name) or parse_day(datasets[name].get("last_day"))
        if last_day is None:
            missing.append(name)
            continue
        lag = (today - last_day).days
        if lag > limit:
            stale.append((name, last_day, lag, limit))
        else:
            ok_count += 1

    print(f"manifest generated_at: {manifest.get('generated_at')}")
    print(f"today: {today} | datasets: {len(datasets)}")
    print(f"ok={ok_count} stale={len(stale)} no_date={len(missing)} exempt={len(exempted)}")

    if stale:
        print("\n-- STALE --")
        for name, last_day, lag, limit in stale:
            print(f"  {name:32s} last={last_day} lag={lag}d limit={limit}d")
    if missing:
        print("\n-- NO DATE (未豁免却解析不出日期，需检查) --")
        for name in missing:
            print(f"  {name}")
    if exempted:
        print("\n-- EXEMPT --")
        for name in exempted:
            print(f"  {name:32s} {EXEMPT[name]}")

    alarms = stale + [(n, None, None, None) for n in missing]  # type: ignore[list-item]
    if not alarms:
        print("\nAll datasets within threshold. No alert sent.")
        return

    lines = [f"【数据新鲜度告警】{len(stale) + len(missing)} 项超阈值 / 无日期"]
    for name, last_day, lag, limit in stale:
        lines.append(f"· {name} 滞后 {lag} 天（{last_day}，阈值 {limit} 天）")
    for name in missing:
        lines.append(f"· {name} 解析不出日期")
    gen = manifest.get("generated_at") or "?"
    lines.append(f"manifest: {gen}")
    lines.append("https://data.wublock123.com/dashboard")
    text = "\n".join(lines)

    print("\n-- ALERT TEXT --")
    print(text)

    if args.dry_run:
        print("\n[dry-run] not sending")
    else:
        env = load_env(args.env_file)
        webhook = env.get("LARK_ALERT_WEBHOOK", "").strip()
        secret = env.get("LARK_ALERT_SECRET", "").strip() or None
        if not webhook:
            print(f"\n[WARN] LARK_ALERT_WEBHOOK missing in {args.env_file}; skip sending")
        else:
            try:
                send_lark_text(webhook, secret, text)
                print("\n[sent] Lark alert delivered")
            except (urllib.error.URLError, RuntimeError, TimeoutError) as e:
                print(f"\n[WARN] Lark send failed: {e}")

    if args.fail_on_stale:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
