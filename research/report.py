"""Single file, offline dashboard. Never fetch quotes in the user's browser."""

import json
from pathlib import Path
import pandas as pd
from research.overnight import TARGET


def render(out, summary, tables):
    k = ["trade_date", "ticker"]
    real = tables["training_matrix"][
        k + ["status", "open_at", "first_open", "bars_seen"] + TARGET
    ].copy()
    predicted = tables["path_estimates"]
    idx = predicted.pivot(
        index=k, columns="horizon_min", values="expected_return"
    ).reindex(columns=list(range(1, 16)))
    idx.columns = ["e" + str(i) for i in range(1, 16)]
    rows = real.join(idx, on=k).sort_values(
        ["trade_date", "ticker"], ascending=[False, True]
    )
    rows["trade_date"] = rows.trade_date.dt.strftime("%Y-%m-%d")
    rows["open_at"] = rows.open_at.dt.tz_convert("Asia/Seoul").dt.strftime(
        "%m.%d %H:%M"
    )
    rows = rows.merge(
        tables["windows"][["trade_date", "training_dates", "model"]].assign(
            trade_date=lambda d: d.trade_date.dt.strftime("%Y-%m-%d")
        ),
        on="trade_date",
    )
    payload = dict(
        meta=summary,
        rows=json.loads(rows.to_json(orient="records")),
        tests=json.loads(tables["validation"].to_json(orient="records")),
    )
    template = Path(__file__).with_name("chart.html").read_text()
    (out / "report.html").write_text(
        template.replace(
            "__INPUT__",
            json.dumps(payload, ensure_ascii=False, allow_nan=False).replace(
                "<", "\\u003c"
            ),
        )
    )
