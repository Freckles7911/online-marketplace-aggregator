"""Sanctioned multi-platform alert ingestion (CCC RSS/email, Craigslist, Freecycle, Userscript)."""

from __future__ import annotations

import email
from email import policy
from email.message import Message
import html as html_lib
import imaplib
import json
import mailbox
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from ..ebay_comparison import build_ebay_sold_search_url
from .junk_learner import JunkLearner
from .storage import BuyHistoryStore
from .watchlist import WatchItem


_PRICE_RE = re.compile(r"\$\s*([\d,]+(?:\.\d{1,2})?)")
_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
_ASIN_RE = re.compile(r"/(?:dp|gp/product|product)/([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE)


def _clean_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    return " ".join(html_lib.unescape(text).split())


def _first_price(text: str) -> Optional[float]:
    m = _PRICE_RE.search(text or "")
    if not m:
        return None
    try:
        return round(float(m.group(1).replace(",", "")), 2)
    except ValueError:
        return None


def _extract_asin(text: str) -> Optional[str]:
    m = _ASIN_RE.search(text or "")
    return m.group(1).upper() if m else None


def build_platform_search_urls(watch_item: WatchItem) -> Dict[str, str]:
    """Generate pre-filtered 1-click verification URLs across all buying platforms."""
    q = watch_item.effective_query()
    q_plus = urllib.parse.quote_plus(q)
    q_pct = urllib.parse.quote(q)

    cl_params: Dict[str, str] = {
        "query": q,
        "postal": watch_item.postal_code,
        "search_distance": str(watch_item.radius_miles),
        "srchType": "T",
        "hasPic": "1",
    }
    if watch_item.min_price_floor is not None:
        cl_params["min_price"] = str(int(watch_item.min_price_floor))
    if watch_item.max_price is not None:
        cl_params["max_price"] = str(int(watch_item.max_price))

    fb_params: Dict[str, str] = {"query": q}
    if watch_item.min_price_floor is not None:
        fb_params["minPrice"] = str(int(watch_item.min_price_floor))
    if watch_item.max_price is not None:
        fb_params["maxPrice"] = str(int(watch_item.max_price))

    urls: Dict[str, str] = {
        "ebay_sold": build_ebay_sold_search_url(q),
        "ebay_active": f"https://www.ebay.com/sch/i.html?_nkw={q_plus}&LH_BIN=1&_sop=15",
        "craigslist": f"https://washingtondc.craigslist.org/search/sss?{urllib.parse.urlencode(cl_params)}",
        "facebook": f"https://www.facebook.com/marketplace/search/?{urllib.parse.urlencode(fb_params)}",
        "freecycle": "https://www.freecycle.org/town/ArlingtonVA",
        "amazon": (
            f"https://www.amazon.com/dp/{watch_item.amazon_asin}"
            if watch_item.amazon_asin
            else f"https://www.amazon.com/s?k={q_plus}"
        ),
        "camelcamelcamel": (
            f"https://camelcamelcamel.com/product/{watch_item.amazon_asin}"
            if watch_item.amazon_asin
            else f"https://camelcamelcamel.com/search?sq={q_plus}"
        ),
    }
    if watch_item.amazon_asin:
        urls["camelcamelcamel_chart"] = (
            f"https://charts.camelcamelcamel.com/us/{watch_item.amazon_asin}/amazon-new-used.png"
        )
    else:
        urls["trash_nothing"] = f"https://trashnothing.com/beta/browse?search={q_pct}"
    return urls


def match_watch_item(
    *,
    title: str,
    description: str = "",
    url: str = "",
    watch_items: Sequence[WatchItem],
) -> Optional[WatchItem]:
    """Match an ingested listing/alert to the best WatchItem."""
    asin = _extract_asin(url) or _extract_asin(description)
    if asin:
        for item in watch_items:
            if item.amazon_asin and item.amazon_asin.upper() == asin:
                return item

    combined = f"{title} {description}".lower()
    best_item: Optional[WatchItem] = None
    best_score = 0

    for item in watch_items:
        score = 0
        if item.model_number and item.model_number.lower() in combined:
            score += 5
        if item.brand and item.brand.lower() in combined:
            score += 2
        tokens = [
            tok.lower()
            for tok in re.findall(r"[a-z0-9\-]{3,}", item.effective_query())
        ]
        for tok in tokens:
            if tok in combined:
                score += 1
        if item.must_include and not all(m.lower() in combined for m in item.must_include):
            continue
        if score > best_score and score >= 2:
            best_score = score
            best_item = item

    return best_item


def _record_ingested_listing(
    *,
    store: BuyHistoryStore,
    learner: JunkLearner,
    watch_item: Optional[WatchItem],
    platform: str,
    listing_id: str,
    title: str,
    description: str,
    price: Optional[float],
    url: str,
    location: str = "",
    seller: str = "",
    raw: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    watch_id = watch_item.id if watch_item else "unmatched"
    benchmark = watch_item.benchmark_price() if watch_item else None
    pred = learner.predict(
        {
            "platform": platform,
            "title": title,
            "description": description,
            "price": price,
            "seller": seller,
        },
        benchmark_price=benchmark,
    )
    landed = round(float(price), 2) if price is not None else None
    deal_score = 0.0
    if landed is not None and benchmark and benchmark > 0:
        deal_score = round(((benchmark - landed) / benchmark) * 100.0, 2)
    initial_status = "hidden" if pred.tier == "auto_hide" else "new"

    effective_status = store.upsert_listing(
        platform=platform,
        listing_id=listing_id,
        watch_id=watch_id,
        title=title,
        description=description,
        price=landed,
        shipping=0.0,
        landed_cost=landed,
        seller=seller,
        location=location,
        url=url,
        relevance_score=1.0 if watch_item else 0.3,
        junk_prob=pred.probability,
        junk_reasons=pred.reasons,
        deal_score=deal_score,
        status=initial_status,
        raw=raw,
    )
    if landed is not None and watch_item is not None and effective_status != "hidden":
        store.record_snapshot(
            watch_id=watch_item.id,
            platform=platform,
            prices=[landed],
        )
    return {
        "platform": platform,
        "listing_id": listing_id,
        "watch_id": watch_id,
        "title": title,
        "price": landed,
        "status": effective_status,
        "junk_prob": pred.probability,
    }


def ingest_ccc_rss_xml(
    xml_text: str,
    *,
    store: BuyHistoryStore,
    watch_items: Sequence[WatchItem],
    learner: Optional[JunkLearner] = None,
) -> List[Dict[str, Any]]:
    """Parse CamelCamelCamel RSS feed XML into Amazon/CCC listings."""
    active_learner = learner or JunkLearner()
    root = ET.fromstring(xml_text)
    ingested: List[Dict[str, Any]] = []

    for item_el in root.findall(".//item"):
        title = _clean_html(item_el.findtext("title") or "")
        link = (item_el.findtext("link") or "").strip()
        desc = _clean_html(item_el.findtext("description") or "")
        guid = (item_el.findtext("guid") or link or title).strip()
        asin = _extract_asin(link) or _extract_asin(desc)
        price = _first_price(title) or _first_price(desc)
        matched = match_watch_item(
            title=title, description=desc, url=link, watch_items=watch_items
        )
        listing_id = f"ccc_{asin}" if asin else f"ccc_{abs(hash(guid))}"
        rec = _record_ingested_listing(
            store=store,
            learner=active_learner,
            watch_item=matched,
            platform="amazon",
            listing_id=listing_id,
            title=title or f"Amazon ASIN {asin or 'Item'}",
            description=desc,
            price=price,
            url=link or (f"https://camelcamelcamel.com/product/{asin}" if asin else ""),
            seller="Amazon / CCC",
            raw={"asin": asin, "source": "ccc_rss"},
        )
        ingested.append(rec)
    return ingested


def fetch_ccc_rss(
    rss_source: str,
    *,
    store: BuyHistoryStore,
    watch_items: Sequence[WatchItem],
    learner: Optional[JunkLearner] = None,
    timeout_sec: float = 12.0,
) -> List[Dict[str, Any]]:
    """Load CamelCamelCamel RSS from a local XML file or HTTP URL."""
    maybe_path = Path(rss_source).expanduser()
    if maybe_path.is_file():
        xml_text = maybe_path.read_text(encoding="utf-8", errors="replace")
    else:
        req = urllib.request.Request(
            rss_source,
            headers={"User-Agent": "local-sales-posting-tool/1.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            xml_text = resp.read().decode("utf-8", errors="replace")
    return ingest_ccc_rss_xml(
        xml_text, store=store, watch_items=watch_items, learner=learner
    )


def _extract_email_body(msg: Message) -> str:
    parts: List[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype in {"text/plain", "text/html"}:
                try:
                    raw = part.get_content()
                except Exception:
                    payload = part.get_payload(decode=True) or b""
                    raw = payload.decode("utf-8", errors="replace")
                text = _clean_html(str(raw)) if ctype == "text/html" else str(raw)
                parts.append(text)
    else:
        try:
            raw = msg.get_content()
        except Exception:
            payload = msg.get_payload(decode=True) or b""
            raw = payload.decode("utf-8", errors="replace")
        text = _clean_html(str(raw)) if msg.get_content_type() == "text/html" else str(raw)
        parts.append(text)
    return "\n".join(parts)


def parse_alert_email_message(
    msg: Message,
    *,
    store: BuyHistoryStore,
    watch_items: Sequence[WatchItem],
    learner: Optional[JunkLearner] = None,
) -> List[Dict[str, Any]]:
    """Detect platform (CamelCamelCamel / Craigslist / Freecycle / Trash Nothing) and ingest listings."""
    active_learner = learner or JunkLearner()
    subject = str(msg.get("Subject") or "").strip()
    sender = str(msg.get("From") or "").strip().lower()
    body = _extract_email_body(msg)
    full = f"{subject}\n{sender}\n{body}"
    urls = _URL_RE.findall(full)

    results: List[Dict[str, Any]] = []

    if "camelcamelcamel" in sender or "camelcamelcamel.com" in full.lower():
        ccc_url = next(
            (u for u in urls if "camelcamelcamel.com" in u.lower() or "amazon.com" in u.lower()),
            "",
        )
        asin = _extract_asin(ccc_url) or _extract_asin(full)
        price = _first_price(subject) or _first_price(body)
        title = re.sub(r"^Price drop alert:\s*", "", subject, flags=re.IGNORECASE).strip()
        matched = match_watch_item(
            title=title, description=body, url=ccc_url, watch_items=watch_items
        )
        listing_id = f"ccc_email_{asin}" if asin else f"ccc_email_{abs(hash(subject + ccc_url))}"
        results.append(
            _record_ingested_listing(
                store=store,
                learner=active_learner,
                watch_item=matched,
                platform="amazon",
                listing_id=listing_id,
                title=title or "CamelCamelCamel Alert",
                description=body[:400],
                price=price,
                url=ccc_url or (f"https://camelcamelcamel.com/product/{asin}" if asin else ""),
                seller="Amazon / CCC",
                raw={"source": "ccc_email", "asin": asin},
            )
        )
        return results

    if "craigslist" in sender or "craigslist.org" in full.lower():
        cl_urls = [u for u in urls if "craigslist.org" in u.lower() and ".html" in u.lower()]
        if not cl_urls:
            cl_urls = [u for u in urls if "craigslist.org" in u.lower()]
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if cl_urls:
            for idx, link in enumerate(cl_urls[:25]):
                # Try to pair the URL with the preceding/matching text line
                snippet = next((l for l in lines if link in l or "$" in l), subject)
                for l_idx, line in enumerate(lines):
                    if link in line:
                        snippet = lines[l_idx - 1] if l_idx > 0 and "$" in lines[l_idx - 1] else line
                        break
                price = _first_price(snippet) or _first_price(subject)
                title = re.sub(r"https?://\S+", "", snippet).strip(" -|•") or subject
                m_id = re.search(r"/(\d+)\.html", link)
                listing_id = f"cl_{m_id.group(1)}" if m_id else f"cl_{abs(hash(link))}"
                matched = match_watch_item(
                    title=title, description=body, url=link, watch_items=watch_items
                )
                results.append(
                    _record_ingested_listing(
                        store=store,
                        learner=active_learner,
                        watch_item=matched,
                        platform="craigslist",
                        listing_id=listing_id,
                        title=title,
                        description=snippet[:400],
                        price=price,
                        url=link,
                        location="Arlington / DC Area",
                        raw={"source": "craigslist_email", "idx": idx},
                    )
                )
            return results

    if (
        "freecycle" in sender
        or "freecycle.org" in full.lower()
        or "trashnothing" in sender
        or "trashnothing.com" in full.lower()
    ):
        fc_url = next(
            (u for u in urls if "freecycle.org" in u.lower() or "trashnothing.com" in u.lower()),
            "https://www.freecycle.org/town/ArlingtonVA",
        )
        title = re.sub(r"^\[?OFFER\]?\s*[:\-]?\s*", "", subject, flags=re.IGNORECASE).strip()
        m_id = re.search(r"/posts?/(\d+)", fc_url)
        listing_id = f"fc_{m_id.group(1)}" if m_id else f"fc_{abs(hash(title + fc_url))}"
        matched = match_watch_item(
            title=title, description=body, url=fc_url, watch_items=watch_items
        )
        results.append(
            _record_ingested_listing(
                store=store,
                learner=active_learner,
                watch_item=matched,
                platform="freecycle",
                listing_id=listing_id,
                title=title or "Freecycle Offer",
                description=body[:400],
                price=0.0,
                url=fc_url,
                location="Arlington, VA",
                raw={"source": "freecycle_email"},
            )
        )
        return results

    return results


def ingest_email_files(
    paths: Sequence[Path],
    *,
    store: BuyHistoryStore,
    watch_items: Sequence[WatchItem],
    learner: Optional[JunkLearner] = None,
) -> List[Dict[str, Any]]:
    """Ingest one or more .eml files, .mbox archives, or directories of emails."""
    active_learner = learner or JunkLearner()
    all_ingested: List[Dict[str, Any]] = []

    email_files: List[Path] = []
    for raw_p in paths:
        p = Path(raw_p).expanduser().resolve()
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in {".eml", ".mbox"}:
                    email_files.append(child)
        elif p.is_file():
            email_files.append(p)

    for ef in email_files:
        if ef.suffix.lower() == ".mbox":
            mbox = mailbox.mbox(str(ef))
            try:
                for m in mbox:
                    msg = email.message_from_bytes(
                        m.as_bytes(), policy=policy.default
                    )
                    all_ingested.extend(
                        parse_alert_email_message(
                            msg,
                            store=store,
                            watch_items=watch_items,
                            learner=active_learner,
                        )
                    )
            finally:
                mbox.close()
        else:
            msg = email.message_from_bytes(ef.read_bytes(), policy=policy.default)
            all_ingested.extend(
                parse_alert_email_message(
                    msg,
                    store=store,
                    watch_items=watch_items,
                    learner=active_learner,
                )
            )
    return all_ingested


def ingest_imap_folder(
    *,
    host: str,
    username: str,
    password: str,
    folder: str = "INBOX",
    search_criteria: str = "UNSEEN",
    port: int = 993,
    store: BuyHistoryStore,
    watch_items: Sequence[WatchItem],
    learner: Optional[JunkLearner] = None,
) -> List[Dict[str, Any]]:
    """Poll an IMAP mailbox folder (e.g., dedicated Gmail label) using stdlib imaplib."""
    active_learner = learner or JunkLearner()
    ingested: List[Dict[str, Any]] = []
    with imaplib.IMAP4_SSL(host, port) as client:
        client.login(username, password)
        status, _ = client.select(folder, readonly=True)
        if status != "OK":
            raise RuntimeError(f"Could not select IMAP folder '{folder}'")
        status, data = client.search(None, search_criteria)
        if status != "OK" or not data or not data[0]:
            return ingested
        for num in data[0].split():
            st, msg_data = client.fetch(num, "(RFC822)")
            if st != "OK" or not msg_data:
                continue
            for item in msg_data:
                if isinstance(item, tuple) and len(item) >= 2:
                    msg = email.message_from_bytes(item[1], policy=policy.default)
                    ingested.extend(
                        parse_alert_email_message(
                            msg,
                            store=store,
                            watch_items=watch_items,
                            learner=active_learner,
                        )
                    )
    return ingested


def ingest_zaps_and_captures(
    json_path: Path,
    *,
    store: BuyHistoryStore,
    watch_items: Sequence[WatchItem],
    learner: Optional[JunkLearner] = None,
) -> Dict[str, Any]:
    """Import zapped/restored feedback + captured marketplace listings from userscript or digest."""
    resolved = Path(json_path).expanduser().resolve()
    payload = json.loads(resolved.read_text(encoding="utf-8"))
    active_learner = learner or JunkLearner()

    zap_count = 0
    keep_count = 0
    capture_count = 0

    raw_zaps = payload.get("zaps") or payload.get("feedback") or []
    for entry in raw_zaps:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "junk").lower()
        if label not in {"junk", "keep"}:
            label = "junk"
        platform = str(entry.get("platform") or "facebook").lower()
        listing_id = str(entry.get("listing_id") or entry.get("id") or "")
        title = str(entry.get("title") or "Zapped Listing")
        if not listing_id:
            listing_id = f"zap_{abs(hash(platform + title))}"
        price_val = _extract_numeric_or_none(entry.get("price"))
        store.add_zap_feedback(
            platform=platform,
            listing_id=listing_id,
            title=title,
            description=str(entry.get("description") or entry.get("fullText") or ""),
            price=price_val,
            seller=str(entry.get("seller") or ""),
            benchmark_price=_extract_numeric_or_none(entry.get("benchmark_price")),
            label=label,
            reason_tag=str(entry.get("reason") or entry.get("reason_tag") or ""),
        )
        if label == "junk":
            zap_count += 1
        else:
            keep_count += 1

    raw_captures = payload.get("captures") or payload.get("listings") or []
    for entry in raw_captures:
        if not isinstance(entry, dict):
            continue
        platform = str(entry.get("platform") or "facebook").lower()
        title = str(entry.get("title") or "").strip()
        if not title:
            continue
        desc = str(entry.get("description") or entry.get("fullText") or "").strip()
        url = str(entry.get("url") or "").strip()
        listing_id = str(entry.get("listing_id") or entry.get("id") or f"cap_{abs(hash(platform + title + url))}")
        price_val = _extract_numeric_or_none(entry.get("price"))
        matched = None
        if entry.get("watch_id"):
            matched = next((w for w in watch_items if w.id == entry["watch_id"]), None)
        if matched is None:
            matched = match_watch_item(
                title=title, description=desc, url=url, watch_items=watch_items
            )
        _record_ingested_listing(
            store=store,
            learner=active_learner,
            watch_item=matched,
            platform=platform,
            listing_id=listing_id,
            title=title,
            description=desc,
            price=price_val,
            url=url,
            location=str(entry.get("location") or ""),
            seller=str(entry.get("seller") or ""),
            raw=entry,
        )
        capture_count += 1

    # Retrain learner immediately after ingesting feedback
    active_learner.fit(store.list_zap_feedback())
    return {
        "zaps_imported": zap_count,
        "keeps_imported": keep_count,
        "captures_imported": capture_count,
        "learner_junk_samples": active_learner.junk_count,
        "learner_keep_samples": active_learner.keep_count,
    }


def _extract_numeric_or_none(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if str(val).strip().lower() in {"free", "gratis"}:
        return 0.0
    return _first_price(str(val)) or (
        float(val) if re.fullmatch(r"\d+(?:\.\d+)?", str(val).strip()) else None
    )
