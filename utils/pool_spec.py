"""对比池的唯一描述：目标车 + 竞品，供各脚本通过 ``--pool`` 读取。

背景：2026-12-12 之前的脚本把「Ray7 / 银河TT / 长安启源A06 / 日产N7」写死在常量里，
换一次竞品池就要改 4 个脚本。本模块把池子抽成一份 JSON：谁是对标目标、竞品有哪几台、
每台用哪个款型（car_id）取证，都只在这份文件里定义。

池子文件由 ``scripts/select_competitor_pool.py`` 按可判定规则生成；不传 ``--pool`` 时
回落到 ``DEFAULT_POOL``（第一跑 run-20261212-01 的四车口径），保证历史运行目录仍可复现。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Member:
    """池内一台车：DB 匹配名 + 款型 car_id + 展示名。"""

    name: str
    car_id: str
    trim: str = ""
    display: str = ""
    series_id: str = ""
    vehicle_class: str = ""
    sales: int = 0
    price_min_wan: float | None = None
    price_max_wan: float | None = None
    energy_type: str = ""
    guide_wan: float | None = None
    why: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Member":
        return cls(
            name=str(payload.get("name") or ""),
            car_id=str(payload.get("car_id") or ""),
            trim=str(payload.get("trim") or ""),
            display=str(payload.get("display") or payload.get("name") or ""),
            series_id=str(payload.get("series_id") or ""),
            vehicle_class=str(payload.get("vehicle_class") or ""),
            sales=int(payload.get("sales_2026_10") or payload.get("sales") or 0),
            price_min_wan=payload.get("price_min_wan"),
            price_max_wan=payload.get("price_max_wan"),
            energy_type=str(payload.get("energy_type") or ""),
            guide_wan=payload.get("guide_wan"),
            why=str(payload.get("why") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "display": self.display, "car_id": self.car_id,
            "trim": self.trim, "series_id": self.series_id,
            "vehicle_class": self.vehicle_class, "sales_2026_10": self.sales,
            "price_min_wan": self.price_min_wan, "price_max_wan": self.price_max_wan,
            "energy_type": self.energy_type, "guide_wan": self.guide_wan,
            "why": self.why,
        }


@dataclass(frozen=True)
class Pool:
    """对比池：一个目标车 + N 个竞品（本流水线按 3 个竞品设定）。"""

    target: Member
    competitors: tuple[Member, ...]
    generated_at: str = ""
    rule: dict[str, Any] = field(default_factory=dict)
    source_path: str = ""

    @property
    def members(self) -> list[Member]:
        return [self.target, *self.competitors]

    @property
    def models(self) -> list[str]:
        return [member.name for member in self.members]

    def car_ids(self) -> dict[str, str]:
        return {member.name: member.car_id for member in self.members if member.car_id}

    def trims(self) -> dict[str, str]:
        return {member.name: member.trim for member in self.members}

    def member(self, name: str) -> Member | None:
        for item in self.members:
            if item.name == name:
                return item
        return None

    def display(self, name: str) -> str:
        item = self.member(name)
        return item.display if item and item.display else name

    def others(self, name: str) -> list[str]:
        return [model for model in self.models if model != name]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "rule": self.rule,
            "target": self.target.to_dict(),
            "competitors": [item.to_dict() for item in self.competitors],
        }


# 第一跑的四车口径：不传 --pool 时用它，保证 run-20261212-01 可复现。
DEFAULT_POOL = Pool(
    target=Member(
        name="Ray7", car_id="79413", trim="2027款 702 后驱EMB激光宁德版",
        display="埃安 Ray7", series_id="8757", vehicle_class="中大型轿车",
        why="目标车（本专题固定），不参与选池",
    ),
    competitors=(
        Member(name="银河TT", car_id="78854", trim="2026款 640 后驱尊贵", display="吉利银河TT"),
        Member(name="长安启源A06", car_id="79410", trim="2027款 800激光远航版", display="长安启源A06"),
        Member(name="日产N7", car_id="79283", trim="2027款 615 Max 黑骑士 激光雷达版", display="日产N7"),
    ),
    generated_at="2026-12-11",
    rule={"note": "默认池：第一跑已冻结的四车口径，仅用于历史复现"},
)


def load_pool(path: str | Path | None = None) -> Pool:
    """读取池子文件；``None``/空串返回默认池。"""

    if not path:
        return DEFAULT_POOL
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"池子文件不存在：{target}")
    payload = json.loads(target.read_text(encoding="utf-8-sig"))
    competitors = tuple(Member.from_dict(item) for item in payload.get("competitors") or [])
    if not competitors:
        raise ValueError(f"池子文件没有竞品：{target}")
    return Pool(
        target=Member.from_dict(payload.get("target") or {}),
        competitors=competitors,
        generated_at=str(payload.get("generated_at") or ""),
        rule=dict(payload.get("rule") or {}),
        source_path=str(target),
    )


def pool_argument(parser) -> None:
    """给 argparse 加统一的 ``--pool`` 参数说明。"""

    parser.add_argument(
        "--pool", default="",
        help="对比池 JSON（scripts/select_competitor_pool.py 生成）；缺省回落四车默认池",
    )


class PoolReceiptMismatch(ValueError):
    """报告要用的车型集合与价格回执的车型集合不同源。"""


def assert_pool_matches_receipts(
    pool: Pool,
    receipts: dict[str, Any],
    *,
    receipts_path: str = "",
    run_dir: str = "",
) -> None:
    """装配闸门：池的车型集合必须等于价格回执的车型集合，否则硬失败。

    允许「碰巧回落默认池」是 12-02 KeyError 的根因，这里改成显式报错：
    旧的默认池与换池后的回执不匹配时，必须写明缺哪台、多哪台、各自来源路径。
    """

    wanted = list(pool.models)
    got = [str(name) for name in (receipts.get("models") or {})]
    missing = [name for name in wanted if name not in set(got)]
    extra = [name for name in got if name not in set(wanted)]
    if not missing and not extra:
        return
    pool_from = pool.source_path or "内置默认池（未传 --pool）"
    detail = [
        f"报告车型 {wanted}（来源：{pool_from}）",
        f"回执车型 {got}（来源：{receipts_path or '(未提供路径)'}）",
    ]
    if missing:
        detail.append(f"回执缺：{missing}")
    if extra:
        detail.append(f"回执多出：{extra}")
    if run_dir:
        detail.append(f"run 目录：{run_dir}")
    raise PoolReceiptMismatch("池与价格回执不同源，拒绝装配报告：" + "；".join(detail))


def missing_pool_hint(fixtures: str | Path) -> str:
    """fixtures 未带 pool.json、但上级 run 目录有：返回可执行提示，否则空串。"""

    target = Path(fixtures)
    if (target / "pool.json").is_file():
        return ""
    parent = target.resolve().parent
    candidate = parent / "pool.json"
    if not candidate.is_file():
        return ""
    return (
        f"池文件未随快照带入：{candidate} 存在，但 {target / 'pool.json'} 缺失；"
        f"跑下去会回落默认池并与价格回执不匹配。请先复制："
        f"Copy-Item '{candidate}' '{target / 'pool.json'}'"
    )
