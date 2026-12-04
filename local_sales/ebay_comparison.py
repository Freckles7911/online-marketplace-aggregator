"""eBay sold-price comparison and ShipBoss shipping profitability calculator."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import statistics
from typing import Any, Dict, List, Optional, Sequence, Tuple
import urllib.parse
import urllib.request


EBAY_SOLD_SEARCH_URL = (
    "https://www.ebay.com/sch/i.html?_nkw={query}&LH_Sold=1&LH_Complete=1&_sop=13"
)
SHIPBOSS_DEFAULT_API_URL = "https://ship.shipboss.io/api/v1/rates"

# Standard eBay US Final Value Fee (non-store vs. Basic Store+)
EBAY_STANDARD_FEE_RATE = 0.136
EBAY_STORE_FEE_RATE = 0.127
EBAY_OVER_THRESHOLD_FEE_RATE = 0.0235
EBAY_FEE_TIER_THRESHOLD = 7500.0
EBAY_FIXED_FEE_LOW = 0.30   # <= $10.00
EBAY_FIXED_FEE_HIGH = 0.40  # > $10.00

# Estimated ShipBoss commercial-plus discounted carrier rate tiers (USD) by billable weight (lbs).
# Used as an offline fallback when no explicit ShipBoss quote or API key is provided.
_SHIPBOSS_WEIGHT_TIERS_LBS: Tuple[Tuple[float, str, float], ...] = (
    (0.25, "USPS Ground Advantage (4 oz)", 4.25),
    (0.50, "USPS Ground Advantage (8 oz)", 4.75),
    (1.00, "USPS Ground Advantage (1 lb)", 5.65),
    (2.00, "USPS Ground Advantage (2 lb)", 7.25),
    (3.00, "USPS Ground Advantage (3 lb)", 8.65),
    (5.00, "UPS Ground / USPS Ground Advantage (5 lb)", 10.50),
    (10.00, "UPS Ground Commercial (10 lb)", 13.75),
    (20.00, "UPS Ground Commercial (20 lb)", 19.50),
    (35.00, "UPS Ground Commercial (35 lb)", 28.00),
    (50.00, "UPS Ground Commercial (50 lb)", 38.50),
)

_DIM_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*[xX×]\s*(\d+(?:\.\d+)?)\s*[xX×]\s*(\d+(?:\.\d+)?)"
)

_EBAY_ITEM_PRICE_RE = re.compile(
    r'class=["\'][^"\']*s-item__price[^"\']*["\'][^>]*>(.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)
_DOLLAR_AMOUNT_RE = re.compile(r"\$\s*([\d,]+(?:\.\d{1,2})?)")


@dataclass
class EbayPriceComps:
    """Summary of eBay sold/sale prices for an item."""

    query: str
    sold_search_url: str
    sale_price: Optional[float]
    low_price: Optional[float]
    high_price: Optional[float]
    sample_count: int
    prices: List[float]
    source: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ShipBossQuote:
    """ShipBoss shipping cost quote or commercial-tier estimate."""

    shipping_cost: float
    carrier_service: str
    billable_weight_lbs: float
    origin_postal: str
    dest_postal: str
    source: str
    estimated: bool
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class EbayProfitabilityComparison:
    """Side-by-side net profit comparison: local cash pickup vs. eBay + ShipBoss."""

    local_price: float
    local_net: float
    ebay_sale_price: Optional[float]
    buyer_paid_shipping: float
    ebay_fees: Optional[float]
    ebay_fee_rate: float
    shipboss_shipping_cost: float
    packaging_cost: float
    ebay_net: Optional[float]
    profit_difference: Optional[float]
    min_ebay_advantage: float
    recommended_channel: str
    should_list_on_ebay: bool
    rationale: str
    ebay_comps: Dict[str, Any]
    shipboss_quote: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def build_ebay_sold_search_url(query: str) -> str:
    """Build an eBay Completed & Sold search URL for manual verification."""
    cleaned = " ".join(query.split()).strip()
    return EBAY_SOLD_SEARCH_URL.format(query=urllib.parse.quote_plus(cleaned))


def parse_dimensions_inches(dimensions: Optional[str]) -> Optional[Tuple[float, float, float]]:
    """Extract (L, W, H) in inches from a string like '14x10x6 in'."""
    if not dimensions:
        return None
    m = _DIM_RE.search(dimensions)
    if not m:
        return None
    try:
        dims = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
    except ValueError:
        return None
    if any(d <= 0 for d in dims):
        return None
    return dims


def estimate_package_weight_lbs(
    title: str = "",
    description: str = "",
    weight_oz: Optional[float] = None,
    weight_lbs: Optional[float] = None,
    dimensions: Optional[str] = None,
) -> Tuple[float, bool]:
    """Return (billable_weight_lbs, is_estimated)."""
    if weight_lbs is not None and weight_lbs > 0:
        actual = float(weight_lbs)
        estimated = False
    elif weight_oz is not None and weight_oz > 0:
        actual = float(weight_oz) / 16.0
        estimated = False
    else:
        combined = f"{title} {description}".lower()
        if any(k in combined for k in ("headphone", "earbud", "mouse", "watch", "router", "webcam")):
            actual = 1.5
        elif any(k in combined for k in ("keyboard", "speaker", "blender", "mixer", "coffee", "drill", "camera")):
            actual = 5.0
        elif any(k in combined for k in ("monitor", "printer", "vacuum", "microwave", "chair", "bike")):
            actual = 18.0
        else:
            actual = 3.0
        estimated = True

    dims = parse_dimensions_inches(dimensions)
    if dims is not None:
        dim_weight = (dims[0] * dims[1] * dims[2]) / 139.0
        billable = max(actual, dim_weight)
    else:
        billable = actual

    return round(max(0.1, billable), 2), estimated


def estimate_shipboss_tier_rate(billable_weight_lbs: float) -> Tuple[str, float]:
    """Return (carrier_service, estimated_usd_cost) from ShipBoss commercial tiers."""
    for max_lbs, service_name, cost in _SHIPBOSS_WEIGHT_TIERS_LBS:
        if billable_weight_lbs <= max_lbs:
            return service_name, cost
    extra_lbs = max(0.0, billable_weight_lbs - 50.0)
    return (
        f"UPS Ground Commercial ({billable_weight_lbs:.1f} lb)",
        round(38.50 + extra_lbs * 0.65, 2),
    )


def get_shipboss_shipping_quote(
    *,
    title: str = "",
    description: str = "",
    explicit_rate: Optional[float] = None,
    weight_oz: Optional[float] = None,
    weight_lbs: Optional[float] = None,
    dimensions: Optional[str] = None,
    origin_postal: str = "22201",
    dest_postal: str = "60601",
    lookup_shipboss: bool = False,
    shipboss_api_key: Optional[str] = None,
    shipboss_api_url: str = SHIPBOSS_DEFAULT_API_URL,
    timeout_sec: float = 8.0,
) -> ShipBossQuote:
    """Resolve ShipBoss shipping cost via explicit quote, ShipBoss API, or tier estimator."""
    billable_lbs, weight_estimated = estimate_package_weight_lbs(
        title=title,
        description=description,
        weight_oz=weight_oz,
        weight_lbs=weight_lbs,
        dimensions=dimensions,
    )

    if explicit_rate is not None and explicit_rate >= 0:
        return ShipBossQuote(
            shipping_cost=round(float(explicit_rate), 2),
            carrier_service="ShipBoss Quoted Rate",
            billable_weight_lbs=billable_lbs,
            origin_postal=origin_postal,
            dest_postal=dest_postal,
            source="explicit_shipboss_rate",
            estimated=False,
        )

    api_key = shipboss_api_key or os.environ.get("SHIPBOSS_API_KEY")
    if lookup_shipboss and api_key:
        dims = parse_dimensions_inches(dimensions)
        payload: Dict[str, Any] = {
            "origin_postal_code": origin_postal,
            "destination_postal_code": dest_postal,
            "weight_lbs": billable_lbs,
            "weight_oz": round(billable_lbs * 16.0, 2),
        }
        if dims is not None:
            payload["dimensions_in"] = {
                "length": dims[0],
                "width": dims[1],
                "height": dims[2],
            }
        try:
            req = urllib.request.Request(
                shipboss_api_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                    "X-API-Key": api_key,
                    "User-Agent": "local-sales-posting-tool/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                resp_data = json.loads(resp.read().decode("utf-8", errors="replace"))
            rates = resp_data.get("rates") if isinstance(resp_data, dict) else resp_data
            parsed_rates: List[Tuple[float, str]] = []
            if isinstance(rates, list):
                for entry in rates:
                    if not isinstance(entry, dict):
                        continue
                    raw_amount = entry.get("rate") or entry.get("amount") or entry.get("total_charge")
                    if raw_amount is None:
                        continue
                    try:
                        amount = float(raw_amount)
                    except (TypeError, ValueError):
                        continue
                    carrier = str(entry.get("carrier") or "ShipBoss").strip()
                    service = str(entry.get("service") or entry.get("service_name") or "").strip()
                    label = f"{carrier} {service}".strip()
                    parsed_rates.append((amount, label))
            if parsed_rates:
                cheapest_cost, cheapest_label = min(parsed_rates, key=lambda r: r[0])
                return ShipBossQuote(
                    shipping_cost=round(cheapest_cost, 2),
                    carrier_service=cheapest_label,
                    billable_weight_lbs=billable_lbs,
                    origin_postal=origin_postal,
                    dest_postal=dest_postal,
                    source="shipboss_api",
                    estimated=weight_estimated,
                    notes="Live cheapest rate from ShipBoss API.",
                )
        except Exception as exc:
            service_name, est_cost = estimate_shipboss_tier_rate(billable_lbs)
            return ShipBossQuote(
                shipping_cost=est_cost,
                carrier_service=service_name,
                billable_weight_lbs=billable_lbs,
                origin_postal=origin_postal,
                dest_postal=dest_postal,
                source="shipboss_estimated_tier",
                estimated=True,
                notes=f"ShipBoss API unavailable ({exc}); using commercial-tier estimate.",
            )

    service_name, est_cost = estimate_shipboss_tier_rate(billable_lbs)
    note = (
        "Estimated package weight & ShipBoss commercial-plus rate tier."
        if weight_estimated
        else "ShipBoss commercial-plus rate tier for specified weight."
    )
    return ShipBossQuote(
        shipping_cost=est_cost,
        carrier_service=service_name,
        billable_weight_lbs=billable_lbs,
        origin_postal=origin_postal,
        dest_postal=dest_postal,
        source="shipboss_estimated_tier",
        estimated=True,
        notes=note,
    )


def parse_ebay_sold_prices_from_html(raw_html: str) -> List[float]:
    """Extract sold item prices from eBay search HTML or plain text."""
    prices: List[float] = []
    # Prefer s-item__price spans when HTML search results are present
    spans = _EBAY_ITEM_PRICE_RE.findall(raw_html)
    if spans:
        for span in spans:
            clean = re.sub(r"<[^>]+>", " ", span)
            # Skip price ranges like "$20.00 to $30.00" or take the lower bound
            m = _DOLLAR_AMOUNT_RE.search(clean)
            if m:
                try:
                    val = float(m.group(1).replace(",", ""))
                    if val > 0:
                        prices.append(val)
                except ValueError:
                    continue
        if prices:
            return prices

    # Fallback: scan lines for dollar prices (for saved text snippets)
    for m in _DOLLAR_AMOUNT_RE.finditer(raw_html):
        try:
            val = float(m.group(1).replace(",", ""))
            if val > 0:
                prices.append(val)
        except ValueError:
            continue
    return prices


def lookup_ebay_sold_prices(
    *,
    query: str,
    explicit_ebay_price: Optional[float] = None,
    explicit_ebay_prices: Optional[Sequence[float]] = None,
    ebay_html_file: Optional[Path] = None,
    ebay_text: Optional[str] = None,
    fetch_online: bool = False,
    timeout_sec: float = 8.0,
) -> EbayPriceComps:
    """Resolve eBay sold prices from explicit values, saved HTML/text, or live search."""
    sold_url = build_ebay_sold_search_url(query)

    if explicit_ebay_price is not None and explicit_ebay_price > 0:
        p = round(float(explicit_ebay_price), 2)
        return EbayPriceComps(
            query=query,
            sold_search_url=sold_url,
            sale_price=p,
            low_price=p,
            high_price=p,
            sample_count=1,
            prices=[p],
            source="explicit_ebay_price",
        )

    if explicit_ebay_prices:
        cleaned = sorted(round(float(x), 2) for x in explicit_ebay_prices if float(x) > 0)
        if cleaned:
            return EbayPriceComps(
                query=query,
                sold_search_url=sold_url,
                sale_price=round(statistics.median(cleaned), 2),
                low_price=cleaned[0],
                high_price=cleaned[-1],
                sample_count=len(cleaned),
                prices=cleaned,
                source="explicit_ebay_prices",
            )

    raw_content = ebay_text or ""
    source = "ebay_text"
    if not raw_content and ebay_html_file is not None:
        p = Path(ebay_html_file).expanduser().resolve()
        if p.is_file():
            raw_content = p.read_text(encoding="utf-8", errors="replace")
            source = f"ebay_file:{p.name}"

    if not raw_content and fetch_online and query.strip():
        try:
            req = urllib.request.Request(
                sold_url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                    ),
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                raw_content = resp.read().decode("utf-8", errors="replace")
            source = "ebay_live_sold_search"
        except Exception as exc:
            return EbayPriceComps(
                query=query,
                sold_search_url=sold_url,
                sale_price=None,
                low_price=None,
                high_price=None,
                sample_count=0,
                prices=[],
                source=f"ebay_lookup_error:{exc}",
            )

    if raw_content:
        extracted = sorted(parse_ebay_sold_prices_from_html(raw_content))
        if extracted:
            return EbayPriceComps(
                query=query,
                sold_search_url=sold_url,
                sale_price=round(statistics.median(extracted), 2),
                low_price=extracted[0],
                high_price=extracted[-1],
                sample_count=len(extracted),
                prices=extracted[:25],
                source=source,
            )

    return EbayPriceComps(
        query=query,
        sold_search_url=sold_url,
        sale_price=None,
        low_price=None,
        high_price=None,
        sample_count=0,
        prices=[],
        source="none",
    )


def calculate_ebay_fee(
    total_sale_amount: float,
    *,
    store_subscriber: bool = False,
    custom_fee_rate: Optional[float] = None,
) -> Tuple[float, float]:
    """Calculate (fee_dollars, primary_fee_rate) for an eBay US sale."""
    if total_sale_amount <= 0:
        rate = custom_fee_rate if custom_fee_rate is not None else (
            EBAY_STORE_FEE_RATE if store_subscriber else EBAY_STANDARD_FEE_RATE
        )
        return 0.0, rate

    rate = (
        float(custom_fee_rate)
        if custom_fee_rate is not None
        else (EBAY_STORE_FEE_RATE if store_subscriber else EBAY_STANDARD_FEE_RATE)
    )
    if total_sale_amount <= EBAY_FEE_TIER_THRESHOLD:
        pct_fee = total_sale_amount * rate
    else:
        pct_fee = (
            EBAY_FEE_TIER_THRESHOLD * rate
            + (total_sale_amount - EBAY_FEE_TIER_THRESHOLD) * EBAY_OVER_THRESHOLD_FEE_RATE
        )
    fixed_fee = (
        EBAY_FIXED_FEE_HIGH if total_sale_amount > 10.0 else EBAY_FIXED_FEE_LOW
    )
    return round(pct_fee + fixed_fee, 2), rate


def compare_local_vs_ebay(
    *,
    title: str,
    description: str = "",
    local_price: float,
    brand: Optional[str] = None,
    model_number: Optional[str] = None,
    explicit_ebay_price: Optional[float] = None,
    explicit_ebay_prices: Optional[Sequence[float]] = None,
    ebay_html_file: Optional[Path] = None,
    ebay_text: Optional[str] = None,
    fetch_ebay_online: bool = False,
    buyer_paid_shipping: float = 0.0,
    shipboss_rate: Optional[float] = None,
    weight_oz: Optional[float] = None,
    weight_lbs: Optional[float] = None,
    dimensions: Optional[str] = None,
    origin_postal: str = "22201",
    dest_postal: str = "60601",
    lookup_shipboss: bool = False,
    shipboss_api_key: Optional[str] = None,
    packaging_cost: float = 0.0,
    ebay_store: bool = False,
    custom_ebay_fee_rate: Optional[float] = None,
    min_ebay_advantage: float = 0.0,
) -> EbayProfitabilityComparison:
    """Compare net profit of local cash pickup vs. selling on eBay with ShipBoss shipping."""
    query_parts = [p for p in (brand, model_number) if p]
    query = " ".join(query_parts) if query_parts else title

    comps = lookup_ebay_sold_prices(
        query=query,
        explicit_ebay_price=explicit_ebay_price,
        explicit_ebay_prices=explicit_ebay_prices,
        ebay_html_file=ebay_html_file,
        ebay_text=ebay_text,
        fetch_online=fetch_ebay_online,
    )

    quote = get_shipboss_shipping_quote(
        title=title,
        description=description,
        explicit_rate=shipboss_rate,
        weight_oz=weight_oz,
        weight_lbs=weight_lbs,
        dimensions=dimensions,
        origin_postal=origin_postal,
        dest_postal=dest_postal,
        lookup_shipboss=lookup_shipboss,
        shipboss_api_key=shipboss_api_key,
    )

    local_net = round(float(local_price), 2)
    pkg_cost = round(max(0.0, float(packaging_cost)), 2)
    buyer_ship = round(max(0.0, float(buyer_paid_shipping)), 2)

    if comps.sale_price is None:
        _, rate = calculate_ebay_fee(
            0.0, store_subscriber=ebay_store, custom_fee_rate=custom_ebay_fee_rate
        )
        return EbayProfitabilityComparison(
            local_price=local_net,
            local_net=local_net,
            ebay_sale_price=None,
            buyer_paid_shipping=buyer_ship,
            ebay_fees=None,
            ebay_fee_rate=rate,
            shipboss_shipping_cost=quote.shipping_cost,
            packaging_cost=pkg_cost,
            ebay_net=None,
            profit_difference=None,
            min_ebay_advantage=round(float(min_ebay_advantage), 2),
            recommended_channel="local",
            should_list_on_ebay=False,
            rationale=(
                "No eBay sold price available (provide --ebay-price, --ebay-html-file, "
                "or --lookup-ebay). Defaulting to local sale."
            ),
            ebay_comps=comps.to_dict(),
            shipboss_quote=quote.to_dict(),
        )

    total_ebay_order = comps.sale_price + buyer_ship
    ebay_fees, fee_rate = calculate_ebay_fee(
        total_ebay_order,
        store_subscriber=ebay_store,
        custom_fee_rate=custom_ebay_fee_rate,
    )
    ebay_net = round(
        total_ebay_order - ebay_fees - quote.shipping_cost - pkg_cost,
        2,
    )
    diff = round(ebay_net - local_net, 2)
    advantage_threshold = round(float(min_ebay_advantage), 2)
    should_ebay = diff > advantage_threshold
    recommended = "ebay" if should_ebay else "local"

    if should_ebay:
        rationale = (
            f"eBay is more profitable by ${diff:.2f}: "
            f"${comps.sale_price:.2f} eBay sale"
            + (f" + ${buyer_ship:.2f} buyer shipping" if buyer_ship > 0 else "")
            + f" - ${ebay_fees:.2f} eBay fees - ${quote.shipping_cost:.2f} ShipBoss ({quote.carrier_service})"
            + (f" - ${pkg_cost:.2f} packaging" if pkg_cost > 0 else "")
            + f" = ${ebay_net:.2f} net vs. ${local_net:.2f} local."
        )
    else:
        rationale = (
            f"Local sale is more profitable (or within ${advantage_threshold:.2f} threshold): "
            f"${local_net:.2f} local net vs. ${ebay_net:.2f} eBay net "
            f"(${comps.sale_price:.2f} eBay sale - ${ebay_fees:.2f} fees - "
            f"${quote.shipping_cost:.2f} ShipBoss"
            + (f" - ${pkg_cost:.2f} packaging" if pkg_cost > 0 else "")
            + ")."
        )

    return EbayProfitabilityComparison(
        local_price=local_net,
        local_net=local_net,
        ebay_sale_price=comps.sale_price,
        buyer_paid_shipping=buyer_ship,
        ebay_fees=ebay_fees,
        ebay_fee_rate=fee_rate,
        shipboss_shipping_cost=quote.shipping_cost,
        packaging_cost=pkg_cost,
        ebay_net=ebay_net,
        profit_difference=diff,
        min_ebay_advantage=advantage_threshold,
        recommended_channel=recommended,
        should_list_on_ebay=should_ebay,
        rationale=rationale,
        ebay_comps=comps.to_dict(),
        shipboss_quote=quote.to_dict(),
    )
