from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.normalizer import VariantSignature, barcode_variants, extract_variant_signature

ANOMALY_DROP_THRESHOLD = 0.30  # >30% cheaper than our official price triggers Price Match Guard

ELIGIBILITY_HOLD_PATH = Path(__file__).resolve().parent.parent / "overrides" / "eligibility-hold.json"


def _load_eligibility_hold() -> dict[str, Any]:
    """Internal eligibility hold (overrides/eligibility-hold.json). Missing/invalid file = no holds."""
    try:
        with ELIGIBILITY_HOLD_PATH.open(encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _is_held(offer: dict[str, Any], hold: dict[str, Any]) -> bool:
    if not hold:
        return False
    store = str(offer.get("store_id") or offer.get("store_name") or "").strip().lower()
    store_name = str(offer.get("store_name") or "").strip().lower()
    url = str(offer.get("url") or "").strip()
    linked_sku = str(offer.get("our_sku") or "").strip().upper()
    status = str(offer.get("importer_status") or "").strip().lower()
    for entry in hold.get("held_urls") or []:
        wanted_sku = str(entry.get("our_sku") or "").strip().upper()
        if wanted_sku and linked_sku != wanted_sku:
            continue
        if (
            str(entry.get("store", "")).strip().lower() in (store, store_name)
            and str(entry.get("url", "")).strip() == url
        ):
            return True
    for rule in hold.get("rules") or []:
        if str(rule.get("store", "")).strip().lower() not in (store, store_name):
            continue
        wanted = str(rule.get("importer_status", "")).strip().lower()
        if wanted and status != wanted:
            continue
        whitelist_key = str(rule.get("unless_url_in") or "").strip()
        whitelist = {str(u).strip() for u in (hold.get(whitelist_key) or [])} if whitelist_key else set()
        if url and url in whitelist:
            continue
        return True
    return False




_ELIGIBILITY_HOLD = _load_eligibility_hold()


def match_catalog_to_competitors(
    base_products: list[dict[str, Any]],
    competitor_offers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    indexed_offers: list[tuple[dict[str, Any], VariantSignature, set[str], str]] = []
    for offer in competitor_offers:
        if offer.get("importer_status") == "parallel":
            continue
        if _is_held(offer, _ELIGIBILITY_HOLD):
            continue
        if float(offer.get("price", 0)) <= 0:
            continue
        sig = extract_variant_signature(offer.get("title", ""))
        bc_set: set[str] = set()
        for bc in offer.get("barcodes") or []:
            bc_set.update(barcode_variants(bc))
        linked_sku = str(offer.get("our_sku") or "").strip().upper()
        indexed_offers.append((offer, sig, bc_set, linked_sku))

    enriched: list[dict[str, Any]] = []

    for prod in base_products:
        our_price = float(prod.get("our_price", 0))
        if our_price <= 0:
            continue

        prod_sku = str(prod.get("sku") or "").strip().upper()
        prod_sig = extract_variant_signature(prod.get("name", ""), prod.get("brand", ""))
        prod_barcodes: set[str] = set()
        for bc in prod.get("barcodes") or []:
            prod_barcodes.update(barcode_variants(bc))

        best_per_store: dict[str, dict[str, Any]] = {}

        for offer, offer_sig, offer_barcodes, linked_sku in indexed_offers:
            match_type, score = _evaluate_match(
                prod_sku, prod_sig, prod_barcodes, linked_sku, offer_sig, offer_barcodes
            )
            if not match_type:
                continue

            comp_price = float(offer["price"])
            diff_ils = round(comp_price - our_price, 2)
            diff_pct = round(((comp_price - our_price) / our_price) * 100, 1)
            drop_ratio = (our_price - comp_price) / our_price

            anomaly_flag = drop_ratio > ANOMALY_DROP_THRESHOLD
            importer_status = offer.get("importer_status", "unverified")
            needs_seller_check = importer_status != "official" or anomaly_flag

            is_approved_match = (
                importer_status == "official"
                and not anomaly_flag
                and bool(offer.get("in_stock", True))
            )

            entry = {
                "store_id": offer["store_id"],
                "store_name": offer["store_name"],
                "title": offer["title"],
                "price": comp_price,
                "url": offer["url"],
                "in_stock": bool(offer.get("in_stock", True)),
                "stock_label": "במלאי" if offer.get("in_stock", True) else "אין במלאי אצל המתחרה",
                "importer_status": importer_status,
                "importer_label": "יבואן רשמי" if importer_status == "official" else "לבדיקת מוכר (יבואן לא ודאי)",
                "anomaly_flag": anomaly_flag,
                "anomaly_warning": (
                    "⚠️ פער חריג — יש לוודא התאמת דגם/חבילה בקישור" if anomaly_flag else ""
                ),
                "needs_seller_check": needs_seller_check,
                "is_approved_match": is_approved_match,
                "diff_ils": diff_ils,
                "diff_pct": diff_pct,
                "match_type": match_type,
                "match_score": round(score, 2),
                "scraped_at": offer.get("scraped_at", ""),
            }

            store_id = offer["store_id"]
            prev = best_per_store.get(store_id)
            if prev is None or (entry["match_score"], -entry["price"]) > (prev["match_score"], -prev["price"]):
                best_per_store[store_id] = entry

        matched_offers = sorted(best_per_store.values(), key=lambda x: x["price"])

        # Highlight the lowest in-stock non-anomaly offer (including 'unverified' with clear seller-check badge)
        in_stock_candidates = [
            o for o in matched_offers if o["in_stock"] and not o["anomaly_flag"]
        ]
        non_anomaly_any_stock = [o for o in matched_offers if not o["anomaly_flag"]]

        best_in_stock = in_stock_candidates[0] if in_stock_candidates else None
        cheapest_overall = (
            non_anomaly_any_stock[0]
            if non_anomaly_any_stock
            else (matched_offers[0] if matched_offers else None)
        )

        enriched.append(
            {
                "id": prod["id"],
                "name": prod["name"],
                "brand": prod.get("brand", ""),
                "sku": prod.get("sku", ""),
                "barcodes": prod.get("barcodes", []),
                "our_price": our_price,
                "regular_price": prod.get("regular_price"),
                "is_on_sale": bool(prod.get("is_on_sale", False)),
                "source_name": prod.get("source_name", ""),
                "source_url": prod.get("source_url", ""),
                "secondary_sources": prod.get("secondary_sources", []),
                "best_in_stock_match": best_in_stock,
                "cheapest_overall": cheapest_overall,
                "competitors": matched_offers,
            }
        )

    return enriched


def _evaluate_match(
    prod_sku: str,
    prod_sig: VariantSignature,
    prod_barcodes: set[str],
    linked_sku: str,
    offer_sig: VariantSignature,
    offer_barcodes: set[str],
) -> tuple[str, float]:
    """Return (match_type, score) or ('', 0.0) if rejected by Price Match Guard."""
    # Explicit Sheet linkage must never fall through to fuzzy matching for
    # another SKU, including a different color or bundle with similar words.
    if linked_sku:
        return ("sku_exact", 1.0) if prod_sku and prod_sku == linked_sku else ("", 0.0)

    if prod_barcodes and offer_barcodes and (prod_barcodes & offer_barcodes):
        return ("barcode", 1.0)

    if prod_sig.brand and offer_sig.brand and prod_sig.brand != offer_sig.brand:
        return ("", 0.0)

    if prod_sig.bundle != offer_sig.bundle:
        return ("", 0.0)

    if (
        prod_sig.storage != "unspecified"
        and offer_sig.storage != "unspecified"
        and prod_sig.storage != offer_sig.storage
    ):
        return ("", 0.0)

    if (
        prod_sig.controller != "unspecified"
        and offer_sig.controller != "unspecified"
        and prod_sig.controller != offer_sig.controller
    ):
        return ("", 0.0)

    if not prod_sig.model_tokens or not offer_sig.model_tokens:
        return ("", 0.0)

    prod_nums = {t for t in prod_sig.model_tokens if any(ch.isdigit() for ch in t)}
    offer_nums = {t for t in offer_sig.model_tokens if any(ch.isdigit() for ch in t)}
    if prod_nums != offer_nums:
        return ("", 0.0)

    intersection = prod_sig.model_tokens & offer_sig.model_tokens
    union = prod_sig.model_tokens | offer_sig.model_tokens
    jaccard = len(intersection) / len(union)
    overlap = len(intersection) / min(len(prod_sig.model_tokens), len(offer_sig.model_tokens))

    if len(intersection) >= 2 and (jaccard >= 0.70 or (overlap >= 0.90 and jaccard >= 0.60)):
        return ("variant_exact", jaccard)

    return ("", 0.0)
