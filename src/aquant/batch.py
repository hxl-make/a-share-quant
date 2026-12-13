"""批量回测编排器（串行子进程、断点续跑、排他锁、WAL 恢复、限流暂停与离线复现）。"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Iterator, Optional
import uuid

import duckdb

from aquant import ENGINE_VERSION
from aquant.config import AquantError, DEFAULT_INITIAL_CASH, classify_symbol_prefix, normalize_symbol
from aquant.data.store import DataStore
from aquant.pools import FrozenPool, PoolItem, load_and_verify_pool, load_and_verify_pool_with_bytes
from aquant.report.batch_html import BATCH_REPORT_VERSION, generate_batch_reports
from aquant.runner import WorkerItemResult, resolve_strategy, run_batch_worker_item
from aquant.selection import load_and_verify_selection, validate_selection_context


class BatchConfigError(AquantError):
    """批量参数、指纹冲突或不可恢复配置错误（对应退出码 2）。"""


class BatchLockError(AquantError):
    """运行目录或数据库排他锁冲突。"""


class BatchReplayError(AquantError):
    """离线复现缺少绑定快照或快照完整性校验失败。"""


@contextmanager
def _exclusive_file_lock(lock_path: Path) -> Iterator[None]:
    """跨平台 OS 排他文件锁（进程异常终止时由操作系统自动释放）。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = lock_path.open("a+b")
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            import msvcrt

            class _OVERLAPPED(ctypes.Structure):
                _fields_ = [
                    ("Internal", ctypes.c_void_p),
                    ("InternalHigh", ctypes.c_void_p),
                    ("Offset", wintypes.DWORD),
                    ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE),
                ]

            handle = msvcrt.get_osfhandle(f.fileno())
            overlapped = _OVERLAPPED()
            # LOCKFILE_FAIL_IMMEDIATELY (0x1) | LOCKFILE_EXCLUSIVE_LOCK (0x2)
            ok = ctypes.windll.kernel32.LockFileEx(
                wintypes.HANDLE(handle), 0x00000003, 0, 1, 0, ctypes.byref(overlapped)
            )
            if not ok:
                raise BatchLockError(f"无法获取排他锁（另一批次正在运行）: {lock_path}")
        else:
            import fcntl

            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise BatchLockError(f"无法获取排他锁（另一批次正在运行）: {lock_path}") from exc

        try:
            yield
        finally:
            if os.name == "nt":
                import ctypes
                from ctypes import wintypes
                import msvcrt

                class _OVERLAPPED_U(ctypes.Structure):
                    _fields_ = [
                        ("Internal", ctypes.c_void_p),
                        ("InternalHigh", ctypes.c_void_p),
                        ("Offset", wintypes.DWORD),
                        ("OffsetHigh", wintypes.DWORD),
                        ("hEvent", wintypes.HANDLE),
                    ]

                handle = msvcrt.get_osfhandle(f.fileno())
                overlapped_u = _OVERLAPPED_U()
                ctypes.windll.kernel32.UnlockFileEx(
                    wintypes.HANDLE(handle), 0, 1, 0, ctypes.byref(overlapped_u)
                )
            else:
                import fcntl

                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
    finally:
        f.close()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    content = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(path, content)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _git_trace_info(repo_root: Path) -> dict[str, Any]:
    """仅用于 manifest 追溯（不进入兼容性指纹，避免合并提交号变化导致拒绝恢复）。"""
    info: dict[str, Any] = {"git_head": None, "git_dirty": None}
    try:
        r_head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r_head.returncode == 0:
            info["git_head"] = r_head.stdout.strip()
        r_st = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r_st.returncode == 0:
            info["git_dirty"] = bool(r_st.stdout.strip())
    except Exception:
        pass
    return info


def _dep_versions() -> dict[str, str]:
    pkgs = ("baostock", "duckdb", "jinja2", "numpy", "pandas", "requests")
    out: dict[str, str] = {}
    for p in pkgs:
        try:
            out[p] = importlib.metadata.version(p)
        except importlib.metadata.PackageNotFoundError:
            out[p] = "unknown"
    return out


def compute_compatibility_fingerprint(
    *,
    pool_id: str,
    start_date: date,
    end_date: date,
    initial_cash: Decimal,
    slippage_ticks: int,
    strategy_name: str,
    strategy_params: dict[str, Any],
    strategy_source_hash: str,
) -> tuple[str, dict[str, Any]]:
    """计算恢复/复现兼容性指纹（基于代码内容摘要、策略参数、规则/费率与依赖版本）。"""
    pkg_dir = Path(__file__).resolve().parent
    core_rel_paths = (
        "__init__.py",
        "config.py",
        "models.py",
        "runner.py",
        "data/schema.py",
        "data/store.py",
        "engine/base.py",
        "engine/rules.py",
        "engine/ledger.py",
        "factors/adjust.py",
        "report/metrics.py",
        "report/batch_html.py",
        "strategies/base.py",
        "strategies/ma_cross.py",
    )
    module_hashes = {
        rel: _sha256_file(pkg_dir / rel) for rel in core_rel_paths if (pkg_dir / rel).exists()
    }
    payload = {
        "pool_id": pool_id,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "initial_cash": str(initial_cash),
        "slippage_ticks": int(slippage_ticks),
        "strategy_name": strategy_name,
        "strategy_params": strategy_params,
        "strategy_source_hash": strategy_source_hash,
        "engine_version": ENGINE_VERSION,
        "batch_report_version": BATCH_REPORT_VERSION,
        "module_hashes": module_hashes,
        "dep_versions": _dep_versions(),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), payload


