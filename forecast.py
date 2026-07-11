import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from finmap_client import Operation

_KYIV = ZoneInfo("Europe/Kyiv")

THRESHOLD_FALLBACK = 6_672_000.0  # used only if config is missing


@dataclass
class FOPStats:
    name: str
    total_ytd: float
    threshold: float
    remaining: float
    pct_used: float
    daily_series: pd.Series      # index: date, values: daily income
    avg_daily_7d: float | None
    forecast_date: date | None
    forecast_days_remaining: int | None
    already_exceeded: bool
    operations: list[Operation] = field(default_factory=list)
    group: str = "F2"


def build_daily_series(
    operations: list[Operation],
    date_from: date,
    date_to: date,
) -> pd.Series:
    if not operations:
        idx = pd.date_range(date_from, date_to, freq="D").date
        return pd.Series(0.0, index=idx)

    df = pd.DataFrame({"date": [op.date.date() for op in operations], "sum": [op.sum for op in operations]})
    daily = df.groupby("date")["sum"].sum()

    full_index = pd.date_range(date_from, date_to, freq="D").date
    return daily.reindex(full_index, fill_value=0.0)


def compute_rolling_avg(daily_series: pd.Series, as_of: date, window_days: int = 7) -> float | None:
    window_start = as_of - timedelta(days=window_days)
    window = daily_series[(daily_series.index > window_start) & (daily_series.index <= as_of)]
    if window.empty or window.sum() == 0:
        return None
    return window.sum() / window_days


def compute_rolling_avg_hours(operations: list[Operation], hours: int) -> float | None:
    """Average daily income over the last `hours` hours, measured from now (Kyiv time)."""
    # op.date is naive Kyiv time (from _from_ms in finmap_client); compare with naive now
    cutoff = datetime.now(_KYIV).replace(tzinfo=None) - timedelta(hours=hours)
    total = sum(op.sum for op in operations if op.date >= cutoff)
    if total == 0:
        return None
    return total / (hours / 24)


def compute_forecast_date(
    total_ytd: float,
    avg_daily: float | None,
    as_of: date,
    threshold: float = THRESHOLD_FALLBACK,
) -> tuple[date | None, int | None]:
    if total_ytd >= threshold:
        return None, None
    if avg_daily is None:
        return None, None
    remaining = threshold - total_ytd
    days = math.ceil(remaining / avg_daily)
    if days > 36500:  # cap at 100 years — effectively "never"
        return None, None
    return as_of + timedelta(days=days), days


def build_category_pivot(operations: list[Operation]) -> pd.DataFrame:
    """Rows = categories, columns = months (Jan…Dec) + Total."""
    if not operations:
        return pd.DataFrame()

    rows = []
    for op in operations:
        rows.append({
            "month": op.date.strftime("%Y-%m"),
            "category": op.category_name or "— uncategorized —",
            "sum": op.sum,
        })
    df = pd.DataFrame(rows)
    pivot = df.pivot_table(index="category", columns="month", values="sum", aggfunc="sum", fill_value=0)
    pivot.columns = [datetime.strptime(m, "%Y-%m").strftime("%b %Y") for m in pivot.columns]
    pivot["Total"] = pivot.sum(axis=1)
    counts = df.groupby("category")["sum"].count()
    pivot["Avg tx"] = pivot["Total"] / counts

    NO_CAT = "— uncategorized —"
    no_cat_row = pivot.loc[[NO_CAT]] if NO_CAT in pivot.index else pd.DataFrame()
    regular = pivot.drop(index=NO_CAT, errors="ignore")
    regular = regular.sort_values("Total", ascending=False)

    total_sum = pivot["Total"].sum()
    total_count = counts.sum()
    total_row = pivot.drop(columns=["Avg tx"]).sum(numeric_only=True)
    total_row["Avg tx"] = total_sum / total_count if total_count else 0
    total_row = total_row.rename("— Total —")

    return pd.concat([regular, no_cat_row, total_row.to_frame().T])


REFUND_CATEGORY_MARKER = "Refund"


def build_monthly_pivot(all_stats: list["FOPStats"]) -> pd.DataFrame:
    """Rows = FOP names, columns = Group + months + Total + Net of refunds."""
    fop_rows: dict[str, dict[str, float | str]] = {}
    for stats in all_stats:
        series = stats.daily_series.copy()
        series.index = pd.to_datetime(list(series.index))
        grouped = series.resample("ME").sum()
        row: dict[str, float | str] = {"Group": stats.group}
        row.update({ts.strftime("%B %Y"): val for ts, val in grouped.items()})
        fop_rows[stats.name] = row
    df = pd.DataFrame(fop_rows).T
    if df.empty:
        return df
    month_cols = [c for c in df.columns if c != "Group"]
    df[month_cols] = df[month_cols].apply(pd.to_numeric).fillna(0.0)
    df["Total"] = df[month_cols].sum(axis=1)

    refund_totals = pd.Series({
        stats.name: sum(
            op.sum for op in stats.operations
            if op.category_name and REFUND_CATEGORY_MARKER in op.category_name
        )
        for stats in all_stats
    })
    df["Net of refunds"] = df["Total"] - refund_totals
    return df


def compute_fop_stats(
    fop_name: str,
    operations: list[Operation],
    date_from: date,
    date_to: date,
    threshold: float = THRESHOLD_FALLBACK,
    group: str = "F2",
) -> FOPStats:
    total_ytd = sum(op.sum for op in operations)
    already_exceeded = total_ytd >= threshold
    remaining = threshold - total_ytd  # negative if exceeded
    pct_used = min(total_ytd / threshold * 100, 100.0)

    daily_series = build_daily_series(operations, date_from, date_to)
    avg_daily_7d = compute_rolling_avg(daily_series, date_to)
    forecast_date, forecast_days = compute_forecast_date(total_ytd, avg_daily_7d, date_to, threshold)

    return FOPStats(
        name=fop_name,
        total_ytd=total_ytd,
        threshold=threshold,
        remaining=remaining,
        pct_used=pct_used,
        daily_series=daily_series,
        avg_daily_7d=avg_daily_7d,
        forecast_date=forecast_date,
        forecast_days_remaining=forecast_days,
        already_exceeded=already_exceeded,
        operations=operations,
        group=group,
    )
