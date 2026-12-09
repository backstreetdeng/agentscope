"""对标矩阵写入的原子性、可解析性与完整性护栏。

本轮事故：矩阵由模型一次性写入，输出被截断后只留下 16900 字节的半截 JSON，
但「文件存在」被当成「阶段完成」，下游装配直接失败。
这里把三道关前移到写入时刻：
1. 临时文件 + 原子替换，任何中途失败都不会覆盖上一版可用矩阵；
2. 写后必须能被 ``json.loads`` 解析；
3. 矩阵格数必须与 ``working/cells.json`` 一致（该文件存在时）。
不满足就拒绝这次写入，并保留上一版供模型修复后重写。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

MATRIX_NAME = "benchmark-matrix.json"
CELLS_REL = "working/cells.json"

# 报告段模型常把矩阵分两段写在工作区：part1=元数据/维度/车型，part2=cells/so_what。
# 生产链路原先只认 working/cells.json，而没有任何代码生成它，导致兜底不可达。
SHARD_GLOBS = (
    "matrix-part*.json", "matrix-part*.txt",
    "matrix*.json", "matrix*.txt",
    "cells*.json", "cells*.txt",
    "so_what*.json",
)
_PAYLOAD_KEYS = {
    "run_id", "target_model", "task_type", "depth", "generated_at",
    "dimensions", "models", "cells", "so_what", "gaps", "pending_verification",
    "trim_selection", "competitor_recommendation", "evidence",
}
_LIST_KEYS = {
    "dimensions", "models", "cells", "so_what", "gaps", "pending_verification", "evidence",
}
# 模型分片可能把单元格写成 cells / cells1 / cells2，都要按 cells 汇总。
_CELLS_KEY_RE = re.compile(r"^cells\d*$", re.IGNORECASE)


def _natural_key(path: Path) -> tuple:
    """按文件名中的数字排序，避免 part10 排在 part2 前面。"""

    return tuple(
        int(token) if token.isdigit() else token.lower()
        for token in re.split(r"(\d+)", path.name)
    )


def _looks_like_matrix(value: Any) -> bool:
    """分片可能是完整矩阵、cells 列表，或只带 cells1/cells2 的非标键。"""

    if isinstance(value, list):
        return True
    if not isinstance(value, dict):
        return False
    return bool(set(value) & _PAYLOAD_KEYS) or any(
        _CELLS_KEY_RE.match(str(key)) for key in value
    )


def _read_payload(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _merge_payloads(payloads: list[Any]) -> dict[str, Any]:
    """按分片顺序做结构合并；只搬运数据，不改证据标准。"""

    merged: dict[str, Any] = {}
    seen: dict[str, set] = {"dimensions": set(), "models": set(), "cells": set()}
    for payload in payloads:
        if isinstance(payload, list):
            payload = {"cells": payload}
        if not isinstance(payload, dict):
            continue
        for key, value in payload.items():
            if _CELLS_KEY_RE.match(str(key)) and isinstance(value, list):
                rows = merged.setdefault("cells", [])
                for cell in value:
                    if not isinstance(cell, dict):
                        continue
                    marker = (
                        str(cell.get("model") or ""),
                        str(cell.get("trim") or ""),
                        str(cell.get("dimension") or ""),
                    )
                    if marker in seen["cells"]:
                        continue
                    seen["cells"].add(marker)
                    rows.append(dict(cell))
            elif key in _LIST_KEYS and isinstance(value, list):
                rows = merged.setdefault(key, [])
                if key in seen:
                    for item in value:
                        name = str(item.get("name") or "") if isinstance(item, dict) else ""
                        if name and name in seen[key]:
                            continue
                        if name:
                            seen[key].add(name)
                        rows.append(item)
                else:
                    rows.extend(value)
            elif isinstance(value, dict):
                current = merged.get(key)
                if isinstance(current, dict):
                    # 后出现的分片覆盖先出现的同名字段，与模型自己的合并脚本一致。
                    merged[key] = {**current, **value}
                else:
                    merged[key] = dict(value)
            elif merged.get(key) in (None, "", [], {}):
                merged[key] = value
    return merged


def collect_matrix_from_shards(run_root: Path | str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """从 ``working/`` 的矩阵分片/cells 文件汇总出矩阵载荷。

    返回 ``(payload, info)``；payload 为 None 表示没有找到可合并的来源，
    info["reason"] 写明为什么不可用。
    """

    working = Path(run_root) / "working"
    if not working.is_dir():
        return None, {"source": "no-working-dir", "reason": "working 目录不存在"}

    candidates: list[Path] = []
    for pattern in SHARD_GLOBS:
        for path in sorted(working.glob(pattern), key=_natural_key):
            # merge_matrix.txt 之类是脚本而不是数据，不能混进拼接。
            if path.name.lower().startswith("merge"):
                continue
            if path.is_file() and path not in candidates:
                candidates.append(path)
    if not candidates:
        return None, {
            "source": "no-shards",
            "reason": "working 下未找到 matrix-part*.json / cells.json 等分片",
        }

    texts: dict[Path, str] = {}
    parsed: dict[Path, Any] = {}
    for path in candidates:
        try:
            texts[path] = path.read_text(encoding="utf-8-sig")
        except OSError:
            texts[path] = ""
        parsed[path] = _read_payload(path)

    payloads: list[Any] = []
    used: list[str] = []
    rejected: list[str] = []
    for path in candidates:
        value = parsed[path]
        if not isinstance(value, (dict, list)):
            rejected.append(f"{path.name}（无法解析为 JSON）")
            continue
        if not _looks_like_matrix(value):
            rejected.append(f"{path.name}（不是矩阵载荷）")
            continue
        payloads.append(value)
        used.append(path.name)

    merged = _merge_payloads(payloads) if payloads else {}
    cells = merged.get("cells")
    if isinstance(cells, list) and cells:
        return merged, {
            "source": "matrix-parts",
            "files": used,
            "rejected": rejected,
            "cells": len(cells),
        }

    # 另一类产出是把同一个 JSON 按文本切段写成 matrix-part1.txt/2/3，单个文件都不是
    # 合法 JSON，只有按顺序拼接后才是完整对象。先拼 part 组，再拼全部候选。
    part_files = [path for path in candidates if "part" in path.stem.lower()]
    attempts = [("matrix-parts-joined", part_files), ("all-joined", candidates)]
    for source, subset in attempts:
        if len(subset) < 2:
            continue
        try:
            combined = json.loads("".join(texts[path] for path in subset))
        except ValueError:
            continue
        if isinstance(combined, dict) and combined.get("cells"):
            return combined, {
                "source": source,
                "files": [path.name for path in subset],
                "rejected": rejected,
                "cells": len(combined["cells"]),
            }

    if not payloads:
        return None, {
            "source": "shards-invalid",
            "reason": "分片文件均无法解析或不是矩阵载荷：" + "、".join(rejected),
        }
    return None, {
        "source": "shards-empty",
        "reason": "已找到分片但合计没有可用的 cells：" + "、".join(used),
    }


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """同目录临时文件写满并落盘后原子替换，避免半截文件覆盖可用版本。"""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent),
    )
    try:
        with os.fdopen(handle, "w", encoding=encoding, newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _read_cells_count(run_root: Path) -> int | None:
    path = Path(run_root) / CELLS_REL
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict) and isinstance(payload.get("cells"), list):
        return len(payload["cells"])
    return None


def matrix_write_errors(path: Path, content: str, run_root: Path) -> list[str]:
    """校验一次矩阵写入内容；返回空列表表示可以落盘。"""

    name = Path(path).name
    errors: list[str] = []
    try:
        payload = json.loads(content)
    except ValueError as exc:
        return [f"矩阵 JSON 无法解析（写入被截断或格式错误）：{exc}"]
    if not isinstance(payload, dict):
        return ["矩阵顶层必须是 JSON 对象"]

    if name != MATRIX_NAME:
        return errors

    cells = payload.get("cells")
    if not isinstance(cells, list) or not cells:
        errors.append("矩阵缺少非空 cells 数组")
    expected = _read_cells_count(Path(run_root))
    if expected is not None and isinstance(cells, list) and len(cells) != expected:
        errors.append(
            f"矩阵格数 {len(cells)} 与 working/cells.json 的 {expected} 格不一致，"
            "缺少的维度不会进入交付"
        )
    return errors


def matrix_completeness_errors(matrix: Any, run_root: Path) -> list[str]:
    """读取已落盘矩阵时的完整性核对（阻断分支与门禁共用同一口径）。"""

    if not isinstance(matrix, dict):
        return ["矩阵内容不是 JSON 对象"]
    errors: list[str] = []
    cells = matrix.get("cells")
    if not isinstance(cells, list) or not cells:
        errors.append("矩阵缺少非空 cells 数组")
        return errors
    expected = _read_cells_count(Path(run_root))
    if expected is not None and len(cells) != expected:
        errors.append(
            f"矩阵格数 {len(cells)} 与 working/cells.json 的 {expected} 格不一致"
        )
    return errors
