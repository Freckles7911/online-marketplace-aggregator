"""Self-contained Weekly HTML Deal Digest dashboard with SVG charts and Alt+Z Zapper."""

from __future__ import annotations

from datetime import datetime
import html as html_lib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .alerts_ingest import build_platform_search_urls
from .junk_learner import JunkLearner
from .storage import BuyHistoryStore
from .watchlist import WatchItem


def _esc(val: Any) -> str:
    return html_lib.escape(str(val if val is not None else ""), quote=True)


def _fmt_usd(val: Optional[float]) -> str:
    if val is None:
        return "—"
    if val == 0.0:
        return "FREE"
    return f"${val:,.2f}"


def build_scrubber_sync_payload(
    *,
    watch_items: Sequence[WatchItem],
    store: BuyHistoryStore,
    learner: JunkLearner,
) -> Dict[str, Any]:
    """Build scrubber_sync.json payload consumed by marketplace-zapper-scrubber.user.js."""
    benchmarks: List[Dict[str, Any]] = []
    for item in watch_items:
        if not item.enabled:
            continue
        benchmarks.append(
            {
                "id": item.id,
                "name": item.name,
                "query": item.effective_query(),
                "brand": item.brand,
                "model_number": item.model_number,
                "amazon_asin": item.amazon_asin,
                "ccc_low_price": item.ccc_low_price,
                "ccc_avg_price": item.ccc_avg_price,
                "target_price": item.target_price,
                "max_price": item.max_price,
                "benchmark_price": item.benchmark_price(),
                "must_include": item.must_include,
                "exclude_keywords": item.exclude_keywords,
            }
        )
    return {
        "schema_version": 1,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "benchmarks": benchmarks,
        "junk_model": learner.export_js_model(),
        "hidden_ids": store.get_hidden_ids(),
    }


def export_scrubber_sync(
    *,
    watch_items: Sequence[WatchItem],
    store: BuyHistoryStore,
    learner: JunkLearner,
    output_path: Path,
) -> Path:
    resolved = Path(output_path).expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    payload = build_scrubber_sync_payload(
        watch_items=watch_items, store=store, learner=learner
    )
    resolved.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return resolved


def render_price_history_svg(
    snapshots: Sequence[Dict[str, Any]],
    *,
    target_price: Optional[float] = None,
    width: int = 340,
    height: int = 92,
) -> str:
    """Render an offline inline SVG sparkline from SQLite price snapshots."""
    if not snapshots:
        return (
            '<div class="chart-empty">No price-history snapshots yet '
            "(snapshots build automatically on each weekly check).</div>"
        )

    points = [
        (
            str(s.get("captured_at") or "")[:10],
            float(s["min_landed"]),
            float(s.get("median_landed") or s["min_landed"]),
            str(s.get("platform") or ""),
        )
        for s in snapshots
        if s.get("min_landed") is not None
    ]
    if not points:
        return '<div class="chart-empty">No numeric price snapshots recorded.</div>'

    vals = [p[1] for p in points] + [p[2] for p in points]
    if target_price is not None and target_price > 0:
        vals.append(float(target_price))
    lo = min(vals)
    hi = max(vals)
    span = max(1.0, hi - lo)
    pad_x = 12
    pad_y = 14
    plot_w = width - 2 * pad_x
    plot_h = height - 2 * pad_y

    def _xy(idx: int, val: float) -> tuple[float, float]:
        x = pad_x + (plot_w * idx / max(1, len(points) - 1)) if len(points) > 1 else width / 2.0
        y = pad_y + plot_h - ((val - lo) / span) * plot_h
        return round(x, 1), round(y, 1)

    min_coords = [_xy(i, p[1]) for i, p in enumerate(points)]
    med_coords = [_xy(i, p[2]) for i, p in enumerate(points)]

    min_poly = " ".join(f"{x},{y}" for x, y in min_coords)
    med_poly = " ".join(f"{x},{y}" for x, y in med_coords)

    target_line = ""
    if target_price is not None and target_price > 0:
        _, ty = _xy(0, float(target_price))
        target_line = (
            f'<line x1="{pad_x}" y1="{ty}" x2="{width - pad_x}" y2="{ty}" '
            'stroke="#10b981" stroke-dasharray="4 3" stroke-width="1.2" />'
            f'<text x="{width - pad_x}" y="{max(10, ty - 3)}" text-anchor="end" '
            f'fill="#10b981" font-size="9">Target {_fmt_usd(target_price)}</text>'
        )

    dots = "".join(
        f'<circle cx="{x}" cy="{y}" r="2.6" fill="#38bdf8">'
        f"<title>{_esc(points[i][0])} ({_esc(points[i][3])}): min {_fmt_usd(points[i][1])}, med {_fmt_usd(points[i][2])}</title>"
        "</circle>"
        for i, (x, y) in enumerate(min_coords)
    )

    latest_date, latest_min, _, _ = points[-1]
    earliest_date = points[0][0]
    return (
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'class="sparkline-svg" role="img" aria-label="Weekly price history chart">'
        f"{target_line}"
        f'<polyline fill="none" stroke="#64748b" stroke-width="1.2" stroke-dasharray="2 2" points="{med_poly}" />'
        f'<polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="{min_poly}" />'
        f"{dots}"
        f'<text x="{pad_x}" y="{height - 2}" fill="#94a3b8" font-size="9">{_esc(earliest_date)}</text>'
        f'<text x="{width - pad_x}" y="{height - 2}" text-anchor="end" fill="#e2e8f0" font-size="9">'
        f'Latest min: {_fmt_usd(latest_min)} ({_esc(latest_date)})</text>'
        "</svg>"
    )


def generate_deal_digest(
    *,
    watch_items: Sequence[WatchItem],
    store: BuyHistoryStore,
    learner: JunkLearner,
    output_path: Path,
    title: str = "Weekly Buy Deal Digest",
) -> Path:
    """Render self-contained deal_digest.html with cross-platform tables, SVG charts & Alt+Z zapper."""
    resolved = Path(output_path).expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    top_deals: List[Dict[str, Any]] = []
    sections_html: List[str] = []

    for item in watch_items:
        if not item.enabled:
            continue
        listings = store.get_listings_for_watch(item.id, include_hidden=False)
        snapshots = store.get_snapshots(item.id, limit=26)
        urls = build_platform_search_urls(item)
        benchmark = item.benchmark_price()

        by_platform: Dict[str, List[Dict[str, Any]]] = {}
        for row in listings:
            by_platform.setdefault(str(row.get("platform") or "other"), []).append(row)

        for row in listings:
            landed = row.get("landed_cost")
            is_deal = False
            if landed is not None:
                if item.target_price is not None and landed <= item.target_price:
                    is_deal = True
                elif benchmark and landed <= benchmark * 0.80:
                    is_deal = True
            if is_deal and row.get("junk_prob", 0.0) < 0.85:
                top_deals.append({**row, "watch_name": item.name, "benchmark": benchmark})

        # Cross-platform comparison summary
        plat_cells: List[str] = []
        # Amazon / CCC cell
        amz_rows = by_platform.get("amazon", [])
        amz_best = amz_rows[0]["landed_cost"] if amz_rows else None
        amz_note_parts = []
        if item.ccc_low_price is not None:
            amz_note_parts.append(f"CCC Low {_fmt_usd(item.ccc_low_price)}")
        if item.ccc_avg_price is not None:
            amz_note_parts.append(f"Avg {_fmt_usd(item.ccc_avg_price)}")
        plat_cells.append(
            f'<div class="plat-box"><div class="plat-name">Amazon / CCC</div>'
            f'<div class="plat-val">{_fmt_usd(amz_best)}</div>'
            f'<div class="plat-sub">{_esc(" · ".join(amz_note_parts) or "Track via CCC")}</div></div>'
        )

        for plat_key, plat_label in (
            ("ebay", "eBay (Anti-Junk)"),
            ("craigslist", "Craigslist"),
            ("facebook", "FB Marketplace"),
            ("freecycle", "Freecycle"),
        ):
            p_rows = [
                r for r in by_platform.get(plat_key, []) if r.get("landed_cost") is not None
            ]
            best = p_rows[0] if p_rows else None
            best_val = (
                "FREE"
                if plat_key == "freecycle" and best
                else _fmt_usd(best["landed_cost"] if best else None)
            )
            sub_txt = f"{len(by_platform.get(plat_key, []))} active" if by_platform.get(plat_key) else "Check search link"
            plat_cells.append(
                f'<div class="plat-box"><div class="plat-name">{_esc(plat_label)}</div>'
                f'<div class="plat-val">{_esc(best_val)}</div>'
                f'<div class="plat-sub">{_esc(sub_txt)}</div></div>'
            )

        # Listing rows
        rows_html: List[str] = []
        for row in listings[:25]:
            landed = row.get("landed_cost")
            price = row.get("price")
            ship = float(row.get("shipping") or 0.0)
            junk_prob = float(row.get("junk_prob") or 0.0)
            reasons = row.get("junk_reasons") or []
            is_suspect = junk_prob >= learner.suspect_threshold
            is_new = row.get("status") == "new"
            savings_badge = ""
            if landed is not None and benchmark and landed < benchmark:
                diff = benchmark - landed
                if diff >= 5:
                    savings_badge = f'<span class="badge badge-deal">Save {_fmt_usd(diff)}</span>'
            new_badge = '<span class="badge badge-new">NEW</span>' if is_new else ""
            suspect_badge = (
                f'<span class="badge badge-junk" title="{_esc(", ".join(reasons))}">'
                f'Likely Junk ({junk_prob:.0%}): {_esc("; ".join(reasons[:2]))}</span>'
                if is_suspect
                else ""
            )

            ship_txt = "Free ship" if ship == 0 else f"+{_fmt_usd(ship)} ship"
            price_display = "FREE" if row["platform"] == "freecycle" else _fmt_usd(landed)
            safe_url = row.get("url") or "#"
            if safe_url.strip().lower().startswith("javascript:"):
                safe_url = "#"

            rows_html.append(
                f"""
                <div class="deal-row {'suspect-row' if is_suspect else ''}"
                     data-platform="{_esc(row['platform'])}"
                     data-listing-id="{_esc(row['listing_id'])}"
                     data-title="{_esc(row['title'])}"
                     data-description="{_esc(row.get('description') or '')}"
                     data-price="{_esc(price if price is not None else '')}"
                     data-seller="{_esc(row.get('seller') or '')}"
                     data-benchmark="{_esc(benchmark if benchmark is not None else '')}">
                  <div class="deal-main">
                    <div class="deal-title-line">
                      <span class="plat-pill plat-{_esc(row['platform'])}">{_esc(row['platform'].upper())}</span>
                      {new_badge}
                      {savings_badge}
                      <a href="{_esc(safe_url)}" target="_blank" rel="noopener noreferrer" class="deal-link">{_esc(row['title'])}</a>
                    </div>
                    <div class="deal-meta">
                      {_esc(row.get('condition') or 'Used')} · {_esc(row.get('seller') or row.get('location') or 'Seller')} · {ship_txt}
                      {f" · {suspect_badge}" if suspect_badge else ""}
                    </div>
                  </div>
                  <div class="deal-right">
                    <div class="deal-price">{_esc(price_display)}</div>
                    <div class="deal-actions">
                      <button type="button" class="btn-mini btn-zap" data-action="zap" title="Zap as Junk / Bait">Zap ✕</button>
                      <button type="button" class="btn-mini btn-keep" data-action="keep" title="Mark Not Junk (train keep)">Keep ✓</button>
                    </div>
                  </div>
                </div>
                """
            )

        if not rows_html:
            rows_html.append(
                '<div class="empty-note">No ingested or fetched listings yet for this item. Use the 1-click links above or run <code>watch check</code>.</div>'
            )

        ccc_chart_toggle = ""
        if urls.get("camelcamelcamel_chart"):
            ccc_chart_toggle = (
                f'<button type="button" class="btn-link btn-ccc-toggle" '
                f'data-ccc-src="{_esc(urls["camelcamelcamel_chart"])}">Show CCC Chart</button>'
                '<div class="ccc-img-slot"></div>'
            )

        link_buttons = [
            f'<a class="btn-link" href="{_esc(urls["ebay_sold"])}" target="_blank" rel="noopener noreferrer">eBay Sold Comps</a>',
            f'<a class="btn-link" href="{_esc(urls["ebay_active"])}" target="_blank" rel="noopener noreferrer">eBay Active</a>',
            f'<a class="btn-link" href="{_esc(urls["amazon"])}" target="_blank" rel="noopener noreferrer">Amazon</a>',
            f'<a class="btn-link" href="{_esc(urls["camelcamelcamel"])}" target="_blank" rel="noopener noreferrer">CamelCamelCamel</a>',
            f'<a class="btn-link" href="{_esc(urls["craigslist"])}" target="_blank" rel="noopener noreferrer">Craigslist ({_esc(item.postal_code)})</a>',
            f'<a class="btn-link" href="{_esc(urls["facebook"])}" target="_blank" rel="noopener noreferrer">FB Marketplace</a>',
            f'<a class="btn-link" href="{_esc(urls["freecycle"])}" target="_blank" rel="noopener noreferrer">Freecycle</a>',
        ]

        svg_chart = render_price_history_svg(snapshots, target_price=item.target_price)
        sections_html.append(
            f"""
            <section class="watch-card" id="watch-{_esc(item.id)}">
              <div class="watch-header">
                <div>
                  <h2>{_esc(item.name)}</h2>
                  <div class="watch-sub">
                    Query: <code>{_esc(item.effective_query())}</code>
                    · Target: <strong>{_fmt_usd(item.target_price)}</strong>
                    · Max: <strong>{_fmt_usd(item.max_price)}</strong>
                    {f" · ASIN: <code>{_esc(item.amazon_asin)}</code>" if item.amazon_asin else ""}
                  </div>
                </div>
                <div class="watch-chart-wrap">
                  {svg_chart}
                  {ccc_chart_toggle}
                </div>
              </div>

              <div class="plat-grid">{"".join(plat_cells)}</div>
              <div class="link-bar">{"".join(link_buttons)}</div>
              <div class="deal-list">{"".join(rows_html)}</div>
            </section>
            """
        )

    top_deals.sort(key=lambda d: (-float(d.get("deal_score") or 0), float(d.get("landed_cost") or 999999)))
    top_cards = "".join(
        f"""
        <div class="top-deal-chip">
          <span class="plat-pill plat-{_esc(d['platform'])}">{_esc(d['platform'].upper())}</span>
          <strong>{_fmt_usd(d.get('landed_cost'))}</strong>
          <a href="{_esc(d.get('url') or '#')}" target="_blank" rel="noopener noreferrer">{_esc(d.get('title'))}</a>
          <span class="top-deal-sub">({_esc(d['watch_name'])})</span>
        </div>
        """
        for d in top_deals[:8]
    )
    if not top_cards:
        top_cards = '<div class="empty-note">No listings currently under target price — review candidates below or adjust targets.</div>'

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{_esc(title)}</title>
<style>
  :root {{
    --bg: #0b1120;
    --panel: #111827;
    --panel2: #1e293b;
    --border: #334155;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --green: #10b981;
    --amber: #f59e0b;
    --red: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px 20px 80px;
    background: var(--bg); color: var(--text);
    font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    line-height: 1.45;
  }}
  .container {{ max-width: 1180px; margin: 0 auto; }}
  header.hero {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; padding-bottom: 16px; border-bottom: 1px solid var(--border); margin-bottom: 20px;
  }}
  .hero h1 {{ margin: 0; font-size: 24px; }}
  .hero-meta {{ color: var(--muted); font-size: 13px; }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .btn-primary {{
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    padding: 8px 12px; border-radius: 8px; font-size: 13px; font-weight: 600; cursor: pointer;
  }}
  .btn-primary:hover {{ border-color: var(--accent); }}
  .btn-primary.zapper-on {{ background: #991b1b; border-color: #f87171; color: #fff; }}
  .top-banner {{
    background: linear-gradient(135deg, #0f172a, #172554);
    border: 1px solid #1d4ed8; border-radius: 12px; padding: 14px 16px; margin-bottom: 20px;
  }}
  .top-banner h2 {{ margin: 0 0 10px; font-size: 16px; color: #93c5fd; }}
  .top-deals-grid {{ display: flex; flex-wrap: wrap; gap: 8px; }}
  .top-deal-chip {{
    background: rgba(15, 23, 42, 0.85); border: 1px solid #334155; border-radius: 8px;
    padding: 6px 10px; font-size: 13px; display: flex; align-items: center; gap: 6px;
  }}
  .top-deal-chip a {{ color: var(--text); text-decoration: none; font-weight: 600; }}
  .top-deal-chip a:hover {{ text-decoration: underline; }}
  .top-deal-sub {{ color: var(--muted); font-size: 12px; }}
  .watch-card {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
    padding: 18px; margin-bottom: 22px;
  }}
  .watch-header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; gap: 16px; margin-bottom: 14px;
  }}
  .watch-header h2 {{ margin: 0 0 4px; font-size: 19px; }}
  .watch-sub {{ color: var(--muted); font-size: 13px; }}
  .watch-chart-wrap {{ display: flex; flex-direction: column; align-items: flex-end; gap: 6px; }}
  .sparkline-svg {{ background: #0f172a; border: 1px solid var(--border); border-radius: 8px; }}
  .chart-empty {{ color: var(--muted); font-size: 12px; padding: 8px 10px; background: #0f172a; border-radius: 8px; border: 1px dashed var(--border); }}
  .plat-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 10px; margin-bottom: 12px;
  }}
  .plat-box {{
    background: #0f172a; border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px;
  }}
  .plat-name {{ font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
  .plat-val {{ font-size: 18px; font-weight: 700; margin: 2px 0; color: var(--accent); }}
  .plat-sub {{ font-size: 11px; color: var(--muted); }}
  .link-bar {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 14px; }}
  .btn-link {{
    background: var(--panel2); color: #cbd5e1; border: 1px solid var(--border);
    border-radius: 6px; padding: 5px 9px; font-size: 12px; text-decoration: none; cursor: pointer;
  }}
  .btn-link:hover {{ border-color: var(--accent); color: #fff; }}
  .deal-list {{ display: flex; flex-direction: column; gap: 8px; }}
  .deal-row {{
    display: flex; justify-content: space-between; align-items: center; gap: 12px;
    background: #0f172a; border: 1px solid #1e293b; border-radius: 10px; padding: 10px 12px;
  }}
  .deal-row.suspect-row {{ opacity: 0.68; border-color: #92400e; background: #1c1917; }}
  .deal-row.zapped-hidden {{ display: none !important; }}
  .deal-title-line {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 3px; }}
  .deal-link {{ color: var(--text); font-weight: 600; text-decoration: none; }}
  .deal-link:hover {{ text-decoration: underline; color: var(--accent); }}
  .deal-meta {{ font-size: 12px; color: var(--muted); }}
  .deal-right {{ display: flex; align-items: center; gap: 10px; flex-shrink: 0; }}
  .deal-price {{ font-size: 16px; font-weight: 700; color: #f8fafc; min-width: 70px; text-align: right; }}
  .deal-actions {{ display: flex; gap: 4px; }}
  .btn-mini {{
    background: #1e293b; color: #cbd5e1; border: 1px solid #334155;
    border-radius: 6px; padding: 4px 8px; font-size: 11px; cursor: pointer;
  }}
  .btn-zap:hover {{ background: #991b1b; color: #fff; border-color: #f87171; }}
  .btn-keep:hover {{ background: #065f46; color: #fff; border-color: #10b981; }}
  .plat-pill {{
    font-size: 10px; font-weight: 700; padding: 2px 6px; border-radius: 4px;
    background: #334155; color: #f8fafc;
  }}
  .plat-ebay {{ background: #1d4ed8; }}
  .plat-amazon {{ background: #b45309; }}
  .plat-craigslist {{ background: #6d28d9; }}
  .plat-facebook {{ background: #0369a1; }}
  .plat-freecycle {{ background: #047857; }}
  .badge {{ font-size: 10px; font-weight: 700; padding: 2px 6px; border-radius: 999px; }}
  .badge-new {{ background: #0e7490; color: #ecfeff; }}
  .badge-deal {{ background: #065f46; color: #d1fae5; }}
  .badge-junk {{ background: #78350f; color: #fef3c7; }}
  .empty-note {{ color: var(--muted); font-size: 13px; padding: 8px 0; }}
  body.zapper-active .deal-row:hover {{
    outline: 2.5px solid #ef4444 !important;
    background: rgba(127, 29, 29, 0.35) !important;
    cursor: crosshair !important;
  }}
  #zapper-toast {{
    position: fixed; bottom: 16px; right: 16px; z-index: 99999;
    background: #0f172a; border: 1px solid #475569; border-radius: 10px;
    padding: 10px 14px; font-size: 13px; display: none; gap: 8px; align-items: center;
    box-shadow: 0 8px 24px rgba(0,0,0,0.55);
  }}
  #zapper-toast.show {{ display: flex; }}
</style>
</head>
<body>
<div class="container">
  <header class="hero">
    <div>
      <h1>{_esc(title)}</h1>
      <div class="hero-meta">
        Generated {_esc(generated_at)} · Local Junk Learner: {learner.junk_count} zapped / {learner.keep_count} kept · Press <code>Alt+Z</code> to zap unwanted listings
      </div>
    </div>
    <div class="toolbar">
      <button type="button" class="btn-primary" id="toggle-zapper-btn">⚡ Zapper (Alt+Z)</button>
      <button type="button" class="btn-primary" id="export-zaps-btn">Export Feedback JSON (<span id="zap-count">0</span>)</button>
      <button type="button" class="btn-primary" id="restore-all-btn">Restore Local Zaps</button>
    </div>
  </header>

  <section class="top-banner">
    <h2>Top Deals Below Target / Benchmark</h2>
    <div class="top-deals-grid">{top_cards}</div>
  </section>

  {"".join(sections_html)}
</div>

<div id="zapper-toast"></div>

<script>
(function () {{
  const STORAGE_KEY = "lspt_digest_feedback_v1";
  let zapperActive = false;
  let feedback = loadFeedback();

  function loadFeedback() {{
    try {{
      const raw = localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : [];
    }} catch (e) {{
      return [];
    }}
  }}

  function saveFeedback() {{
    try {{
      localStorage.setItem(STORAGE_KEY, JSON.stringify(feedback));
    }} catch (e) {{}}
    document.getElementById("zap-count").textContent = String(feedback.length);
  }}

  function rowData(row) {{
    return {{
      platform: row.dataset.platform || "other",
      listing_id: row.dataset.listingId || "",
      title: row.dataset.title || "",
      description: row.dataset.description || "",
      price: row.dataset.price ? Number(row.dataset.price) : null,
      seller: row.dataset.seller || "",
      benchmark_price: row.dataset.benchmark ? Number(row.dataset.benchmark) : null,
      timestamp: new Date().toISOString()
    }};
  }}

  function applySavedZaps() {{
    const zappedSet = new Set(
      feedback.filter(f => f.label === "junk").map(f => f.platform + "::" + f.listing_id)
    );
    document.querySelectorAll(".deal-row").forEach(row => {{
      const key = row.dataset.platform + "::" + row.dataset.listingId;
      row.classList.toggle("zapped-hidden", zappedSet.has(key));
    }});
    document.getElementById("zap-count").textContent = String(feedback.length);
  }}

  function showToast(entry, row) {{
    const toast = document.getElementById("zapper-toast");
    toast.innerHTML = "";
    const msg = document.createElement("span");
    msg.textContent = "Zapped: " + entry.title.slice(0, 42);
    toast.appendChild(msg);

    ["Make Offer / Bait", "Parts / Box", "Spam", "Undo"].forEach(label => {{
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn-mini";
      btn.textContent = label;
      btn.addEventListener("click", () => {{
        if (label === "Undo") {{
          feedback = feedback.filter(
            f => !(f.platform === entry.platform && f.listing_id === entry.listing_id)
          );
          row.classList.remove("zapped-hidden");
        }} else {{
          entry.reason_tag = label;
        }}
        saveFeedback();
        toast.classList.remove("show");
      }});
      toast.appendChild(btn);
    }});
    toast.classList.add("show");
    window.setTimeout(() => toast.classList.remove("show"), 6500);
  }}

  function recordAction(row, label, reasonTag) {{
    const entry = {{ ...rowData(row), label, reason_tag: reasonTag || "" }};
    feedback = feedback.filter(
      f => !(f.platform === entry.platform && f.listing_id === entry.listing_id)
    );
    feedback.push(entry);
    if (label === "junk") {{
      row.classList.add("zapped-hidden");
      showToast(entry, row);
    }} else {{
      row.classList.remove("suspect-row");
    }}
    saveFeedback();
  }}

  function setZapper(on) {{
    zapperActive = on;
    document.body.classList.toggle("zapper-active", on);
    const btn = document.getElementById("toggle-zapper-btn");
    btn.classList.toggle("zapper-on", on);
    btn.textContent = on ? "🎯 Zapper Active (Click row · Esc)" : "⚡ Zapper (Alt+Z)";
  }}

  document.getElementById("toggle-zapper-btn").addEventListener("click", () => setZapper(!zapperActive));

  document.addEventListener("keydown", (e) => {{
    if (e.altKey && (e.key === "z" || e.key === "Z")) {{
      e.preventDefault();
      setZapper(!zapperActive);
    }} else if (e.key === "Escape" && zapperActive) {{
      setZapper(false);
    }}
  }});

  document.addEventListener("click", (e) => {{
    const zapBtn = e.target.closest("[data-action='zap']");
    if (zapBtn) {{
      const row = zapBtn.closest(".deal-row");
      if (row) recordAction(row, "junk", "digest_button");
      return;
    }}
    const keepBtn = e.target.closest("[data-action='keep']");
    if (keepBtn) {{
      const row = keepBtn.closest(".deal-row");
      if (row) recordAction(row, "keep", "digest_keep");
      return;
    }}
    const cccBtn = e.target.closest(".btn-ccc-toggle");
    if (cccBtn) {{
      const slot = cccBtn.nextElementSibling;
      if (slot && !slot.querySelector("img")) {{
        const img = document.createElement("img");
        img.src = cccBtn.dataset.cccSrc;
        img.alt = "CamelCamelCamel price history chart";
        img.style.cssText = "max-width:340px;border-radius:8px;border:1px solid #334155;margin-top:6px;";
        slot.appendChild(img);
        cccBtn.textContent = "Hide CCC Chart";
      }} else if (slot) {{
        slot.innerHTML = "";
        cccBtn.textContent = "Show CCC Chart";
      }}
      return;
    }}
    if (!zapperActive) return;
    const row = e.target.closest(".deal-row");
    if (!row) return;
    e.preventDefault();
    e.stopPropagation();
    recordAction(row, "junk", "alt_z_zapper");
  }}, true);

  document.getElementById("export-zaps-btn").addEventListener("click", () => {{
    const payload = {{
      exported_at: new Date().toISOString(),
      source: "deal_digest",
      zaps: feedback,
      captures: []
    }};
    const blob = new Blob([JSON.stringify(payload, null, 2)], {{ type: "application/json" }});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "digest_zaps.json";
    a.click();
    URL.revokeObjectURL(a.href);
  }});

  document.getElementById("restore-all-btn").addEventListener("click", () => {{
    feedback = [];
    saveFeedback();
    applySavedZaps();
  }});

  applySavedZaps();
}})();
</script>
</body>
</html>
"""
    resolved.write_text(html_doc, encoding="utf-8")
    return resolved
