"""Official eBay Browse API client and anti-junk landed-cost deal ranker."""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence
import urllib.parse
import urllib.request

from ..ebay_comparison import build_ebay_sold_search_url
from ..enrichment import extract_model_and_brand
from .junk_learner import JunkLearner
from .watchlist import WatchItem


EBAY_OAUTH_TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
EBAY_BROWSE_SEARCH_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
EBAY_OAUTH_SCOPE = "https://api.ebay.com/oauth/api_scope"

DEFAULT_NEGATIVE_KEYWORDS: tuple[str, ...] = (
    "box only",
    "empty box",
    "original box only",
    "for parts",
    "parts only",
    "not working",
    "broken",
    "salvage",
    "as-is",
    "as is",
    "manual only",
    "instruction manual",
    "cable only",
    "cord only",
    "charger only",
    "adapter only",
    "remote only",
    "case only",
    "shell only",
    "replacement",
    "compatible with",
    "dummy unit",
    "display model",
    "sticker",
    "decal",
)

_EBAY_CONDITION_MAP: Dict[str, str] = {
    "new": "NEW",
    "open_box": "OPEN_BOX",
    "like_new": "LIKE_NEW",
    "very_good": "VERY_GOOD",
    "good": "GOOD",
    "acceptable": "ACCEPTABLE",
    "used": "USED",
}


@dataclass
class RankedDealListing:
    """Normalized, relevance-scored, anti-junk ranked listing candidate."""

    platform: str
    listing_id: str
    watch_id: str
    title: str
    description: str
    price: float
    shipping: float
    landed_cost: float
    condition: str
    seller: str
    location: str
    url: str
    image_url: str
    relevance_score: float
    junk_prob: float
    junk_tier: str
    junk_reasons: List[str] = field(default_factory=list)
    deal_score: float = 0.0
    savings_vs_benchmark: Optional[float] = None
    filtered_out_reason: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _extract_numeric(raw_val: Any) -> Optional[float]:
    if raw_val is None or raw_val == "":
        return None
    if isinstance(raw_val, (int, float)):
        return float(raw_val)
    if isinstance(raw_val, dict):
        return _extract_numeric(raw_val.get("value"))
    cleaned = re.sub(r"[^0-9.]", "", str(raw_val))
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


class EbayBrowseClient:
    """Client Credentials OAuth + eBay Browse API item_summary/search client."""

    def __init__(
        self,
        *,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        access_token: Optional[str] = None,
        timeout_sec: float = 12.0,
    ) -> None:
        self.client_id = client_id or os.environ.get("EBAY_CLIENT_ID")
        self.client_secret = client_secret or os.environ.get("EBAY_CLIENT_SECRET")
        self._access_token = access_token or os.environ.get("EBAY_ACCESS_TOKEN")
        self.timeout_sec = timeout_sec

    def has_credentials(self) -> bool:
        return bool(self._access_token or (self.client_id and self.client_secret))

    def get_access_token(self) -> str:
        if self._access_token:
            return self._access_token
        if not (self.client_id and self.client_secret):
            raise RuntimeError(
                "Missing eBay API credentials. Set EBAY_CLIENT_ID and EBAY_CLIENT_SECRET "
                "(or pass --ebay-fixture for offline runs)."
            )
        creds = f"{self.client_id}:{self.client_secret}".encode("utf-8")
        basic = base64.b64encode(creds).decode("ascii")
        body = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "scope": EBAY_OAUTH_SCOPE,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            EBAY_OAUTH_TOKEN_URL,
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": f"Basic {basic}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        token = payload.get("access_token")
        if not token:
            raise RuntimeError(f"eBay OAuth token response missing access_token: {payload}")
        self._access_token = str(token)
        return self._access_token

    @staticmethod
    def build_search_params(watch_item: WatchItem, limit: int = 100) -> Dict[str, str]:
        """Build Browse API parameters using relevance-first query + price floor/cap."""
        params: Dict[str, str] = {
            "q": watch_item.effective_query(),
            "limit": str(max(1, min(200, int(limit)))),
            "sort": "bestMatch",
        }
        if watch_item.ebay_category_id:
            params["category_ids"] = str(watch_item.ebay_category_id)

        filters: List[str] = ["buyingOptions:{FIXED_PRICE|AUCTION}"]
        min_floor = watch_item.min_price_floor
        if min_floor is None and watch_item.benchmark_price():
            min_floor = round(float(watch_item.benchmark_price()) * 0.25, 2)
        max_cap = watch_item.max_price

        if min_floor is not None and max_cap is not None:
            filters.append(f"price:[{min_floor:.2f}..{max_cap:.2f}]")
            filters.append("priceCurrency:USD")
        elif min_floor is not None:
            filters.append(f"price:[{min_floor:.2f}..]")
            filters.append("priceCurrency:USD")
        elif max_cap is not None:
            filters.append(f"price:[..{max_cap:.2f}]")
            filters.append("priceCurrency:USD")

        mapped_conds = []
        for cond in watch_item.allowed_conditions:
            token = _EBAY_CONDITION_MAP.get(cond.strip().lower())
            if token and token not in mapped_conds:
                mapped_conds.append(token)
        if mapped_conds:
            filters.append("conditions:{" + "|".join(mapped_conds) + "}")

        params["filter"] = ",".join(filters)
        return params

    def search_items(
        self,
        watch_item: WatchItem,
        *,
        limit: int = 100,
        fixture_path: Optional[Path] = None,
    ) -> List[Dict[str, Any]]:
        """Query eBay Browse API item_summary/search (or load offline JSON fixture)."""
        if fixture_path is not None:
            resolved = Path(fixture_path).expanduser().resolve()
            data = json.loads(resolved.read_text(encoding="utf-8"))
            if isinstance(data, dict) and watch_item.id in data:
                section = data[watch_item.id]
                if isinstance(section, dict):
                    return list(section.get("itemSummaries") or [])
                if isinstance(section, list):
                    return list(section)
            if isinstance(data, dict):
                return list(data.get("itemSummaries") or [])
            if isinstance(data, list):
                return list(data)
            return []

        token = self.get_access_token()
        params = self.build_search_params(watch_item, limit=limit)
        url = f"{EBAY_BROWSE_SEARCH_URL}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        return list(payload.get("itemSummaries") or [])


