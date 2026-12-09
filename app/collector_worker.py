"""Call declared AKShare functions in a disposable networked container."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import akshare as ak
import pandas as pd
import pyarrow as pa

JOB = Path(os.environ.get("STOCK_SEL_JOB", "/job"))
OUT = Path(os.environ.get("STOCK_SEL_OUT", "/out"))


def main():
    manifest = json.loads((JOB / "manifest.json").read_text(encoding="utf-8"))
    snapshots = []
    for source in manifest["sources"]:
        name = source["function"]
        fn = getattr(ak, name, None)
        if name.startswith("_") or not callable(fn):
            raise ValueError(f"当前 AKShare 版本没有公开接口 {name}")
        print("@@LOG@@采集 " + source["id"] + ": ak." + name, flush=True)
        value = fn(**source["kwargs"])
        if isinstance(value, pd.DataFrame):
            if value.empty:
                raise ValueError(f"{source['id']} 返回空表")
            target = OUT / (source["id"] + ".parquet")
            try:
                value.to_parquet(target)
                kind = "dataframe"
            except (pa.ArrowException, ValueError, TypeError, UnicodeError):
                target = OUT / (source["id"] + ".table.json")
                value.to_json(target, orient="table", date_format="iso", force_ascii=False)
                kind = "dataframe_json"
            shape = [int(value.shape[0]), int(value.shape[1])]
            columns = [str(column) for column in value.columns]
        elif isinstance(value, pd.Series):
            target = OUT / (source["id"] + ".parquet")
            value.to_frame().to_parquet(target)
            shape = [int(len(value))]
            columns = []
            kind = "dataframe"
        else:
            target = OUT / (source["id"] + ".json")
            target.write_text(json.dumps(value, ensure_ascii=False, default=str), encoding="utf-8")
            shape = []
            columns = []
            kind = "json"
        if target.stat().st_size > 100 * 1024 * 1024:
            target.unlink()
            raise ValueError(f"{source['id']} 数据超过 100 MiB 单源限制")
        item = {"id": source["id"], "function": name, "kwargs": source["kwargs"],
                "kind": kind, "file": target.name, "shape": shape, "columns": columns,
                "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "akshare_version": ak.__version__, "pandas_version": pd.__version__}
        snapshots.append(item)
        print("@@LOG@@完成 " + source["id"] + f"：{shape}", flush=True)
    (OUT / "snapshots.json").write_text(json.dumps(snapshots, ensure_ascii=False, indent=2), encoding="utf-8")
    print("@@RESULT@@" + json.dumps(snapshots, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
