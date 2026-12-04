"""Buy watchlist schema and zero-dependency YAML/JSON loader."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence


DEFAULT_WATCHLIST_PATH = (
    Path.home() / ".config" / "local-sales-posting-tool" / "watchlist.yaml"
)

DEFAULT_BUY_PLATFORMS: tuple[str, ...] = (
    "amazon",
    "ebay",
    "craigslist",
    "facebook",
    "freecycle",
)

DEFAULT_ALLOWED_CONDITIONS: tuple[str, ...] = (
    "new",
    "open_box",
    "like_new",
    "very_good",
    "good",
)


def slugify_watch_id(text: str) -> str:
    """Create a stable lowercase identifier from a watch item name."""
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug or "watch-item"


@dataclass
class WatchItem:
    """Target product or broad category hunt on the buying watchlist."""

    id: str
    name: str
    kind: str = "product"  # "product" | "category"
    query: str = ""
    brand: Optional[str] = None
    model_number: Optional[str] = None
    amazon_asin: Optional[str] = None
    ccc_low_price: Optional[float] = None
    ccc_avg_price: Optional[float] = None
    target_price: Optional[float] = None
    max_price: Optional[float] = None
    min_price_floor: Optional[float] = None
    ebay_category_id: Optional[str] = None
    allowed_conditions: List[str] = field(
        default_factory=lambda: list(DEFAULT_ALLOWED_CONDITIONS)
    )
    must_include: List[str] = field(default_factory=list)
    exclude_keywords: List[str] = field(default_factory=list)
    postal_code: str = "22201"
    radius_miles: int = 25
    platforms: List[str] = field(default_factory=lambda: list(DEFAULT_BUY_PLATFORMS))
    enabled: bool = True
    notes: Optional[str] = None

    def effective_query(self) -> str:
        """Return search query string, falling back to brand + model or name."""
        if self.query and self.query.strip():
            return self.query.strip()
        parts = [p for p in (self.brand, self.model_number) if p]
        if parts:
            return " ".join(parts)
        return self.name.strip()

    def benchmark_price(self) -> Optional[float]:
        """Return reference price (CCC average -> target -> max -> CCC low)."""
        for val in (self.ccc_avg_price, self.target_price, self.max_price, self.ccc_low_price):
            if val is not None and val > 0:
                return float(val)
        return None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "WatchItem":
        name = str(raw.get("name") or raw.get("query") or "Untitled Watch").strip()
        watch_id = str(raw.get("id") or slugify_watch_id(name)).strip()
        kind = str(raw.get("kind") or "product").strip().lower()
        if kind not in {"product", "category"}:
            kind = "product"

        def _opt_float(val: Any) -> Optional[float]:
            if val is None or val == "":
                return None
            return float(val)

        def _str_list(val: Any, default: Sequence[str] = ()) -> List[str]:
            if val is None:
                return list(default)
            if isinstance(val, str):
                return [s.strip() for s in val.split(",") if s.strip()]
            return [str(s).strip() for s in val if str(s).strip()]

        return cls(
            id=watch_id,
            name=name,
            kind=kind,
            query=str(raw.get("query") or "").strip(),
            brand=str(raw["brand"]).strip() if raw.get("brand") else None,
            model_number=str(raw["model_number"]).strip()
            if raw.get("model_number")
            else None,
            amazon_asin=str(raw["amazon_asin"]).strip().upper()
            if raw.get("amazon_asin")
            else None,
            ccc_low_price=_opt_float(raw.get("ccc_low_price")),
            ccc_avg_price=_opt_float(raw.get("ccc_avg_price")),
            target_price=_opt_float(raw.get("target_price")),
            max_price=_opt_float(raw.get("max_price")),
            min_price_floor=_opt_float(raw.get("min_price_floor")),
            ebay_category_id=str(raw["ebay_category_id"]).strip()
            if raw.get("ebay_category_id")
            else None,
            allowed_conditions=_str_list(
                raw.get("allowed_conditions"), DEFAULT_ALLOWED_CONDITIONS
            ),
            must_include=_str_list(raw.get("must_include")),
            exclude_keywords=_str_list(raw.get("exclude_keywords")),
            postal_code=str(raw.get("postal_code") or "22201").strip(),
            radius_miles=int(raw.get("radius_miles") or 25),
            platforms=_str_list(raw.get("platforms"), DEFAULT_BUY_PLATFORMS),
            enabled=bool(raw.get("enabled", True)),
            notes=str(raw["notes"]).strip() if raw.get("notes") else None,
        )


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def _parse_yaml_scalar(token: str) -> Any:
    val = token.strip()
    if not val or val in {"null", "Null", "NULL", "~"}:
        return None
    if val in {"true", "True", "TRUE"}:
        return True
    if val in {"false", "False", "FALSE"}:
        return False
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        return val[1:-1]
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(part) for part in inner.split(",")]
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if re.fullmatch(r"-?\d+\.\d+", val):
        return float(val)
    return val


def parse_simple_yaml(raw_text: str) -> Dict[str, Any]:
    """Zero-dependency fallback parser for simple watchlist YAML files."""
    root: Dict[str, Any] = {}
    lines = raw_text.splitlines()
    current_top_list: Optional[List[Any]] = None
    current_item: Optional[Dict[str, Any]] = None
    current_nested_list: Optional[List[Any]] = None

    for raw_line in lines:
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.lstrip(" ")

        if indent == 0:
            current_nested_list = None
            if ":" in stripped:
                key, rest = stripped.split(":", 1)
                key = key.strip()
                rest = rest.strip()
                if rest == "":
                    new_list: List[Any] = []
                    root[key] = new_list
                    current_top_list = new_list
                    current_item = None
                else:
                    root[key] = _parse_yaml_scalar(rest)
                    current_top_list = None
                    current_item = None
            continue

        if stripped.startswith("- "):
            after_dash = stripped[2:].strip()
            if indent <= 2 and current_top_list is not None:
                current_nested_list = None
                if ":" in after_dash:
                    k, v = after_dash.split(":", 1)
                    item_dict: Dict[str, Any] = {k.strip(): _parse_yaml_scalar(v)}
                    current_top_list.append(item_dict)
                    current_item = item_dict
                else:
                    current_top_list.append(_parse_yaml_scalar(after_dash))
                    current_item = None
            elif current_nested_list is not None:
                current_nested_list.append(_parse_yaml_scalar(after_dash))
            continue

        if current_item is not None and ":" in stripped:
            k, v = stripped.split(":", 1)
            k = k.strip()
            v = v.strip()
            if v == "":
                nested: List[Any] = []
                current_item[k] = nested
                current_nested_list = nested
            else:
                current_item[k] = _parse_yaml_scalar(v)
                current_nested_list = None

    return root


def load_watchlist(path: Path) -> List[WatchItem]:
    """Load WatchItem entries from a JSON or YAML watchlist file."""
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Watchlist file not found: {resolved}")

    raw_text = resolved.read_text(encoding="utf-8")
    data: Any
    if resolved.suffix.lower() == ".json":
        data = json.loads(raw_text)
    else:
        try:
            import yaml  # type: ignore

            data = yaml.safe_load(raw_text)
        except ImportError:
            data = parse_simple_yaml(raw_text)

    if isinstance(data, list):
        raw_items = data
    elif isinstance(data, dict):
        raw_items = data.get("items") or data.get("watchlist") or []
    else:
        raw_items = []

    return [WatchItem.from_dict(item) for item in raw_items if isinstance(item, dict)]


def _yaml_scalar_str(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    text = str(val)
    if text == "" or any(ch in text for ch in (":", "#", '"', "'", "[", "]", "{", "}")):
        escaped = text.replace('"', '\\"')
        return f'"{escaped}"'
    return text


def dump_simple_yaml(items: Sequence[WatchItem]) -> str:
    """Serialize WatchItem list to clean YAML without requiring PyYAML."""
    lines = ["items:"]
    for item in items:
        d = item.to_dict()
        lines.append(f"  - id: {_yaml_scalar_str(d['id'])}")
        for key in (
            "name",
            "kind",
            "query",
            "brand",
            "model_number",
            "amazon_asin",
            "ccc_low_price",
            "ccc_avg_price",
            "target_price",
            "max_price",
            "min_price_floor",
            "ebay_category_id",
            "postal_code",
            "radius_miles",
            "enabled",
            "notes",
        ):
            if d.get(key) is not None:
                lines.append(f"    {key}: {_yaml_scalar_str(d[key])}")
        for list_key in (
            "allowed_conditions",
            "must_include",
            "exclude_keywords",
            "platforms",
        ):
            vals = d.get(list_key) or []
            if vals:
                formatted = ", ".join(_yaml_scalar_str(v) for v in vals)
                lines.append(f"    {list_key}: [{formatted}]")
    return "\n".join(lines) + "\n"


def save_watchlist(items: Sequence[WatchItem], path: Path) -> Path:
    """Save WatchItem entries as JSON or YAML based on file extension."""
    resolved = Path(path).expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if resolved.suffix.lower() == ".json":
        payload = {"items": [item.to_dict() for item in items]}
        resolved.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    else:
        resolved.write_text(dump_simple_yaml(items), encoding="utf-8")
    return resolved


def default_watchlist_examples() -> List[WatchItem]:
    """Return example product + broad category WatchItems for starter configs."""
    return [
        WatchItem(
            id="sony-wh-1000xm5",
            name="Sony WH-1000XM5 Headphones",
            kind="product",
            query="Sony WH-1000XM5",
            brand="Sony",
            model_number="WH-1000XM5",
            amazon_asin="B09XS7JWHH",
            ccc_low_price=248.0,
            ccc_avg_price=328.0,
            target_price=190.0,
            max_price=235.0,
            min_price_floor=75.0,
            ebay_category_id="112529",
            allowed_conditions=["new", "open_box", "like_new", "very_good", "good"],
            must_include=["wh-1000xm5", "sony"],
            exclude_keywords=[
                "earpad",
                "ear pad",
                "cushion",
                "headband cover",
                "hinge",
                "carrying case only",
            ],
            postal_code="22201",
            radius_miles=25,
            notes="Check earcup wear on local pickups; verify USB-C charging.",
        ),
        WatchItem(
            id="herman-miller-aeron-local",
            name="Herman Miller Aeron Chair (Local Hunt)",
            kind="category",
            query="Herman Miller Aeron",
            brand="Herman Miller",
            ccc_avg_price=750.0,
            target_price=325.0,
            max_price=425.0,
            min_price_floor=120.0,
            allowed_conditions=["new", "open_box", "like_new", "very_good", "good"],
            must_include=["aeron"],
            exclude_keywords=[
                "arm pad",
                "armpad",
                "caster",
                "wheel",
                "cylinder",
                "mesh seat pan",
                "lumbar pad",
            ],
            postal_code="22201",
            radius_miles=20,
            notes="Prefer Size B or C; check hydraulic cylinder and tilt lock.",
        ),
    ]
