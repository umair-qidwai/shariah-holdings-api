"""Catalog of Shariah-compliant indexes and the listed ETF used to measure each one.

Index levels and constituents are licensed by their providers, so performance is
measured through a listed fund that tracks (or, where noted, benchmarks against)
each index. Proxy returns therefore include fund fees and tracking error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

INDEX_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
CATEGORIES = ("us_equity", "global_equity", "sector", "sukuk")
MANAGEMENT = ("index", "active")


@dataclass(frozen=True)
class IndexDefinition:
    id: str
    name: str
    provider: str
    region: str
    category: str
    proxy_symbol: str
    proxy_name: str
    proxy_exchange: str
    quote_symbol: str
    quote_currency: str
    management: str = "index"
    notes: str = ""

    def __post_init__(self) -> None:
        if not INDEX_ID_RE.fullmatch(self.id):
            raise ValueError(f"invalid index id {self.id!r}")
        if self.category not in CATEGORIES:
            raise ValueError(f"invalid category {self.category!r}")
        if self.management not in MANAGEMENT:
            raise ValueError(f"invalid management {self.management!r}")
        if self.quote_currency not in {"USD", "GBP"}:
            raise ValueError(f"unsupported quote currency {self.quote_currency!r}")


INDEXES: tuple[IndexDefinition, ...] = (
    IndexDefinition(
        id="sp-500-shariah-industry-exclusions",
        name="S&P 500 Shariah Industry Exclusions Index",
        provider="S&P Dow Jones Indices", region="US", category="us_equity",
        proxy_symbol="SPUS", proxy_name="SP Funds S&P 500 Sharia Industry Exclusions ETF",
        proxy_exchange="NYSE Arca", quote_symbol="SPUS", quote_currency="USD",
    ),
    IndexDefinition(
        id="ftse-usa-shariah",
        name="FTSE USA Shariah Index",
        provider="FTSE Russell", region="US", category="us_equity",
        proxy_symbol="HLAL", proxy_name="Wahed FTSE USA Shariah ETF",
        proxy_exchange="Nasdaq", quote_symbol="HLAL", quote_currency="USD",
    ),
    IndexDefinition(
        id="russell-idealratings-manzil-halal-usa-broad-market",
        name="Russell IdealRatings Manzil Halal USA Broad Market Custom Index",
        provider="FTSE Russell / IdealRatings", region="US", category="us_equity",
        proxy_symbol="MNZL", proxy_name="Manzil Russell Halal USA Broad Market ETF",
        proxy_exchange="Nasdaq", quote_symbol="MNZL", quote_currency="USD",
        notes="Fund launched November 2025, so long-horizon returns are unavailable.",
    ),
    IndexDefinition(
        id="msci-usa-islamic",
        name="MSCI USA Islamic Index",
        provider="MSCI", region="US", category="us_equity",
        proxy_symbol="ISDU", proxy_name="iShares MSCI USA Islamic UCITS ETF USD (Dist)",
        proxy_exchange="London Stock Exchange", quote_symbol="ISDU.L", quote_currency="USD",
        notes="Irish-domiciled UCITS fund; dividends are received net of withholding tax.",
    ),
    IndexDefinition(
        id="msci-usa-islamic-universal-screened-select",
        name="MSCI USA Islamic Universal Screened Select Index",
        provider="MSCI", region="US", category="us_equity",
        proxy_symbol="HIUS", proxy_name="HSBC MSCI USA Islamic Screened UCITS ETF USD (Acc)",
        proxy_exchange="London Stock Exchange", quote_symbol="HIUS.L", quote_currency="GBP",
        notes="GBP line converted to USD at daily GBP/USD. Benchmark was the MSCI USA "
              "Islamic ESG Universal Screened Index before 30 April 2025.",
    ),
    IndexDefinition(
        id="msci-world-islamic",
        name="MSCI World Islamic Index",
        provider="MSCI", region="Developed markets", category="global_equity",
        proxy_symbol="ISDW", proxy_name="iShares MSCI World Islamic UCITS ETF USD (Dist)",
        proxy_exchange="London Stock Exchange", quote_symbol="ISDW.L", quote_currency="USD",
        notes="Irish-domiciled UCITS fund; dividends are received net of withholding tax.",
    ),
    IndexDefinition(
        id="msci-world-islamic-universal-screened-select",
        name="MSCI World Islamic Universal Screened Select Index",
        provider="MSCI", region="Developed markets", category="global_equity",
        proxy_symbol="HIWS", proxy_name="HSBC MSCI World Islamic Screened UCITS ETF USD (Acc)",
        proxy_exchange="London Stock Exchange", quote_symbol="HIWS.L", quote_currency="GBP",
        notes="GBP line converted to USD at daily GBP/USD. Benchmark was the MSCI World "
              "Islamic Universal ESG Screened Index before 30 April 2025.",
    ),
    IndexDefinition(
        id="msci-em-islamic",
        name="MSCI Emerging Markets Islamic Index",
        provider="MSCI", region="Emerging markets", category="global_equity",
        proxy_symbol="ISDE", proxy_name="iShares MSCI EM Islamic UCITS ETF USD (Dist)",
        proxy_exchange="London Stock Exchange", quote_symbol="ISDE.L", quote_currency="USD",
        notes="Irish-domiciled UCITS fund; dividends are received net of withholding tax.",
    ),
    IndexDefinition(
        id="dow-jones-islamic-market-developed-markets",
        name="Dow Jones Islamic Market Developed Markets Index",
        provider="S&P Dow Jones Indices", region="Developed markets", category="global_equity",
        proxy_symbol="IGDA",
        proxy_name="Invesco Dow Jones Islamic Global Developed Markets UCITS ETF USD (Acc)",
        proxy_exchange="London Stock Exchange", quote_symbol="IGDA.L", quote_currency="USD",
    ),
    IndexDefinition(
        id="dow-jones-islamic-market-international-titans-100",
        name="Dow Jones Islamic Market International Titans 100 Index",
        provider="S&P Dow Jones Indices", region="International (ex-US)", category="global_equity",
        proxy_symbol="UMMA", proxy_name="Wahed Dow Jones Islamic World ETF",
        proxy_exchange="Nasdaq", quote_symbol="UMMA", quote_currency="USD", management="active",
        notes="Actively managed fund that seeks returns similar to this index; it is a "
              "looser proxy than an index-tracking fund.",
    ),
    IndexDefinition(
        id="sp-dm-ex-us-em-50-50-shariah",
        name="S&P DM Ex-U.S. & EM 50/50 Shariah Index",
        provider="S&P Dow Jones Indices", region="International (ex-US)", category="global_equity",
        proxy_symbol="SPWO", proxy_name="SP Funds S&P World (ex-US) ETF",
        proxy_exchange="NYSE Arca", quote_symbol="SPWO", quote_currency="USD",
    ),
    IndexDefinition(
        id="sp-global-1200-shariah-it-capped",
        name="S&P Global 1200 Shariah Information Technology Capped Index",
        provider="S&P Dow Jones Indices", region="Global", category="sector",
        proxy_symbol="SPTE", proxy_name="SP Funds S&P Global Technology ETF",
        proxy_exchange="NYSE Arca", quote_symbol="SPTE", quote_currency="USD",
    ),
    IndexDefinition(
        id="sp-global-all-equity-reit-shariah-capped",
        name="S&P Global All Equity REIT Shariah Capped Index",
        provider="S&P Dow Jones Indices", region="Global", category="sector",
        proxy_symbol="SPRE", proxy_name="SP Funds S&P Global REIT Sharia ETF",
        proxy_exchange="NYSE Arca", quote_symbol="SPRE", quote_currency="USD",
    ),
    IndexDefinition(
        id="dow-jones-sukuk",
        name="Dow Jones Sukuk Total Return (ex-Reinvestment) Index",
        provider="S&P Dow Jones Indices", region="Global", category="sukuk",
        proxy_symbol="SPSK", proxy_name="SP Funds Dow Jones Global Sukuk ETF",
        proxy_exchange="NYSE Arca", quote_symbol="SPSK", quote_currency="USD",
        notes="USD-denominated investment-grade sukuk (Islamic fixed income), not equities.",
    ),
)

INDEX_BY_ID = {index.id: index for index in INDEXES}
FX_QUOTE_SYMBOLS = {"GBP": "GBPUSD=X"}

if len(INDEX_BY_ID) != len(INDEXES):  # pragma: no cover - catalog invariant
    raise RuntimeError("duplicate index id")
