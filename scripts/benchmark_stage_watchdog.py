"""监工条件唤醒 CLI：先本地判断，再决定是否进入巡检分析。

用法：
    ..\\Scripts\\python.exe -B scripts/benchmark_stage_watchdog.py --check
    ..\\Scripts\\python.exe -B scripts/benchmark_stage_watchdog.py --commit

``--check`` 退出码 10 表示需要唤醒，0 表示跳过；始终输出 JSON。
``--commit`` 在巡检记录已更新（或确认无需更新）后写入指纹标记。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.benchmark_monitor import check, commit_marker, latest_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="竞品对标监工条件唤醒检查")
    parser.add_argument("--root", default=str(ROOT), help="项目根目录")
    parser.add_argument("--window-minutes", type=int, default=30,
                        help="stage-state 心跳窗口（分钟）")
    parser.add_argument("--report", default="", help="巡检记录路径")
    parser.add_argument("--check", action="store_true", help="只检查是否唤醒")
    parser.add_argument("--commit", action="store_true", help="写入指纹标记")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    report = Path(args.report) if args.report else latest_report(root)
    result = check(root, window_minutes=args.window_minutes, report=report)
    if args.commit:
        target = report or (root / "outputs" / "decisions"
                            / f"monitor-{__import__('datetime').date.today()}.md")
        commit_marker(target, result)
        result["committed"] = str(target)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 10 if result["wake"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
