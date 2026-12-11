# -*- coding: utf-8 -*-
"""修正轮 Item1：核验本机 Chronos-2 协变量能力与生产调用路径。

只读本机安装包、模型 config 与生产源码，不加载权重、不改生产参数。
产出：share-files/tasks/CHRONOS-016/outputs/corr_item1_chronos_covariate_20261211.{json,md}

运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage4a_chronos_covariate_probe.py
"""
import importlib.metadata
import inspect
import json
import re
from datetime import datetime
from pathlib import Path

FE_ROOT = Path(__file__).resolve().parents[3]
OUT = FE_ROOT / "share-files" / "tasks" / "CHRONOS-016" / "outputs"
MODEL_DIR = FE_ROOT / "_models" / "amazon__chronos-2"
M3_SRC = FE_ROOT / "models" / "m3_chronos.py"
BACKTEST_SRC = FE_ROOT / "eval" / "backtest.py"


def version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def sig_params(obj):
    return list(inspect.signature(obj).parameters)


def sig_str(obj):
    return "%s%s" % (obj.__qualname__ if hasattr(obj, "__qualname__") else obj,
                     inspect.signature(obj))


def doc_excerpt(obj, start_kw, end_kw, max_lines=18):
    doc = inspect.getdoc(obj) or ""
    lines = doc.splitlines()
    for i, line in enumerate(lines):
        if start_kw in line:
            chunk = lines[i:i + max_lines]
            if end_kw and not any(end_kw in x for x in chunk):
                chunk = lines[i:i + max_lines]
            return "\n".join(chunk)
    return ""


