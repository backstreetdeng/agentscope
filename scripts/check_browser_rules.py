"""只读检查：浏览器自动化脚本是否符合 competitor_insight/RULES.md §13。

判定项（V1–V4 机械判定，V5 需人工）：
    V1 有窗口启动：launch(...) 未显式 headless=True
    V2 占用用户 profile：launch_persistent_context 的 user_data_dir 不在 runtime/browser-profiles/
    V3 接管已有实例：connect_over_cdp / connect( 未登记为例外
    V4 读取登录态文件：字符串字面量里拼接 Cookies / Login Data / Local Storage / User Data
    V5 用插件代替 Playwright：无法静态判定，只列出供人工复核

运行（项目根目录）：
    ../Scripts/python.exe -B scripts/check_browser_rules.py

退出码 0 = 未发现违反；1 = 有违反。只读，不修改任何文件。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ("competitor_insight", "scripts", "tools", "temp", "outputs", "tests", "ops")
EXCLUDE_PARTS = {
    ".git", "node_modules", "__pycache__", "runtime", "backup", "logs",
    ".venv", "venv", "site-packages", ".mypy_cache", ".pytest_cache",
}
MARKER = "# browser-rule-exception:"
# 本检查器自身只做文本匹配，不启动浏览器；其正文引用了判据关键字，跳过以免自检误报。
SELF = "scripts/check_browser_rules.py"

# RULES.md §13.3 已登记的例外；新增例外须先经用户确认再改这里和 RULES。
EXCEPTIONS = {
    "tools/monthly_report_browser.py":
        "月报 BI 需真实登录态；持久 profile 在 runtime/monthly-report-browser-profile",
    "scripts/capture_monthly_ppt_grids.py":
        "通过 CDP 复用上述已登录会话取 PPT 网格，不新开窗口",
    "scripts/check_monthly_browser_lifecycle.py":
        "用随机临时 profile 验证上述会话生命周期，不碰生产 profile 与用户日常 Chrome",
}

PLAYWRIGHT_RE = re.compile(r"(?:from|import)\s+playwright|async_playwright|sync_playwright")
LAUNCH_RE = re.compile(r"\.launch\s*\(")
PERSISTENT_RE = re.compile(r"launch_persistent_context\s*\(")
CDP_RE = re.compile(r"connect_over_cdp|\.connect\s*\(")
SENSITIVE_RE = re.compile(
    r"""["'][^"'\n]*(?:User Data|Login Data|Local Storage|Cookies)[^"'\n]*["']"""
)
PATH_SEP_RE = re.compile(r"[/\\]")


def line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def call_args(text: str, open_index: int) -> str:
    """从 '(' 开始取成对括号内的内容，容忍嵌套与换行。"""
    depth = 0
    for i in range(open_index, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[open_index + 1:i]
    return text[open_index + 1:]


def iter_py_files():
    seen = set()
    for name in SCAN_DIRS:
        base = ROOT / name
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            rel_parts = path.relative_to(ROOT).parts
            if any(part in EXCLUDE_PARTS for part in rel_parts):
                continue
            if path in seen:
                continue
            seen.add(path)
            if path.relative_to(ROOT).as_posix() == SELF:
                continue
            yield path


def main() -> int:
    violations: list[dict] = []
    audited: list[dict] = []
    for path in iter_py_files():
        rel = path.relative_to(ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            violations.append({"rule": "READ", "file": rel, "detail": f"读取失败: {exc}"})
            continue
        if not PLAYWRIGHT_RE.search(text):
            continue
        registered = rel in EXCEPTIONS
        marked = MARKER in text
        found = []

        if registered and not marked:
            violations.append({
                "rule": "EXC-MARK", "file": rel,
                "detail": f"已登记为例外但缺少 `{MARKER} <原因>` 头注释",
            })
        if marked and not registered:
            violations.append({
                "rule": "EXC-REG", "file": rel,
                "detail": "写了例外标记但未在 RULES §13.3 与检查器登记",
            })

        for match in LAUNCH_RE.finditer(text):
            args = call_args(text, match.end() - 1)
            compact = re.sub(r"\s+", "", args)
            if "headless=True" in compact:
                continue
            if registered:
                continue  # 例外脚本由 §13.3 管理，不按 V1 判
            found.append({
                "rule": "V1", "file": rel, "line": line_of(text, match.start()),
                "detail": "launch() 未显式 headless=True：" + compact[:80],
            })

        for match in PERSISTENT_RE.finditer(text):
            args = call_args(text, match.end() - 1)
            if "browser-profiles" in args.replace("\\", "/"):
                continue
            if registered:
                continue
            found.append({
                "rule": "V2", "file": rel, "line": line_of(text, match.start()),
                "detail": "launch_persistent_context 的 user_data_dir 未落在 runtime/browser-profiles/",
            })

        if not registered:
            for match in CDP_RE.finditer(text):
                found.append({
                    "rule": "V3", "file": rel, "line": line_of(text, match.start()),
                    "detail": "连接已有浏览器实例：" + match.group(0),
                })

        for match in SENSITIVE_RE.finditer(text):
            literal = match.group(0)
            if not PATH_SEP_RE.search(literal):
                continue
            if registered:
                continue
            found.append({
                "rule": "V4", "file": rel, "line": line_of(text, match.start()),
                "detail": "疑似拼接登录态文件路径：" + literal[:80],
            })

        violations.extend(found)
        audited.append({
            "file": rel,
            "exception": registered,
            "marked": marked,
            "violations": len(found),
        })

    print("status: " + ("success" if not violations else "failed"))
    print(f"应查 {len(audited)} 个 Playwright 脚本 / 实查 {len(audited)} / 命中 {len(violations)}")
    print(f"V5（用 chrome / chrome-devtools 插件代替 Playwright）：无法静态判定，需人工复核验收记录；本检查器不计数")
    for item in audited:
        flag = "EXC " if item["exception"] else "    "
        print(f"  {flag}{item['file']}  违反 {item['violations']}")
    if violations:
        print("\n违反明细：")
        for item in violations:
            line = f":{item['line']}" if "line" in item else ""
            print(f"  [{item['rule']}] {item['file']}{line}  {item['detail']}")
    print(json.dumps({
        "status": "success" if not violations else "failed",
        "checked": len(audited),
        "violations": len(violations),
        "registered_exceptions": sorted(EXCEPTIONS),
        "v5": "manual",
    }, ensure_ascii=False))
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
