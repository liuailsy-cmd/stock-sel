"""Execute editable AKQuant research code against frozen input snapshots."""

import importlib.util
import json
import os
import platform
import traceback
from pathlib import Path

import akquant
import pandas as pd

JOB = Path(os.environ.get("STOCK_SEL_JOB", "/job"))
OUT = Path(os.environ.get("STOCK_SEL_OUT", "/out"))


def main():
    manifest = json.loads((JOB / "manifest.json").read_text(encoding="utf-8"))
    snapshots = json.loads((JOB / "snapshots.json").read_text(encoding="utf-8"))
    datasets = {}
    for item in snapshots:
        path = JOB / item["file"]
        if item["kind"] == "dataframe":
            datasets[item["id"]] = pd.read_parquet(path)
        elif item["kind"] == "dataframe_csv":
            datasets[item["id"]] = pd.read_csv(path)
        elif item["kind"] == "dataframe_json":
            datasets[item["id"]] = pd.read_json(path, orient="table")
        else:
            datasets[item["id"]] = json.loads(path.read_text(encoding="utf-8"))
        print("@@LOG@@载入 " + item["id"] + "：" + str(item["shape"]), flush=True)
    if manifest.get("schema_version") == 2:
        datasets["__config__"] = json.loads((JOB / "config.json").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("research_task", JOB / "research.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not callable(getattr(module, "run", None)):
        raise ValueError("研究代码需要定义 run(datasets) 函数")
    print("@@LOG@@开始执行 run(datasets)", flush=True)
    result = module.run(datasets)
    if not isinstance(result, dict):
        raise ValueError("run(datasets) 必须返回包含具名产物的 dict")
    if len(result) > 30:
        raise ValueError("单次运行最多返回 30 个产物")
    report_input = result.pop("__backtest_report__", None)
    report_input_error = None
    if report_input is not None:
        try:
            encoded_report = json.dumps(report_input, allow_nan=False)
            if len(encoded_report.encode("utf-8")) > 5 * 1024 * 1024:
                raise ValueError("报告输入超过 5 MiB")
        except (TypeError, ValueError) as exc:
            report_input = None
            report_input_error = f"结构化回测报告输入不是有效 JSON：{exc}"
    artifacts = []
    for index, (name, value) in enumerate(result.items()):
        if not isinstance(name, str) or not name or len(name) > 100:
            raise ValueError("产物名称必须是 1 到 100 字符的字符串")
        stem = f"artifact_{index}"
        if isinstance(value, pd.DataFrame) and "trade" in name.lower() and "symbol" in value.columns and not value.empty:
            if {str(symbol).upper() for symbol in value["symbol"]} == {"BENCHMARK"}:
                if any(source["function"].startswith("stock_zh_a_") and source["kwargs"].get("symbol")
                       for source in manifest.get("sources", [])) or manifest.get("schema_version") == 2:
                    raise ValueError("交易标的显示 BENCHMARK；请在传给 AKQuant 的行情表中设置真实 symbol 列")
        if isinstance(value, pd.DataFrame):
            path = OUT / (stem + ".csv")
            value.to_csv(path, index=True, encoding="utf-8-sig")
            if any(term in name.lower() for term in ("equity", "curve", "净值", "资金曲线")):
                sample = value.iloc[::max(1, len(value) // 400)]
            else:
                sample = value.head(100)
            preview = json.loads(sample.to_json(orient="table", date_format="iso"))
            kind = "table"
        elif isinstance(value, pd.Series):
            path = OUT / (stem + ".csv")
            value.to_csv(path, encoding="utf-8-sig")
            preview = json.loads(value.iloc[::max(1, len(value) // 400)].to_json(date_format="iso"))
            kind = "series"
        else:
            path = OUT / (stem + ".json")
            try:
                payload = json.dumps(value, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"产物 {name} 不是可序列化的表或 JSON 值；请提取 metrics_df、trades_df 等原始表") from exc
            path.write_text(payload, encoding="utf-8")
            preview = json.loads(payload[:20000]) if len(payload) <= 20000 else {"summary": "产物较大，请下载查看"}
            kind = "json"
        if path.stat().st_size > 100 * 1024 * 1024:
            path.unlink()
            raise ValueError(f"产物 {name} 超过 100 MiB")
        artifacts.append({"name": name, "kind": kind, "file": path.name, "preview": preview})
        print("@@LOG@@保存产物 " + name, flush=True)
    metadata = {"python": platform.python_version(), "akquant": akquant.__version__, "pandas": pd.__version__}
    output = {"artifacts": artifacts, "versions": metadata, "report_input": report_input,
              "report_input_error": report_input_error}
    (OUT / "result.json").write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    print("@@RESULT@@" + json.dumps(output, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise
