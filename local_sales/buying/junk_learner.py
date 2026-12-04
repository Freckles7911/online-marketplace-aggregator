"""Local self-learning Naive Bayes + structural junk/bait predictor."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


_TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)?")

_MAKE_OFFER_PHRASES = (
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
)

_ACCESSORY_PHRASES = (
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
)

_BAIT_PRICE_NUMBERS = {123.0, 1234.0, 12345.0, 9999.0, 99999.0, 111.0, 1111.0}

# Curated seed log-odds priors so obvious bait is flagged immediately while user
# zaps/restores rapidly dominate as training examples accumulate.
DEFAULT_SEED_WEIGHTS: Dict[str, float] = {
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
}


def _human_feature_label(feat: str) -> str:
    labels = {
        "struct:price_is_1": "price=$1",
        "struct:price_is_0": "price=$0/Free",
        "struct:price_is_bait_num": "placeholder price",
        "struct:price_ratio_very_low": "price <20% of benchmark",
        "struct:has_make_offer_phrase": '"make offer / PM for price"',
        "struct:has_accessory_phrase": '"parts / box / accessory only"',
        "struct:all_caps_title": "ALL CAPS title",
    }
    if feat in labels:
        return labels[feat]
    if feat.startswith("tok:"):
        return f'"{feat[4:]}"'
    if feat.startswith("bg:"):
        return f'"{feat[3:].replace("_", " ")}"'
    if feat.startswith("seller:"):
        return f"seller:{feat[7:]}"
    if feat.startswith("platform:"):
        return f"platform:{feat[9:]}"
    return feat


def extract_listing_features(
    listing: Dict[str, Any], benchmark_price: Optional[float] = None
) -> List[str]:
    """Extract binary/categorical text and structural features for a listing."""
    title = str(listing.get("title") or "").strip()
    description = str(listing.get("description") or "").strip()
    seller = str(listing.get("seller") or "").strip().lower()
    platform = str(listing.get("platform") or "").strip().lower()
    raw_price = listing.get("price")

    price_val: Optional[float] = None
    if raw_price is not None and raw_price != "":
        try:
            price_val = float(str(raw_price).replace("$", "").replace(",", "").strip())
        except ValueError:
            price_val = None

    combined = f"{title} {description}".lower()
    tokens = _TOKEN_RE.findall(combined)

    feats: List[str] = []
    seen = set()

    def _add(feat: str) -> None:
        if feat not in seen:
            seen.add(feat)
            feats.append(feat)

    for tok in tokens[:80]:
        if len(tok) >= 2:
            _add(f"tok:{tok}")

    for i in range(max(0, len(tokens) - 1)):
        if i >= 60:
            break
        t1, t2 = tokens[i], tokens[i + 1]
        if len(t1) >= 2 and len(t2) >= 2:
            _add(f"bg:{t1}_{t2}")

    if price_val is not None:
        if abs(price_val - 1.0) < 1e-6:
            _add("struct:price_is_1")
        elif price_val == 0.0 and platform != "freecycle":
            _add("struct:price_is_0")
        if price_val in _BAIT_PRICE_NUMBERS:
            _add("struct:price_is_bait_num")
        if (
            benchmark_price is not None
            and benchmark_price > 20.0
            and 0.0 < price_val < (benchmark_price * 0.20)
            and platform != "freecycle"
        ):
            _add("struct:price_ratio_very_low")

    if any(phrase in combined for phrase in _MAKE_OFFER_PHRASES):
        _add("struct:has_make_offer_phrase")
    if any(phrase in combined for phrase in _ACCESSORY_PHRASES):
        _add("struct:has_accessory_phrase")

    alpha_chars = [c for c in title if c.isalpha()]
    if len(alpha_chars) >= 8 and sum(c.isupper() for c in alpha_chars) / len(alpha_chars) >= 0.8:
        _add("struct:all_caps_title")

    if seller:
        _add(f"seller:{seller[:40]}")
    if platform:
        _add(f"platform:{platform}")

    return feats


@dataclass
class JunkPrediction:
    probability: float
    tier: str  # "clean" | "suspect" | "auto_hide"
    reasons: List[str]
    score: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class JunkLearner:
    """Laplace-smoothed Multinomial Naive Bayes junk predictor with curated priors."""

    def __init__(
        self,
        *,
        alpha: float = 1.0,
        suspect_threshold: float = 0.55,
        auto_hide_threshold: float = 0.85,
        min_auto_hide_samples: int = 5,
    ) -> None:
        self.alpha = float(alpha)
        self.suspect_threshold = float(suspect_threshold)
        self.auto_hide_threshold = float(auto_hide_threshold)
        self.min_auto_hide_samples = int(min_auto_hide_samples)
        self.bias: float = -1.2
        self.feature_weights: Dict[str, float] = dict(DEFAULT_SEED_WEIGHTS)
        self.junk_count: int = 0
        self.keep_count: int = 0

    @staticmethod
    def _sigmoid(x: float) -> float:
        if x >= 30.0:
            return 1.0
        if x <= -30.0:
            return 0.0
        return 1.0 / (1.0 + math.exp(-x))

    def fit(self, feedback_rows: Sequence[Dict[str, Any]]) -> "JunkLearner":
        """Fit log-odds feature weights from user zap/keep feedback + seed priors."""
        junk_docs: List[List[str]] = []
        keep_docs: List[List[str]] = []

        for row in feedback_rows:
            label = str(row.get("label") or "").lower()
            if label not in {"junk", "keep"}:
                continue
            bench = row.get("benchmark_price")
            feats = extract_listing_features(
                row, benchmark_price=float(bench) if bench is not None else None
            )
            if label == "junk":
                junk_docs.append(feats)
            else:
                keep_docs.append(feats)

        self.junk_count = len(junk_docs)
        self.keep_count = len(keep_docs)

        if self.junk_count == 0 and self.keep_count == 0:
            self.bias = -1.2
            self.feature_weights = dict(DEFAULT_SEED_WEIGHTS)
            return self

        junk_counts: Dict[str, int] = {}
        keep_counts: Dict[str, int] = {}
        vocab = set(DEFAULT_SEED_WEIGHTS.keys())

        for doc in junk_docs:
            for f in doc:
                vocab.add(f)
                junk_counts[f] = junk_counts.get(f, 0) + 1
        for doc in keep_docs:
            for f in doc:
                vocab.add(f)
                keep_counts[f] = keep_counts.get(f, 0) + 1

        # Prior odds slightly conservative (-0.9 bias) unless balanced by feedback
        prior_junk = (self.junk_count + 1.0) / (self.junk_count + self.keep_count + 2.0)
        self.bias = round(math.log(prior_junk / (1.0 - prior_junk)) - 0.9, 4)

        total_junk_feats = sum(junk_counts.values())
        total_keep_feats = sum(keep_counts.values())
        denom_junk = total_junk_feats + self.alpha * max(1, len(vocab))
        denom_keep = total_keep_feats + self.alpha * max(1, len(vocab))

        weights: Dict[str, float] = {}
        # Decay seed prior influence smoothly as real examples arrive, but keep
        # structural bait cues intact unless overridden by keep examples.
        seed_decay = max(0.35, 1.0 / (1.0 + (self.junk_count + self.keep_count) / 20.0))

        for feat in vocab:
            jc = junk_counts.get(feat, 0)
            kc = keep_counts.get(feat, 0)
            nb_log_odds = math.log(
                ((jc + self.alpha) / denom_junk) / ((kc + self.alpha) / denom_keep)
            )
            seed_w = DEFAULT_SEED_WEIGHTS.get(feat, 0.0) * seed_decay
            combined_w = nb_log_odds + seed_w
            if abs(combined_w) >= 0.05:
                weights[feat] = round(combined_w, 4)

        self.feature_weights = weights
        return self

    def predict(
        self, listing: Dict[str, Any], benchmark_price: Optional[float] = None
    ) -> JunkPrediction:
        """Predict junk probability, confidence tier, and explainable top reasons."""
        feats = extract_listing_features(listing, benchmark_price=benchmark_price)
        score = self.bias
        contributions: List[Tuple[float, str]] = []

        for feat in feats:
            w = self.feature_weights.get(feat, 0.0)
            if w != 0.0:
                score += w
                if w > 0.15:
                    contributions.append((w, f"+{w:.1f} {_human_feature_label(feat)}"))

        prob = round(self._sigmoid(score), 4)
        contributions.sort(key=lambda pair: pair[0], reverse=True)
        reasons = [label for _, label in contributions[:3]]

        if (
            prob >= self.auto_hide_threshold
            and self.junk_count >= self.min_auto_hide_samples
        ):
            tier = "auto_hide"
        elif prob >= self.suspect_threshold:
            tier = "suspect"
        else:
            tier = "clean"

        return JunkPrediction(
            probability=prob,
            tier=tier,
            reasons=reasons,
            score=round(score, 4),
        )

    def export_js_model(self) -> Dict[str, Any]:
        """Export compact JSON weights for userscripts and deal_digest.html."""
        # Keep the strongest weights so exported JSON stays compact
        sorted_weights = sorted(
            self.feature_weights.items(), key=lambda kv: abs(kv[1]), reverse=True
        )[:400]
        return {
            "version": 1,
            "bias": self.bias,
            "junk_count": self.junk_count,
            "keep_count": self.keep_count,
            "suspect_threshold": self.suspect_threshold,
            "auto_hide_threshold": self.auto_hide_threshold,
            "min_auto_hide_samples": self.min_auto_hide_samples,
            "feature_weights": {k: v for k, v in sorted_weights},
        }
