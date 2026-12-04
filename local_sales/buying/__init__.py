"""Desktop-first buying, anti-junk eBay ranking, alert ingestion, and deal digest suite."""

from .alerts_ingest import (
    build_platform_search_urls,
    fetch_ccc_rss,
    ingest_ccc_rss_xml,
    ingest_email_files,
    ingest_imap_folder,
    ingest_zaps_and_captures,
    match_watch_item,
)
from .digest import (
    build_scrubber_sync_payload,
    export_scrubber_sync,
    generate_deal_digest,
    render_price_history_svg,
)
from .ebay_buyer import (
    EbayBrowseClient,
    RankedDealListing,
    rank_ebay_listings,
)
from .junk_learner import (
    JunkLearner,
    JunkPrediction,
    extract_listing_features,
)
from .storage import (
    BuyHistoryStore,
    DEFAULT_BUY_DB_PATH,
)
from .watchlist import (
    DEFAULT_WATCHLIST_PATH,
    WatchItem,
    default_watchlist_examples,
    load_watchlist,
    save_watchlist,
)

__all__ = [
    "BuyHistoryStore",
    "DEFAULT_BUY_DB_PATH",
    "DEFAULT_WATCHLIST_PATH",
    "EbayBrowseClient",
    "JunkLearner",
    "JunkPrediction",
    "RankedDealListing",
    "WatchItem",
    "build_platform_search_urls",
    "build_scrubber_sync_payload",
    "default_watchlist_examples",
    "export_scrubber_sync",
    "extract_listing_features",
    "fetch_ccc_rss",
    "generate_deal_digest",
    "ingest_ccc_rss_xml",
    "ingest_email_files",
    "ingest_imap_folder",
    "ingest_zaps_and_captures",
    "load_watchlist",
    "match_watch_item",
    "rank_ebay_listings",
    "render_price_history_svg",
    "save_watchlist",
]
