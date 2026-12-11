"""支持 `python -m aquant ...` 直接调用 CLI。"""

from aquant.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
