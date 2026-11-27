import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shariah_holdings import performance_cli
from shariah_holdings.api import create_app
from shariah_holdings.indexes import INDEXES, IndexDefinition
from shariah_holdings.performance import (
    PERFORMANCE_FILE, PerformanceRepository, PerformanceUnavailable, PerformanceValidationError,
    acquire_charts, build_document, chart_url, clean_bars, compute_metrics, convert_to_usd,
    parse_chart, publish, required_symbols, serialize, validate_document,
)
from shariah_holdings.refresh import ValidationPolicy, refresh_to_directory

from tests.test_api import POLICY, sources

NOW = datetime(2026, 7, 31, 23, 30, tzinfo=timezone.utc)
US_OFFSET = -14400


def business_days(start: date, end: date) -> list[date]:
    days, day = [], start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def chart(symbol: str, currency: str = "USD", *, start: date = date(2019, 1, 2),
          end: date = date(2026, 7, 31), daily: float = 0.0003, base: float = 50.0,
          overrides: dict[date, float | None] | None = None, gmtoffset: int = US_OFFSET,
          regular_end: int | None = None, adjclose: bool = True) -> str:
    days = business_days(start, end)
    values: list[float | None] = [base * (1 + daily) ** position for position in range(len(days))]
    for position, day in enumerate(days):
        if overrides and day in overrides:
            values[position] = overrides[day]
    stamps = [int(datetime(day.year, day.month, day.day, 14, 30, tzinfo=timezone.utc).timestamp())
              for day in days]
    indicators: dict = {"quote": [{"close": values}]}
    if adjclose:
        indicators["adjclose"] = [{"adjclose": values}]
    meta = {"symbol": symbol, "currency": currency, "gmtoffset": gmtoffset}
    if regular_end is not None:
        meta["currentTradingPeriod"] = {"regular": {"end": regular_end}}
    return json.dumps({"chart": {"result": [{"meta": meta, "timestamp": stamps,
                                             "indicators": indicators}], "error": None}})


def all_charts(**changes: str) -> dict[str, str]:
    charts = {"GBPUSD=X": chart("GBPUSD=X", daily=0, base=1.25, gmtoffset=0)}
    for index in INDEXES:
        charts[index.quote_symbol] = chart(index.quote_symbol, index.quote_currency)
    charts.update(changes)
    return charts


@pytest.fixture
def document() -> dict:
    return build_document(all_charts(), NOW)


@pytest.fixture
def data_dir(tmp_path: Path, document: dict) -> Path:
    refresh_to_directory(sources(), tmp_path, POLICY, datetime(2026, 7, 31, 18, tzinfo=timezone.utc))
    publish(document, tmp_path)
    return tmp_path


@pytest.fixture
def client(data_dir: Path) -> TestClient:
    return TestClient(create_app(data_dir=data_dir))


# ----------------------------------------------------------------------------- catalog


def test_catalog_covers_us_global_sector_and_sukuk_indexes():
    categories = {index.category for index in INDEXES}
    assert categories == {"us_equity", "global_equity", "sector", "sukuk"}
    assert {"SPUS", "HLAL", "MNZL"} <= {index.proxy_symbol for index in INDEXES}
    assert len({index.quote_symbol for index in INDEXES}) == len(INDEXES)
    assert required_symbols()[0] == "GBPUSD=X"


def test_catalog_rejects_invalid_definitions():
    with pytest.raises(ValueError):
        IndexDefinition("Bad Id", "n", "p", "r", "us_equity", "X", "x", "e", "X", "USD")
    with pytest.raises(ValueError):
        IndexDefinition("ok", "n", "p", "r", "bonds", "X", "x", "e", "X", "USD")
    with pytest.raises(ValueError):
        IndexDefinition("ok", "n", "p", "r", "us_equity", "X", "x", "e", "X", "EUR")


def test_chart_url_encodes_fx_symbol_and_rejects_injection():
    assert "GBPUSD%3DX" in chart_url("GBPUSD=X", NOW)
    assert chart_url("ISDU.L", NOW).startswith("https://query1.finance.yahoo.com/v8/finance/chart/ISDU.L?")
    with pytest.raises(ValueError):
        chart_url("SPUS/../x?y", NOW)


# ----------------------------------------------------------------------------- parsing


