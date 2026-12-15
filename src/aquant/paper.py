"""反攻 E 模拟盘。盘后收取全池行情，核对历史并逐日发布，只写本地文件。"""

import argparse
from contextlib import contextmanager, redirect_stdout
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from aquant.current import verify_current
from aquant.paper_feed import BaoStockFeed
from aquant.paper_inputs import History, collect, digest, encode
from aquant.paper_report import build_report
from aquant.years_data import decode

START, END = date(2026, 12, 15), date(2027, 12, 15)
CST = timezone(timedelta(hours=8))
FILES = ("input.json", "account.json", "report.md")
VERSION = "E-47-v1"


def clock():
    return datetime.now(CST)


@contextmanager
def exclusive(root):
    """同一账户只能有一个写进程。进程退出后操作系统释放锁。"""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a+b") as handle:
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def receipt(previous, files):
    return digest(encode([previous, {k: digest(v) for k, v in files.items()}]))


def publish(root, previous, frame, account, report):
    """同卷临时目录改名。半写入的行情和报告不能成为有效日结。"""
    files = {"input.json": encode(frame), "account.json": encode(account), "report.md": report}
    marker = receipt(previous, files)
    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / frame["day"]
        stage.mkdir()
        for name, content in files.items():
            (stage / name).write_text(content, encoding="utf-8", newline="")
        (stage / "sha256.txt").write_text(marker, encoding="ascii")
        stage.rename(root / "days" / frame["day"])
    # 独立记录链尾，避免最后几天目录丢失后自动回退、重抓和重复发布。
    stamp = root / ".head.tmp"
    stamp.write_text(encode(dict(day=frame["day"], receipt=marker)), encoding="utf-8")
    stamp.replace(root / "head.json")
    return marker


def restore(root, start, stop, dry):
    history, accounts = History(), []
    marker = digest(encode([VERSION, start, stop, dry]))
    head = root / "head.json"
    witness = json.loads(head.read_text(encoding="utf-8")) if head.exists() else None
    for folder in sorted((root / "days").iterdir()):
        day = date.fromisoformat(folder.name)
        files = {name: (folder / name).read_bytes().decode("utf-8") for name in FILES}
        marker = receipt(marker, files)
        if marker != (folder / "sha256.txt").read_text(encoding="ascii"):
            raise ValueError(f"{day} 账户或快照校验失败，保留现场。")
        if witness and folder.name == witness["day"]:
            if witness["receipt"] != marker:
                raise ValueError("本地日结与上次记录的校验值不同。")
            witness = None
        frame = json.loads(files["input.json"], object_hook=decode)
        account = json.loads(files["account.json"])
        if not start <= day <= stop or frame["day"] != folder.name or account["date"] != folder.name:
            raise ValueError("日结日期或账户区间不符。")
        history.append(frame)
        accounts.append(account)
    if witness:
        raise ValueError("缺少已封存的日结，禁止倒退或重新出账。")
    if accounts:
        result, leaders = history.run()
        check_prior(result, accounts)
        current, _ = report_for(history, result, leaders, dry, stop, frame)
        if encode(current) != encode(accounts[-1]):
            raise ValueError("恢复出的末日账本或待执行单与封存结果不符。")
    return history, accounts, marker


def check_prior(result, accounts):
    """重算不得改变历史权益，且每一张待执行单都须在下一开盘留下处置记录。"""
    if len(result.daily) not in (len(accounts), len(accounts) + 1):
        raise ValueError("回放日历与已封存账本长度不符。")
    for row, saved in zip(result.daily, accounts):
        if any(str(v) != str(saved[k]) for k, v in row.items()):
            raise ValueError(f"{row['date']} 历史日结发生变化，停止推进。")
    if accounts and len(result.daily) > len(accounts):
        day = result.daily[len(accounts)]["date"]

        def keys(rows):
            fields = ("symbol", "side", "signal_date", "rank", "target_weight", "pool_rank",
                      "trigger", "exit_type", "reason", "signal_amount")
            return sorted(encode([o.get(key) for key in fields]) for o in rows)

        if keys(accounts[-1]["pending"]) != keys(o for o in result.orders if o["trade_date"] == day):
            raise ValueError(f"{day} 开盘处理与上次日结的委托不一致。")


def report_for(history, result, leaders, dry, stop, frame):
    today = history.days[-1]
    names = {}
    for year, pool in history.names.items():
        if year <= today.year:
            names.update(pool)
    account, report = build_report(result, leaders, names, history.index, dry, not dry and today == stop)
    if not dry:
        observed = datetime.fromisoformat(frame["observed_at"])
        account["delayed"] = observed.date() > today
        if account["delayed"]:
            report = f"> 延后补账。{today} 的信号在北京时间 {observed:%Y-%m-%d %H:%M} 才完成复算。\n\n" + report
    return account, report


