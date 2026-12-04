// ==UserScript==
// @name         Desktop Marketplace Alt+Z Zapper, Junk Learner & Deal Scrubber
// @namespace    https://github.com/Freckles7911/local-sales-posting-tool
// @version      2.0.0
// @description  uBlock-style Alt+Z Element Zapper, self-learning local Naive Bayes bait/junk predictor, Sponsored/$1/Free scrubbing, and watchlist deal badges across Facebook Marketplace, Craigslist, eBay, and Freecycle.
// @author       Freckles7911
// @match        *://*.facebook.com/marketplace*
// @match        *://*.craigslist.org/*
// @match        *://*.ebay.com/sch/*
// @match        *://*.freecycle.org/*
// @downloadURL  https://raw.githubusercontent.com/Freckles7911/local-sales-posting-tool/main/userscripts/marketplace-zapper-scrubber.user.js
// @updateURL    https://raw.githubusercontent.com/Freckles7911/local-sales-posting-tool/main/userscripts/marketplace-zapper-scrubber.user.js
// @run-at       document-idle
// @grant        none
// ==/UserScript==

(function () {
  "use strict";

  const STORAGE_KEY = "lspt_zapper_v1";

  const DETECTED_PLATFORM = (() => {
    const host = window.location.hostname.toLowerCase();
    if (host.includes("facebook.com")) return "facebook";
    if (host.includes("craigslist.org")) return "craigslist";
    if (host.includes("ebay.com")) return "ebay";
    if (host.includes("freecycle.org")) return "freecycle";
    return null;
  })();

  if (!DETECTED_PLATFORM) return;

  const SEED_WEIGHTS = {
    "struct:price_is_1": 2.1,
    "struct:price_is_bait_num": 2.3,
    "struct:price_ratio_very_low": 1.6,
    "struct:has_make_offer_phrase": 2.5,
    "struct:has_accessory_phrase": 2.2,
    "tok:make": 0.5,
    "tok:offer": 0.9,
    "bg:make_offer": 1.6,
    "bg:make_me": 1.1,
    "bg:box_only": 2.1,
    "bg:empty_box": 2.4,
    "bg:for_parts": 2.3,
    "bg:parts_only": 2.3,
    "bg:not_working": 1.9,
    "bg:cable_only": 1.8,
    "bg:charger_only": 1.8,
    "bg:case_only": 1.8,
    "bg:pm_for": 1.4,
    "bg:dm_for": 1.4,
    "bg:compatible_with": 1.4,
    "tok:sponsored": 2.0,
  };

  const MAKE_OFFER_PHRASES = [
    "make me an offer",
    "make an offer",
    "make offer",
    "best offer",
    "pm for price",
    "dm for price",
    "message for price",
    "text for price",
    "price in description",
    "read description for price",
    "not actually free",
    "not free",
    "obo",
    "taking offers",
    "serious inquiries",
    "price is not $1",
    "ask for price",
  ];

  const ACCESSORY_PHRASES = [
    "box only",
    "empty box",
    "original box only",
    "for parts",
    "parts only",
    "not working",
    "broken",
    "manual only",
    "cable only",
    "charger only",
    "case only",
    "replacement only",
    "compatible with",
    "shell only",
    "read carefully",
    "salvage",
  ];

  const BAIT_NUMBERS = new Set([123, 1234, 12345, 9999, 99999, 111, 1111]);

  const defaultState = {
    settings: {
      blockAds: true,
      blockOneDollar: true,
      blockFree: true,
      blockBaitNumbers: true,
      enableLearner: true,
    },
    customBlocklist: [],
    hiddenItems: {},
    caughtItems: {},
    feedbackLog: [],
    benchmarks: [],
    capturedListings: {},
    model: {
      version: 1,
      bias: -1.2,
      junk_count: 0,
      keep_count: 0,
      suspect_threshold: 0.55,
      auto_hide_threshold: 0.85,
      min_auto_hide_samples: 5,
      feature_weights: { ...SEED_WEIGHTS },
    },
  };

  let state = loadState();
  let zapperActive = false;
  let hoveredCard = null;
  let currentTab = "manual";

  function loadState() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return structuredClone(defaultState);
      const parsed = JSON.parse(raw);
      return {
        settings: { ...defaultState.settings, ...(parsed.settings || {}) },
        customBlocklist: Array.isArray(parsed.customBlocklist) ? parsed.customBlocklist : [],
        hiddenItems: parsed.hiddenItems || {},
        caughtItems: parsed.caughtItems || {},
        feedbackLog: Array.isArray(parsed.feedbackLog) ? parsed.feedbackLog : [],
        benchmarks: Array.isArray(parsed.benchmarks) ? parsed.benchmarks : [],
        capturedListings: parsed.capturedListings || {},
        model: {
          ...defaultState.model,
          ...(parsed.model || {}),
          feature_weights: {
            ...SEED_WEIGHTS,
            ...((parsed.model && parsed.model.feature_weights) || {}),
          },
        },
      };
    } catch (e) {
      return structuredClone(defaultState);
    }
  }

  function saveState() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
      updateBadgeCount();
    } catch (e) {
      console.warn("LSPT Zapper: could not persist state", e);
    }
  }

  function escapeHtml(str) {
    return String(str || "").replace(/[&<>"']/g, (m) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[m]));
  }

  function parsePriceNumber(priceStr) {
    if (priceStr == null) return null;
    const s = String(priceStr).trim().toLowerCase();
    if (!s) return null;
    if (s === "free" || s === "gratis") return 0;
    const m = s.match(/\$?\s*([\d,]+(?:\.\d{1,2})?)/);
    if (!m) return null;
    const val = Number(m[1].replace(/,/g, ""));
    return Number.isFinite(val) ? val : null;
  }

  function extractFeatures(item, benchmarkPrice) {
    const title = String(item.title || "").trim();
    const desc = String(item.description || item.fullText || "").trim();
    const seller = String(item.seller || "").trim().toLowerCase();
    const platform = String(item.platform || DETECTED_PLATFORM).toLowerCase();
    const priceVal = typeof item.priceNum === "number" ? item.priceNum : parsePriceNumber(item.price);

    const combined = (title + " " + desc).toLowerCase();
    const tokens = combined.match(/[a-z0-9]+(?:'[a-z0-9]+)?/g) || [];
    const feats = [];
    const seen = new Set();
    const add = (f) => {
      if (!seen.has(f)) {
        seen.add(f);
        feats.push(f);
      }
    };

    for (let i = 0; i < Math.min(tokens.length, 80); i++) {
      if (tokens[i].length >= 2) add("tok:" + tokens[i]);
    }
    for (let i = 0; i < Math.min(tokens.length - 1, 60); i++) {
      if (tokens[i].length >= 2 && tokens[i + 1].length >= 2) {
        add("bg:" + tokens[i] + "_" + tokens[i + 1]);
      }
    }

    if (priceVal !== null) {
      if (Math.abs(priceVal - 1.0) < 1e-6) add("struct:price_is_1");
      else if (priceVal === 0 && platform !== "freecycle") add("struct:price_is_0");
      if (BAIT_NUMBERS.has(priceVal)) add("struct:price_is_bait_num");
      if (benchmarkPrice && benchmarkPrice > 20 && priceVal > 0 && priceVal < benchmarkPrice * 0.2 && platform !== "freecycle") {
        add("struct:price_ratio_very_low");
      }
    }

    if (MAKE_OFFER_PHRASES.some((p) => combined.includes(p))) add("struct:has_make_offer_phrase");
    if (ACCESSORY_PHRASES.some((p) => combined.includes(p))) add("struct:has_accessory_phrase");

    const alpha = title.replace(/[^a-zA-Z]/g, "");
    const upper = title.replace(/[^A-Z]/g, "");
    if (alpha.length >= 8 && upper.length / alpha.length >= 0.8) add("struct:all_caps_title");

    if (seller) add("seller:" + seller.slice(0, 40));
    add("platform:" + platform);
    return feats;
  }

  function humanFeatureLabel(feat) {
    const map = {
      "struct:price_is_1": "price=$1",
      "struct:price_is_0": "price=$0/Free",
      "struct:price_is_bait_num": "placeholder price",
      "struct:price_ratio_very_low": "price <20% benchmark",
      "struct:has_make_offer_phrase": '"make offer / PM for price"',
      "struct:has_accessory_phrase": '"parts / box / accessory"',
      "struct:all_caps_title": "ALL CAPS",
    };
    if (map[feat]) return map[feat];
    if (feat.startsWith("tok:")) return '"' + feat.slice(4) + '"';
    if (feat.startsWith("bg:")) return '"' + feat.slice(3).replace(/_/g, " ") + '"';
    return feat;
  }

  function predictJunk(item, benchmarkPrice) {
    const model = state.model || defaultState.model;
    const weights = model.feature_weights || SEED_WEIGHTS;
    const feats = extractFeatures(item, benchmarkPrice);
    let score = Number(model.bias ?? -1.2);
    const contribs = [];

    for (const f of feats) {
      const w = Number(weights[f] || 0);
      if (w !== 0) {
        score += w;
        if (w > 0.15) contribs.push([w, `+${w.toFixed(1)} ${humanFeatureLabel(f)}`]);
      }
    }

    const prob = 1 / (1 + Math.exp(-Math.max(-30, Math.min(30, score))));
    contribs.sort((a, b) => b[0] - a[0]);
    const reasons = contribs.slice(0, 3).map((c) => c[1]);

    const junkCount = Number(model.junk_count || 0);
    const autoThresh = Number(model.auto_hide_threshold || 0.85);
    const suspectThresh = Number(model.suspect_threshold || 0.55);
    const minSamples = Number(model.min_auto_hide_samples || 5);

    let tier = "clean";
    if (prob >= autoThresh && junkCount >= minSamples) tier = "auto_hide";
    else if (prob >= suspectThresh) tier = "suspect";

    return { probability: prob, tier, reasons };
  }

  function updateLocalModelFromFeedback(item, label, benchmarkPrice) {
    const model = state.model;
    const weights = model.feature_weights;
    const feats = extractFeatures(item, benchmarkPrice);
    const delta = label === "junk" ? 0.65 : -0.75;

    for (const f of feats) {
      const prev = Number(weights[f] || 0);
      weights[f] = Math.max(-4.5, Math.min(5.0, Number((prev + delta).toFixed(3))));
    }
    if (label === "junk") model.junk_count = Number(model.junk_count || 0) + 1;
    else model.keep_count = Number(model.keep_count || 0) + 1;
  }

  function findBenchmarkMatch(item) {
    if (!state.benchmarks.length) return null;
    const text = (item.title + " " + item.fullText).toLowerCase();
    for (const b of state.benchmarks) {
      const tokens = [];
      if (b.model_number) tokens.push(String(b.model_number).toLowerCase());
      else if (b.query) {
        for (const tok of String(b.query).toLowerCase().split(/\s+/)) {
          if (tok.length >= 3) tokens.push(tok);
        }
      }
      if (tokens.length && tokens.every((t) => text.includes(t))) {
        return b;
      }
    }
    return null;
  }

  function findListingCards() {
    const cards = new Set();
    if (DETECTED_PLATFORM === "facebook") {
      document.querySelectorAll('a[href*="/marketplace/item/"]').forEach((a) => {
        let el = a;
        for (let i = 0; i < 3; i++) {
          if (el.parentElement && el.parentElement.children.length === 1) el = el.parentElement;
        }
        cards.add(el);
      });
    } else if (DETECTED_PLATFORM === "craigslist") {
      document.querySelectorAll("li.cl-search-result, li.result-row, div.cl-search-result").forEach((el) => cards.add(el));
    } else if (DETECTED_PLATFORM === "ebay") {
      document.querySelectorAll("li.s-item, li.s-card").forEach((el) => {
        if (!el.classList.contains("s-item--watch-at-corner")) cards.add(el);
      });
    } else if (DETECTED_PLATFORM === "freecycle") {
      document.querySelectorAll("article, .post-card, .fc-post, li.post").forEach((el) => cards.add(el));
    }
    return Array.from(cards);
  }

  function extractCardData(card) {
    let url = "";
    let id = "";
    let title = "";
    let price = "";
    let seller = "";

    const linkEl =
      card.tagName === "A"
        ? card
        : card.querySelector('a[href*="/marketplace/item/"], a.posting-title, a.titlestring, a.s-item__link, a[href]');
    if (linkEl) url = linkEl.href || "";

    if (DETECTED_PLATFORM === "facebook") {
      const m = url.match(/\/marketplace\/item\/(\d+)/);
      if (m) id = "fb_" + m[1];
    } else if (DETECTED_PLATFORM === "craigslist") {
      const m = url.match(/\/(\d+)\.html/);
      id = card.dataset.pid ? "cl_" + card.dataset.pid : m ? "cl_" + m[1] : "";
    } else if (DETECTED_PLATFORM === "ebay") {
      const m = url.match(/\/itm\/(\d+)/);
      id = m ? "ebay_" + m[1] : card.id || "";
    } else if (DETECTED_PLATFORM === "freecycle") {
      const m = url.match(/\/posts?\/(\d+)/);
      if (m) id = "fc_" + m[1];
      price = "FREE";
    }

    const lines = (card.innerText || "")
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);

    for (const line of lines) {
      if (!price && /^(\$[0-9,.]+|free|gratis)$/i.test(line)) {
        price = line;
      } else if (!title && line.length > 2 && !/^(\$[0-9,.]+|free|sponsored|just listed|new listing)$/i.test(line)) {
        title = line;
      }
    }

    if (!title) {
      const tEl = card.querySelector(".s-item__title, .title, .label, h3, h2");
      title = (tEl && tEl.innerText ? tEl.innerText.trim() : lines[0]) || "Listing";
    }
    if (!price) {
      const pEl = card.querySelector(".s-item__price, .priceinfo, .price");
      price = (pEl && pEl.innerText ? pEl.innerText.trim() : lines.find((l) => l.includes("$"))) || "N/A";
    }
    const sellerEl = card.querySelector(".s-item__seller-info-text");
    if (sellerEl) seller = sellerEl.innerText.trim();

    if (!id) {
      const slug = (title + "_" + price).toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 40);
      if (slug.length < 4) return null;
      id = DETECTED_PLATFORM + "_" + slug;
    }

    const imgEl = card.querySelector("img");
    return {
      platform: DETECTED_PLATFORM,
      id,
      title,
      price,
      priceNum: parsePriceNumber(price),
      seller,
      url: url || window.location.href,
      img: imgEl ? imgEl.src : "",
      fullText: lines.join(" | "),
    };
  }

  function evaluateDeterministicFilter(data, card) {
    const fullLower = data.fullText.toLowerCase();
    const priceClean = data.price.trim().toLowerCase();

    for (const kw of state.customBlocklist) {
      if (kw && fullLower.includes(kw.toLowerCase())) {
        return { blocked: true, reason: "Blocklist: " + kw };
      }
    }

    if (state.settings.blockAds) {
      if (
        /\bsponsored\b/i.test(data.fullText) ||
        /\bpromoted\b/i.test(data.fullText) ||
        card.querySelector('[aria-label="Sponsored"]') !== null
      ) {
        return { blocked: true, reason: "Sponsored Ad" };
      }
    }

    if (DETECTED_PLATFORM !== "freecycle") {
      if (state.settings.blockOneDollar && /^\$1(\.00)?$/.test(priceClean)) {
        return { blocked: true, reason: "$1 Bait Listing" };
      }
      if (state.settings.blockFree && (priceClean === "free" || /^\$0(\.00)?$/.test(priceClean))) {
        return { blocked: true, reason: "Free / $0 Bait" };
      }
      if (state.settings.blockBaitNumbers) {
        if (/^\$(123|1,?234|12,?345|9,?999|99,?999|111|1,?111)(\.00)?$/.test(priceClean)) {
          return { blocked: true, reason: "Placeholder Price (" + data.price + ")" };
        }
        if (MAKE_OFFER_PHRASES.some((p) => fullLower.includes(p))) {
          return { blocked: true, reason: "Make Offer / Price Bait" };
        }
      }
    }
    return { blocked: false, reason: "" };
  }

  function injectStyles() {
    if (document.getElementById("lspt-zapper-styles")) return;
    const style = document.createElement("style");
    style.id = "lspt-zapper-styles";
    style.textContent = `
      .lspt-hidden { display: none !important; }
      .lspt-card-host { position: relative !important; }
      .lspt-suspect { opacity: 0.65 !important; outline: 2px dashed #f59e0b !important; }
      .lspt-zapper-hover {
        outline: 3px solid #ef4444 !important;
        outline-offset: -2px !important;
        background: rgba(220, 38, 38, 0.16) !important;
        cursor: crosshair !important;
      }
      #lspt-zapper-tooltip {
        position: fixed; z-index: 2147483647; pointer-events: none;
        background: #0f172a; color: #f8fafc; border: 1px solid #ef4444;
        border-radius: 8px; padding: 6px 10px; font: 12px/1.35 system-ui, sans-serif;
        max-width: 300px; box-shadow: 0 6px 20px rgba(0,0,0,0.55); display: none;
      }
      .lspt-quick-zap {
        position: absolute; top: 6px; right: 6px; z-index: 999;
        width: 28px; height: 28px; border-radius: 50%;
        background: rgba(15, 23, 42, 0.88); color: #f87171;
        border: 1.5px solid rgba(248, 113, 113, 0.8); font-size: 15px; font-weight: bold;
        cursor: pointer; line-height: 24px; text-align: center;
      }
      .lspt-quick-zap:hover { background: #dc2626; color: #fff; }
      .lspt-badge-bar {
        display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; z-index: 998;
      }
      .lspt-pill {
        font: 600 11px/1.2 system-ui, sans-serif; padding: 3px 7px; border-radius: 999px;
      }
      .lspt-pill-deal { background: #065f46; color: #ecfdf5; border: 1px solid #10b981; }
      .lspt-pill-junk { background: #78350f; color: #fef3c7; border: 1px solid #f59e0b; }
      .lspt-pill-btn {
        background: #1e293b; color: #e2e8f0; border: 1px solid #475569;
        border-radius: 999px; padding: 2px 7px; font-size: 11px; cursor: pointer;
      }
      #lspt-bar {
        position: fixed; bottom: 14px; right: 14px; z-index: 2147483646;
        display: flex; gap: 6px; align-items: center;
        background: #0f172a; color: #f8fafc; padding: 7px 11px;
        border-radius: 999px; border: 1px solid #334155;
        box-shadow: 0 6px 20px rgba(0,0,0,0.55); font: 600 12px system-ui, sans-serif;
      }
      .lspt-bar-btn {
        background: #1e293b; color: #e2e8f0; border: 1px solid #475569;
        border-radius: 999px; padding: 5px 10px; font-size: 12px; font-weight: 600; cursor: pointer;
      }
      .lspt-bar-btn.active { background: #dc2626; color: #fff; border-color: #fca5a5; }
      #lspt-toast {
        position: fixed; bottom: 60px; right: 14px; z-index: 2147483647;
        background: #0f172a; color: #f8fafc; border: 1px solid #475569;
        border-radius: 10px; padding: 9px 12px; font: 12px system-ui, sans-serif;
        display: none; gap: 6px; align-items: center; box-shadow: 0 6px 20px rgba(0,0,0,0.55);
      }
      #lspt-toast.show { display: flex; }
      #lspt-drawer {
        position: fixed; right: 14px; bottom: 60px; width: 420px; max-width: 94vw; max-height: 76vh;
        background: #0f172a; color: #f8fafc; z-index: 2147483646;
        border: 1px solid #334155; border-radius: 14px; box-shadow: 0 12px 32px rgba(0,0,0,0.65);
        display: none; flex-direction: column; font-family: system-ui, sans-serif;
      }
      #lspt-drawer.open { display: flex; }
      .lspt-drawer-head {
        display: flex; justify-content: space-between; align-items: center;
        padding: 11px 14px; border-bottom: 1px solid #1e293b;
      }
      .lspt-tabs { display: flex; border-bottom: 1px solid #334155; }
      .lspt-tab {
        flex: 1; text-align: center; padding: 8px; font-size: 12px; font-weight: 600;
        color: #94a3b8; cursor: pointer; border-bottom: 2px solid transparent;
      }
      .lspt-tab.active { color: #38bdf8; border-bottom-color: #38bdf8; }
      .lspt-drawer-body { overflow-y: auto; padding: 10px 12px; flex: 1; font-size: 12px; }
      .lspt-row {
        display: flex; justify-content: space-between; align-items: center; gap: 8px;
        padding: 7px 0; border-bottom: 1px solid #1e293b;
      }
      .lspt-row-title { font-weight: 600; color: #f1f5f9; }
      .lspt-row-meta { color: #94a3b8; font-size: 11px; }
      .lspt-chip-wrap { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
      .lspt-chip {
        padding: 4px 9px; border-radius: 999px; font-size: 11px;
        border: 1px solid #475569; background: #1e293b; color: #94a3b8; cursor: pointer;
      }
      .lspt-chip.on { background: #065f46; color: #ecfdf5; border-color: #10b981; }
    `;
    document.head.appendChild(style);
  }

  function zapListing(data, card, reasonTag) {
    const bench = findBenchmarkMatch(data);
    const benchPrice = bench ? bench.benchmark_price : null;
    state.hiddenItems[data.id] = {
      ...data,
      reason: reasonTag || "Alt+Z Zap",
      timestamp: Date.now(),
    };
    state.feedbackLog.push({
      platform: data.platform,
      listing_id: data.id,
      title: data.title,
      description: data.fullText,
      price: data.priceNum,
      seller: data.seller,
      benchmark_price: benchPrice,
      label: "junk",
      reason_tag: reasonTag || "alt_z_zap",
      timestamp: new Date().toISOString(),
    });
    updateLocalModelFromFeedback(data, "junk", benchPrice);
    if (card) card.classList.add("lspt-hidden");
    saveState();
    showZapToast(data, card, benchPrice);
  }

  function restoreListing(id, trainKeep) {
    const item = state.hiddenItems[id] || state.caughtItems[id];
    delete state.hiddenItems[id];
    delete state.caughtItems[id];
    if (item && trainKeep) {
      const bench = findBenchmarkMatch(item);
      const benchPrice = bench ? bench.benchmark_price : null;
      state.feedbackLog.push({
        platform: item.platform || DETECTED_PLATFORM,
        listing_id: item.id,
        title: item.title,
        description: item.fullText || "",
        price: item.priceNum,
        seller: item.seller || "",
        benchmark_price: benchPrice,
        label: "keep",
        reason_tag: "restored_not_junk",
        timestamp: new Date().toISOString(),
      });
      updateLocalModelFromFeedback(item, "keep", benchPrice);
    }
    const card = document.querySelector(`[data-lspt-id="${id}"]`);
    if (card) {
      card.classList.remove("lspt-hidden", "lspt-suspect");
    }
    saveState();
  }

  function showZapToast(data, card, benchPrice) {
    const toast = document.getElementById("lspt-toast");
    if (!toast) return;
    toast.innerHTML = "";
    const txt = document.createElement("span");
    txt.textContent = `Zapped "${data.title.slice(0, 34)}"`;
    toast.appendChild(txt);

    ["Make Offer/Bait", "Parts/Box", "Spam/Ad", "Undo"].forEach((lbl) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "lspt-pill-btn";
      btn.textContent = lbl;
      btn.addEventListener("click", () => {
        if (lbl === "Undo") {
          restoreListing(data.id, false);
          if (card) card.classList.remove("lspt-hidden");
        } else {
          if (state.hiddenItems[data.id]) state.hiddenItems[data.id].reason = lbl;
          const last = state.feedbackLog[state.feedbackLog.length - 1];
          if (last && last.listing_id === data.id) last.reason_tag = lbl;
          saveState();
        }
        toast.classList.remove("show");
      });
      toast.appendChild(btn);
    });
    toast.classList.add("show");
    window.setTimeout(() => toast.classList.remove("show"), 6500);
  }

  function processFeed() {
    const cards = findListingCards();
    for (const card of cards) {
      const data = extractCardData(card);
      if (!data) continue;
      card.dataset.lsptId = data.id;

      if (state.hiddenItems[data.id]) {
        card.classList.add("lspt-hidden");
        continue;
      }

      const det = evaluateDeterministicFilter(data, card);
      if (det.blocked) {
        card.classList.add("lspt-hidden");
        if (!state.caughtItems[data.id]) {
          state.caughtItems[data.id] = { ...data, reason: det.reason, timestamp: Date.now() };
          saveState();
        }
        continue;
      }

      const bench = findBenchmarkMatch(data);
      const benchPrice = bench ? bench.benchmark_price : null;
      const pred = state.settings.enableLearner
        ? predictJunk(data, benchPrice)
        : { probability: 0, tier: "clean", reasons: [] };

      if (pred.tier === "auto_hide") {
        card.classList.add("lspt-hidden");
        if (!state.caughtItems[data.id]) {
          state.caughtItems[data.id] = {
            ...data,
            reason: `Learned Junk (${Math.round(pred.probability * 100)}%: ${pred.reasons.join(", ")})`,
            timestamp: Date.now(),
          };
          saveState();
        }
        continue;
      }

      card.classList.remove("lspt-hidden");
      card.classList.toggle("lspt-suspect", pred.tier === "suspect");

      if (!card.querySelector(".lspt-quick-zap")) {
        card.classList.add("lspt-card-host");
        const qBtn = document.createElement("button");
        qBtn.type = "button";
        qBtn.className = "lspt-quick-zap";
        qBtn.title = "Quick Zap to Vault (trains junk predictor)";
        qBtn.textContent = "✕";
        qBtn.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          zapListing(data, card, "Quick Zap");
        }, true);
        card.appendChild(qBtn);
      }

      let badgeBar = card.querySelector(".lspt-badge-bar");
      if (!badgeBar) {
        badgeBar = document.createElement("div");
        badgeBar.className = "lspt-badge-bar";
        card.appendChild(badgeBar);
      }
      badgeBar.innerHTML = "";

      if (bench && typeof data.priceNum === "number" && data.priceNum > 0 && data.priceNum < benchPrice) {
        const diff = Math.round(benchPrice - data.priceNum);
        if (diff >= 5) {
          const dealPill = document.createElement("span");
          dealPill.className = "lspt-pill lspt-pill-deal";
          dealPill.textContent = `🔥 $${diff} below avg`;
          badgeBar.appendChild(dealPill);
        }
      }

      if (pred.tier === "suspect") {
        const pct = Math.round(pred.probability * 100);
        const junkPill = document.createElement("span");
        junkPill.className = "lspt-pill lspt-pill-junk";
        junkPill.title = pred.reasons.join(" | ");
        junkPill.textContent = `⚠️ Likely Junk (${pct}%)`;
        badgeBar.appendChild(junkPill);

        const zapBtn = document.createElement("button");
        zapBtn.type = "button";
        zapBtn.className = "lspt-pill-btn";
        zapBtn.textContent = "Zap";
        zapBtn.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          zapListing(data, card, "Confirmed Suspect");
        }, true);
        badgeBar.appendChild(zapBtn);

        const keepBtn = document.createElement("button");
        keepBtn.type = "button";
        keepBtn.className = "lspt-pill-btn";
        keepBtn.textContent = "Not Junk";
        keepBtn.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          state.hiddenItems[data.id] = data; // temporary reuse for feedback helper
          restoreListing(data.id, true);
        }, true);
        badgeBar.appendChild(keepBtn);
      }
    }
  }

  function toggleZapper(force) {
    zapperActive = typeof force === "boolean" ? force : !zapperActive;
    const btn = document.getElementById("lspt-zapper-btn");
    if (btn) {
      btn.classList.toggle("active", zapperActive);
      btn.textContent = zapperActive ? "🎯 Click Listing to Zap (Esc)" : "⚡ Zapper (Alt+Z)";
    }
    if (!zapperActive) {
      if (hoveredCard) hoveredCard.classList.remove("lspt-zapper-hover");
      hoveredCard = null;
      const tip = document.getElementById("lspt-zapper-tooltip");
      if (tip) tip.style.display = "none";
    }
  }

  function updateBadgeCount() {
    const el = document.getElementById("lspt-vault-count");
    if (!el) return;
    el.textContent = String(
      Object.keys(state.hiddenItems).length + Object.keys(state.caughtItems).length
    );
  }

  function captureVisibleListings() {
    let added = 0;
    for (const card of findListingCards()) {
      if (card.classList.contains("lspt-hidden")) continue;
      const data = extractCardData(card);
      if (!data) continue;
      state.capturedListings[data.id] = {
        ...data,
        captured_at: new Date().toISOString(),
      };
      added += 1;
    }
    saveState();
    return added;
  }

  function exportZapsAndCaptures() {
    captureVisibleListings();
    const payload = {
      exported_at: new Date().toISOString(),
      source: "marketplace-zapper-scrubber",
      zaps: state.feedbackLog,
      captures: Object.values(state.capturedListings),
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "zaps_and_captures.json";
    a.click();
    URL.revokeObjectURL(a.href);
  }

  function renderDrawer() {
    const body = document.getElementById("lspt-drawer-body");
    if (!body) return;
    document.querySelectorAll(".lspt-tab").forEach((t) => {
      t.classList.toggle("active", t.dataset.tab === currentTab);
    });

    if (currentTab === "settings") {
      body.innerHTML = "";
      const chipWrap = document.createElement("div");
      chipWrap.className = "lspt-chip-wrap";
      [
        ["blockAds", "🚫 Sponsored"],
        ["blockOneDollar", "💲 $1 Bait"],
        ["blockFree", "🆓 Free/$0 Bait"],
        ["blockBaitNumbers", "🔢 $123 / Make Offer"],
        ["enableLearner", "🧠 Local Junk Learner"],
      ].forEach(([key, label]) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "lspt-chip " + (state.settings[key] ? "on" : "");
        chip.textContent = label;
        chip.addEventListener("click", () => {
          state.settings[key] = !state.settings[key];
          saveState();
          processFeed();
          renderDrawer();
        });
        chipWrap.appendChild(chip);
      });
      body.appendChild(chipWrap);

      const stats = document.createElement("p");
      stats.style.color = "#94a3b8";
      stats.textContent = `Learner model: ${state.model.junk_count} junk / ${state.model.keep_count} keep samples | Benchmarks loaded: ${state.benchmarks.length}`;
      body.appendChild(stats);

      const syncLabel = document.createElement("label");
      syncLabel.style.display = "block";
      syncLabel.style.marginBottom = "8px";
      syncLabel.innerHTML = "<strong>Import scrubber_sync.json:</strong> ";
      const fileIn = document.createElement("input");
      fileIn.type = "file";
      fileIn.accept = "application/json,.json";
      fileIn.addEventListener("change", async () => {
        const f = fileIn.files && fileIn.files[0];
        if (!f) return;
        try {
          const parsed = JSON.parse(await f.text());
          if (Array.isArray(parsed.benchmarks)) state.benchmarks = parsed.benchmarks;
          if (parsed.junk_model) {
            state.model = {
              ...state.model,
              ...parsed.junk_model,
              feature_weights: {
                ...SEED_WEIGHTS,
                ...(parsed.junk_model.feature_weights || {}),
              },
            };
          }
          if (parsed.hidden_ids && Array.isArray(parsed.hidden_ids[DETECTED_PLATFORM])) {
            for (const hid of parsed.hidden_ids[DETECTED_PLATFORM]) {
              if (!state.hiddenItems[hid]) {
                state.hiddenItems[hid] = { id: hid, title: "Synced Hidden", price: "", reason: "CLI Sync", timestamp: Date.now() };
              }
            }
          }
          saveState();
          processFeed();
          renderDrawer();
        } catch (err) {
          alert("Invalid scrubber_sync.json: " + err.message);
        }
      });
      syncLabel.appendChild(fileIn);
      body.appendChild(syncLabel);

      const kwWrap = document.createElement("div");
      kwWrap.style.marginTop = "8px";
      kwWrap.innerHTML = "<strong>Custom Keyword Blocklist (comma-separated):</strong>";
      const kwInput = document.createElement("input");
      kwInput.type = "text";
      kwInput.value = state.customBlocklist.join(", ");
      kwInput.style.cssText = "width:100%;margin-top:4px;padding:6px;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:6px;";
      kwInput.addEventListener("change", () => {
        state.customBlocklist = kwInput.value.split(",").map((s) => s.trim()).filter(Boolean);
        saveState();
        processFeed();
      });
      kwWrap.appendChild(kwInput);
      body.appendChild(kwWrap);
      return;
    }

    const map = currentTab === "manual" ? state.hiddenItems : state.caughtItems;
    const rows = Object.values(map).sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0));
    if (!rows.length) {
      body.innerHTML = '<p style="color:#64748b;text-align:center;padding:18px;">No listings in this tab yet.</p>';
      return;
    }
    body.innerHTML = "";
    for (const item of rows) {
      const row = document.createElement("div");
      row.className = "lspt-row";
      row.innerHTML = `
        <div style="min-width:0;flex:1;">
          <div class="lspt-row-title">${escapeHtml(item.title)}</div>
          <div class="lspt-row-meta">${escapeHtml(item.price || "")} · ${escapeHtml(item.reason || "")}</div>
        </div>
        <button type="button" class="lspt-pill-btn" data-restore="${escapeHtml(item.id)}">Restore</button>
      `;
      row.querySelector("[data-restore]").addEventListener("click", () => {
        restoreListing(item.id, true);
        renderDrawer();
      });
      body.appendChild(row);
    }
  }

  function buildUI() {
    if (document.getElementById("lspt-bar")) return;

    const tip = document.createElement("div");
    tip.id = "lspt-zapper-tooltip";
    document.body.appendChild(tip);

    const toast = document.createElement("div");
    toast.id = "lspt-toast";
    document.body.appendChild(toast);

    const bar = document.createElement("div");
    bar.id = "lspt-bar";
    bar.innerHTML = `
      <button type="button" class="lspt-bar-btn" id="lspt-zapper-btn">⚡ Zapper (Alt+Z)</button>
      <button type="button" class="lspt-bar-btn" id="lspt-capture-btn">📥 Capture</button>
      <button type="button" class="lspt-bar-btn" id="lspt-export-btn">💾 Export JSON</button>
      <button type="button" class="lspt-bar-btn" id="lspt-vault-btn">🗂️ Vault (<span id="lspt-vault-count">0</span>)</button>
    `;
    document.body.appendChild(bar);

    const drawer = document.createElement("div");
    drawer.id = "lspt-drawer";
    drawer.innerHTML = `
      <div class="lspt-drawer-head">
        <strong>🛡️ Desktop Zapper & Vault (${escapeHtml(DETECTED_PLATFORM)})</strong>
        <button type="button" class="lspt-pill-btn" id="lspt-close-drawer">Close ✕</button>
      </div>
      <div class="lspt-tabs">
        <div class="lspt-tab active" data-tab="manual">Zapped</div>
        <div class="lspt-tab" data-tab="caught">Auto-Caught</div>
        <div class="lspt-tab" data-tab="settings">Model & Sync</div>
      </div>
      <div class="lspt-drawer-body" id="lspt-drawer-body"></div>
    `;
    document.body.appendChild(drawer);

    document.getElementById("lspt-zapper-btn").addEventListener("click", () => toggleZapper());
    document.getElementById("lspt-capture-btn").addEventListener("click", () => {
      const count = captureVisibleListings();
      alert(`Captured ${count} visible ${DETECTED_PLATFORM} listing(s). Click Export JSON to feed watch ingest.`);
    });
    document.getElementById("lspt-export-btn").addEventListener("click", exportZapsAndCaptures);
    document.getElementById("lspt-vault-btn").addEventListener("click", () => {
      drawer.classList.toggle("open");
      renderDrawer();
    });
    document.getElementById("lspt-close-drawer").addEventListener("click", () => drawer.classList.remove("open"));
    drawer.querySelectorAll(".lspt-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        currentTab = tab.dataset.tab;
        renderDrawer();
      });
    });

    document.addEventListener("keydown", (e) => {
      if (e.altKey && (e.key === "z" || e.key === "Z")) {
        e.preventDefault();
        toggleZapper();
      } else if (e.key === "Escape" && zapperActive) {
        toggleZapper(false);
      }
    });

    document.addEventListener("mousemove", (e) => {
      if (!zapperActive) return;
      if (e.target.closest("#lspt-bar, #lspt-drawer, #lspt-toast")) return;
      const candidate =
        e.target.closest("[data-lspt-id]") ||
        findListingCards().find((c) => c.contains(e.target));
      if (hoveredCard && hoveredCard !== candidate) {
        hoveredCard.classList.remove("lspt-zapper-hover");
      }
      hoveredCard = candidate || null;
      if (hoveredCard) {
        hoveredCard.classList.add("lspt-zapper-hover");
        const data = extractCardData(hoveredCard);
        if (data) {
          tip.innerHTML = `<strong>${escapeHtml(data.platform.toUpperCase())}</strong> · ${escapeHtml(data.price)}<br>${escapeHtml(data.title.slice(0, 80))}`;
          tip.style.left = Math.min(window.innerWidth - 310, e.clientX + 14) + "px";
          tip.style.top = Math.min(window.innerHeight - 70, e.clientY + 14) + "px";
          tip.style.display = "block";
        }
      } else {
        tip.style.display = "none";
      }
    });

    document.addEventListener("click", (e) => {
      if (!zapperActive) return;
      if (e.target.closest("#lspt-bar, #lspt-drawer, #lspt-toast")) return;
      e.preventDefault();
      e.stopPropagation();

      const targetCard =
        e.target.closest("[data-lspt-id]") ||
        findListingCards().find((c) => c.contains(e.target));
      if (!targetCard) return;
      const data = extractCardData(targetCard);
      if (data) {
        zapListing(data, targetCard, e.shiftKey ? "Shift+Zap (Local)" : "Alt+Z Zap");
      }
      if (hoveredCard) hoveredCard.classList.remove("lspt-zapper-hover");
      hoveredCard = null;
      tip.style.display = "none";
      // Keep zapper active if Shift held so multiple cards can be zapped rapidly
      if (!e.shiftKey) toggleZapper(false);
    }, true);

    updateBadgeCount();
  }

  function init() {
    injectStyles();
    buildUI();
    processFeed();

    let timer = null;
    const observer = new MutationObserver(() => {
      if (timer) return;
      timer = window.setTimeout(() => {
        timer = null;
        processFeed();
      }, 250);
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