def _is_multi_variation_bait(summary: Dict[str, Any]) -> bool:
    """Detect eBay multi-variation listings where the low headline price is an accessory."""
    if summary.get("itemGroupType") == "SELLER_DEFINED_VARIATIONS":
        return True
    if summary.get("priceRange"):
        return True
    return False


def _shipping_cost(summary: Dict[str, Any]) -> float:
    options = summary.get("shippingOptions") or []
    if not isinstance(options, list) or not options:
        return 0.0
    costs: List[float] = []
    for opt in options:
        if not isinstance(opt, dict):
            continue
        if opt.get("shippingCostType") == "FREE":
            costs.append(0.0)
            continue
        c = _extract_numeric(opt.get("shippingCost"))
        if c is not None:
            costs.append(c)
    return min(costs) if costs else 0.0


def rank_ebay_listings(
    raw_items: Sequence[Dict[str, Any]],
    watch_item: WatchItem,
    *,
    learner: Optional[JunkLearner] = None,
) -> Dict[str, Any]:
    """Filter junk/bait/parts from eBay Browse results and re-sort by lowest landed cost."""
    active_learner = learner or JunkLearner()
    benchmark = watch_item.benchmark_price()
    neg_keywords = [
        kw.lower() for kw in (*DEFAULT_NEGATIVE_KEYWORDS, *watch_item.exclude_keywords)
    ]
    must_tokens = [tok.lower() for tok in watch_item.must_include if tok.strip()]

    min_floor = watch_item.min_price_floor
    if min_floor is None and benchmark is not None:
        min_floor = round(benchmark * 0.20, 2)

    kept: List[RankedDealListing] = []
    rejected: List[RankedDealListing] = []

    for idx, summary in enumerate(raw_items):
        if not isinstance(summary, dict):
            continue
        item_id = str(summary.get("itemId") or f"ebay_{idx}")
        title = str(summary.get("title") or "").strip()
        desc = str(summary.get("shortDescription") or summary.get("subtitle") or "").strip()
        combined = f"{title} {desc}".lower()

        price = _extract_numeric(summary.get("price"))
        if price is None:
            price = _extract_numeric(summary.get("currentBidPrice"))
        if price is None:
            continue
        shipping = _shipping_cost(summary)
        landed = round(price + shipping, 2)

        cond = str(summary.get("condition") or "").strip()
        seller_obj = summary.get("seller") or {}
        seller = str(
            seller_obj.get("username") if isinstance(seller_obj, dict) else seller_obj
        ).strip()
        loc_obj = summary.get("itemLocation") or {}
        location = (
            f"{loc_obj.get('city', '')}, {loc_obj.get('stateOrProvince', '')} {loc_obj.get('postalCode', '')}".strip(" ,")
            if isinstance(loc_obj, dict)
            else str(loc_obj)
        )
        url = str(
            summary.get("itemWebUrl")
            or f"https://www.ebay.com/itm/{item_id}"
        )
        img_obj = summary.get("image") or {}
        image_url = str(img_obj.get("imageUrl") if isinstance(img_obj, dict) else "")

        reject_reason: Optional[str] = None
        if _is_multi_variation_bait(summary):
            reject_reason = "multi-variation bait"
        elif "for parts" in cond.lower() or "not working" in cond.lower():
            if "for_parts" not in [c.lower() for c in watch_item.allowed_conditions]:
                reject_reason = f"excluded condition ({cond})"
        elif any(neg in combined for neg in neg_keywords):
            matched = next(neg for neg in neg_keywords if neg in combined)
            reject_reason = f"negative keyword ({matched})"
        elif must_tokens and not all(tok in combined for tok in must_tokens):
            missing = [tok for tok in must_tokens if tok not in combined]
            reject_reason = f"missing required token ({', '.join(missing)})"
        elif min_floor is not None and landed < min_floor:
            reject_reason = f"below min price floor (${landed:.2f} < ${min_floor:.2f})"
        elif watch_item.max_price is not None and landed > watch_item.max_price:
            reject_reason = f"above max price (${landed:.2f} > ${watch_item.max_price:.2f})"

        # Reuse enrichment.py brand/model parser to boost exact model matches
        detected_brand, detected_model = extract_model_and_brand(title, desc)
        relevance = 0.65
        if watch_item.brand and detected_brand and watch_item.brand.lower() == detected_brand.lower():
            relevance += 0.15
        if watch_item.model_number and detected_model and watch_item.model_number.lower() == detected_model.lower():
            relevance += 0.20
        elif watch_item.model_number and watch_item.model_number.lower() in combined:
            relevance += 0.15
        relevance = round(min(1.0, relevance), 2)

        pred = active_learner.predict(
            {
                "platform": "ebay",
                "title": title,
                "description": desc,
                "price": price,
                "seller": seller,
            },
            benchmark_price=benchmark,
        )
        if reject_reason is None and pred.tier == "auto_hide":
            reject_reason = f"junk_learner auto-hide ({pred.probability:.0%})"

        savings: Optional[float] = None
        deal_score = round(relevance * 50.0, 2)
        if benchmark and benchmark > 0:
            savings = round(benchmark - landed, 2)
            deal_score = round(((benchmark - landed) / benchmark) * 100.0 + relevance * 20.0, 2)
        if watch_item.target_price and landed <= watch_item.target_price:
            deal_score = round(deal_score + 25.0, 2)

        ranked = RankedDealListing(
            platform="ebay",
            listing_id=item_id,
            watch_id=watch_item.id,
            title=title,
            description=desc,
            price=round(price, 2),
            shipping=round(shipping, 2),
            landed_cost=landed,
            condition=cond,
            seller=seller,
            location=location,
            url=url,
            image_url=image_url,
            relevance_score=relevance,
            junk_prob=pred.probability,
            junk_reasons=pred.reasons,
            junk_tier=pred.tier,
            deal_score=deal_score,
            savings_vs_benchmark=savings,
            filtered_out_reason=reject_reason,
            raw=summary,
        )

        if reject_reason is not None:
            rejected.append(ranked)
        else:
            kept.append(ranked)

    # Core objective: sort verified-relevant results by lowest true landed cost
    kept.sort(key=lambda item: (item.landed_cost, -item.relevance_score, item.junk_prob))

    return {
        "watch_id": watch_item.id,
        "query": watch_item.effective_query(),
        "sold_comps_url": build_ebay_sold_search_url(watch_item.effective_query()),
        "total_fetched": len(raw_items),
        "kept_count": len(kept),
        "rejected_count": len(rejected),
        "listings": kept,
        "rejected": rejected,
    }