def update(root, *, start=START, stop=END, dry=False, through, offline=False, source=BaoStockFeed):
    """调用方持有账户锁。只按完整的开市日序列推进，不接受自选证券或交易参数。"""
    verify_current()
    (root / "days").mkdir(parents=True, exist_ok=True)
    history, accounts, marker = restore(root, start, stop, dry)
    if offline:
        if not history.days:
            raise ValueError("没有已封存的日结，无法离线核验。")
        return f"已离线复核 {len(accounts)} 日", accounts[-1]
    cutoff = min(through, stop)
    if history.days and history.days[-1] > cutoff:
        raise ValueError("本机日期早于当前账本，请检查时钟。")
    if history.days and history.days[-1] == cutoff:
        return "该日已入账，不重复成交", accounts[-1]
    if cutoff < start:
        return "尚未到首个收盘信号日", None

    # 只用预先公布的开市日历定位年末。次年成分绝不提前用于排名。
    year_end = date(2026, 12, 31)
    until = max(cutoff, year_end) if cutoff >= date(2026, 12, 21) else cutoff
    with source() as feed:
        calendar = feed.calendar(start - timedelta(days=60), until)
        if calendar != sorted(set(calendar)) or start not in calendar:
            raise ValueError("首个信号日不在开市日历内，或日历顺序异常。")
        all_days = [d for d in calendar if start <= d <= cutoff]
        if history.days != all_days[:len(history.days)]:
            raise ValueError("过往开市日历与已封存账本不符。")
        last_2026 = max(d for d in calendar if d.year == 2026) if until >= year_end else None
        if not dry and cutoff > START and all_days[1:2] != [date(2026, 12, 16)]:
            raise ValueError("首个成交日与登记不一致。")
        count = len(accounts)
        while len(accounts) < len(all_days):
            first = all_days[len(accounts)]
            group = [d for d in all_days[len(accounts):] if d.year == first.year]
            symbols = history.required(first.year)
            if symbols != set(history.names[first.year]):
                group = [first]  # 逐日判断调出股是否仍需行情
            for frame in collect(feed, root, group, calendar, symbols, history.series):
                day = date.fromisoformat(frame["day"])
                if day == last_2026:
                    frame["next_pool"] = feed.constituents(day)
                history.append(frame)
                result, leaders = history.run()
                check_prior(result, accounts)
                frame["observed_at"] = clock().isoformat(timespec="seconds")
                account, report = report_for(history, result, leaders, dry, stop, frame)
                marker = publish(root, marker, frame, account, report)
                accounts.append(account)
    if len(accounts) == count:
        return "休市，沿用最近一次日结", accounts[-1]
    return f"新增 {len(accounts) - count} 个开市日日结", accounts[-1]


def log(root, status):
    data = encode(status) + "\n"
    with (root / "runs.jsonl").open("a", encoding="utf-8", newline="") as handle:
        handle.write(data)
    tmp = root / ".status.tmp"
    tmp.write_text(data, encoding="utf-8", newline="")
    tmp.replace(root / "status.json")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/paper_e"), help="本地数据根目录")
    parser.add_argument("--dry-run", nargs=2, type=date.fromisoformat, metavar=("START", "END"),
                        help="独立干跑的首个信号日和最后一个收盘日，格式 YYYY-MM-DD")
    parser.add_argument("--offline", action="store_true", help="只复核已封存日结，不访问数据源")
    args = parser.parse_args(argv)
    now = clock()
    through = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
    dry = bool(args.dry_run)
    start, stop = args.dry_run or (START, END)
    if dry and (start.year != 2026 or not date(2026, 12, 1) <= start <= stop <= min(through, END)):
        parser.error("干跑须从 2026 年 12 月的开市日开始，终点不得晚于已收盘日或验证期末。")
    root = args.root / (f"dry-{start}-{stop}" if dry else "live")
    status = dict(at=now.isoformat(timespec="seconds"), through=str(min(through, stop)), dry_run=dry,
                  offline=args.offline, version=VERSION, start=str(start), stop=str(stop))
    try:
        with exclusive(root):
            prior = {d.name for d in (root / "days").glob("????-??-??")}
            try:
                # SDK 的登录提示送到 stderr。标准输出只给调度程序一行 JSON。
                with redirect_stdout(sys.stderr):
                    message, account = update(root, start=start, stop=stop, dry=dry,
                                              through=through, offline=args.offline)
            except Exception as exc:
                done = sorted((root / "days").glob("????-??-??"))
                status["new_days"] = [d.name for d in done if d.name not in prior]
                status.update(ok=False, message=f"暂停推进，待补齐或核查后重试。{type(exc).__name__} {exc}",
                              last_committed=None, last_directory=done[-1].name if done else None)
                log(root, status)
                print(encode(status))
                return 2
            status.update(ok=True, message=message, last_committed=None,
                          new_days=sorted(d.name for d in (root / "days").glob("????-??-??") if d.name not in prior))
            if account:
                day = str(account["date"])
                status.update(last_committed=day, equity=str(account["equity"]),
                              report=str(root / "days" / day / "report.md"))
            log(root, status)
            print(encode(status))
    except OSError as exc:
        print(f"账户锁或本地文件不可用，停止本次操作。{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
