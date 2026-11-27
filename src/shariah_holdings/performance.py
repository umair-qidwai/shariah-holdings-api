"""Shariah index performance: acquisition, validation, metrics, publication, loading.

Performance is computed from the dividend-and-split-adjusted daily closes of the
listed fund that tracks each index (see :mod:`shariah_holdings.indexes`), in USD.
This dataset is independent of the holdings generations: it is written to its own
``performance.json`` so a price-source failure can never block a holdings refresh,
and a failed performance refresh leaves the previously published file in place.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence

from .indexes import CATEGORIES, FX_QUOTE_SYMBOLS, INDEX_ID_RE, INDEXES, MANAGEMENT, IndexDefinition

PERFORMANCE_FILE = "performance.json"
SCHEMA_VERSION = 1
BASE_CURRENCY = "USD"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?period1=0&period2={now}&interval=1d&events=div%2Csplit"
PRICE_SOURCE = {
    "name": "Yahoo Finance chart API",
    "url": "https://query1.finance.yahoo.com/v8/finance/chart/",
    "field": "adjclose",
}
METHODOLOGY = (
    "Total return of the listed fund that tracks each index, from daily closes adjusted "
    "for dividends and splits, converted to USD where the fund is quoted in another "
    "currency. Proxy returns include fund fees and tracking error and are not official "
    "index levels. Periods up to one year are cumulative; 3, 5 and 10 year returns are "
    "annualized. Returns are fractions (0.1 = 10%)."
)
TRADING_DAYS = 252
MIN_OBSERVATIONS = 20
SPIKE_THRESHOLD = 0.10
SPIKE_REVERSAL_TOLERANCE = 0.05
MAX_DAILY_MOVE = 0.25
MAX_DROPPED = 5
MAX_FX_GAP_DAYS = 5
MAX_FILE_BYTES = 5_000_000
RETURN_KEYS = ("1m", "3m", "6m", "ytd", "1y", "3y", "5y", "10y",
               "since_inception", "since_inception_annualized")
RISK_KEYS = ("volatility_1y", "volatility_3y", "max_drawdown")
DROP_REASONS = ("launch_outlier", "reverting_spike")
YAHOO_SYMBOL_RE = re.compile(r"^[A-Z0-9.=^-]{1,20}$")

Bars = list[tuple[date, float]]


class PerformanceValidationError(ValueError):
    """A price series or computed dataset failed a fail-closed check."""


class PerformanceUnavailable(RuntimeError):
    """The published performance dataset cannot be safely loaded."""


# --------------------------------------------------------------------------- parsing

def parse_chart(raw: str, expected_symbol: str, expected_currency: str,
                now: datetime) -> Bars:
    """Parse one Yahoo chart response into strictly increasing (date, value) bars."""
    try:
        document = json.loads(raw)
        chart = document["chart"]
        if chart.get("error"):
            raise PerformanceValidationError(f"{expected_symbol}: source error {chart['error']}")
        result = chart["result"][0]
        meta = result["meta"]
        timestamps = result["timestamp"]
        indicators = result["indicators"]
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise PerformanceValidationError(f"{expected_symbol}: malformed chart response") from exc
    if str(meta.get("symbol", "")).upper() != expected_symbol.upper():
        raise PerformanceValidationError(f"{expected_symbol}: response is for {meta.get('symbol')!r}")
    if meta.get("currency") != expected_currency:
        raise PerformanceValidationError(
            f"{expected_symbol}: currency {meta.get('currency')!r} != {expected_currency}")
    adjusted = (indicators.get("adjclose") or [{}])[0].get("adjclose")
    values = adjusted if adjusted is not None else indicators["quote"][0]["close"]
    if not isinstance(timestamps, list) or not isinstance(values, list) or len(timestamps) != len(values):
        raise PerformanceValidationError(f"{expected_symbol}: misaligned chart arrays")
    offset = int(meta.get("gmtoffset") or 0)

    by_date: dict[date, float] = {}
    for stamp, value in zip(timestamps, values):
        if value is None:
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            raise PerformanceValidationError(f"{expected_symbol}: invalid price {value!r}")
        day = datetime.fromtimestamp(int(stamp) + offset, tz=timezone.utc).date()
        by_date[day] = float(value)  # a repeated session date keeps its latest bar
    bars = sorted(by_date.items())

    # Drop a bar for a session that has not closed yet (manual mid-day runs).
    regular_end = (meta.get("currentTradingPeriod") or {}).get("regular", {}).get("end")
    local_today = datetime.fromtimestamp(now.timestamp() + offset, tz=timezone.utc).date()
    if bars and bars[-1][0] == local_today and isinstance(regular_end, int) and now.timestamp() < regular_end:
        bars.pop()
    return bars


def clean_bars(symbol: str, bars: Bars) -> tuple[Bars, list[dict[str, str]]]:
    """Remove auditable single-bar data errors, then enforce hard plausibility limits."""
    bars = list(bars)
    dropped: list[dict[str, str]] = []
    # A first print far from the next session is a listing artefact, not a return.
    while len(bars) > MIN_OBSERVATIONS and abs(bars[1][1] / bars[0][1] - 1) > SPIKE_THRESHOLD:
        dropped.append({"date": bars[0][0].isoformat(), "reason": "launch_outlier"})
        bars.pop(0)
        if len(dropped) > MAX_DROPPED:
            break
    cleaned: Bars = bars[:1]
    for index in range(1, len(bars)):
        current = bars[index]
        if index + 1 < len(bars):
            previous, following = cleaned[-1][1], bars[index + 1][1]
            into, out_of = current[1] / previous - 1, following / current[1] - 1
            if (abs(into) > SPIKE_THRESHOLD and abs(out_of) > SPIKE_THRESHOLD and into * out_of < 0
                    and abs(following / previous - 1) < SPIKE_REVERSAL_TOLERANCE):
                dropped.append({"date": current[0].isoformat(), "reason": "reverting_spike"})
                continue
        cleaned.append(current)
    if len(dropped) > MAX_DROPPED:
        raise PerformanceValidationError(f"{symbol}: too many anomalous bars ({len(dropped)})")
    if len(cleaned) < MIN_OBSERVATIONS:
        raise PerformanceValidationError(f"{symbol}: only {len(cleaned)} observations")
    for (_, before), (day, after) in zip(cleaned, cleaned[1:]):
        if abs(after / before - 1) > MAX_DAILY_MOVE:
            raise PerformanceValidationError(f"{symbol}: implausible {after / before - 1:+.1%} move on {day}")
    return cleaned, dropped


def convert_to_usd(symbol: str, bars: Bars, fx: Bars) -> Bars:
    """Multiply local prices by the latest FX rate on or before each session."""
    fx_dates = [day for day, _ in fx]
    converted: Bars = []
    for day, value in bars:
        position = bisect.bisect_right(fx_dates, day) - 1
        if position < 0 or (day - fx_dates[position]).days > MAX_FX_GAP_DAYS:
            raise PerformanceValidationError(f"{symbol}: no FX rate near {day}")
        converted.append((day, value * fx[position][1]))
    return converted


# --------------------------------------------------------------------------- metrics

def _minus_months(day: date, months: int) -> date:
    month_index = day.year * 12 + day.month - 1 - months
    year, month = divmod(month_index, 12)
    month += 1
    for candidate in (31, 30, 29, 28):
        try:
            return date(year, month, min(day.day, candidate))
        except ValueError:
            continue
    raise AssertionError("unreachable")


def _value_on_or_before(bars: Bars, dates: list[date], target: date) -> float | None:
    position = bisect.bisect_right(dates, target) - 1
    return bars[position][1] if position >= 0 else None


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    rounded = round(value, digits)
    return 0.0 if rounded == 0 else rounded


def _volatility(bars: Bars, dates: list[date], start: date) -> float | None:
    if bars[0][0] > start:
        return None
    first = bisect.bisect_right(dates, start) - 1
    window = [value for _, value in bars[first:]]
    logs = [math.log(after / before) for before, after in zip(window, window[1:])]
    if len(logs) < MIN_OBSERVATIONS:
        return None
    mean = sum(logs) / len(logs)
    variance = sum((item - mean) ** 2 for item in logs) / (len(logs) - 1)
    return math.sqrt(variance * TRADING_DAYS)


def compute_metrics(bars: Bars) -> dict[str, Any]:
    """Trailing returns, risk, calendar-year returns and a month-end growth series."""
    dates = [day for day, _ in bars]
    first_day, first_value = bars[0]
    as_of, last_value = bars[-1]

    def trailing(start: date, years: int | None = None) -> float | None:
        if first_day > start:
            return None
        base = _value_on_or_before(bars, dates, start)
        assert base is not None
        total = last_value / base - 1
        return (1 + total) ** (1 / years) - 1 if years else total

    span_years = (as_of - first_day).days / 365.25
    since = last_value / first_value - 1
    returns = {
        "1m": trailing(_minus_months(as_of, 1)),
        "3m": trailing(_minus_months(as_of, 3)),
        "6m": trailing(_minus_months(as_of, 6)),
        "ytd": trailing(date(as_of.year - 1, 12, 31)),
        "1y": trailing(_minus_months(as_of, 12)),
        "3y": trailing(_minus_months(as_of, 36), 3),
        "5y": trailing(_minus_months(as_of, 60), 5),
        "10y": trailing(_minus_months(as_of, 120), 10),
        "since_inception": since,
        "since_inception_annualized": (1 + since) ** (1 / span_years) - 1 if span_years >= 1 else None,
    }

    peak, drawdown = first_value, 0.0
    for _, value in bars:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1)
    risk = {
        "volatility_1y": _volatility(bars, dates, _minus_months(as_of, 12)),
        "volatility_3y": _volatility(bars, dates, _minus_months(as_of, 36)),
        "max_drawdown": drawdown,
    }

    calendar = []
    for year in range(first_day.year, as_of.year):
        end = _value_on_or_before(bars, dates, date(year, 12, 31))
        start = _value_on_or_before(bars, dates, date(year - 1, 12, 31))
        partial = start is None
        assert end is not None
        calendar.append({"year": year, "return": _round(end / (first_value if partial else start) - 1),
                         "partial": partial})

    growth: list[list[Any]] = [[first_day.isoformat(), 100.0]]
    for index, (day, value) in enumerate(bars[1:], start=1):
        is_last = index == len(bars) - 1
        if is_last or (bars[index + 1][0].year, bars[index + 1][0].month) != (day.year, day.month):
            growth.append([day.isoformat(), round(100 * value / first_value, 4)])

    return {
        "as_of": as_of.isoformat(),
        "first_date": first_day.isoformat(),
        "observations": len(bars),
        "returns": {key: _round(value) for key, value in returns.items()},
        "risk": {key: _round(value) for key, value in risk.items()},
        "calendar_returns": calendar,
        "growth": growth,
    }


# --------------------------------------------------------------------------- building

def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _definition_fields(index: IndexDefinition) -> dict[str, Any]:
    return {
        "id": index.id,
        "name": index.name,
        "provider": index.provider,
        "region": index.region,
        "category": index.category,
        "management": index.management,
        "notes": index.notes,
        "proxy": {
            "symbol": index.proxy_symbol,
            "name": index.proxy_name,
            "exchange": index.proxy_exchange,
            "quote_symbol": index.quote_symbol,
            "quote_currency": index.quote_currency,
        },
    }


def build_document(charts: Mapping[str, str], checked_at: datetime, *,
                   indexes: Sequence[IndexDefinition] = INDEXES,
                   max_age_days: int = 7) -> dict[str, Any]:
    """Validate every series and build the dataset; any failure aborts the whole build."""
    fx_series: dict[str, Bars] = {}
    for currency in sorted({index.quote_currency for index in indexes} - {BASE_CURRENCY}):
        fx_symbol = FX_QUOTE_SYMBOLS[currency]
        fx_bars = parse_chart(charts[fx_symbol], fx_symbol, BASE_CURRENCY, checked_at)
        fx_series[currency], _ = clean_bars(fx_symbol, fx_bars)

    oldest_allowed = checked_at.astimezone(timezone.utc).date() - timedelta(days=max_age_days)
    items = []
    for index in indexes:
        bars = parse_chart(charts[index.quote_symbol], index.quote_symbol, index.quote_currency, checked_at)
        bars, dropped = clean_bars(index.quote_symbol, bars)
        if index.quote_currency != BASE_CURRENCY:
            bars = convert_to_usd(index.quote_symbol, bars, fx_series[index.quote_currency])
        if bars[-1][0] < oldest_allowed:
            raise PerformanceValidationError(
                f"{index.quote_symbol}: latest close {bars[-1][0]} is older than {max_age_days} days")
        items.append({**_definition_fields(index), **compute_metrics(bars), "dropped_observations": dropped})
    document = {
        "schema_version": SCHEMA_VERSION,
        "checked_at": _timestamp(checked_at),
        "base_currency": BASE_CURRENCY,
        "methodology": METHODOLOGY,
        "price_source": dict(PRICE_SOURCE),
        "indexes": items,
    }
    validate_document(document)
    return document


def serialize(document: Mapping[str, Any]) -> str:
    text = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
    # Keep each [date, value] growth point on one line so daily diffs stay readable.
    return re.sub(r'\[\s+("\d{4}-\d{2}-\d{2}"),\s+(-?[0-9.eE+-]+)\s+\]', r"[\1, \2]", text) + "\n"


# --------------------------------------------------------------------------- acquisition

def chart_url(symbol: str, now: datetime) -> str:
    if not YAHOO_SYMBOL_RE.fullmatch(symbol):
        raise ValueError(f"invalid quote symbol {symbol!r}")
    return CHART_URL.format(symbol=symbol.replace("=", "%3D"), now=int(now.timestamp()))


def required_symbols(indexes: Iterable[IndexDefinition] = INDEXES) -> list[str]:
    indexes = list(indexes)
    fx = [FX_QUOTE_SYMBOLS[currency] for currency in
          sorted({index.quote_currency for index in indexes} - {BASE_CURRENCY})]
    return fx + [index.quote_symbol for index in indexes]


def acquire_charts(get_text: Callable[[str], str], now: datetime, *,
                   indexes: Iterable[IndexDefinition] = INDEXES, pause: float = 0.5,
                   sleep: Callable[[float], None] | None = None) -> dict[str, str]:
    """Download every required series sequentially; any failure aborts acquisition."""
    charts = {}
    for position, symbol in enumerate(required_symbols(indexes)):
        if position and pause:
            (sleep or time.sleep)(pause)
        charts[symbol] = get_text(chart_url(symbol, now))
    return charts


# --------------------------------------------------------------------------- publication

def _comparable(document: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key != "checked_at"}


def publish(document: Mapping[str, Any], output_dir: Path) -> bool:
    """Atomically replace ``performance.json``; return False for a semantic no-op."""
    from .refresh import _fsync_directory, _PublicationLock

    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / PERFORMANCE_FILE
    with _PublicationLock(output_dir):
        if target.exists():
            try:
                current = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                current = None
            if isinstance(current, dict) and _comparable(current) == _comparable(document):
                return False
        descriptor, temporary = tempfile.mkstemp(prefix=".performance-", suffix=".json", dir=output_dir)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(serialize(document))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        _fsync_directory(output_dir)
    return True


# --------------------------------------------------------------------------- validation

def _is_text(value: Any, *, empty: bool = False) -> bool:
    return isinstance(value, str) and (empty or bool(value)) and value == value.strip() and len(value) <= 4096


def _is_date(value: Any) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _is_number(value: Any, *, optional: bool = False) -> bool:
    if value is None:
        return optional
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise PerformanceValidationError(message)


def validate_document(document: Any) -> None:
    """Strictly validate a performance document before publication or serving."""
    _require(isinstance(document, dict) and set(document) == {
        "schema_version", "checked_at", "base_currency", "methodology", "price_source", "indexes",
    }, "invalid performance document keys")
    _require(document["schema_version"] == SCHEMA_VERSION, "unsupported schema version")
    try:
        checked = datetime.fromisoformat(str(document["checked_at"]).replace("Z", "+00:00"))
    except ValueError as exc:
        raise PerformanceValidationError("invalid checked_at") from exc
    _require(checked.tzinfo is not None, "checked_at must be timezone-aware")
    _require(document["base_currency"] == BASE_CURRENCY, "invalid base currency")
    _require(_is_text(document["methodology"]), "invalid methodology")
    source = document["price_source"]
    _require(isinstance(source, dict) and set(source) == {"name", "url", "field"}
             and all(_is_text(value) for value in source.values()), "invalid price source")
    items = document["indexes"]
    _require(isinstance(items, list) and 0 < len(items) <= 100, "invalid index list")
    seen: set[str] = set()
    for item in items:
        _require(isinstance(item, dict) and set(item) == {
            "id", "name", "provider", "region", "category", "management", "notes", "proxy",
            "as_of", "first_date", "observations", "returns", "risk", "calendar_returns",
            "growth", "dropped_observations",
        }, "invalid index keys")
        _require(isinstance(item["id"], str) and bool(INDEX_ID_RE.fullmatch(item["id"]))
                 and item["id"] not in seen, "invalid or duplicate index id")
        seen.add(item["id"])
        _require(all(_is_text(item[key]) for key in ("name", "provider", "region")), "invalid index text")
        _require(_is_text(item["notes"], empty=True), "invalid notes")
        _require(item["category"] in CATEGORIES and item["management"] in MANAGEMENT, "invalid index enum")
        proxy = item["proxy"]
        _require(isinstance(proxy, dict) and set(proxy) == {
            "symbol", "name", "exchange", "quote_symbol", "quote_currency",
        } and all(_is_text(value) for value in proxy.values()), "invalid proxy")
        _require(_is_date(item["as_of"]) and _is_date(item["first_date"])
                 and item["first_date"] <= item["as_of"], "invalid index dates")
        _require(isinstance(item["observations"], int) and not isinstance(item["observations"], bool)
                 and item["observations"] >= MIN_OBSERVATIONS, "invalid observation count")
        _require(isinstance(item["returns"], dict) and tuple(sorted(item["returns"])) == tuple(sorted(RETURN_KEYS))
                 and all(_is_number(value, optional=True) and (value is None or value > -1)
                         for value in item["returns"].values()), "invalid returns")
        _require(_is_number(item["returns"]["since_inception"]), "missing since-inception return")
        _require(isinstance(item["risk"], dict) and tuple(sorted(item["risk"])) == tuple(sorted(RISK_KEYS))
                 and all(_is_number(value, optional=True) for value in item["risk"].values())
                 and _is_number(item["risk"]["max_drawdown"])
                 and -1 < item["risk"]["max_drawdown"] <= 0, "invalid risk")
        calendar = item["calendar_returns"]
        _require(isinstance(calendar, list) and all(
            isinstance(row, dict) and set(row) == {"year", "return", "partial"}
            and isinstance(row["year"], int) and not isinstance(row["year"], bool)
            and _is_number(row["return"]) and row["return"] > -1 and isinstance(row["partial"], bool)
            for row in calendar
        ), "invalid calendar returns")
        years = [row["year"] for row in calendar]
        _require(years == sorted(set(years)), "calendar years must be increasing")
        growth = item["growth"]
        _require(isinstance(growth, list) and 1 <= len(growth) <= 2000 and all(
            isinstance(point, list) and len(point) == 2 and _is_date(point[0])
            and _is_number(point[1]) and point[1] > 0 for point in growth
        ), "invalid growth series")
        growth_dates = [point[0] for point in growth]
        _require(growth_dates == sorted(set(growth_dates)) and growth_dates[0] == item["first_date"]
                 and growth_dates[-1] == item["as_of"] and growth[0][1] == 100, "inconsistent growth series")
        months = [point[0][:7] for point in growth[1:]]
        _require(len(months) == len(set(months)), "growth series has more than one point per month")
        dropped = item["dropped_observations"]
        _require(isinstance(dropped, list) and len(dropped) <= MAX_DROPPED and all(
            isinstance(row, dict) and set(row) == {"date", "reason"} and _is_date(row["date"])
            and row["reason"] in DROP_REASONS for row in dropped
        ), "invalid dropped observations")


# --------------------------------------------------------------------------- loading

def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class PerformanceSnapshot:
    digest: str
    document: Mapping[str, Any]
    by_id: Mapping[str, Mapping[str, Any]]

    @property
    def checked_at(self) -> str:
        return str(self.document["checked_at"])

    @property
    def indexes(self) -> tuple[Mapping[str, Any], ...]:
        return self.document["indexes"]


class PerformanceRepository:
    """Cache the validated performance dataset until the file changes."""

    def __init__(self, data_dir: Path | str):
        self.path = Path(data_dir) / PERFORMANCE_FILE
        self._cache: tuple[tuple[int, int, int, int], PerformanceSnapshot] | None = None
        self._lock = threading.Lock()

    def load(self) -> PerformanceSnapshot:
        with self._lock:
            try:
                stat = self.path.stat()
                identity = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
                if self._cache is not None and self._cache[0] == identity:
                    return self._cache[1]
                if stat.st_size > MAX_FILE_BYTES:
                    raise ValueError("performance file is too large")
                raw = self.path.read_bytes()
                if len(raw) > MAX_FILE_BYTES:
                    raise ValueError("performance file is too large")

                def reject_constant(value: str) -> None:
                    raise ValueError(f"invalid JSON numeric constant: {value}")

                document = json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
                validate_document(document)
                frozen = _freeze(document)
                snapshot = PerformanceSnapshot(
                    digest=hashlib.sha256(raw).hexdigest()[:24],
                    document=frozen,
                    by_id=MappingProxyType({item["id"]: item for item in frozen["indexes"]}),
                )
                self._cache = (identity, snapshot)
                return snapshot
            except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
                raise PerformanceUnavailable("performance data is unavailable") from exc


# --------------------------------------------------------------------------- comparison

def compare(snapshot: PerformanceSnapshot, ids: Sequence[str], start: str | None = None) -> dict[str, Any]:
    """Rebase month-end growth series to 100 over the months every index shares."""
    items = [snapshot.by_id[index_id] for index_id in ids]
    by_month = [{point[0][:7]: point[1] for point in item["growth"]} for item in items]
    common = sorted(set.intersection(*(set(series) for series in by_month)))
    if start is not None:
        common = [month for month in common if month >= start]
    if len(common) < 2:
        raise ValueError("the selected indexes share fewer than two month-end observations")
    years = (len(common) - 1) / 12
    series = []
    for item, values in zip(items, by_month):
        base = values[common[0]]
        rebased = [round(100 * values[month] / base, 4) for month in common]
        total = rebased[-1] / 100 - 1
        series.append({
            "id": item["id"],
            "name": item["name"],
            "proxy_symbol": item["proxy"]["symbol"],
            "as_of": item["as_of"],
            "values": rebased,
            "cumulative_return": _round(total),
            "annualized_return": _round((1 + total) ** (1 / years) - 1) if years >= 1 else None,
        })
    return {"start": common[0], "end": common[-1], "months": common, "series": series}
