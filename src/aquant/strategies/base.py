"""策略抽象接口、自动发现与单文件加载注册表（换策略只需新增 1 个文件，无需修改引擎或 __init__.py）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
import importlib
import importlib.util
import inspect
from pathlib import Path
import pkgutil
import sys
from typing import Any, Optional

from aquant.models import OrderIntent, PortfolioView, StrategyMarketView


class Strategy(ABC):
    """策略基类：仅在收盘后读取截至当日的只读数据，不得直接联网或修改账户账本。"""

    name: str = "base"

    def validate_backtest(self, symbol: str, start_date: date) -> None:
        """在读取第一根日线前校验策略使用的外部输入。"""

    @abstractmethod
    def on_close(
        self,
        view: StrategyMarketView,
        portfolio: PortfolioView,
    ) -> list[OrderIntent]:
        """在交易日 T 收盘后生成下一交易日开盘执行意图。"""

    def params(self) -> dict[str, Any]:
        return {}


_STRATEGY_REGISTRY: dict[str, type[Strategy]] = {}


def register_strategy(cls: type[Strategy]) -> type[Strategy]:
    _STRATEGY_REGISTRY[cls.name] = cls
    return cls


def discover_strategies() -> list[str]:
    """自动扫描并导入 aquant.strategies 包下的全部本地策略模块，触发 @register_strategy 注册。"""
    import aquant.strategies as strategies_pkg

    pkg_paths = getattr(strategies_pkg, "__path__", None)
    if pkg_paths:
        for mod_info in pkgutil.iter_modules(pkg_paths):
            mod_name = mod_info.name
            if mod_name.startswith("_") or mod_name == "base":
                continue
            full_name = f"aquant.strategies.{mod_name}"
            if full_name not in sys.modules:
                importlib.import_module(full_name)
    return sorted(_STRATEGY_REGISTRY.keys())


def load_strategy_from_file(
    file_path: str | Path,
    strategy_name: Optional[str] = None,
    **kwargs: Any,
) -> Strategy:
    """从单个本地 Python 策略文件加载策略类（支持 @register_strategy 或单文件唯一 Strategy 子类）。"""
    path = Path(file_path).resolve()
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"策略文件不存在: {path}")

    before_keys = set(_STRATEGY_REGISTRY.keys())
    module_name = f"aquant_user_strategy_{path.stem}_{abs(hash(str(path)))}"
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise ValueError(f"无法从路径加载策略模块: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)

    # 收集该文件定义的 Strategy 子类（含未显式加 @register_strategy 的子类）
    defined_classes: list[type[Strategy]] = []
    for _, obj in inspect.getmembers(module, inspect.isclass):
        if (
            issubclass(obj, Strategy)
            and obj is not Strategy
            and obj.__module__ == module_name
            and not inspect.isabstract(obj)
        ):
            defined_classes.append(obj)
            if obj.name not in _STRATEGY_REGISTRY:
                _STRATEGY_REGISTRY[obj.name] = obj

    newly_registered = sorted(set(_STRATEGY_REGISTRY.keys()) - before_keys)
    file_class_by_name = {cls.name: cls for cls in defined_classes}

    if strategy_name is not None:
        if strategy_name in file_class_by_name:
            return file_class_by_name[strategy_name](**kwargs)
        if strategy_name in _STRATEGY_REGISTRY:
            return _STRATEGY_REGISTRY[strategy_name](**kwargs)
        available = ", ".join(sorted(file_class_by_name.keys()) or newly_registered)
        raise ValueError(f"策略文件 {path.name} 中未找到策略 {strategy_name!r}（文件内可用: {available or '无'}）。")

    if len(file_class_by_name) == 1:
        cls = next(iter(file_class_by_name.values()))
        return cls(**kwargs)
    if len(newly_registered) == 1:
        return _STRATEGY_REGISTRY[newly_registered[0]](**kwargs)
    if not file_class_by_name and not newly_registered:
        raise ValueError(f"策略文件 {path} 未定义任何可实例化的 Strategy 子类。")

    candidates = ", ".join(sorted(file_class_by_name.keys() or newly_registered))
    raise ValueError(
        f"策略文件 {path.name} 包含多个策略（{candidates}），请同时使用 --strategy <名称> 指定其一。"
    )


def get_strategy(name: str, **kwargs: Any) -> Strategy:
    discover_strategies()
    if name not in _STRATEGY_REGISTRY:
        available = ", ".join(sorted(_STRATEGY_REGISTRY.keys()))
        raise ValueError(f"未知策略 {name!r}，可用策略: {available}")
    return _STRATEGY_REGISTRY[name](**kwargs)


def list_strategies() -> list[str]:
    discover_strategies()
    return sorted(_STRATEGY_REGISTRY.keys())
