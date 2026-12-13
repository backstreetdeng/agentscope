"""阶段契约注册表：把 P1「阶段输入输出契约」落成机器可读对象。

数据来源与口径（避免把设计目标写成代码事实）：
- ``s1``/``s2``/``s3``/``s4``/``s7`` 的输入、产物、超时/预算取自
  ``utils/benchmark_stage_cli.py`` 的实际实现（``require`` 调用、``max_seconds``、
  ``deadline``、``benchmark_board.token_budget`` 默认值）；
- ``s5``/``s6``/``s8``/``s9`` 的产物取自实际代码，超时取
  ``outputs/competitor-capability-upgrade/20261210-stage-isolation/02-stage-isolation-design.md``
  的设计目标，代码当前没有对这些阶段加硬超时（``token_budget=0`` 表示无独立硬预算）。

约束：
- 纯规则、纯离线，不调用模型、不读写 run 目录以外状态；
- 未知阶段必须显式报错，不返回兜底契约；
- 契约只描述“应当满足什么”，执行与落盘仍由 ``benchmark_stage_cli`` 负责。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

CONTRACT_VERSION = "benchmark-stage-contract@1"

STAGE_ORDER = ("s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9")
BOARD_KEYS = ("price", "size", "powertrain", "adas", "chassis", "cockpit")

# 阶段标签（CLI 用法）与阶段编号的映射；board:*/report:* 单独处理。
LABEL_TO_CODE = {
    "parse": "s1",
    "plan": "s2",
    "freeze": "s3",
    "evidence": "s5",
    "matrix": "s6",
    "assemble": "s8",
    "validate": "s9",
}

FAILURE_POLICIES = ("fallback", "retry", "isolate", "degrade", "abort")


class ContractError(ValueError):
    """未知阶段/板块/章节，或契约声明不合法。"""


@dataclass(frozen=True)
class StageContract:
    stage_id: str
    name: str
    label: str
    requires: tuple[str, ...]
    produces: tuple[str, ...]
    criteria: tuple[str, ...]
    failure_policy: str
    retry_limit: int
    token_budget: int
    timeout_seconds: int
    human_intervention: bool
    parallel_key: str = ""

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["requires"] = list(self.requires)
        data["produces"] = list(self.produces)
        data["criteria"] = list(self.criteria)
        data["contract_version"] = CONTRACT_VERSION
        return data


def _contract(**kwargs: Any) -> StageContract:
    policy = str(kwargs.get("failure_policy") or "")
    if policy not in FAILURE_POLICIES:
        raise ContractError(f"未知失败处理策略：{policy}")
    return StageContract(**kwargs)


_BASE_CONTRACTS: dict[str, StageContract] = {
    "s1": _contract(
        stage_id="s1", name="题面解析", label="parse",
        requires=("inputs/request.json",),
        produces=("outputs/scope.json",),
        criteria=("target 非空", "竞品非诉求词", "库外目标显式标注"),
        failure_policy="fallback", retry_limit=0, token_budget=20_000,
        timeout_seconds=60, human_intervention=False,
    ),
    "s2": _contract(
        stage_id="s2", name="板块裁剪", label="plan",
        requires=("inputs/request.json",),
        produces=("outputs/boards.json",),
        criteria=("六板块逐项 required/optional/na", "每项带依据"),
        failure_policy="fallback", retry_limit=0, token_budget=30_000,
        timeout_seconds=60, human_intervention=False,
    ),
    "s3": _contract(
        stage_id="s3", name="计划审核与冻结", label="freeze",
        requires=("outputs/boards.json", "outputs/benchmark-plan-frozen.json"),
        produces=("outputs/benchmark-plan-frozen.json",),
        criteria=("audit.passed=true", "plan_hash 已落盘"),
        failure_policy="fallback", retry_limit=1, token_budget=40_000,
        timeout_seconds=90, human_intervention=False,
    ),
    "s4": _contract(
        stage_id="s4", name="单板块取证", label="board",
        requires=("outputs/benchmark-dag.json",),
        produces=(),
        criteria=("节点状态非 failed", "证据回执可回溯", "未越过板块 token 上限"),
        failure_policy="isolate", retry_limit=2, token_budget=150_000,
        timeout_seconds=240, human_intervention=False, parallel_key="board",
    ),
    "s5": _contract(
        stage_id="s5", name="证据治理", label="evidence",
        requires=("outputs/benchmark-dag.json", "outputs/benchmark-matrix.json"),
        produces=("outputs/benchmark-matrix.json",),
        criteria=("回执可回溯", "证据已合并进矩阵", "缺口落槽位"),
        failure_policy="degrade", retry_limit=0, token_budget=0,
        timeout_seconds=30, human_intervention=False,
    ),
    "s6": _contract(
        stage_id="s6", name="矩阵写入", label="matrix",
        requires=("outputs/benchmark-matrix.json",),
        produces=("outputs/benchmark-matrix.json",),
        criteria=("prewrite 校验无错误", "契约字段齐全"),
        failure_policy="degrade", retry_limit=0, token_budget=0,
        timeout_seconds=30, human_intervention=False,
    ),
    "s7": _contract(
        stage_id="s7", name="单章写作", label="report",
        requires=("outputs/benchmark-matrix.json", "outputs/benchmark-dag.json"),
        produces=(),
        criteria=("章节非空", "引用可回溯", "失败写占位与原因"),
        failure_policy="degrade", retry_limit=1, token_budget=0,
        timeout_seconds=150, human_intervention=False, parallel_key="report",
    ),
    "s8": _contract(
        stage_id="s8", name="报告装配", label="assemble",
        requires=("working/report-parts",),
        produces=("outputs/benchmark-report.md",),
        criteria=("七段齐全", "≥5 张表", "MD/HTML 同源"),
        failure_policy="fallback", retry_limit=1, token_budget=0,
        timeout_seconds=60, human_intervention=False,
    ),
    "s9": _contract(
        stage_id="s9", name="验收与交付", label="validate",
        requires=("outputs/benchmark-report.md", "outputs/benchmark-matrix.json"),
        produces=("outputs/stage-validation.json",),
        criteria=("报告门禁通过", "矩阵无问题", "判断门禁通过"),
        failure_policy="abort", retry_limit=0, token_budget=0,
        timeout_seconds=30, human_intervention=True,
    ),
}


def _board_contract(key: str) -> StageContract:
    base = _BASE_CONTRACTS["s4"]
    return StageContract(
        stage_id=base.stage_id, name=base.name, label=f"board:{key}",
        requires=base.requires,
        produces=(
            f"outputs/stage-board-{key}.json",
            f"outputs/board-runs/{key}/benchmark-dag.json",
        ),
        criteria=base.criteria, failure_policy=base.failure_policy,
        retry_limit=base.retry_limit, token_budget=base.token_budget,
        timeout_seconds=base.timeout_seconds,
        human_intervention=base.human_intervention, parallel_key=base.parallel_key,
    )


def _report_contract(part: str) -> StageContract:
    base = _BASE_CONTRACTS["s7"]
    return StageContract(
        stage_id=base.stage_id, name=base.name, label=f"report:{part}",
        requires=base.requires,
        produces=(f"working/report-parts/{part}.md",),
        criteria=base.criteria, failure_policy=base.failure_policy,
        retry_limit=base.retry_limit, token_budget=base.token_budget,
        timeout_seconds=base.timeout_seconds,
        human_intervention=base.human_intervention, parallel_key=base.parallel_key,
    )


def contract_for(stage: str) -> StageContract:
    """按阶段标签或阶段编号取契约；未知输入抛 ``ContractError``。"""
    label = str(stage or "").strip()
    if not label:
        raise ContractError("阶段不能为空")
    if label.startswith("board:"):
        key = label.split(":", 1)[1].strip()
        if key not in BOARD_KEYS:
            raise ContractError(f"未知板块：{key or '(empty)'}")
        return _board_contract(key)
    if label.startswith("report:"):
        part = label.split(":", 1)[1].strip()
        if not part:
            raise ContractError("章节名不能为空")
        return _report_contract(part)
    code = LABEL_TO_CODE.get(label, label)
    if code not in _BASE_CONTRACTS:
        raise ContractError(f"未知阶段：{label}")
    return _BASE_CONTRACTS[code]


def all_contracts() -> list[StageContract]:
    """按执行顺序返回 9 个阶段的基契约（不含 board/report 子阶段）。"""
    return [_BASE_CONTRACTS[code] for code in STAGE_ORDER]


def check_inputs(stage: str, run_dir: Path) -> list[str]:
    """返回缺失的前置输入（相对路径）；空列表表示齐全。"""
    root = Path(run_dir)
    contract = contract_for(stage)
    return [rel for rel in contract.requires if not (root / rel).exists()]


def check_outputs(stage: str, run_dir: Path) -> list[str]:
    """返回缺失的必出产物（相对路径）；空列表表示齐全。"""
    root = Path(run_dir)
    contract = contract_for(stage)
    return [rel for rel in contract.produces if not (root / rel).exists()]


def contracts_document() -> dict[str, Any]:
    """给 CLI / 文档消费的 JSON 视图；包含阶段顺序与并行键。"""
    return {
        "version": CONTRACT_VERSION,
        "stage_order": list(STAGE_ORDER),
        "parallel_keys": sorted({item.parallel_key for item in all_contracts() if item.parallel_key}),
        "board_keys": list(BOARD_KEYS),
        "contracts": [item.as_dict() for item in all_contracts()],
    }
