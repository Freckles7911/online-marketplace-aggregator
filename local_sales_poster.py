#!/usr/bin/env python3
"""CLI entrypoint for local-sales-posting-tool.

Automates oldest-photo date-stamped album creation, common + service-unique
description generation (Craigslist, Facebook Marketplace, Freecycle), and
WSL-native photo upload/form automation.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence

from local_sales.album import (
    GooglePhotosClient,
    collect_images,
    create_dated_album,
)
from local_sales.buying import (
    BuyHistoryStore,
    DEFAULT_BUY_DB_PATH,
    DEFAULT_WATCHLIST_PATH,
    EbayBrowseClient,
    JunkLearner,
    WatchItem,
    default_watchlist_examples,
    export_scrubber_sync,
    fetch_ccc_rss,
    generate_deal_digest,
    ingest_email_files,
    ingest_imap_folder,
    ingest_zaps_and_captures,
    load_watchlist,
    rank_ebay_listings,
    save_watchlist,
)
from local_sales.ebay_comparison import compare_local_vs_ebay
from local_sales.enrichment import enrich_listing_metadata
from local_sales.exif_dates import find_oldest_photo
from local_sales.posters import (
    DEFAULT_BROWSER_PROFILE_DIR,
    PlaywrightPoster,
    VALID_SUBMIT_MODES,
    load_listing_bundle,
)
from local_sales.templates import (
    ItemDetails,
    ListingConfig,
    normalize_services,
    render_all_listings,
)


def _merge_image_inputs(args: argparse.Namespace) -> List[Path]:
    raw_inputs: List[str] = []
    if getattr(args, "positional_images", None):
        raw_inputs.extend(args.positional_images)
    if getattr(args, "images", None):
        raw_inputs.extend(args.images)
    if not raw_inputs:
        raise ValueError(
            "Provide at least one image path, directory, or Takeout .zip file."
        )
    return [Path(p) for p in raw_inputs]


def _load_config(args: argparse.Namespace) -> ListingConfig:
    if getattr(args, "config", None):
        cfg = ListingConfig.from_file(Path(args.config))
    else:
        cfg = ListingConfig()

    if getattr(args, "common_text", None):
        cfg.common_text = args.common_text.strip()
    if getattr(args, "craigslist_text", None):
        cfg.service_unique_text["craigslist"] = args.craigslist_text.strip()
    if getattr(args, "facebook_text", None):
        cfg.service_unique_text["facebook"] = args.facebook_text.strip()
    if getattr(args, "freecycle_text", None):
        cfg.service_unique_text["freecycle"] = args.freecycle_text.strip()
    return cfg


def _cmd_inspect_dates(args: argparse.Namespace) -> int:
    images = collect_images(_merge_image_inputs(args))
    oldest, sorted_metas = find_oldest_photo(images)

    if args.json:
        payload = {
            "oldest_photo": oldest.to_dict(),
            "date_stamp": oldest.taken_at.strftime("%Y-%m-%d"),
            "photos": [m.to_dict() for m in sorted_metas],
        }
        print(json.dumps(payload, indent=2))
        return 0

    print(
        f"Oldest photo: {oldest.path.name} -> {oldest.taken_at.isoformat(timespec='seconds')} "
        f"(source: {oldest.source})"
    )
    print(f"Album date stamp: {oldest.taken_at.strftime('%Y-%m-%d')}\n")
    print("Chronological photo order:")
    for idx, meta in enumerate(sorted_metas, start=1):
        marker = " [OLDEST]" if meta.path == oldest.path else ""
        print(
            f"  {idx:02d}. {meta.taken_at.isoformat(timespec='seconds')} "
            f"[{meta.source:12s}] {meta.path}{marker}"
        )
    return 0


def _maybe_compare_ebay(
    *,
    args: argparse.Namespace,
    enriched: Dict[str, Any],
    local_price: float,
    origin_postal: str,
    dimensions: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    should_run = any(
        [
            getattr(args, "compare_ebay", False),
            getattr(args, "ebay_price", None) is not None,
            getattr(args, "ebay_html_file", None) is not None,
            getattr(args, "lookup_ebay", False),
            getattr(args, "shipboss_rate", None) is not None,
            getattr(args, "lookup_shipboss", False),
        ]
    )
    if not should_run:
        return None
    comp = compare_local_vs_ebay(
        title=args.title,
        description=args.description,
        local_price=local_price,
        brand=enriched.get("brand"),
        model_number=enriched.get("model_number"),
        explicit_ebay_price=getattr(args, "ebay_price", None),
        ebay_html_file=(
            Path(args.ebay_html_file) if getattr(args, "ebay_html_file", None) else None
        ),
        fetch_ebay_online=getattr(args, "lookup_ebay", False),
        buyer_paid_shipping=getattr(args, "buyer_paid_shipping", 0.0) or 0.0,
        shipboss_rate=getattr(args, "shipboss_rate", None),
        weight_oz=getattr(args, "weight_oz", None),
        weight_lbs=getattr(args, "weight_lbs", None),
        dimensions=dimensions,
        origin_postal=origin_postal,
        dest_postal=getattr(args, "dest_postal", "60601") or "60601",
        lookup_shipboss=getattr(args, "lookup_shipboss", False),
        shipboss_api_key=getattr(args, "shipboss_api_key", None),
        packaging_cost=getattr(args, "packaging_cost", 0.0) or 0.0,
        ebay_store=getattr(args, "ebay_store", False),
        min_ebay_advantage=getattr(args, "min_ebay_advantage", 0.0) or 0.0,
    )
    return comp.to_dict()


def _run_prepare(args: argparse.Namespace) -> Dict[str, Any]:
    cfg = _load_config(args)
    services = normalize_services(args.targets)
    image_inputs = _merge_image_inputs(args)

    enriched = enrich_listing_metadata(
        title=args.title,
        description=args.description,
        explicit_brand=args.brand,
        explicit_model=args.model_number,
        explicit_mfr_url=args.mfr_url,
        mfr_text=args.mfr_text,
        mfr_text_file=Path(args.mfr_text_file) if args.mfr_text_file else None,
        fetch_mfr_online=args.lookup_mfr,
        explicit_condition=args.condition,
        explicit_msrp=args.msrp,
    )

    album = create_dated_album(
        inputs=image_inputs,
        item_title=args.title,
        output_root=Path(args.output_dir),
        date_format=cfg.date_format,
        copy_mode=args.copy_mode,
        strip_exif=args.strip_exif,
        remove_bg=args.remove_bg,
        remove_bg_backend=args.remove_bg_backend,
        remove_bg_command=args.remove_bg_command,
    )

    raw_price = str(args.price).strip()
    effective_price = (
        str(enriched["price_suggestion"]["recommended_price"])
        if raw_price.lower() == "auto"
        else raw_price
    )

    try:
        local_price_num = float(effective_price.lstrip("$").replace(",", ""))
    except ValueError:
        local_price_num = float(enriched["price_suggestion"]["recommended_price"])

    ebay_comparison = _maybe_compare_ebay(
        args=args,
        enriched=enriched,
        local_price=local_price_num,
        origin_postal=args.postal_code or cfg.default_postal_code,
        dimensions=args.dimensions,
    )
    if (
        ebay_comparison is not None
        and ebay_comparison.get("should_list_on_ebay")
        and "ebay" not in services
    ):
        services = list(services) + ["ebay"]

    ebay_price_str = (
        f"{ebay_comparison['ebay_sale_price']:.2f}"
        if ebay_comparison and ebay_comparison.get("ebay_sale_price") is not None
        else None
    )

    item = ItemDetails(
        title=args.title,
        body=args.description,
        price=effective_price,
        condition=enriched["condition"]["display_label"],
        location=args.location or cfg.default_location,
        postal_code=args.postal_code or cfg.default_postal_code,
        dimensions=args.dimensions,
        extra_notes=args.notes,
        category_hint=args.category,
        brand=enriched.get("brand"),
        model_number=enriched.get("model_number"),
        manufacturer_url=enriched.get("manufacturer_url"),
        manufacturer_description=enriched.get("manufacturer_description"),
        condition_dropdowns=enriched["condition"]["dropdown_values"],
        price_suggestion=enriched["price_suggestion"],
        ebay_price=ebay_price_str,
        ebay_comparison=ebay_comparison,
    )

    rendered = render_all_listings(
        item=item,
        services=services,
        album=album,
        config=cfg,
    )

    google_photos_result: Optional[Dict[str, Any]] = None
    if args.sync_google_photos or args.google_photos_dry_run:
        gp_client = GooglePhotosClient(
            access_token=args.google_photos_token,
            token_file=(
                Path(args.google_photos_token_file)
                if args.google_photos_token_file
                else None
            ),
        )
        google_photos_result = gp_client.create_dated_google_album(
            album_bundle=album,
            dry_run=args.google_photos_dry_run,
        )

    return {
        "album": album.to_dict(),
        "enrichment": enriched,
        "ebay_comparison": ebay_comparison,
        "effective_price": effective_price,
        "bundle_json_path": rendered["bundle_json_path"],
        "launchpad_html_path": rendered["launchpad_html_path"],
        "selected_services": services,
        "google_photos": google_photos_result,
    }


def _print_prepare_summary(summary: Dict[str, Any]) -> None:
    album = summary["album"]
    enrichment = summary.get("enrichment", {})
    print(f"Created date-stamped album: {album['album_title']}")
    print(f"  Directory     : {album['album_dir']}")
    print(
        f"  Oldest photo  : {album['oldest_photo']['filename']} "
        f"({album['oldest_photo']['taken_at']}, source={album['oldest_photo']['source']})"
    )
    print(
        f"  Photos staged : {len(album['photos'])} "
        f"(EXIF stripped: {'yes' if album.get('exif_stripped') else 'no'})"
    )
    if enrichment.get("brand") or enrichment.get("model_number"):
        print(
            f"  Product ID    : brand={enrichment.get('brand') or '-'}, "
            f"model={enrichment.get('model_number') or '-'}"
        )
    if enrichment.get("manufacturer_url"):
        print(f"  Mfr Link      : {enrichment['manufacturer_url']}")
    cond = enrichment.get("condition", {})
    if cond:
        print(
            f"  Condition     : {cond.get('display_label')} ({cond.get('confidence')}) "
            f"dropdowns={cond.get('dropdown_values')}"
        )
    ps = enrichment.get("price_suggestion", {})
    if ps:
        print(
            f"  Price         : ${summary.get('effective_price')} "
            f"(suggested ${ps.get('recommended_price')}, range ${ps.get('low_price')}-${ps.get('high_price')})"
        )
    ec = summary.get("ebay_comparison")
    if ec:
        if ec.get("ebay_net") is not None:
            print(
                f"  eBay vs Local : {ec['recommended_channel'].upper()} "
                f"(eBay net ${ec['ebay_net']:.2f} vs Local ${ec['local_net']:.2f}, "
                f"ShipBoss ${ec['shipboss_shipping_cost']:.2f})"
            )
        else:
            print(f"  eBay vs Local : {ec['rationale']}")
    print(f"  Bundle JSON   : {summary['bundle_json_path']}")
    print(f"  Launchpad HTML: {summary['launchpad_html_path']}")
    print(f"  Services      : {', '.join(summary['selected_services'])}")
    if summary.get("google_photos"):
        gp = summary["google_photos"]
        print(f"  Google Photos : {gp.get('status')} ({gp.get('album_title')})")


def _cmd_analyze(args: argparse.Namespace) -> int:
    enriched = enrich_listing_metadata(
        title=args.title,
        description=args.description,
        explicit_brand=args.brand,
        explicit_model=args.model_number,
        explicit_mfr_url=args.mfr_url,
        mfr_text=args.mfr_text,
        mfr_text_file=Path(args.mfr_text_file) if args.mfr_text_file else None,
        fetch_mfr_online=args.lookup_mfr,
        explicit_condition=args.condition,
        explicit_msrp=args.msrp,
    )
    ebay_comparison = _maybe_compare_ebay(
        args=args,
        enriched=enriched,
        local_price=float(enriched["price_suggestion"]["recommended_price"])
        if getattr(args, "local_price", None) is None
        else float(args.local_price),
        origin_postal=getattr(args, "postal_code", None) or "22201",
        dimensions=getattr(args, "dimensions", None),
    )
    if args.json:
        payload = dict(enriched)
        if ebay_comparison is not None:
            payload["ebay_comparison"] = ebay_comparison
        print(json.dumps(payload, indent=2))
        return 0

    print(f"Title             : {args.title}")
    print(f"Brand             : {enriched.get('brand') or '-'}")
    print(f"Model Number      : {enriched.get('model_number') or '-'}")
    print(f"Manufacturer Link : {enriched.get('manufacturer_url') or '-'}")
    cond = enriched["condition"]
    print(
        f"Estimated Cond.   : {cond['display_label']} ({cond['canonical']}, "
        f"confidence={cond['confidence']}, cues={cond['matched_cues']})"
    )
    print(f"Platform Dropdowns: {cond['dropdown_values']}")
    ps = enriched["price_suggestion"]
    print(
        f"Suggested Price   : ${ps['recommended_price']} "
        f"(range ${ps['low_price']}-${ps['high_price']}; {ps['rationale']})"
    )
    if ebay_comparison is not None:
        print("\neBay vs. Local Profitability (with ShipBoss):")
        print(f"  Local Net       : ${ebay_comparison['local_net']:.2f}")
        if ebay_comparison.get("ebay_sale_price") is not None:
            print(
                f"  eBay Sale Price : ${ebay_comparison['ebay_sale_price']:.2f} "
                f"(source: {ebay_comparison['ebay_comps']['source']})"
            )
            print(f"  eBay Fees       : -${ebay_comparison['ebay_fees']:.2f}")
            print(
                f"  ShipBoss Ship   : -${ebay_comparison['shipboss_shipping_cost']:.2f} "
                f"({ebay_comparison['shipboss_quote']['carrier_service']})"
            )
            if ebay_comparison.get("packaging_cost", 0) > 0:
                print(f"  Packaging Cost  : -${ebay_comparison['packaging_cost']:.2f}")
            print(f"  eBay Net        : ${ebay_comparison['ebay_net']:.2f}")
            print(f"  Recommendation  : {ebay_comparison['recommended_channel'].upper()}")
        print(f"  Rationale       : {ebay_comparison['rationale']}")
    if enriched.get("manufacturer_description"):
        print("\nExtracted Manufacturer Description:")
        print(enriched["manufacturer_description"])
    return 0


def _cmd_prepare(args: argparse.Namespace) -> int:
    summary = _run_prepare(args)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        _print_prepare_summary(summary)
    return 0


def _cmd_post(args: argparse.Namespace) -> int:
    bundle = load_listing_bundle(Path(args.bundle))
    poster = PlaywrightPoster(
        profile_dir=Path(args.profile_dir),
        headless=args.headless,
        submit_mode=args.submit_mode,
    )
    targets = normalize_services(args.targets) if args.targets else None
    result = poster.post_bundle(
        bundle=bundle,
        services=targets,
        pause_for_review=not args.no_pause,
    )
    print(json.dumps(result, indent=2))
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    summary = _run_prepare(args)
    _print_prepare_summary(summary)
    bundle = load_listing_bundle(Path(summary["bundle_json_path"]))
    poster = PlaywrightPoster(
        profile_dir=Path(args.profile_dir),
        headless=args.headless,
        submit_mode=args.submit_mode,
    )
    result = poster.post_bundle(
        bundle=bundle,
        services=summary["selected_services"],
        pause_for_review=not args.no_pause,
    )
    print(json.dumps(result, indent=2))
    return 0


def _add_enrichment_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--brand", default=None, help="Explicit brand/manufacturer name.")
    parser.add_argument("--model-number", default=None, help="Explicit model number.")
    parser.add_argument(
        "--mfr-url",
        default=None,
        help="Explicit manufacturer product page URL.",
    )
    parser.add_argument(
        "--mfr-text",
        default=None,
        help="Raw manufacturer product text or HTML to extract description and MSRP from.",
    )
    parser.add_argument(
        "--mfr-text-file",
        default=None,
        help="Path to text/HTML file containing manufacturer specs or product info.",
    )
    parser.add_argument(
        "--lookup-mfr",
        action="store_true",
        help="Fetch --mfr-url online to extract product description when available.",
    )
    parser.add_argument(
        "--msrp",
        type=float,
        default=None,
        help="Optional original retail/MSRP price to anchor price suggestion.",
    )


def _add_ebay_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--compare-ebay",
        action="store_true",
        help="Compare local net vs. eBay sold prices (minus fees & ShipBoss shipping) and auto-add eBay if more profitable.",
    )
    parser.add_argument(
        "--ebay-price",
        type=float,
        default=None,
        help="Explicit eBay sold/sale price (USD) to compare against local price.",
    )
    parser.add_argument(
        "--ebay-html-file",
        default=None,
        help="Path to saved eBay completed/sold search HTML or text file.",
    )
    parser.add_argument(
        "--lookup-ebay",
        action="store_true",
        help="Fetch eBay completed/sold listings online to estimate eBay sale price.",
    )
    parser.add_argument(
        "--shipboss-rate",
        type=float,
        default=None,
        help="Explicit ShipBoss shipping quote (USD).",
    )
    parser.add_argument(
        "--lookup-shipboss",
        action="store_true",
        help="Fetch live cheapest shipping rate from ShipBoss API (uses --shipboss-api-key or SHIPBOSS_API_KEY).",
    )
    parser.add_argument(
        "--shipboss-api-key",
        default=None,
        help="ShipBoss API key for live rate shopping.",
    )
    parser.add_argument(
        "--weight-oz",
        type=float,
        default=None,
        help="Package weight in ounces for ShipBoss shipping calculation.",
    )
    parser.add_argument(
        "--weight-lbs",
        type=float,
        default=None,
        help="Package weight in pounds for ShipBoss shipping calculation.",
    )
    parser.add_argument(
        "--dest-postal",
        default="60601",
        help="Representative destination ZIP code for ShipBoss shipping estimate (default: 60601).",
    )
    parser.add_argument(
        "--buyer-paid-shipping",
        type=float,
        default=0.0,
        help="Shipping charged to eBay buyer in USD (default: 0.0 / free shipping).",
    )
    parser.add_argument(
        "--packaging-cost",
        type=float,
        default=0.0,
        help="Estimated box/packing material cost in USD (default: 0.0).",
    )
    parser.add_argument(
        "--ebay-store",
        action="store_true",
        help="Use eBay Basic Store+ final value fee rate (12.7%%) instead of standard (13.6%%).",
    )
    parser.add_argument(
        "--min-ebay-advantage",
        type=float,
        default=0.0,
        help="Minimum extra net profit (USD) required to recommend/list on eBay over local pickup.",
    )


def _add_prepare_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "positional_images",
        nargs="*",
        help="Image file(s), directory, or Google Takeout .zip archive(s).",
    )
    parser.add_argument(
        "--images",
        nargs="+",
        help="Explicit image file(s), directory, or .zip archive(s).",
    )
    parser.add_argument("--title", required=True, help="Listing & album title.")
    parser.add_argument(
        "--description",
        "--body",
        dest="description",
        required=True,
        help="Main item description body.",
    )
    parser.add_argument(
        "--price",
        default="auto",
        help="Asking price ('auto' uses suggested price, or e.g. '45' / '$45'). Freecycle always shows FREE.",
    )
    parser.add_argument(
        "--condition",
        default="auto",
        help="Item condition ('auto' estimates from text cues, or e.g. 'Like New', 'Good', 'Fair').",
    )
    parser.add_argument(
        "--location",
        default=None,
        help="Pickup neighborhood/city (default from config or 'Arlington, VA').",
    )
    parser.add_argument(
        "--postal-code",
        default=None,
        help="ZIP/postal code (default from config or '22201').",
    )
    parser.add_argument("--dimensions", default=None, help="Optional dimensions/specs.")
    parser.add_argument("--notes", default=None, help="Optional extra item notes.")
    parser.add_argument("--category", default=None, help="Optional category hint.")
    _add_enrichment_arguments(parser)
    _add_ebay_arguments(parser)
    parser.add_argument(
        "--strip-exif",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Strip all EXIF/XMP/IPTC/comment metadata from staged album photos (default: enabled).",
    )
    parser.add_argument(
        "--remove-bg",
        action="store_true",
        help="Run optional background removal pipeline on staged album photos.",
    )
    parser.add_argument(
        "--remove-bg-backend",
        choices=("auto", "rembg", "pillow", "simple", "command"),
        default="auto",
        help="Background removal backend (default: auto).",
    )
    parser.add_argument(
        "--remove-bg-command",
        default=None,
        help="Custom command template when --remove-bg-backend=command, e.g. 'rembg i {input} {output}'.",
    )
    parser.add_argument(
        "--targets",
        nargs="+",
        default=["craigslist", "facebook", "freecycle"],
        help="Target services: craigslist, facebook, freecycle / freecycle.com.",
    )
    parser.add_argument("--config", default=None, help="Path to YAML or JSON config file.")
    parser.add_argument("--common-text", default=None, help="Override shared policy text.")
    parser.add_argument(
        "--craigslist-text",
        default=None,
        help="Override Craigslist-only instructions.",
    )
    parser.add_argument(
        "--facebook-text",
        default=None,
        help="Override Facebook Marketplace-only instructions.",
    )
    parser.add_argument(
        "--freecycle-text",
        default=None,
        help="Override Freecycle-only instructions.",
    )
    parser.add_argument(
        "--output-dir",
        default="./albums",
        help="Output parent directory for date-stamped albums (default: ./albums).",
    )
    parser.add_argument(
        "--copy-mode",
        choices=("copy", "hardlink", "symlink"),
        default="copy",
        help="How photos are placed into the date-stamped album folder (default: copy).",
    )
    parser.add_argument(
        "--sync-google-photos",
        action="store_true",
        help="Create a date-stamped album in Google Photos and upload batch photos.",
    )
    parser.add_argument(
        "--google-photos-dry-run",
        action="store_true",
        help="Preview Google Photos album creation API payloads without uploading.",
    )
    parser.add_argument(
        "--google-photos-token",
        default=None,
        help="OAuth 2.0 Bearer access token for Google Photos API.",
    )
    parser.add_argument(
        "--google-photos-token-file",
        default=None,
        help="Path to JSON file containing a Google Photos OAuth token.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON summary.",
    )


def _add_post_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--profile-dir",
        default=str(DEFAULT_BROWSER_PROFILE_DIR),
        help="WSL Playwright persistent profile directory.",
    )
    parser.add_argument(
        "--submit-mode",
        choices=VALID_SUBMIT_MODES,
        default="review",
        help="review (pause before publish), draft, or publish (default: review).",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Chromium headless (not recommended for interactive logins).",
    )
    parser.add_argument(
        "--no-pause",
        action="store_true",
        help="Do not wait for Enter before closing the browser window.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local_sales_poster",
        description=(
            "Create oldest-photo date-stamped albums and post items to "
            "Craigslist, Facebook Marketplace, and Freecycle from WSL."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser(
        "inspect-dates",
        help="Inspect capture dates of a photo batch and identify the oldest photo.",
    )
    p_inspect.add_argument(
        "positional_images",
        nargs="*",
        help="Image file(s), directory, or .zip archive(s).",
    )
    p_inspect.add_argument("--images", nargs="+", help="Explicit image path(s).")
    p_inspect.add_argument("--json", action="store_true", help="Output JSON.")
    p_inspect.set_defaults(func=_cmd_inspect_dates)

    p_prepare = sub.add_parser(
        "prepare",
        help="Create a date-stamped album and generate per-service listings + launchpad.",
    )
    _add_prepare_arguments(p_prepare)
    p_prepare.set_defaults(func=_cmd_prepare)

    p_analyze = sub.add_parser(
        "analyze",
        help="Extract model number, manufacturer link/description, condition dropdowns, and suggested price.",
    )
    p_analyze.add_argument("--title", required=True, help="Item title.")
    p_analyze.add_argument("--description", "--body", dest="description", required=True, help="Item description text.")
    p_analyze.add_argument("--condition", default="auto", help="Explicit condition or 'auto'.")
    p_analyze.add_argument("--local-price", type=float, default=None, help="Override local asking price for eBay comparison.")
    p_analyze.add_argument("--dimensions", default=None, help="Optional package dimensions (e.g. 12x8x6) for ShipBoss.")
    p_analyze.add_argument("--postal-code", default="22201", help="Origin ZIP code (default: 22201).")
    _add_enrichment_arguments(p_analyze)
    _add_ebay_arguments(p_analyze)
    p_analyze.add_argument("--json", action="store_true", help="Output JSON.")
    p_analyze.set_defaults(func=_cmd_analyze)

    p_post = sub.add_parser(
        "post",
        help="Open Playwright browser tabs, fill forms, and upload photos from a bundle.",
    )
    p_post.add_argument(
        "bundle",
        help="Path to listing_bundle.json or date-stamped album directory.",
    )
    p_post.add_argument(
        "--targets",
        nargs="+",
        default=None,
        help="Optional subset of services to post from the bundle.",
    )
    _add_post_arguments(p_post)
    p_post.set_defaults(func=_cmd_post)

    p_run = sub.add_parser(
        "run",
        help="Prepare date-stamped album + descriptions, then launch Playwright posting.",
    )
    _add_prepare_arguments(p_run)
    _add_post_arguments(p_run)
    p_run.set_defaults(func=_cmd_run)

    p_watch = sub.add_parser(
        "watch",
        help="Buy-side watchlist, eBay Browse API anti-junk checks, alert ingestion, junk learner & Deal Digest.",
    )
    _add_watch_subcommands(p_watch)

    return parser


def _resolve_watchlist_path(raw_path: Optional[str]) -> Path:
    if raw_path:
        return Path(raw_path).expanduser().resolve()
    local_yaml = Path("watchlist.yaml")
    if local_yaml.is_file():
        return local_yaml.resolve()
    local_json = Path("watchlist.json")
    if local_json.is_file():
        return local_json.resolve()
    return DEFAULT_WATCHLIST_PATH


def _cmd_watch_init(args: argparse.Namespace) -> int:
    wl_path = (
        Path(args.watchlist).expanduser().resolve()
        if args.watchlist
        else DEFAULT_WATCHLIST_PATH
    )
    if wl_path.exists() and not args.force:
        items = load_watchlist(wl_path)
    else:
        items = default_watchlist_examples()
        save_watchlist(items, wl_path)

    store = BuyHistoryStore(Path(args.db) if args.db else None)
    store.sync_watch_items(items)
    payload = {
        "watchlist_path": str(wl_path),
        "db_path": str(store.db_path),
        "item_count": len(items),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Initialized watchlist ({len(items)} item(s)) at: {wl_path}")
        print(f"SQLite history store ready at: {store.db_path}")
    return 0


def _cmd_watch_add(args: argparse.Namespace) -> int:
    wl_path = _resolve_watchlist_path(args.watchlist)
    items = load_watchlist(wl_path) if wl_path.is_file() else []
    new_item = WatchItem.from_dict(
        {
            "name": args.name,
            "kind": args.kind,
            "query": args.query or args.name,
            "brand": args.brand,
            "model_number": args.model_number,
            "amazon_asin": args.asin,
            "ccc_low_price": args.ccc_low,
            "ccc_avg_price": args.ccc_avg,
            "target_price": args.target_price,
            "max_price": args.max_price,
            "min_price_floor": args.min_floor,
            "ebay_category_id": args.ebay_category_id,
            "must_include": args.must_include or [],
            "exclude_keywords": args.exclude or [],
            "postal_code": args.postal_code,
            "radius_miles": args.radius_miles,
        }
    )
    items = [it for it in items if it.id != new_item.id] + [new_item]
    save_watchlist(items, wl_path)
    store = BuyHistoryStore(Path(args.db) if args.db else None)
    store.sync_watch_items(items)
    if args.json:
        print(json.dumps(new_item.to_dict(), indent=2))
    else:
        print(f"Added watch item '{new_item.id}' -> {wl_path}")
    return 0


def _cmd_watch_list(args: argparse.Namespace) -> int:
    wl_path = _resolve_watchlist_path(args.watchlist)
    items = load_watchlist(wl_path)
    if args.json:
        print(json.dumps([i.to_dict() for i in items], indent=2))
        return 0
    print(f"Watchlist ({wl_path}): {len(items)} item(s)")
    for item in items:
        target = f"${item.target_price:.2f}" if item.target_price is not None else "—"
        ccc = f"CCC avg ${item.ccc_avg_price:.2f}" if item.ccc_avg_price is not None else "no CCC avg"
        print(f"  - [{item.kind}] {item.id}: {item.name} (target {target}, {ccc})")
    return 0


def _cmd_watch_ingest(args: argparse.Namespace) -> int:
    wl_path = _resolve_watchlist_path(args.watchlist)
    items = load_watchlist(wl_path) if wl_path.is_file() else []
    store = BuyHistoryStore(Path(args.db) if args.db else None)
    store.sync_watch_items(items)
    learner = JunkLearner().fit(store.list_zap_feedback())

    summary: Dict[str, Any] = {
        "email_ingested": 0,
        "imap_ingested": 0,
        "ccc_rss_ingested": 0,
        "zaps_sync": None,
    }

    email_inputs: List[Path] = []
    if args.eml_dir:
        email_inputs.append(Path(args.eml_dir))
    if args.mbox:
        email_inputs.append(Path(args.mbox))
    if email_inputs:
        res = ingest_email_files(
            email_inputs, store=store, watch_items=items, learner=learner
        )
        summary["email_ingested"] = len(res)

    if args.imap_host and args.imap_user:
        imap_pass = args.imap_password or os.environ.get("LSPT_IMAP_PASSWORD") or ""
        if not imap_pass:
            raise ValueError(
                "Provide --imap-password or set LSPT_IMAP_PASSWORD for IMAP ingestion."
            )
        res = ingest_imap_folder(
            host=args.imap_host,
            username=args.imap_user,
            password=imap_pass,
            folder=args.imap_folder,
            store=store,
            watch_items=items,
            learner=learner,
        )
        summary["imap_ingested"] = len(res)

    for rss in args.ccc_rss or []:
        res = fetch_ccc_rss(rss, store=store, watch_items=items, learner=learner)
        summary["ccc_rss_ingested"] += len(res)

    if args.zaps_json:
        summary["zaps_sync"] = ingest_zaps_and_captures(
            Path(args.zaps_json), store=store, watch_items=items, learner=learner
        )

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"Ingested: emails={summary['email_ingested']}, imap={summary['imap_ingested']}, "
            f"ccc_rss={summary['ccc_rss_ingested']}"
        )
        if summary["zaps_sync"]:
            print(f"Userscript/Digest sync: {summary['zaps_sync']}")
    return 0


def _cmd_watch_train(args: argparse.Namespace) -> int:
    store = BuyHistoryStore(Path(args.db) if args.db else None)
    feedback = store.list_zap_feedback()
    learner = JunkLearner().fit(feedback)
    model_info = learner.export_js_model()
    if args.json:
        print(json.dumps(model_info, indent=2))
    else:
        print(
            f"Trained JunkLearner on {learner.junk_count} junk + {learner.keep_count} keep sample(s) "
            f"({len(model_info['feature_weights'])} active feature weights)."
        )
    return 0


def _cmd_watch_check(args: argparse.Namespace) -> int:
    wl_path = _resolve_watchlist_path(args.watchlist)
    items = load_watchlist(wl_path)
    store = BuyHistoryStore(Path(args.db) if args.db else None)
    store.sync_watch_items(items)
    learner = JunkLearner().fit(store.list_zap_feedback())
    ebay_client = EbayBrowseClient()

    fixture_path = Path(args.ebay_fixture) if args.ebay_fixture else None
    per_watch_summary: List[Dict[str, Any]] = []

    for item in items:
        if not item.enabled:
            continue
        kept_count = 0
        rejected_count = 0
        if not args.skip_ebay and "ebay" in [p.lower() for p in item.platforms]:
            if fixture_path is not None or ebay_client.has_credentials():
                raw = ebay_client.search_items(item, fixture_path=fixture_path)
                ranked = rank_ebay_listings(raw, item, learner=learner)
                kept_count = ranked["kept_count"]
                rejected_count = ranked["rejected_count"]
                for deal in ranked["listings"]:
                    store.upsert_listing(
                        platform=deal.platform,
                        listing_id=deal.listing_id,
                        watch_id=deal.watch_id,
                        title=deal.title,
                        description=deal.description,
                        price=deal.price,
                        shipping=deal.shipping,
                        landed_cost=deal.landed_cost,
                        condition=deal.condition,
                        seller=deal.seller,
                        location=deal.location,
                        url=deal.url,
                        image_url=deal.image_url,
                        relevance_score=deal.relevance_score,
                        junk_prob=deal.junk_prob,
                        junk_reasons=deal.junk_reasons,
                        deal_score=deal.deal_score,
                        raw=deal.raw,
                    )
                prices = [d.landed_cost for d in ranked["listings"] if d.junk_tier != "auto_hide"]
                if prices:
                    store.record_snapshot(watch_id=item.id, platform="ebay", prices=prices)
        per_watch_summary.append(
            {
                "watch_id": item.id,
                "ebay_kept": kept_count,
                "ebay_rejected": rejected_count,
            }
        )

    if args.output:
        digest_path = Path(args.output).expanduser().resolve()
    else:
        stamp = datetime.now().strftime("%Y-%m-%d")
        digest_path = Path("./digests") / f"{stamp}_deal_digest.html"

    generated = generate_deal_digest(
        watch_items=items, store=store, learner=learner, output_path=digest_path
    )
    scrubber_path = None
    if args.export_scrubber:
        scrubber_path = export_scrubber_sync(
            watch_items=items,
            store=store,
            learner=learner,
            output_path=Path(args.export_scrubber),
        )

    result = {
        "digest_html": str(generated),
        "scrubber_sync_json": str(scrubber_path) if scrubber_path else None,
        "db_path": str(store.db_path),
        "watches": per_watch_summary,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Weekly Deal Digest generated: {generated}")
        if scrubber_path:
            print(f"Userscript sync exported:   {scrubber_path}")
        for row in per_watch_summary:
            print(
                f"  - {row['watch_id']}: eBay kept={row['ebay_kept']}, filtered_junk={row['ebay_rejected']}"
            )
    return 0


def _cmd_watch_export_scrubber(args: argparse.Namespace) -> int:
    wl_path = _resolve_watchlist_path(args.watchlist)
    items = load_watchlist(wl_path)
    store = BuyHistoryStore(Path(args.db) if args.db else None)
    learner = JunkLearner().fit(store.list_zap_feedback())
    out_path = export_scrubber_sync(
        watch_items=items,
        store=store,
        learner=learner,
        output_path=Path(args.output),
    )
    if args.json:
        print(json.dumps({"scrubber_sync_json": str(out_path)}, indent=2))
    else:
        print(f"Exported scrubber sync bundle: {out_path}")
    return 0


def _cmd_watch_schedule_unit(args: argparse.Namespace) -> int:
    unit_dir = Path(args.output_dir).expanduser().resolve()
    unit_dir.mkdir(parents=True, exist_ok=True)
    repo_dir = Path(__file__).resolve().parent
    cli_path = Path(__file__).resolve()
    wl_arg = f" --watchlist {Path(args.watchlist).expanduser().resolve()}" if args.watchlist else ""

    service_content = (
        "[Unit]\n"
        "Description=Local Sales Posting Tool Weekly Buy Deal Check\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"WorkingDirectory={repo_dir}\n"
        f"ExecStart={sys.executable} {cli_path} watch check{wl_arg}\n"
    )
    timer_content = (
        "[Unit]\n"
        "Description=Weekly Buy Deal Check Timer (WSL Catch-Up Enabled)\n\n"
        "[Timer]\n"
        f"OnCalendar={args.calendar}\n"
        "Persistent=true\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    service_file = unit_dir / "local-sales-watch.service"
    timer_file = unit_dir / "local-sales-watch.timer"
    service_file.write_text(service_content, encoding="utf-8")
    timer_file.write_text(timer_content, encoding="utf-8")
    if args.json:
        print(
            json.dumps(
                {"service": str(service_file), "timer": str(timer_file)}, indent=2
            )
        )
    else:
        print(f"Wrote systemd --user service: {service_file}")
        print(f"Wrote systemd --user timer:   {timer_file}")
        print("Enable inside WSL with: systemctl --user enable --now local-sales-watch.timer")
    return 0


def _add_watch_subcommands(p_watch: argparse.ArgumentParser) -> None:
    wsub = p_watch.add_subparsers(dest="watch_command", required=True)

    w_init = wsub.add_parser("init", help="Create starter watchlist.yaml and initialize SQLite store.")
    w_init.add_argument("--watchlist", default=None, help=f"Target watchlist path (default: {DEFAULT_WATCHLIST_PATH}).")
    w_init.add_argument("--db", default=None, help=f"SQLite DB path (default: {DEFAULT_BUY_DB_PATH}).")
    w_init.add_argument("--force", action="store_true", help="Overwrite existing watchlist with examples.")
    w_init.add_argument("--json", action="store_true")
    w_init.set_defaults(func=_cmd_watch_init)

    w_add = wsub.add_parser("add", help="Add or update a product or category hunt in the watchlist.")
    w_add.add_argument("--watchlist", default=None)
    w_add.add_argument("--db", default=None)
    w_add.add_argument("--name", required=True)
    w_add.add_argument("--kind", choices=("product", "category"), default="product")
    w_add.add_argument("--query", default=None)
    w_add.add_argument("--brand", default=None)
    w_add.add_argument("--model-number", default=None)
    w_add.add_argument("--asin", default=None, help="Amazon ASIN for CamelCamelCamel links/benchmarks.")
    w_add.add_argument("--ccc-low", type=float, default=None)
    w_add.add_argument("--ccc-avg", type=float, default=None)
    w_add.add_argument("--target-price", type=float, default=None)
    w_add.add_argument("--max-price", type=float, default=None)
    w_add.add_argument("--min-floor", type=float, default=None)
    w_add.add_argument("--ebay-category-id", default=None)
    w_add.add_argument("--must-include", nargs="+", default=None)
    w_add.add_argument("--exclude", nargs="+", default=None)
    w_add.add_argument("--postal-code", default="22201")
    w_add.add_argument("--radius-miles", type=int, default=25)
    w_add.add_argument("--json", action="store_true")
    w_add.set_defaults(func=_cmd_watch_add)

    w_list = wsub.add_parser("list", help="List configured buy watchlist items.")
    w_list.add_argument("--watchlist", default=None)
    w_list.add_argument("--json", action="store_true")
    w_list.set_defaults(func=_cmd_watch_list)

    w_ingest = wsub.add_parser("ingest", help="Ingest CCC RSS/emails, Craigslist/Freecycle alerts, and Zapper JSON.")
    w_ingest.add_argument("--watchlist", default=None)
    w_ingest.add_argument("--db", default=None)
    w_ingest.add_argument("--eml-dir", default=None, help="Directory of .eml/.mbox alert emails.")
    w_ingest.add_argument("--mbox", default=None, help="Single .mbox file.")
    w_ingest.add_argument("--ccc-rss", action="append", default=None, help="CamelCamelCamel RSS URL or XML file.")
    w_ingest.add_argument("--zaps-json", default=None, help="JSON exported from userscript or deal_digest.html.")
    w_ingest.add_argument("--imap-host", default=None)
    w_ingest.add_argument("--imap-user", default=None)
    w_ingest.add_argument("--imap-password", default=None, help="Or set LSPT_IMAP_PASSWORD env var.")
    w_ingest.add_argument("--imap-folder", default="INBOX")
    w_ingest.add_argument("--json", action="store_true")
    w_ingest.set_defaults(func=_cmd_watch_ingest)

    w_train = wsub.add_parser("train", help="Retrain local Naive Bayes junk predictor from stored zap feedback.")
    w_train.add_argument("--db", default=None)
    w_train.add_argument("--json", action="store_true")
    w_train.set_defaults(func=_cmd_watch_train)

    w_check = wsub.add_parser("check", help="Run weekly eBay Browse API anti-junk check + build deal_digest.html.")
    w_check.add_argument("--watchlist", default=None)
    w_check.add_argument("--db", default=None)
    w_check.add_argument("--output", default=None, help="Output deal_digest.html path.")
    w_check.add_argument("--ebay-fixture", default=None, help="Optional offline Browse API JSON fixture.")
    w_check.add_argument("--skip-ebay", action="store_true", help="Skip live eBay Browse API calls.")
    w_check.add_argument("--export-scrubber", default=None, help="Also write scrubber_sync.json for userscript.")
    w_check.add_argument("--json", action="store_true")
    w_check.set_defaults(func=_cmd_watch_check)

    w_exp = wsub.add_parser("export-scrubber", help="Export benchmarks + trained junk model for desktop userscript.")
    w_exp.add_argument("--watchlist", default=None)
    w_exp.add_argument("--db", default=None)
    w_exp.add_argument("--output", default="scrubber_sync.json")
    w_exp.add_argument("--json", action="store_true")
    w_exp.set_defaults(func=_cmd_watch_export_scrubber)

    w_sched = wsub.add_parser("schedule-unit", help="Generate WSL systemd --user service & weekly Persistent=true timer.")
    w_sched.add_argument("--watchlist", default=None)
    w_sched.add_argument("--calendar", default="weekly")
    w_sched.add_argument("--output-dir", default="~/.config/systemd/user")
    w_sched.add_argument("--json", action="store_true")
    w_sched.set_defaults(func=_cmd_watch_schedule_unit)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