def test_parse_chart_skips_missing_values_and_uses_exchange_dates():
    raw = chart("SPUS", start=date(2026, 7, 1), overrides={date(2026, 7, 2): None})
    bars = parse_chart(raw, "SPUS", "USD", NOW)
    assert bars[0][0] == date(2026, 7, 1)
    assert date(2026, 7, 2) not in {day for day, _ in bars}
    assert bars[-1][0] == date(2026, 7, 31)


def test_parse_chart_falls_back_to_close_without_adjclose():
    bars = parse_chart(chart("SPUS", start=date(2026, 7, 1), adjclose=False), "SPUS", "USD", NOW)
    assert bars[0][1] == 50.0


@pytest.mark.parametrize("symbol,currency", [("HLAL", "USD"), ("SPUS", "GBP")])
def test_parse_chart_rejects_wrong_symbol_or_currency(symbol: str, currency: str):
    with pytest.raises(PerformanceValidationError):
        parse_chart(chart("SPUS"), symbol, currency, NOW)


@pytest.mark.parametrize("raw", [
    "not json",
    json.dumps({"chart": {"result": None, "error": {"code": "Not Found"}}}),
    json.dumps({"chart": {"result": [], "error": None}}),
])
def test_parse_chart_rejects_malformed_or_error_responses(raw: str):
    with pytest.raises(PerformanceValidationError):
        parse_chart(raw, "SPUS", "USD", NOW)


@pytest.mark.parametrize("bad", [0, -1.0, "12", True])
def test_parse_chart_rejects_invalid_prices(bad):
    raw = json.loads(chart("SPUS", start=date(2026, 7, 1)))
    raw["chart"]["result"][0]["indicators"]["adjclose"][0]["adjclose"][3] = bad
    with pytest.raises(PerformanceValidationError):
        parse_chart(json.dumps(raw), "SPUS", "USD", NOW)


def test_parse_chart_drops_an_unfinished_session():
    mid_session = datetime(2026, 7, 31, 16, tzinfo=timezone.utc)
    raw = chart("SPUS", start=date(2026, 7, 1), regular_end=int(NOW.timestamp()))
    assert parse_chart(raw, "SPUS", "USD", mid_session)[-1][0] == date(2026, 7, 30)
    assert parse_chart(raw, "SPUS", "USD", NOW)[-1][0] == date(2026, 7, 31)


# ----------------------------------------------------------------------------- cleaning


def series(values: list[float], start: date = date(2026, 1, 1)) -> list[tuple[date, float]]:
    return [(start + timedelta(days=position), value) for position, value in enumerate(values)]


def test_clean_drops_launch_outlier_and_reverting_spike_auditably():
    values = [80.0] + [100.0] * 10 + [134.0] + [101.0] * 20
    cleaned, dropped = clean_bars("HIUS.L", series(values))
    assert [row["reason"] for row in dropped] == ["launch_outlier", "reverting_spike"]
    assert len(cleaned) == len(values) - 2
    assert max(value for _, value in cleaned) == 101.0


def test_clean_keeps_large_real_moves_that_do_not_revert():
    values = [100.0] * 10 + [113.0] * 20
    cleaned, dropped = clean_bars("SPTE", series(values))
    assert dropped == [] and len(cleaned) == 30


@pytest.mark.parametrize("values,message", [
    ([100.0] * 10 + [130.0] * 20, "implausible"),
    ([100.0] * 10, "observations"),
])
def test_clean_fails_closed(values: list[float], message: str):
    with pytest.raises(PerformanceValidationError, match=message):
        clean_bars("SPUS", series(values))


def test_clean_rejects_too_many_anomalies():
    values = [100.0] * 5
    for _ in range(6):
        values += [140.0, 100.0, 100.0]
    values += [100.0] * 20
    with pytest.raises(PerformanceValidationError, match="anomalous"):
        clean_bars("SPUS", series(values))


def test_convert_to_usd_uses_latest_prior_rate_and_rejects_gaps():
    bars = series([10.0, 10.0, 10.0])
    fx = [(date(2026, 1, 1), 1.2), (date(2026, 1, 3), 1.3)]
    assert [value for _, value in convert_to_usd("HIUS.L", bars, fx)] == [12.0, 12.0, 13.0]
    with pytest.raises(PerformanceValidationError):
        convert_to_usd("HIUS.L", bars, [(date(2025, 12, 1), 1.2)])


# ----------------------------------------------------------------------------- metrics