def _resolve_strategy_and_hash(
    strategy_arg: Optional[str],
    strategy_file: Optional[str],
    strategy_kwargs: Optional[dict[str, Any]] = None,
) -> tuple[str, dict[str, Any], str, Optional[str]]:
    strategy = resolve_strategy(
        strategy_arg,
        strategy_file=strategy_file,
        strategy_kwargs=strategy_kwargs,
    )
    import inspect

    src_file = inspect.getsourcefile(type(strategy))
    src_hash = _sha256_file(Path(src_file)) if src_file else hashlib.sha256(b"unknown").hexdigest()
    return strategy.name, strategy.params(), src_hash, src_file


def _default_item_record(item: PoolItem, pool_source: str) -> dict[str, Any]:
    return {
        "code": item.code,
        "raw_code": item.raw_code,
        "pool_name": item.name,
        "security_name": item.name if item.name != "名称未知" else "",
        "pool_rank": item.rank,
        "source_rank": item.source_rank,
        "sample_order": item.sample_order,
        "pool_item_source": item.source or pool_source,
        "segment": item.segment,
        "industry_tag": item.industry_tag,
        "board_prefix": item.board_prefix,
        "status": "pending",
        "reason_code": "pending",
        "reason_detail": "",
        "bound_snapshot_id": "",
        "reused_snapshot": False,
        "snapshot_commit_unverified": False,
        "snapshot_id": "",
        "snapshot_source": "",
        "snapshot_created_at": "",
        "snapshot_cutoff_date": "",
        "net_return": None,
        "annualized_return": None,
        "max_drawdown": None,
        "sharpe_ratio": None,
        "win_rate": None,
        "trade_count": None,
        "buy_count": None,
        "sell_count": None,
        "rejection_count": None,
        "total_fees": None,
        "final_equity": None,
        "trading_days": None,
        "closed_trade_count": None,
        "closed_trade_wins": None,
        "ledger_sha256": "",
    }


def _item_path(run_dir: Path, rank: int, code: str) -> Path:
    safe_code = code.replace(".", "_")
    return run_dir / "items" / f"{rank:04d}_{safe_code}.json"


def _load_all_items(run_dir: Path, pool: FrozenPool) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for item in pool.items:
        p = _item_path(run_dir, item.rank, item.code)
        if p.exists():
            records.append(json.loads(p.read_text(encoding="utf-8")))
        else:
            rec = _default_item_record(item, pool.source)
            _atomic_write_json(p, rec)
            records.append(rec)
    return records


WorkerRunnerFn = Callable[..., WorkerItemResult]


def _subprocess_worker_runner(
    *,
    db_path: Path,
    symbol: str,
    start_date: date,
    end_date: date,
    strategy_arg: Optional[str],
    strategy_file: Optional[str],
    initial_cash: Decimal,
    slippage_ticks: int,
    bound_snapshot_id: Optional[str],
    reused_snapshot: bool,
    offline: bool,
    write_detail_reports: bool,
    detail_output_dir: Optional[Path],
    result_file: Path,
    timeout_seconds: float,
    socket_timeout: float,
    selection_file: Optional[str] = None,
) -> WorkerItemResult:
    cmd = [
        sys.executable,
        "-m",
        "aquant",
        "--db",
        str(db_path),
        "_batch-worker",
        "--symbol",
        symbol,
        "--start",
        start_date.isoformat(),
        "--end",
        end_date.isoformat(),
        "--cash",
        str(initial_cash),
        "--slippage-ticks",
        str(slippage_ticks),
        "--result-file",
        str(result_file),
        "--socket-timeout",
        str(socket_timeout),
    ]
    if strategy_arg:
        cmd.extend(["--strategy", strategy_arg])
    if strategy_file:
        cmd.extend(["--strategy-file", strategy_file])
    if selection_file:
        cmd.extend(["--selection-file", selection_file])
    if bound_snapshot_id:
        cmd.extend(["--snapshot-id", bound_snapshot_id])
    if reused_snapshot:
        cmd.append("--reused-snapshot")
    if offline:
        cmd.append("--offline")
    if write_detail_reports and detail_output_dir is not None:
        cmd.extend(["--write-detail-reports", "--detail-output-dir", str(detail_output_dir)])

    if result_file.exists():
        result_file.unlink()

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        return WorkerItemResult(
            code=symbol,
            status="failed",
            reason_code="failed_timeout",
            reason_detail=f"单只回测子进程超过 {timeout_seconds:.1f} 秒超时并已终止",
        )

    if result_file.exists():
        data = json.loads(result_file.read_text(encoding="utf-8"))
        return WorkerItemResult(**data)

    err_tail = (stderr or stdout or "").strip()[-400:]
    return WorkerItemResult(
        code=symbol,
        status="failed",
        reason_code="failed_network",
        reason_detail=f"子进程异常退出 (returncode={proc.returncode}): {err_tail}",
    )


