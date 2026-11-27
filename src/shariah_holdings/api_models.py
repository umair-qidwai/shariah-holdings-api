"""Public response contracts used for validation and OpenAPI generation."""

from pydantic import BaseModel, Field


class Generation(BaseModel):
    generation: str
    checked_at: str


class Health(Generation):
    status: str


class Exclusion(BaseModel):
    reason: str
    row_number: int
    symbol: str


class FundMetadata(BaseModel):
    excluded_row_count: int
    exclusions: list[Exclusion]
    fund: str
    holding_count: int
    holdings_date: str
    source_row_count: int
    source_url: str


class Metadata(Generation):
    acquired_at: str
    funds: list[FundMetadata]
    unique_symbols: int


class StockSummary(BaseModel):
    symbol: str
    name: str
    source: str
    membership: list[str]


class Holding(BaseModel):
    fund: str
    symbol: str
    name: str
    cusip: str | None
    weight: str
    shares: str
    market_value: str | None
    holdings_date: str
    source_url: str


class Page(Generation):
    total: int
    page: int
    page_size: int
    pages: int


class StocksPage(Page):
    items: list[StockSummary]


class StockDetail(StockSummary, Generation):
    funds: list[Holding]


class FundSummary(BaseModel):
    fund: str
    holding_count: int
    holdings_date: str
    source_url: str


class FundsResponse(Generation):
    items: list[FundSummary]


class FundHoldingsPage(Page):
    fund: str
    items: list[Holding]


class OverlapResponse(Generation):
    fund_totals: dict[str, int]
    etf_totals: dict[str, int]
    union: int
    exactly_one: int
    at_least_two: int
    pairwise_including_triple: dict[str, int]
    exact_only: dict[str, int]


class PriceSource(BaseModel):
    name: str
    url: str
    field: str


class IndexProxy(BaseModel):
    symbol: str
    name: str
    exchange: str
    quote_symbol: str
    quote_currency: str


class IndexReturns(BaseModel):
    """Fractions (0.1 = 10%). Up to 1y cumulative; 3y/5y/10y annualized; null if history is shorter."""

    model_config = {"populate_by_name": True}

    m1: float | None = Field(alias="1m")
    m3: float | None = Field(alias="3m")
    m6: float | None = Field(alias="6m")
    ytd: float | None
    y1: float | None = Field(alias="1y")
    y3: float | None = Field(alias="3y")
    y5: float | None = Field(alias="5y")
    y10: float | None = Field(alias="10y")
    since_inception: float
    since_inception_annualized: float | None


class IndexRisk(BaseModel):
    volatility_1y: float | None
    volatility_3y: float | None
    max_drawdown: float


class CalendarReturn(BaseModel):
    """``partial`` marks the fund's first year, measured from its first close."""

    model_config = {"populate_by_name": True}

    year: int
    return_: float = Field(alias="return")
    partial: bool


class DroppedObservation(BaseModel):
    date: str
    reason: str


class IndexSummary(BaseModel):
    id: str
    name: str
    provider: str
    region: str
    category: str
    management: str
    notes: str
    proxy: IndexProxy
    holdings_available: bool
    as_of: str
    first_date: str
    observations: int
    returns: IndexReturns
    risk: IndexRisk


class PerformanceDataset(BaseModel):
    dataset: str
    checked_at: str
    base_currency: str
    methodology: str
    price_source: PriceSource


class IndexesResponse(PerformanceDataset):
    items: list[IndexSummary]


class IndexDetail(IndexSummary, PerformanceDataset):
    calendar_returns: list[CalendarReturn]
    growth: list[tuple[str, float]]
    dropped_observations: list[DroppedObservation]


class ComparisonSeries(BaseModel):
    id: str
    name: str
    proxy_symbol: str
    as_of: str
    values: list[float]
    cumulative_return: float
    annualized_return: float | None


class IndexComparison(PerformanceDataset):
    start: str
    end: str
    months: list[str]
    series: list[ComparisonSeries]