def test_metrics_for_known_compounding_series():
    days = business_days(date(2015, 12, 31), date(2026, 7, 31))
    bars = [(day, 100 * 1.0004 ** position) for position, day in enumerate(days)]
    metrics = compute_metrics(bars)
    position = {day: index for index, day in enumerate(days)}

    def expected(start: date) -> float:
        prior = max(day for day in days if day <= start)
        return 1.0004 ** (position[date(2026, 7, 31)] - position[prior]) - 1

    returns = metrics["returns"]
    assert returns["1y"] == pytest.approx(expected(date(2025, 7, 31)), abs=1e-6)
    assert returns["ytd"] == pytest.approx(expected(date(2025, 12, 31)), abs=1e-6)
    assert returns["5y"] == pytest.approx((1 + expected(date(2021, 7, 31))) ** 0.2 - 1, abs=1e-6)
    assert returns["10y"] is not None
    assert metrics["risk"]["max_drawdown"] == 0.0
    assert metrics["risk"]["volatility_1y"] == pytest.approx(0.0, abs=1e-6)
    assert metrics["calendar_returns"][0] == {
        "year": 2015, "return": 0.0, "partial": True,
    }
    assert all(not row["partial"] for row in metrics["calendar_returns"][1:])
    assert [row["year"] for row in metrics["calendar_returns"]][-1] == 2025
    growth = metrics["growth"]
    assert growth[0] == ["2015-12-31", 100.0] and growth[-1][0] == "2026-07-31"
    assert len({point[0][:7] for point in growth}) == len(growth)


def test_metrics_leave_unavailable_periods_null_and_measure_drawdown():
    days = business_days(date(2026, 1, 5), date(2026, 7, 31))
    values = [100.0] * 40 + [80.0] * 40 + [90.0] * (len(days) - 80)
    metrics = compute_metrics(list(zip(days, values)))
    assert metrics["returns"]["1y"] is None and metrics["returns"]["3y"] is None
    assert metrics["returns"]["ytd"] is None
    assert metrics["returns"]["since_inception_annualized"] is None
    assert metrics["returns"]["since_inception"] == pytest.approx(-0.1)
    assert metrics["risk"]["max_drawdown"] == pytest.approx(-0.2)
    assert metrics["calendar_returns"] == []


# ----------------------------------------------------------------------------- building


def test_build_document_covers_catalog_and_validates(document: dict):
    validate_document(document)
    assert [item["id"] for item in document["indexes"]] == [index.id for index in INDEXES]
    hius = next(item for item in document["indexes"] if item["proxy"]["symbol"] == "HIUS")
    spus = next(item for item in document["indexes"] if item["proxy"]["symbol"] == "SPUS")
    # Constant FX: converted series has identical returns to its local series.
    assert hius["returns"]["1y"] == spus["returns"]["1y"]
    assert document["checked_at"] == "2026-07-31T23:30:00Z"


def test_build_document_converts_gbp_with_fx_moves():
    fx = chart("GBPUSD=X", daily=0.0001, base=1.25, gmtoffset=0)
    document = build_document(all_charts(**{"GBPUSD=X": fx}), NOW)
    hius = next(item for item in document["indexes"] if item["proxy"]["symbol"] == "HIUS")
    spus = next(item for item in document["indexes"] if item["proxy"]["symbol"] == "SPUS")
    assert hius["returns"]["1y"] > spus["returns"]["1y"]


def test_build_document_fails_closed_on_stale_or_bad_series():
    stale = chart("SPUS", end=date(2026, 7, 10))
    with pytest.raises(PerformanceValidationError, match="older than"):
        build_document(all_charts(SPUS=stale), NOW)
    spike = chart("HLAL", overrides={date(2026, 7, 15): 500.0, date(2026, 7, 16): 520.0})
    with pytest.raises(PerformanceValidationError, match="implausible"):
        build_document(all_charts(HLAL=spike), NOW)
    with pytest.raises(KeyError):
        build_document({key: value for key, value in all_charts().items() if key != "SPSK"}, NOW)


def test_serialize_round_trips_with_compact_growth_points(document: dict):
    text = serialize(document)
    assert json.loads(text) == document
    assert '["2019-01-02", 100.0]' in text