def _format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h{m:02d}m{s:02d}s"
    if m > 0:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _log_line(log_path: Path, message: str) -> None:
    print(message, flush=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(message + "\n")


@dataclass(frozen=True)
class BatchRunSummary:
    exit_code: int
    run_dir: Path
    html_path: Path
    csv_path: Path
    total_count: int
    success_count: int
    skipped_count: int
    failed_count: int
    pending_count: int
    status: str


def _compute_exit_code(records: list[dict[str, Any]], batch_status: str) -> int:
    if batch_status == "interrupted":
        return 130
    if batch_status == "paused":
        return 4
    if batch_status == "global_fatal":
        return 1
    pending = sum(1 for r in records if r["status"] in ("pending", "running"))
    failed = sum(1 for r in records if r["status"] == "failed")
    success = sum(1 for r in records if r["status"] == "success")
    if pending > 0:
        return 4
    if failed == 0 and success >= 1:
        return 0
    return 3


def run_batch(
    *,
    run_dir: str | Path,
    db_path: Optional[str | Path] = None,
    pool_path: Optional[str | Path] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    strategy_arg: Optional[str] = None,
    strategy_file: Optional[str] = None,
    initial_cash: Optional[Decimal] = None,
    slippage_ticks: Optional[int] = None,
    offline: bool = False,
    refresh: bool = False,
    resume: bool = False,
    retry_failed: bool = False,
    timeout_seconds: float = 120.0,
    request_interval: float = 0.5,
    max_consecutive_network_failures: int = 3,
    write_detail_reports: bool = False,
    worker_runner: WorkerRunnerFn = _subprocess_worker_runner,
    socket_timeout: float = 30.0,
    selection_file: Optional[str | Path] = None,
) -> BatchRunSummary:
    """执行或断点续跑批量回测。"""
    rdir = Path(run_dir).resolve()
    manifest_path = rdir / "manifest.json"
    frozen_pool_path = rdir / "pool_frozen.json"
    frozen_selection_path = rdir / "selection_frozen.json"
    log_path = rdir / "batch.log"

    if resume:
        if any(
            x is not None
            for x in (
                pool_path,
                start_date,
                end_date,
                strategy_arg,
                strategy_file,
                initial_cash,
                slippage_ticks,
                selection_file,
            )
        ):
            raise BatchConfigError("--resume 不允许同时传入与原批次冲突的新 --pool / --start / --end / --strategy / --selection-file / --cash / --slippage-ticks 参数。")
        if not rdir.exists() or not manifest_path.exists() or not frozen_pool_path.exists():
            raise BatchConfigError(f"--resume 目录缺少 manifest.json 或 pool_frozen.json: {rdir}")
    else:
        if pool_path is None or start_date is None or end_date is None:
            raise BatchConfigError("初次运行 batch 必须提供 --pool、--start 与 --end。")
        if start_date > end_date:
            raise BatchConfigError(f"开始日期 ({start_date}) 不能晚于结束日期 ({end_date})。")

        pool, pool_raw_bytes = load_and_verify_pool_with_bytes(pool_path)
        norm_db = Path(db_path or "data/aquant.duckdb").resolve()
        start_d = start_date
        end_d = end_date
        cash_d = initial_cash if initial_cash is not None else DEFAULT_INITIAL_CASH
        slip_i = int(slippage_ticks if slippage_ticks is not None else 1)
        strat_arg = strategy_arg
        strat_file = strategy_file

        sel_raw_bytes: Optional[bytes] = None
        sel_arg_for_resolve: Optional[str] = None
        if selection_file is not None:
            sel_src = Path(selection_file).resolve()
            selection = load_and_verify_selection(sel_src)
            validate_selection_context(selection, start_date=start_d, pool=pool)
            sel_raw_bytes = json.dumps(selection, ensure_ascii=False, indent=2).encode("utf-8")
            sel_arg_for_resolve = str(sel_src)

        strat_name, strat_params, strat_hash, resolved_strat_file = _resolve_strategy_and_hash(
            strat_arg,
            strat_file,
            strategy_kwargs={"selection_file": sel_arg_for_resolve} if sel_arg_for_resolve else None,
        )
        if selection_file is not None and strat_params.get("selection_id") != selection["selection_id"]:
            raise BatchConfigError("解析策略期间选股名单发生变化，请重新运行。")
        cur_fp, fp_detail = compute_compatibility_fingerprint(
            pool_id=pool.pool_id,
            start_date=start_d,
            end_date=end_d,
            initial_cash=cash_d,
            slippage_ticks=slip_i,
            strategy_name=strat_name,
            strategy_params=strat_params,
            strategy_source_hash=strat_hash,
        )

    run_lock_path = rdir / ".batch.lock"

    interrupted = {"flag": False}
    prev_sigint = signal.getsignal(signal.SIGINT)

    def _on_sigint(signum: int, frame: Any) -> None:
        interrupted["flag"] = True

    signal.signal(signal.SIGINT, _on_sigint)
    try:
        with _exclusive_file_lock(run_lock_path):
            if resume:
                if not manifest_path.exists() or not frozen_pool_path.exists():
                    raise BatchConfigError(f"--resume 目录缺少 manifest.json 或 pool_frozen.json: {rdir}")
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                norm_db = Path(manifest["db_path"]).resolve()
                if db_path is not None and Path(db_path).resolve() != norm_db:
                    raise BatchConfigError(
                        f"--resume 传入的 --db ({Path(db_path).resolve()}) 与原批次记录 ({norm_db}) 不一致。"
                    )
                pool = load_and_verify_pool(frozen_pool_path)
                start_d = date.fromisoformat(manifest["start_date"])
                end_d = date.fromisoformat(manifest["end_date"])
                cash_d = Decimal(str(manifest["initial_cash"]))
                slip_i = int(manifest["slippage_ticks"])
                strat_arg = manifest.get("strategy_arg")
                strat_file = manifest.get("strategy_file")
                active_sel_file: Optional[str] = None
                if manifest.get("has_frozen_selection"):
                    if not frozen_selection_path.exists():
                        raise BatchConfigError(f"--resume 目录缺少冻结选股名单 selection_frozen.json: {rdir}")
                    selection = load_and_verify_selection(frozen_selection_path)
                    validate_selection_context(selection, start_date=start_d, pool=pool)
                    active_sel_file = str(frozen_selection_path)

                strat_name, strat_params, strat_hash, _ = _resolve_strategy_and_hash(
                    strat_arg,
                    strat_file,
                    strategy_kwargs={"selection_file": active_sel_file} if active_sel_file else None,
                )
                cur_fp, _ = compute_compatibility_fingerprint(
                    pool_id=pool.pool_id,
                    start_date=start_d,
                    end_date=end_d,
                    initial_cash=cash_d,
                    slippage_ticks=slip_i,
                    strategy_name=strat_name,
                    strategy_params=strat_params,
                    strategy_source_hash=strat_hash,
                )
                if cur_fp != manifest["fingerprint"]:
                    raise BatchConfigError(
                        "代码、策略参数、依赖版本或股票池指纹与原运行不一致，拒绝续跑混合结果；请新建 --run-dir 运行。"
                    )
            else:
                if manifest_path.exists() or frozen_pool_path.exists():
                    raise BatchConfigError(
                        f"运行目录已存在批次记录 {manifest_path}；如需续跑请使用 --resume {rdir}。"
                    )
                _atomic_write_bytes(frozen_pool_path, pool_raw_bytes)
                active_sel_file = None
                if sel_raw_bytes is not None:
                    _atomic_write_bytes(frozen_selection_path, sel_raw_bytes)
                    active_sel_file = str(frozen_selection_path)
                git_info = _git_trace_info(Path(__file__).resolve().parents[2])
                manifest = {
                    "schema_version": 1,
                    "run_id": uuid.uuid4().hex[:12],
                    "pool_id": pool.pool_id,
                    "db_path": str(norm_db),
                    "start_date": start_d.isoformat(),
                    "end_date": end_d.isoformat(),
                    "initial_cash": str(cash_d),
                    "slippage_ticks": slip_i,
                    "strategy_arg": strat_arg,
                    "strategy_file": strat_file,
                    "resolved_strategy_file": resolved_strat_file,
                    "has_frozen_selection": active_sel_file is not None,
                    "selection_file": active_sel_file,
                    "strategy_name": strat_name,
                    "strategy_params": strat_params,
                    "engine_version": ENGINE_VERSION,
                    "fingerprint": cur_fp,
                    "fingerprint_detail": fp_detail,
                    "git_trace": git_info,
                    "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "finished_at": None,
                    "status": "running",
                }
                _atomic_write_json(manifest_path, manifest)

            db_lock_path = Path(str(norm_db) + ".batch.lock")
            with _exclusive_file_lock(db_lock_path):
                store = DataStore(norm_db)
                # 若数据库已存在，在无子进程运行状态下先核验与恢复 WAL
                if store.exists():
                    store.recover_and_verify()

                records = _load_all_items(rdir, pool)
                pool_dict = pool.to_dict(include_pool_id=True)
                total = len(records)
                batch_status = "completed"
                consecutive_net_failures = 0
                fetch_durations: deque[float] = deque(maxlen=20)
                cache_durations: deque[float] = deque(maxlen=50)
                batch_start_ts = time.monotonic()

                for idx, rec in enumerate(records):
                    if interrupted["flag"]:
                        batch_status = "interrupted"
                        break

                    cur_status = rec["status"]
                    if cur_status == "success" or cur_status == "skipped":
                        continue
                    if cur_status == "failed" and not retry_failed:
                        continue

                    code = rec["code"]
                    item_file = _item_path(rdir, int(rec["pool_rank"]), code)

                    # 前缀初筛非主板：无需进入 DuckDB / BaoStock 子进程，直接标记 skipped
                    ex, inferred_board = classify_symbol_prefix(code)
                    if ex not in ("SH", "SZ") or inferred_board != "MAINBOARD":
                        rec.update(
                            {
                                "status": "skipped",
                                "reason_code": "skipped_scope",
                                "reason_detail": f"代码前缀初筛非沪深主板（{ex}/{inferred_board}）",
                            }
                        )
                        _atomic_write_json(item_file, rec)
                        done_cnt = sum(1 for r in records if r["status"] in ("success", "skipped", "failed"))
                        if done_cnt % 50 == 0 or done_cnt == total:
                            _log_progress(
                                log_path, records, idx, total, code, "skipped", batch_start_ts, fetch_durations, cache_durations
                            )
                        continue

                    # 崩溃恢复与重试绑定快照 ID 逻辑：
                    # 凡已有 bound_snapshot_id 或已提交 snapshot_id 的条目（含 running 崩溃、failed_timeout 重试等），
                    # 一律沿用原绑定 ID，绝不因失败重试而暗中切换成库里新增的最新快照！
                    existing_bound = str(rec.get("bound_snapshot_id") or "").strip()
                    existing_committed = str(rec.get("snapshot_id") or "").strip()
                    existing_unverified = bool(rec.get("snapshot_commit_unverified", False))
                    if existing_bound or existing_committed:
                        bound_id = existing_bound or existing_committed
                        reused = (
                            bool(rec.get("reused_snapshot", False))
                            or bool(existing_committed)
                            or existing_unverified
                        )
                    else:
                        cached = (
                            None
                            if refresh
                            else store.find_latest_snapshot(
                                code, start_date=start_d, end_date=end_d, require_valid=True
                            )
                        )
                        if cached is not None:
                            bound_id = cached.snapshot_id
                            reused = True
                        elif not offline:
                            ts_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                            bound_id = f"snap_{code.replace('.', '_')}_{ts_tag}_{uuid.uuid4().hex[:6]}"
                            reused = False
                        else:
                            bound_id = ""
                            reused = False

                    rec["status"] = "running"
                    rec["reason_code"] = "running"
                    rec["bound_snapshot_id"] = bound_id
                    rec["reused_snapshot"] = reused
                    _atomic_write_json(item_file, rec)

                    t0 = time.monotonic()
                    tmp_res_file = rdir / "tmp_worker_result.json"
                    worker_kwargs: dict[str, Any] = {
                        "db_path": norm_db,
                        "symbol": code,
                        "start_date": start_d,
                        "end_date": end_d,
                        "strategy_arg": strat_arg,
                        "strategy_file": strat_file,
                        "initial_cash": cash_d,
                        "slippage_ticks": slip_i,
                        "bound_snapshot_id": bound_id or None,
                        "reused_snapshot": reused,
                        "offline": offline,
                        "write_detail_reports": write_detail_reports,
                        "detail_output_dir": (rdir / "details") if write_detail_reports else None,
                        "result_file": tmp_res_file,
                        "timeout_seconds": timeout_seconds,
                        "socket_timeout": socket_timeout,
                    }
                    if active_sel_file is not None:
                        worker_kwargs["selection_file"] = active_sel_file
                    wres = worker_runner(**worker_kwargs)
                    dt = time.monotonic() - t0
                    if tmp_res_file.exists():
                        try:
                            tmp_res_file.unlink()
                        except OSError:
                            pass

                    # 若子进程超时或异常崩溃，在子进程已完全退出后立即恢复 WAL 并核验库安全
                    if wres.reason_code == "failed_timeout" or (
                        wres.status == "failed" and "子进程异常退出" in wres.reason_detail
                    ):
                        if store.exists():
                            try:
                                store.recover_and_verify()
                            except (duckdb.Error, OSError) as exc:
                                if bound_id and not reused:
                                    batch_status = _mark_unverified_and_pause(
                                        rec,
                                        item_file=item_file,
                                        log_path=log_path,
                                        code=code,
                                        bound_id=bound_id,
                                        existing_committed=existing_committed,
                                        detail=(
                                            f"超时/崩溃后 WAL 恢复失败，快照 {bound_id} 提交状态待核验，禁止重抓 "
                                            f"({type(exc).__name__}: {exc}；原失败: {wres.reason_detail})"
                                        ),
                                    )
                                else:
                                    rec["status"] = "pending"
                                    rec["reason_code"] = "pending"
                                    rec["reason_detail"] = f"超时/崩溃后 WAL 恢复失败 ({type(exc).__name__}: {exc})"
                                    _atomic_write_json(item_file, rec)
                                    _log_line(log_path, f"[全局故障] {code}: {rec['reason_detail']}")
                                    batch_status = "global_fatal"
                                break

                    if wres.status == "global_fatal":
                        persisted_reused = bool(reused) or bool(wres.reused_snapshot) or bool(existing_committed)
                        persisted_snapshot_id = wres.snapshot_id or existing_committed
                        unverified = bool(existing_unverified)
                        if not persisted_reused and bound_id and store.exists():
                            try:
                                if store.has_snapshot(bound_id):
                                    persisted_reused = True
                                    persisted_snapshot_id = persisted_snapshot_id or bound_id
                                    unverified = False
                            except (duckdb.Error, OSError) as exc:
                                batch_status = _mark_unverified_and_pause(
                                    rec,
                                    item_file=item_file,
                                    log_path=log_path,
                                    code=code,
                                    bound_id=bound_id,
                                    existing_committed=existing_committed,
                                    detail=(
                                        f"全局故障后无法核验快照 {bound_id} 提交状态，状态待核验，禁止重抓 "
                                        f"({type(exc).__name__}: {exc}；原故障: {wres.reason_detail})"
                                    ),
                                )
                                break
                        rec["status"] = "pending"
                        rec["reason_code"] = "pending_snapshot_verify" if unverified else "pending"
                        rec["reason_detail"] = wres.reason_detail
                        rec["bound_snapshot_id"] = bound_id
                        rec["reused_snapshot"] = persisted_reused
                        rec["snapshot_commit_unverified"] = unverified
                        rec["snapshot_id"] = persisted_snapshot_id
                        _atomic_write_json(item_file, rec)
                        _log_line(log_path, f"[全局故障] {code}: {wres.reason_detail}")
                        batch_status = "global_fatal"
                        break

                    if wres.status == "rate_limited":
                        rec["status"] = "pending"
                        rec["reason_code"] = "pending"
                        _atomic_write_json(item_file, rec)
                        _log_line(log_path, f"[限流暂停] {code}: {wres.reason_detail}（未完成项保留 pending 待恢复）")
                        batch_status = "paused"
                        break

                    persisted_snapshot_id = wres.snapshot_id or existing_committed
                    persisted_reused = bool(reused) or bool(wres.reused_snapshot) or bool(existing_committed)
                    snapshot_commit_unverified = False
                    if not persisted_reused and bound_id and wres.status == "failed" and store.exists():
                        try:
                            if store.has_snapshot(bound_id):
                                persisted_reused = True
                                persisted_snapshot_id = persisted_snapshot_id or bound_id
                        except (duckdb.Error, OSError) as exc:
                            batch_status = _mark_unverified_and_pause(
                                rec,
                                item_file=item_file,
                                log_path=log_path,
                                code=code,
                                bound_id=bound_id,
                                existing_committed=existing_committed,
                                detail=(
                                    f"无法核验快照 {bound_id} 提交状态，状态待核验，禁止重抓 "
                                    f"({type(exc).__name__}: {exc}；原失败: {wres.reason_detail})"
                                ),
                            )
                            break

                    rec.update(
                        {
                            "status": wres.status,
                            "reason_code": wres.reason_code,
                            "reason_detail": wres.reason_detail,
                            "security_name": wres.security_name or rec.get("security_name", ""),
                            "snapshot_id": persisted_snapshot_id,
                            "snapshot_source": wres.snapshot_source or rec.get("snapshot_source", ""),
                            "snapshot_created_at": wres.snapshot_created_at or rec.get("snapshot_created_at", ""),
                            "snapshot_cutoff_date": wres.snapshot_cutoff_date or rec.get("snapshot_cutoff_date", ""),
                            "reused_snapshot": persisted_reused,
                            "snapshot_commit_unverified": snapshot_commit_unverified,
                            "net_return": wres.net_return,
                            "annualized_return": wres.annualized_return,
                            "max_drawdown": wres.max_drawdown,
                            "sharpe_ratio": wres.sharpe_ratio,
                            "win_rate": wres.win_rate,
                            "trade_count": wres.trade_count,
                            "buy_count": wres.buy_count,
                            "sell_count": wres.sell_count,
                            "rejection_count": wres.rejection_count,
                            "total_fees": wres.total_fees,
                            "final_equity": wres.final_equity,
                            "trading_days": wres.trading_days,
                            "closed_trade_count": wres.closed_trade_count,
                            "closed_trade_wins": wres.closed_trade_wins,
                            "ledger_sha256": wres.ledger_sha256,
                        }
                    )
                    _atomic_write_json(item_file, rec)

                    if wres.reused_snapshot or offline:
                        cache_durations.append(dt)
                    else:
                        fetch_durations.append(dt)

                    _log_progress(
                        log_path, records, idx, total, code, wres.status, batch_start_ts, fetch_durations, cache_durations
                    )

                    if wres.status == "failed" and wres.reason_code == "failed_network":
                        consecutive_net_failures += 1
                        if consecutive_net_failures >= max_consecutive_network_failures:
                            _log_line(
                                log_path,
                                f"[连续网络故障暂停] 连续 {consecutive_net_failures} 只标的遭遇网络故障，"
                                "已暂停剩余标的（保留 pending，可通过 --resume 续跑）。",
                            )
                            batch_status = "paused"
                            break
                    else:
                        consecutive_net_failures = 0

                    if not offline and not reused and request_interval > 0:
                        time.sleep(request_interval)

                    if interrupted["flag"]:
                        batch_status = "interrupted"
                        break

                manifest["status"] = batch_status
                manifest["finished_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                _atomic_write_json(manifest_path, manifest)

                html_path, csv_path = generate_batch_reports(
                    manifest=manifest,
                    pool=pool_dict,
                    items=records,
                    html_path=rdir / "summary.html",
                    csv_path=rdir / "summary.csv",
                )
                exit_code = _compute_exit_code(records, batch_status)
                return BatchRunSummary(
                    exit_code=exit_code,
                    run_dir=rdir,
                    html_path=html_path,
                    csv_path=csv_path,
                    total_count=total,
                    success_count=sum(1 for r in records if r["status"] == "success"),
                    skipped_count=sum(1 for r in records if r["status"] == "skipped"),
                    failed_count=sum(1 for r in records if r["status"] == "failed"),
                    pending_count=sum(1 for r in records if r["status"] in ("pending", "running")),
                    status=batch_status,
                )
    finally:
        signal.signal(signal.SIGINT, prev_sigint)


def _mark_unverified_and_pause(
    rec: dict[str, Any],
    *,
    item_file: Path,
    log_path: Path,
    code: str,
    bound_id: str,
    existing_committed: str,
    detail: str,
) -> str:
    """当 DuckDB 核验异常导致无法确认预分配快照是否已提交时，持久化待核验状态并按全局故障暂停。"""
    rec["status"] = "pending"
    rec["reason_code"] = "pending_snapshot_verify"
    rec["reason_detail"] = detail
    rec["bound_snapshot_id"] = bound_id
    rec["reused_snapshot"] = True
    rec["snapshot_commit_unverified"] = True
    rec["snapshot_id"] = existing_committed
    _atomic_write_json(item_file, rec)
    _log_line(log_path, f"[全局故障] {code}: {detail}")
    return "global_fatal"


def _log_progress(
    log_path: Path,
    records: list[dict[str, Any]],
    idx: int,
    total: int,
    code: str,
    last_status: str,
    batch_start_ts: float,
    fetch_durations: deque[float],
    cache_durations: deque[float],
) -> None:
    succ = sum(1 for r in records if r["status"] == "success")
    skip = sum(1 for r in records if r["status"] == "skipped")
    fail = sum(1 for r in records if r["status"] == "failed")
    pend = sum(1 for r in records if r["status"] in ("pending", "running"))
    done = succ + skip + fail
    elapsed = time.monotonic() - batch_start_ts

    rem_mainboard = sum(
        1
        for r in records
        if r["status"] in ("pending", "running") and r.get("board_prefix") == "MAINBOARD"
    )
    if fetch_durations:
        avg_mb = sum(fetch_durations) / len(fetch_durations)
    elif cache_durations:
        avg_mb = sum(cache_durations) / len(cache_durations)
    else:
        avg_mb = 14.0
    eta_sec = rem_mainboard * avg_mb
    _log_line(
        log_path,
        f"[进度 {done}/{total}] 成功={succ} 跳过={skip} 失败={fail} 待处理={pend} | "
        f"当前={code}({last_status}) | 已用={_format_duration(elapsed)} | "
        f"预计剩余={_format_duration(eta_sec)}(估算)",
    )


_REPLAY_COMPARE_FIELDS = (
    "security_name",
    "snapshot_id",
    "snapshot_source",
    "snapshot_created_at",
    "snapshot_cutoff_date",
    "net_return",
    "annualized_return",
    "max_drawdown",
    "sharpe_ratio",
    "win_rate",
    "trade_count",
    "buy_count",
    "sell_count",
    "rejection_count",
    "total_fees",
    "final_equity",
    "trading_days",
    "closed_trade_count",
    "closed_trade_wins",
    "ledger_sha256",
)


def replay_batch(
    *,
    run_dir: str | Path,
    output_dir: Optional[str | Path] = None,
    worker_runner: Optional[WorkerRunnerFn] = None,
) -> BatchRunSummary:
    """真正离线重算已完成批次的全部成功项（不读缓存成绩），先在临时目录比对基线，一致才发布。"""
    rdir = Path(run_dir).resolve()
    manifest_path = rdir / "manifest.json"
    frozen_pool_path = rdir / "pool_frozen.json"
    if not manifest_path.exists() or not frozen_pool_path.exists():
        raise BatchConfigError(f"--replay 目录缺少 manifest.json 或 pool_frozen.json: {rdir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pool = load_and_verify_pool(frozen_pool_path)
    norm_db = Path(manifest["db_path"]).resolve()
    start_d = date.fromisoformat(manifest["start_date"])
    end_d = date.fromisoformat(manifest["end_date"])
    cash_d = Decimal(str(manifest["initial_cash"]))
    slip_i = int(manifest["slippage_ticks"])
    strat_arg = manifest.get("strategy_arg")
    strat_file = manifest.get("strategy_file")
    frozen_selection_path = rdir / "selection_frozen.json"
    active_sel_file: Optional[str] = None
    if manifest.get("has_frozen_selection"):
        if not frozen_selection_path.exists():
            raise BatchConfigError(f"--replay 目录缺少冻结选股名单 selection_frozen.json: {rdir}")
        selection = load_and_verify_selection(frozen_selection_path)
        validate_selection_context(selection, start_date=start_d, pool=pool)
        active_sel_file = str(frozen_selection_path)

    strat_name, strat_params, strat_hash, _ = _resolve_strategy_and_hash(
        strat_arg,
        strat_file,
        strategy_kwargs={"selection_file": active_sel_file} if active_sel_file else None,
    )
    cur_fp, _ = compute_compatibility_fingerprint(
        pool_id=pool.pool_id,
        start_date=start_d,
        end_date=end_d,
        initial_cash=cash_d,
        slippage_ticks=slip_i,
        strategy_name=strat_name,
        strategy_params=strat_params,
        strategy_source_hash=strat_hash,
    )
    if cur_fp != manifest["fingerprint"]:
        raise BatchConfigError("当前代码、策略或配置指纹与原批次不一致，拒绝执行 --replay。")

    out_dir = Path(output_dir).resolve() if output_dir else rdir
    run_lock_path = rdir / ".batch.lock"

    with _exclusive_file_lock(run_lock_path):
        baseline_html = rdir / "summary.html"
        baseline_csv = rdir / "summary.csv"
        if not baseline_html.exists() or not baseline_csv.exists():
            raise BatchReplayError(
                f"原批次缺少冻结基线报告 summary.html 或 summary.csv，无法校验一致性: {rdir}"
            )
        baseline_html_bytes = baseline_html.read_bytes()
        baseline_csv_bytes = baseline_csv.read_bytes()

        records = _load_all_items(rdir, pool)
        recomputed: list[dict[str, Any]] = []

        with tempfile.TemporaryDirectory(prefix="aquant_replay_") as stage_dir_str:
            stage_dir = Path(stage_dir_str)
            for rec in records:
                if rec["status"] != "success":
                    # 保留 skipped / failed 的已记录原因，绝不伪称已算出收益
                    recomputed.append(dict(rec))
                    continue

                bound_sid = str(rec.get("snapshot_id") or rec.get("bound_snapshot_id") or "").strip()
                if not bound_sid:
                    raise BatchReplayError(f"成功标的 {rec['code']} 缺少绑定 snapshot_id，拒绝离线复现。")

                if worker_runner is not None:
                    tmp_res = stage_dir / ".tmp_replay_result.json"
                    rw_kwargs: dict[str, Any] = {
                        "db_path": norm_db,
                        "symbol": rec["code"],
                        "start_date": start_d,
                        "end_date": end_d,
                        "strategy_arg": strat_arg,
                        "strategy_file": strat_file,
                        "initial_cash": cash_d,
                        "slippage_ticks": slip_i,
                        "bound_snapshot_id": bound_sid,
                        "reused_snapshot": True,
                        "offline": True,
                        "write_detail_reports": False,
                        "detail_output_dir": None,
                        "result_file": tmp_res,
                        "timeout_seconds": 120.0,
                        "socket_timeout": 30.0,
                    }
                    if active_sel_file is not None:
                        rw_kwargs["selection_file"] = active_sel_file
                    wres = worker_runner(**rw_kwargs)
                    if tmp_res.exists():
                        try:
                            tmp_res.unlink()
                        except OSError:
                            pass
                else:
                    wres = run_batch_worker_item(
                        db_path=norm_db,
                        symbol=rec["code"],
                        start_date=start_d,
                        end_date=end_d,
                        strategy_arg=strat_arg,
                        strategy_file=strat_file,
                        initial_cash=cash_d,
                        slippage_ticks=slip_i,
                        bound_snapshot_id=bound_sid,
                        reused_snapshot=True,
                        offline=True,
                        write_detail_reports=False,
                        selection_file=active_sel_file,
                    )

                if wres.status != "success":
                    raise BatchReplayError(
                        f"离线复现 {rec['code']}（快照 {bound_sid}）失败（{wres.status}/{wres.reason_code}）: {wres.reason_detail}"
                    )

                new_rec = dict(rec)
                new_rec.update(
                    {
                        "security_name": wres.security_name or rec.get("security_name", ""),
                        "snapshot_id": wres.snapshot_id,
                        "snapshot_source": wres.snapshot_source,
                        "snapshot_created_at": wres.snapshot_created_at,
                        "snapshot_cutoff_date": wres.snapshot_cutoff_date,
                        "net_return": wres.net_return,
                        "annualized_return": wres.annualized_return,
                        "max_drawdown": wres.max_drawdown,
                        "sharpe_ratio": wres.sharpe_ratio,
                        "win_rate": wres.win_rate,
                        "trade_count": wres.trade_count,
                        "buy_count": wres.buy_count,
                        "sell_count": wres.sell_count,
                        "rejection_count": wres.rejection_count,
                        "total_fees": wres.total_fees,
                        "final_equity": wres.final_equity,
                        "trading_days": wres.trading_days,
                        "closed_trade_count": wres.closed_trade_count,
                        "closed_trade_wins": wres.closed_trade_wins,
                        "ledger_sha256": wres.ledger_sha256,
                    }
                )
                diffs = [
                    f"{k}: 原={rec.get(k)!r} vs 重算={new_rec.get(k)!r}"
                    for k in _REPLAY_COMPARE_FIELDS
                    if rec.get(k) != new_rec.get(k)
                ]
                if diffs:
                    raise BatchReplayError(
                        f"离线重算 {rec['code']}（快照 {bound_sid}）结果与原冻结基线不一致，拒绝发布报告: "
                        + "; ".join(diffs)
                    )
                recomputed.append(new_rec)

            stage_html, stage_csv = generate_batch_reports(
                manifest=manifest,
                pool=pool.to_dict(include_pool_id=True),
                items=recomputed,
                html_path=stage_dir / "summary.html",
                csv_path=stage_dir / "summary.csv",
            )
            stage_html_bytes = stage_html.read_bytes()
            stage_csv_bytes = stage_csv.read_bytes()
            if stage_html_bytes != baseline_html_bytes or stage_csv_bytes != baseline_csv_bytes:
                raise BatchReplayError(
                    "离线重算生成的汇总报告（summary.html / summary.csv）与原冻结基线字节不一致，拒绝发布并保留原基线。"
                )

            html_path = out_dir / "summary.html"
            csv_path = out_dir / "summary.csv"
            _atomic_write_bytes(html_path, stage_html_bytes)
            _atomic_write_bytes(csv_path, stage_csv_bytes)

        exit_code = _compute_exit_code(recomputed, str(manifest.get("status", "completed")))
        return BatchRunSummary(
            exit_code=exit_code,
            run_dir=rdir,
            html_path=html_path,
            csv_path=csv_path,
            total_count=len(recomputed),
            success_count=sum(1 for r in recomputed if r["status"] == "success"),
            skipped_count=sum(1 for r in recomputed if r["status"] == "skipped"),
            failed_count=sum(1 for r in recomputed if r["status"] == "failed"),
            pending_count=sum(1 for r in recomputed if r["status"] in ("pending", "running")),
            status="replayed",
        )