def main():
    from chronos import Chronos2Pipeline
    from chronos.chronos2 import preprocess

    config = json.loads((MODEL_DIR / "config.json").read_text(encoding="utf-8"))
    cc = config.get("chronos_config", {})
    context_limit = int(cc.get("context_length", 0))
    pred_limit = int(cc.get("max_output_patches", 0)) * int(cc.get("output_patch_size", 0))

    m3_text = M3_SRC.read_text(encoding="utf-8")
    bt_text = BACKTEST_SRC.read_text(encoding="utf-8")
    m3_res = re.search(r"ctx = torch\.tensor\(hist.*?\n.*?predict_quantiles\(", m3_text, re.S)
    production_path = (m3_res.group(0) if m3_res else "")[:600]
    per_series = bool(re.search(r"for c in COLS:\s*\n\s*pred = m3\.predict\(", bt_text))

    m3_lines = m3_text.splitlines()
    call_lines = [i for i, line in enumerate(m3_lines)
                  if "reshape(1, 1, -1)" in line or "predict_quantiles(" in line
                  or "quantile_levels=qs" in line]
    production_source = "\n".join(
        "L%d: %s" % (i + 1, m3_lines[i].strip())
        for i in range(max(0, min(call_lines) - 1), min(len(m3_lines), max(call_lines) + 2))
    ) if call_lines else ""

    raw_probe = {
        "class": "%s.%s" % (Chronos2Pipeline.__module__, Chronos2Pipeline.__qualname__),
        "signatures": {
            "predict": sig_str(Chronos2Pipeline.predict),
            "predict_quantiles": sig_str(Chronos2Pipeline.predict_quantiles),
            "fit": sig_str(Chronos2Pipeline.fit),
            "from_data_frame": sig_str(preprocess.from_data_frame),
        },
        "source_lines": {
            "predict": inspect.getsourcelines(Chronos2Pipeline.predict)[1],
            "predict_quantiles": inspect.getsourcelines(Chronos2Pipeline.predict_quantiles)[1],
            "from_data_frame": inspect.getsourcelines(preprocess.from_data_frame)[1],
        },
        "covariate_schema_doc_excerpt": doc_excerpt(
            Chronos2Pipeline.predict, "`past_covariates` (optional)", "prediction_length", 12),
        "cross_learning_doc_excerpt": doc_excerpt(
            Chronos2Pipeline.predict, "cross_learning", None, 9),
        "model_config_raw": cc,
        "production_call_source": production_source,
        "runtime_checks": {
            "predict_top_level_params": sig_params(Chronos2Pipeline.predict),
            "predict_accepts_cross_learning": "cross_learning" in sig_params(Chronos2Pipeline.predict),
            "covariates_are_input_dict_keys_not_top_level_params":
                ("past_covariates" not in sig_params(Chronos2Pipeline.predict)
                 and "past_covariates" in (inspect.getdoc(Chronos2Pipeline.predict) or "")),
            "from_data_frame_has_known_covariates_names":
                "known_covariates_names" in sig_params(preprocess.from_data_frame),
            "prediction_guard": "limit_prediction_length" in sig_params(Chronos2Pipeline.predict),
        },
    }

    payload = {
        "run_id": "corr-item1-%s" % datetime.now().strftime("%Y%m%d-%H%M%S"),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": "CHRONOS-016",
        "stage": "修正轮 Item1：Chronos-2 协变量能力核验",
        "environment": {
            "chronos_forecasting": version("chronos-forecasting"),
            "transformers": version("transformers"),
            "torch": version("torch"),
            "model_dir": str(MODEL_DIR.relative_to(FE_ROOT.parent.parent)),
            "weights_loaded": False,
        },
        "model_limits": {
            "context_length_max": context_limit,
            "output_patch_size": cc.get("output_patch_size"),
            "max_output_patches": cc.get("max_output_patches"),
            "prediction_length_max": pred_limit,
            "quantiles": cc.get("quantiles"),
            "time_encoding_scale": cc.get("time_encoding_scale"),
            "use_arcsinh": cc.get("use_arcsinh"),
            "use_reg_token": cc.get("use_reg_token"),
            "source": "forecast-engine/_models/amazon__chronos-2/config.json → chronos_config",
            "note": "prediction_length_max = max_output_patches × output_patch_size；超过时默认告警，"
                    "limit_prediction_length=True 时直接报错；本项目视界 h≤12 远低于上限。",
        },
        "raw_probe": raw_probe,
        "api_signatures": {
            "Chronos2Pipeline.predict": sig_params(Chronos2Pipeline.predict),
            "Chronos2Pipeline.predict_quantiles": sig_params(Chronos2Pipeline.predict_quantiles),
            "Chronos2Pipeline.fit": sig_params(Chronos2Pipeline.fit),
            "preprocess.from_data_frame": sig_params(preprocess.from_data_frame),
            "preprocess.from_list_of_dicts": sig_params(preprocess.from_list_of_dicts),
        },
        "covariate_capability": {
            "target": "必填；一维 (history_length,) 或二维 (n_variates, history_length)",
            "past_covariates": {
                "supported": True,
                "内容": "past-only 协变量，或 known-future 协变量的历史段；每个键一维，长度=history_length",
                "数值型": True,
                "分类型": True,
                "分类限制": "必须用 numpy str 数组；torch 不支持 str dtype",
            },
            "future_covariates": {
                "supported": True,
                "内容": "仅 known-future 协变量的未来段；长度=prediction_length；键必须是 past_covariates 的子集",
                "数值型": True,
                "分类型": True,
            },
            "多变量目标": True,
            "cross_learning": {
                "supported": True,
                "参数": "predict(..., cross_learning=True)",
                "语义": "同一批 inputs 联合预测、跨序列共享信息（group_ids 置零）",
                "注意": "结果依赖 batch size；官方建议约 100；不保证改善，需逐用例验证",
            },
            "长视界": "prediction_length 超过单次输出 patch 时走自回归展开，future_covariates 会滑动，"
                    "已知未来值直接代入（_autoregressive_unroll_for_long_horizon）",
            "微调": "fit() 接受同一 inputs 结构；官方建议用 preprocess.from_data_frame / "
                    "from_list_of_dicts 构造含协变量输入；支持 full / lora",
            "预处理": "from_data_frame(df, target_columns, prediction_length, future_df=None, "
                    "known_covariates_names=None, id_column='item_id', timestamp_column='timestamp', "
                    "use_target_encoding=True)；分类协变量默认 target encoding，可改 ordinal",
            "源码依据": [
                "chronos/chronos2/pipeline.py: predict 文档第 494-541 行（inputs dict 结构、分类用 numpy str）",
                "chronos/chronos2/pipeline.py: cross_learning 文档第 550-556 行",
                "chronos/chronos2/pipeline.py: 长视界展开第 419-465、750-761 行",
                "chronos/chronos2/preprocess.py: from_data_frame 第 115-160 行",
            ],
        },
        "production_usage": {
            "files": ["forecast-engine/models/m3_chronos.py", "forecast-engine/eval/backtest.py",
                      "forecast-engine/run_forecast.py"],
            "path": "run_forecast.py → m3_forecast_frame(M3Chronos(), df, horizon) → "
                    "eval/backtest.py 逐列 m3.predict(train[c].values, H)",
            "series_count": 5,
            "series": ["total", "bev", "phev", "hev", "ice"],
            "per_series_independent": per_series,
            "univariate_only": "reshape(1, 1, -1)" in m3_text,
            "covariates_used": bool("past_covariates" in m3_text or "future_covariates" in m3_text),
            "call_snippet": production_path,
            "current_call": "pipe.predict_quantiles(inputs=ctx, prediction_length=H, "
                            "quantile_levels=qs)，ctx 为 (1,1,history) 张量",
            "to_enable_covariates": [
                "1) 保持 M3Chronos.predict(hist_values, horizon) 兼容，新增可选参数 "
                "past_covariates/future_covariates（dict[str, 1-D array]）",
                "2) 内部把 inputs 从张量改为 [{'target': hist, 'past_covariates': {...}, "
                "'future_covariates': {...}}]，分类协变量用 numpy str 数组",
                "3) 调用方 m3_forecast_frame / run_forecast.py 需按 series 构造协变量："
                "政策强度（past-only）、月份/春节（known-future）、油价（past-only 或滞后已知值）",
                "4) 预测期 known-future 值必须显式传入；past-only 协变量只给历史段，"
                "未知未来不要填 NaN 到 future_covariates（键可省略）",
                "5) 若需微调，用 preprocess.from_data_frame(..., known_covariates_names=[...]) "
                "重建训练输入，再 fit()",
            ],
        },
        "conclusion": {
            "covariate_channel_ready": True,
            "evidence": "安装包源码与签名显示 past-only / known-future 协变量（含分类）均为原生接口；"
                        "上下文 8192、预测上限 1024，满足当前 h≤12。",
            "blocking_point": "不是模型能力，而是评估判据与协变量面板尚未接入生产调用；"
                              "生产仍为 5 条单变量序列各自独立预测，未使用任何协变量。",
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    stem = "corr_item1_chronos_covariate_20261211"
    (OUT / (stem + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Item1：Chronos-2 协变量能力核验（本机代码与权重配置）", "",
        "- 环境：chronos-forecasting `%s`、transformers `%s`、torch `%s`；未加载权重。"
        % (payload["environment"]["chronos_forecasting"],
           payload["environment"]["transformers"], payload["environment"]["torch"]),
        "- 模型：`_models/amazon__chronos-2`；上下文上限 **%d**，预测上限 **%d**（%d×%d），"
        "%d 个分位。" % (context_limit, pred_limit, cc.get("max_output_patches"),
                         cc.get("output_patch_size"), len(cc.get("quantiles", []))),
        "", "## 原生能力（以安装包源码为准）", "",
        "| 能力 | 结论 | 依据 |", "|---|---|---|",
        "| past-only 协变量 | 支持，数值与分类均可 | pipeline.py `past_covariates` 文档 |",
        "| known-future 协变量 | 支持，`future_covariates` 键须为 past 子集、长度=prediction_length | 同上 |",
        "| 分类协变量 | 支持，须用 numpy str 数组（torch 不支持 str） | pipeline.py 第 524-541 行 |",
        "| 跨序列 cross-learning | 支持，`cross_learning=True`，结果依赖 batch size | pipeline.py 第 550-556 行 |",
        "| 长视界 | 超单次 patch 时自回归展开并滑动 future_covariates | `_autoregressive_unroll_for_long_horizon` |",
        "| 微调 | `fit()` 接受同一 inputs；`from_data_frame` 处理分类编码 | preprocess.py 第 115-160 行 |",
        "", "## 本机实测原始输出（探测脚本 stdout 摘录）", "",
        "- 类：`%s`" % raw_probe["class"],
        "- 预测上限：`max_output_patches=%s × output_patch_size=%s = %d`；上下文 `%d`；分位 `%s`。"
        % (cc.get("max_output_patches"), cc.get("output_patch_size"), pred_limit,
           context_limit, cc.get("quantiles")),
        "- 签名：", "",
        "```text",
        raw_probe["signatures"]["predict"],
        raw_probe["signatures"]["predict_quantiles"],
        raw_probe["signatures"]["fit"],
        raw_probe["signatures"]["from_data_frame"],
        "```",
        "- 运行时判定：`predict_accepts_cross_learning=%s`；"
        "`covariates_are_input_dict_keys_not_top_level_params=%s`；"
        "`from_data_frame_has_known_covariates_names=%s`；`prediction_guard=%s`。"
        % (raw_probe["runtime_checks"]["predict_accepts_cross_learning"],
           raw_probe["runtime_checks"]["covariates_are_input_dict_keys_not_top_level_params"],
           raw_probe["runtime_checks"]["from_data_frame_has_known_covariates_names"],
           raw_probe["runtime_checks"]["prediction_guard"]),
        "- 协变量 schema 原文摘录：", "", "```text",
        raw_probe["covariate_schema_doc_excerpt"], "```",
        "- 生产调用原文（`models/m3_chronos.py`）：", "", "```text",
        raw_probe["production_call_source"], "```",
        "- 重要差异：协变量**不是** `predict()` 的顶层参数，而是每个 input dict 的 "
        "`past_covariates` / `future_covariates` 键；顶层只有 `cross_learning`、"
        "`limit_prediction_length` 等开关。",
        "", "## 生产调用现状", "",
        "- 链路：`run_forecast.py` → `eval/backtest.py: m3_forecast_frame()` → 逐列 "
        "`m3.predict(train[c].values, H)`（total/bev/phev/hev/ice 共 5 条独立序列）。",
        "- `models/m3_chronos.py` 只构造 `(1,1,history)` 张量并调用 "
        "`predict_quantiles(inputs=ctx, prediction_length, quantile_levels)`；"
        "源码中无 `past_covariates` / `future_covariates`，**当前完全走单变量路径**。",
        "- 改带协变量需动：`M3Chronos.predict` 增加协变量参数 → inputs 改为 list[dict] → "
        "`m3_forecast_frame`/`run_forecast.py` 构造每序列协变量（政策 past-only、日历 known-future、油价滞后已知值）。",
        "", "## 结论", "",
        "- **协变量通道技术上已具备**：接口、分类编码、长视界 future 滑动、cross-learning 均在安装包内可直接调用；"
        "上下文 8192、预测 1024 足够当前 h≤12。",
        "- **当前阻塞不在模型能力**，而在：①生产调用未接协变量；②政策/油价协变量的评估判据与面板尚未建立。",
        "- 本轮不修改生产参数、不加载权重重训；仅记录接口事实。",
    ]
    (OUT / (stem + ".md")).write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(payload["conclusion"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