@pytest.mark.parametrize("mutate", [
    lambda doc: doc.update(schema_version=2),
    lambda doc: doc["indexes"][0].update(id="Bad Id"),
    lambda doc: doc["indexes"].append(dict(doc["indexes"][0])),
    lambda doc: doc["indexes"][0]["returns"].update({"1y": float("nan")}),
    lambda doc: doc["indexes"][0]["returns"].update({"1y": -1.5}),
    lambda doc: doc["indexes"][0]["returns"].pop("ytd"),
    lambda doc: doc["indexes"][0]["risk"].update(max_drawdown=0.2),
    lambda doc: doc["indexes"][0]["growth"].reverse(),
    lambda doc: doc["indexes"][0].update(as_of="2026-13-01"),
    lambda doc: doc["indexes"][0]["calendar_returns"].reverse(),
    lambda doc: doc["indexes"][0].update(dropped_observations=[{"date": "2026-01-01", "reason": "guess"}]),
    lambda doc: doc["indexes"][0]["proxy"].pop("symbol"),
    lambda doc: doc.update(extra=True),
])
def test_validate_document_rejects_tampering(document: dict, mutate):
    mutate(document)
    with pytest.raises(PerformanceValidationError):
        validate_document(document)


# ----------------------------------------------------------------------------- publication


def test_publish_is_atomic_and_skips_timestamp_only_changes(tmp_path: Path, document: dict):
    assert publish(document, tmp_path) is True
    first = (tmp_path / PERFORMANCE_FILE).read_bytes()
    later = {**document, "checked_at": "2026-08-01T23:30:00Z"}
    assert publish(later, tmp_path) is False
    assert (tmp_path / PERFORMANCE_FILE).read_bytes() == first
    changed = build_document(all_charts(SPUS=chart("SPUS", daily=0.0005)), NOW)
    assert publish(changed, tmp_path) is True
    assert (tmp_path / PERFORMANCE_FILE).read_bytes() != first
    assert sorted(path.name for path in tmp_path.iterdir()) == [".publish.lock", PERFORMANCE_FILE]


def test_repository_caches_and_rejects_invalid_files(tmp_path: Path, document: dict):
    repository = PerformanceRepository(tmp_path)
    with pytest.raises(PerformanceUnavailable):
        repository.load()
    publish(document, tmp_path)
    snapshot = repository.load()
    assert repository.load() is snapshot
    assert set(snapshot.by_id) == {index.id for index in INDEXES}
    (tmp_path / PERFORMANCE_FILE).write_text('{"schema_version": NaN}', encoding="utf-8")
    with pytest.raises(PerformanceUnavailable):
        repository.load()


def test_acquire_charts_fetches_every_symbol_sequentially():
    requested: list[str] = []
    charts = acquire_charts(lambda url: requested.append(url) or "{}", NOW, sleep=lambda _: None)
    assert list(charts) == required_symbols()
    assert len(requested) == len(INDEXES) + 1


def test_cli_dry_run_validates_without_writing(tmp_path: Path, monkeypatch, capsys):
    charts = all_charts()
    by_url = {chart_url(symbol, NOW): text for symbol, text in charts.items()}

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    class FakeDownloader:
        def get_text(self, url: str) -> str:
            return by_url[url]

    monkeypatch.setattr(performance_cli, "datetime", FrozenDatetime)
    monkeypatch.setattr(performance_cli, "HttpDownloader", FakeDownloader)
    monkeypatch.setattr("shariah_holdings.performance.time.sleep", lambda _: None)
    assert performance_cli.main(["--output-dir", str(tmp_path), "--dry-run"]) == 0
    assert not (tmp_path / PERFORMANCE_FILE).exists()
    assert performance_cli.main(["--output-dir", str(tmp_path)]) == 0
    assert (tmp_path / PERFORMANCE_FILE).exists()
    output = capsys.readouterr().out
    assert f"{len(INDEXES)} Shariah indexes [dry run]" in output and "[updated]" in output


# ----------------------------------------------------------------------------- API


def test_indexes_endpoint_lists_summaries_with_dataset_metadata(client: TestClient):
    response = client.get("/indexes")
    assert response.status_code == 200
    body = response.json()
    assert body["base_currency"] == "USD" and body["price_source"]["field"] == "adjclose"
    assert len(body["items"]) == len(INDEXES)
    item = body["items"][0]
    assert set(item["returns"]) == {"1m", "3m", "6m", "ytd", "1y", "3y", "5y", "10y",
                                    "since_inception", "since_inception_annualized"}
    assert "growth" not in item and "calendar_returns" not in item
    holdings = {row["proxy"]["symbol"]: row["holdings_available"] for row in body["items"]}
    assert holdings["SPUS"] and holdings["MNZL"] and not holdings["ISDU"]
    assert response.headers["etag"].startswith('"p')


