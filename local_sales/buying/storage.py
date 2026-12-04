"""SQLite price-history, deduplicated listings, and zap-feedback storage."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from .watchlist import WatchItem


DEFAULT_BUY_DB_PATH = (
    Path.home() / ".config" / "local-sales-posting-tool" / "buy_history.sqlite3"
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class BuyHistoryStore:
    """Local SQLite store for watchlist items, listings, weekly snapshots, and zap feedback."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = (
            Path(db_path).expanduser().resolve()
            if db_path is not None
            else DEFAULT_BUY_DB_PATH
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS watch_items (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    query TEXT NOT NULL,
                    amazon_asin TEXT,
                    ccc_low_price REAL,
                    ccc_avg_price REAL,
                    target_price REAL,
                    max_price REAL,
                    updated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS listings (
                    platform TEXT NOT NULL,
                    listing_id TEXT NOT NULL,
                    watch_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    price REAL,
                    shipping REAL NOT NULL DEFAULT 0.0,
                    landed_cost REAL,
                    condition TEXT DEFAULT '',
                    seller TEXT DEFAULT '',
                    location TEXT DEFAULT '',
                    url TEXT NOT NULL,
                    image_url TEXT DEFAULT '',
                    relevance_score REAL NOT NULL DEFAULT 0.0,
                    junk_prob REAL NOT NULL DEFAULT 0.0,
                    junk_reasons_json TEXT NOT NULL DEFAULT '[]',
                    deal_score REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'new',
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    raw_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (platform, listing_id)
                );

                CREATE INDEX IF NOT EXISTS idx_listings_watch
                    ON listings (watch_id, status, landed_cost);

                CREATE TABLE IF NOT EXISTS price_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    watch_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    min_landed REAL,
                    p25_landed REAL,
                    median_landed REAL,
                    sample_count INTEGER NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_snapshots_watch
                    ON price_snapshots (watch_id, platform, captured_at);

                CREATE TABLE IF NOT EXISTS zap_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL,
                    listing_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    price REAL,
                    seller TEXT DEFAULT '',
                    benchmark_price REAL,
                    label TEXT NOT NULL CHECK (label IN ('junk', 'keep')),
                    reason_tag TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_zap_unique
                    ON zap_feedback (platform, listing_id, label);
                """
            )

    def sync_watch_items(self, items: Sequence[WatchItem]) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO watch_items (
                        id, name, kind, query, amazon_asin, ccc_low_price,
                        ccc_avg_price, target_price, max_price, updated_at, payload_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name = excluded.name,
                        kind = excluded.kind,
                        query = excluded.query,
                        amazon_asin = excluded.amazon_asin,
                        ccc_low_price = COALESCE(excluded.ccc_low_price, watch_items.ccc_low_price),
                        ccc_avg_price = COALESCE(excluded.ccc_avg_price, watch_items.ccc_avg_price),
                        target_price = excluded.target_price,
                        max_price = excluded.max_price,
                        updated_at = excluded.updated_at,
                        payload_json = excluded.payload_json
                    """,
                    (
                        item.id,
                        item.name,
                        item.kind,
                        item.effective_query(),
                        item.amazon_asin,
                        item.ccc_low_price,
                        item.ccc_avg_price,
                        item.target_price,
                        item.max_price,
                        now,
                        json.dumps(item.to_dict()),
                    ),
                )

    def upsert_listing(
        self,
        *,
        platform: str,
        listing_id: str,
        watch_id: str,
        title: str,
        description: str = "",
        price: Optional[float] = None,
        shipping: float = 0.0,
        landed_cost: Optional[float] = None,
        condition: str = "",
        seller: str = "",
        location: str = "",
        url: str = "",
        image_url: str = "",
        relevance_score: float = 1.0,
        junk_prob: float = 0.0,
        junk_reasons: Optional[Sequence[str]] = None,
        deal_score: float = 0.0,
        status: Optional[str] = None,
        seen_at: Optional[str] = None,
        raw: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Insert or update a listing, preserving 'hidden' status unless explicitly overridden."""
        now = seen_at or utc_now_iso()
        reasons_json = json.dumps(list(junk_reasons or []))
        raw_json = json.dumps(raw or {})
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status, first_seen FROM listings WHERE platform = ? AND listing_id = ?",
                (platform, listing_id),
            ).fetchone()
            if row is None:
                effective_status = status or "new"
                first_seen = now
            else:
                prev_status = row["status"]
                if prev_status == "hidden" and status != "seen" and status != "new":
                    effective_status = "hidden"
                elif status is not None:
                    effective_status = status
                elif prev_status == "new":
                    effective_status = "seen"
                else:
                    effective_status = prev_status
                first_seen = row["first_seen"]

            conn.execute(
                """
                INSERT INTO listings (
                    platform, listing_id, watch_id, title, description, price,
                    shipping, landed_cost, condition, seller, location, url,
                    image_url, relevance_score, junk_prob, junk_reasons_json,
                    deal_score, status, first_seen, last_seen, raw_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, listing_id) DO UPDATE SET
                    watch_id = excluded.watch_id,
                    title = excluded.title,
                    description = excluded.description,
                    price = excluded.price,
                    shipping = excluded.shipping,
                    landed_cost = excluded.landed_cost,
                    condition = excluded.condition,
                    seller = excluded.seller,
                    location = excluded.location,
                    url = excluded.url,
                    image_url = excluded.image_url,
                    relevance_score = excluded.relevance_score,
                    junk_prob = excluded.junk_prob,
                    junk_reasons_json = excluded.junk_reasons_json,
                    deal_score = excluded.deal_score,
                    status = excluded.status,
                    last_seen = excluded.last_seen,
                    raw_json = excluded.raw_json
                """,
                (
                    platform,
                    listing_id,
                    watch_id,
                    title,
                    description,
                    price,
                    float(shipping),
                    landed_cost,
                    condition,
                    seller,
                    location,
                    url,
                    image_url,
                    float(relevance_score),
                    float(junk_prob),
                    reasons_json,
                    float(deal_score),
                    effective_status,
                    first_seen,
                    now,
                    raw_json,
                ),
            )
            return effective_status

    def record_snapshot(
        self,
        *,
        watch_id: str,
        platform: str,
        prices: Sequence[float],
        captured_at: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        cleaned = sorted(float(p) for p in prices if p is not None and p >= 0)
        if not cleaned:
            return None
        ts = captured_at or utc_now_iso()
        n = len(cleaned)
        min_val = round(cleaned[0], 2)
        p25_val = round(cleaned[max(0, (n - 1) // 4)], 2)
        mid = n // 2
        median_val = (
            round(cleaned[mid], 2)
            if n % 2 == 1
            else round((cleaned[mid - 1] + cleaned[mid]) / 2.0, 2)
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO price_snapshots (
                    watch_id, platform, captured_at, min_landed, p25_landed, median_landed, sample_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (watch_id, platform, ts, min_val, p25_val, median_val, n),
            )
        return {
            "watch_id": watch_id,
            "platform": platform,
            "captured_at": ts,
            "min_landed": min_val,
            "p25_landed": p25_val,
            "median_landed": median_val,
            "sample_count": n,
        }

    def get_snapshots(
        self, watch_id: str, platform: Optional[str] = None, limit: int = 26
    ) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if platform:
                rows = conn.execute(
                    """
                    SELECT * FROM price_snapshots
                    WHERE watch_id = ? AND platform = ?
                    ORDER BY captured_at ASC
                    LIMIT ?
                    """,
                    (watch_id, platform, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM price_snapshots
                    WHERE watch_id = ?
                    ORDER BY captured_at ASC
                    LIMIT ?
                    """,
                    (watch_id, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_listings_for_watch(
        self, watch_id: str, include_hidden: bool = False
    ) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if include_hidden:
                rows = conn.execute(
                    """
                    SELECT * FROM listings
                    WHERE watch_id = ?
                    ORDER BY COALESCE(landed_cost, 9999999) ASC, deal_score DESC
                    """,
                    (watch_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM listings
                    WHERE watch_id = ? AND status != 'hidden'
                    ORDER BY COALESCE(landed_cost, 9999999) ASC, deal_score DESC
                    """,
                    (watch_id,),
                ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["junk_reasons"] = json.loads(d.get("junk_reasons_json") or "[]")
            except json.JSONDecodeError:
                d["junk_reasons"] = []
            out.append(d)
        return out

    def add_zap_feedback(
        self,
        *,
        platform: str,
        listing_id: str,
        title: str,
        description: str = "",
        price: Optional[float] = None,
        seller: str = "",
        benchmark_price: Optional[float] = None,
        label: str = "junk",
        reason_tag: str = "",
        created_at: Optional[str] = None,
    ) -> None:
        if label not in {"junk", "keep"}:
            raise ValueError(f"Invalid feedback label: {label}")
        ts = created_at or utc_now_iso()
        opposite = "keep" if label == "junk" else "junk"
        with self._connect() as conn:
            # Remove contradictory prior label for the same listing if restored/re-zapped
            conn.execute(
                "DELETE FROM zap_feedback WHERE platform = ? AND listing_id = ? AND label = ?",
                (platform, listing_id, opposite),
            )
            conn.execute(
                """
                INSERT INTO zap_feedback (
                    platform, listing_id, title, description, price, seller,
                    benchmark_price, label, reason_tag, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, listing_id, label) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    price = excluded.price,
                    seller = excluded.seller,
                    benchmark_price = excluded.benchmark_price,
                    reason_tag = excluded.reason_tag,
                    created_at = excluded.created_at
                """,
                (
                    platform,
                    listing_id,
                    title,
                    description,
                    price,
                    seller,
                    benchmark_price,
                    label,
                    reason_tag,
                    ts,
                ),
            )
            if label == "junk":
                conn.execute(
                    "UPDATE listings SET status = 'hidden' WHERE platform = ? AND listing_id = ?",
                    (platform, listing_id),
                )
            else:
                conn.execute(
                    "UPDATE listings SET status = 'seen' WHERE platform = ? AND listing_id = ? AND status = 'hidden'",
                    (platform, listing_id),
                )

    def list_zap_feedback(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM zap_feedback ORDER BY created_at DESC, id DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_hidden(self, platform: str, listing_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE listings SET status = 'hidden' WHERE platform = ? AND listing_id = ?",
                (platform, listing_id),
            )

    def restore_hidden(self, platform: str, listing_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE listings SET status = 'seen' WHERE platform = ? AND listing_id = ?",
                (platform, listing_id),
            )

    def get_hidden_ids(self) -> Dict[str, List[str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT platform, listing_id FROM listings WHERE status = 'hidden'"
            ).fetchall()
        grouped: Dict[str, List[str]] = {}
        for r in rows:
            grouped.setdefault(r["platform"], []).append(r["listing_id"])
        return grouped

    def get_hidden_key_set(self) -> Set[Tuple[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT platform, listing_id FROM listings WHERE status = 'hidden'"
            ).fetchall()
        return {(r["platform"], r["listing_id"]) for r in rows}