def test_indexes_category_filter(client: TestClient):
    body = client.get("/indexes", params={"category": "sukuk"}).json()
    assert [item["proxy"]["symbol"] for item in body["items"]] == ["SPSK"]
    assert client.get("/indexes", params={"category": "crypto"}).status_code == 422


def test_index_detail_includes_series_and_404s(client: TestClient):
    body = client.get("/indexes/msci-usa-islamic").json()
    assert body["proxy"]["quote_symbol"] == "ISDU.L"
    assert body["growth"][0] == ["2019-01-02", 100.0]
    assert body["calendar_returns"][0]["year"] == 2019 and "return" in body["calendar_returns"][0]
    assert client.get("/indexes/nope").status_code == 404


def test_compare_rebases_common_months(client: TestClient):
    response = client.get("/indexes/compare", params={
        "ids": "sp-500-shariah-industry-exclusions, ftse-usa-shariah,ftse-usa-shariah", "start": "2021-01"})
    assert response.status_code == 200
    body = response.json()
    assert body["start"] == "2021-01" and body["end"] == "2026-07"
    assert [series["proxy_symbol"] for series in body["series"]] == ["SPUS", "HLAL"]
    assert all(series["values"][0] == 100.0 for series in body["series"])
    assert all(len(series["values"]) == len(body["months"]) for series in body["series"])
    total = body["series"][0]["values"][-1] / 100 - 1
    assert body["series"][0]["cumulative_return"] == pytest.approx(total, abs=1e-5)
    years = (len(body["months"]) - 1) / 12
    assert body["series"][0]["annualized_return"] == pytest.approx((1 + total) ** (1 / years) - 1, abs=1e-5)


@pytest.mark.parametrize("params,detail", [
    ({"ids": "msci-usa-islamic"}, "between 2"),
    ({"ids": "msci-usa-islamic,nope"}, "Unknown index: nope"),
    ({"ids": "msci-usa-islamic,ftse-usa-shariah", "start": "2030-01"}, "fewer than two"),
])
def test_compare_rejects_invalid_requests(client: TestClient, params: dict, detail: str):
    response = client.get("/indexes/compare", params=params)
    assert response.status_code == 422 and detail in response.json()["detail"]


def test_compare_rejects_malformed_start(client: TestClient):
    response = client.get("/indexes/compare", params={"ids": "a,b", "start": "2021-13"})
    assert response.status_code == 422


def test_performance_endpoints_503_without_breaking_holdings(tmp_path: Path):
    refresh_to_directory(sources(), tmp_path, POLICY, datetime(2026, 7, 31, 18, tzinfo=timezone.utc))
    client = TestClient(create_app(data_dir=tmp_path))
    response = client.get("/indexes")
    assert response.status_code == 503
    assert response.json() == {"detail": "Performance data is unavailable"}
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/stocks").status_code == 200
    home = client.get("/")
    assert home.status_code == 200 and "Index performance data is not available" in home.text


def test_homepage_renders_grouped_index_table(client: TestClient):
    home = client.get("/")
    assert home.status_code == 200
    assert "Shariah index performance" in home.text
    for label in ("US equity", "Global &amp; international equity", "Sector", "Sukuk"):
        assert label in home.text
    assert 'href="/indexes/msci-world-islamic"' in home.text
    assert "active proxy" in home.text


def test_homepage_etag_tracks_performance_changes(data_dir: Path):
    client = TestClient(create_app(data_dir=data_dir))
    first = client.get("/").headers["etag"]
    publish(build_document(all_charts(SPUS=chart("SPUS", daily=0.0005)), NOW), data_dir)
    assert client.get("/").headers["etag"] != first


def test_openapi_documents_index_routes(client: TestClient):
    paths = client.get("/openapi.json").json()["paths"]
    assert {"/indexes", "/indexes/compare", "/indexes/{index_id}"} <= set(paths)


def test_committed_performance_dataset_is_valid():
    path = Path(__file__).parents[1] / "data" / PERFORMANCE_FILE
    snapshot = PerformanceRepository(path.parent).load()
    assert {item["id"] for item in snapshot.indexes} == {index.id for index in INDEXES}
    assert all(math.isfinite(item["returns"]["since_inception"]) for item in snapshot.indexes)
