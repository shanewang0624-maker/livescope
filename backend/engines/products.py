"""Read-only capture and display of public live-room product cards."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from aiohttp import web


IMAGE_HOSTS = (
    "douyinpic.com", "douyincdn.com", "byteimg.com", "ibytedtos.com",
    "pstatp.com", "jinritemai.com", "ecombdimg.com",
)
PRODUCT_KEYS = (
    "product_id", "productid", "goods_id", "goodsid", "promotion_id",
    "promotionid", "item_id", "itemid", "id",
)
NAME_KEYS = ("title", "name", "product_name", "productname", "goods_name", "goodsname", "item_name", "itemname")
PRICE_KEYS = ("min_price_str", "price_text", "price_str", "show_price", "price_desc", "sale_price_text", "price")
ORIGINAL_PRICE_KEYS = ("original_price_text", "origin_price_text", "market_price_text", "list_price_text", "regular_price_text", "regular_price", "origin_price")
IMAGE_KEYS = ("cover_url", "cover", "detail_cover", "image_url", "image", "img", "small_image", "thumbnail", "thumb_url", "product_image")
URL_KEYS = ("detail_url", "product_url", "goods_url", "share_url", "url", "schema", "short_url", "schema_url")
MAX_LIVE_PRODUCTS = 300


def _normalized_map(value):
    return {re.sub(r"[^a-z0-9]", "", str(key).lower()): item for key, item in value.items()}


def _text(value, limit=240):
    if isinstance(value, dict):
        normalized = _normalized_map(value)
        for key in ("text", "content", "value", "formatted_price", "price_text"):
            token = re.sub(r"[^a-z0-9]", "", key.lower())
            if token in normalized:
                return _text(normalized[token], limit)
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return ""
    if not isinstance(value, str):
        return ""
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit] if value else ""


def _field(mapping, keys):
    for key in keys:
        value = mapping.get(re.sub(r"[^a-z0-9]", "", key.lower()))
        text = _text(value)
        if text:
            return text
    return ""


def _identifier(mapping, keys):
    for key in keys:
        value = mapping.get(re.sub(r"[^a-z0-9]", "", key.lower()))
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            text = str(value).strip()
            if text and text.lower() not in {"none", "null", "0.0"}:
                return text[:120]
    return ""


def safe_image_url(value):
    if isinstance(value, list):
        for item in value[:5]:
            result = safe_image_url(item)
            if result:
                return result
        return ""
    if isinstance(value, dict):
        normalized = _normalized_map(value)
        for key in ("url", "uri", "src", "urllist"):
            if key in normalized:
                result = safe_image_url(normalized[key])
                if result:
                    return result
        return ""
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        trusted = any(host == suffix or host.endswith("." + suffix) for suffix in IMAGE_HOSTS)
        if parsed.scheme != "https" or not trusted or parsed.username or parsed.password or parsed.port not in (None, 443):
            return ""
        return urlunsplit(("https", parsed.netloc, parsed.path, parsed.query, ""))
    except ValueError:
        return ""


def safe_product_url(value):
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        trusted = host == "douyin.com" or host.endswith(".douyin.com") or host == "jinritemai.com" or host.endswith(".jinritemai.com")
        if parsed.scheme != "https" or not trusted or parsed.username or parsed.password or parsed.port not in (None, 443):
            return ""
        identifiers = [(key, val) for key, val in parse_qsl(parsed.query)
                       if key in {"id", "product_id", "promotion_id", "goods_id", "item_id"}
                       and re.fullmatch(r"[A-Za-z0-9_-]{1,120}", val)]
        return urlunsplit(("https", parsed.netloc, parsed.path, urlencode(identifiers), ""))
    except ValueError:
        return ""


def _looks_like_price(text):
    """True only when the text is a money amount, not a marketing banner.

    The goods card sometimes fills its price text with a coupon label such as
    "券立减10元" while the real amount sits in the numeric field. Treating that
    label as the price both hides the real value and pollutes the report, so a
    text is accepted only if nothing but digits, separators and currency marks
    remain after stripping.
    """
    if not isinstance(text, str):
        return False
    cleaned = text.strip()
    if not cleaned or not any(ch.isdigit() for ch in cleaned):
        return False
    return not re.sub(r"[\d\s.,¥￥$元起\-–—~～/]", "", cleaned)


def _api_price(mapping, original=False):
    """Numeric promotion API money is in fen; formatted text is already yuan."""
    text = _field(mapping, ORIGINAL_PRICE_KEYS if original else PRICE_KEYS[:-1])
    if text and _looks_like_price(text):
        return text
    keys = ("marketprice", "market_price", "originprice", "origin_price", "originalprice", "regularprice", "regular_price") if original else ("minprice", "min_price", "discountprice", "discount_price", "promotionprice", "promotion_price", "price")
    for key in keys:
        raw = mapping.get(key)
        if isinstance(raw, (str, int, float)) and not isinstance(raw, bool):
            try:
                amount = Decimal(str(raw)) / 100
            except (InvalidOperation, ValueError):
                continue
            if not amount.is_finite() or amount < 0:
                continue
            price = "¥" + format(amount, ".2f").rstrip("0").rstrip(".")
            maximum = next((mapping.get(candidate) for candidate in ("maxprice", "max_price") if mapping.get(candidate) is not None), None) if not original else None
            if maximum is not None:
                try:
                    maximum_amount = Decimal(str(maximum)) / 100
                    if maximum_amount.is_finite() and maximum_amount > amount:
                        price += "–¥" + format(maximum_amount, ".2f").rstrip("0").rstrip(".")
                except (InvalidOperation, ValueError):
                    pass
            return price
    fallback = _field(mapping, ORIGINAL_PRICE_KEYS if original else PRICE_KEYS)
    return fallback if _looks_like_price(fallback) else ""


def product_shapes(payloads):
    """Bounded field-name diagnostics, without response values or credentials."""
    shapes, stack = [], [(p, 0) for p in payloads[:30]]
    visited = 0
    while stack and visited < 12000 and len(shapes) < 6:
        value, depth = stack.pop()
        visited += 1
        if depth > 20:
            continue
        if isinstance(value, list):
            stack.extend((v, depth + 1) for v in value[:200])
        elif isinstance(value, dict):
            mapped = _normalized_map(value)
            if _identifier(mapped, PRODUCT_KEYS[:-1]) and _field(mapped, NAME_KEYS):
                shape = {"fields": sorted(str(k)[:60] for k in value)[:65],
                         "nested": {str(k)[:60]: sorted(str(n)[:60] for n in v)[:35]
                                    for k, v in value.items() if isinstance(v, dict)}}
                image_hosts = set()
                candidates = [mapped.get(re.sub(r"[^a-z0-9]", "", k)) for k in IMAGE_KEYS]
                for _ in range(4):
                    children = []
                    for candidate in candidates[:60]:
                        if isinstance(candidate, str):
                            try:
                                host = urlsplit(candidate).hostname
                                if host:
                                    image_hosts.add(host)
                            except ValueError:
                                pass
                        elif isinstance(candidate, dict):
                            children.extend(candidate.values())
                        elif isinstance(candidate, list):
                            children.extend(candidate[:5])
                    candidates = children
                shape["image_hosts"] = sorted(image_hosts)[:8]
                product_links = []
                for key in (*URL_KEYS, "directly_jump_url", "order_url"):
                    token = re.sub(r"[^a-z0-9]", "", key.lower())
                    candidate_url = safe_product_url(_text(mapped.get(token), 2000))
                    if not candidate_url:
                        continue
                    parsed_url = urlsplit(candidate_url)
                    link = {"field": token, "host": parsed_url.hostname or "", "path": parsed_url.path[:120]}
                    if link not in product_links:
                        product_links.append(link)
                shape["product_links"] = product_links[:8]
                if shape not in shapes:
                    shapes.append(shape)
            stack.extend((v, depth + 1) for v in list(value.values())[:300] if isinstance(v, (dict, list)))
    return shapes


def _numeric_price_class(raw):
    if isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        raw = raw.strip().replace(",", "")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", raw):
            return None
    elif not isinstance(raw, (int, float)):
        return None
    try:
        amount = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return "non_finite"
    if not amount.is_finite():
        return "non_finite"
    if amount < 0:
        return "negative"
    if amount == 0:
        return "zero"
    if amount < 100:
        return "positive_under_100"
    if amount < 1_000_000:
        return "positive_100_to_999999"
    return "positive_at_least_1000000"


def product_price_field_stats(payloads):
    """Report price-field presence and types without retaining raw values."""
    price_keys = {
        "minprice", "minpricestr", "discountprice", "promotionprice",
        "price", "pricestr", "pricetext", "showprice", "pricedesc",
        "salepricetext", "regularprice", "originprice", "marketprice",
    }
    stats = {"cards": 0, "fields": {}, "nested_price_fields": {}, "price_text_candidates": {}}
    stack = [(payload, 0) for payload in payloads[:30]]
    visited = price_scan_visited = 0
    while stack and visited < 12000:
        value, depth = stack.pop()
        visited += 1
        if depth > 20:
            continue
        if isinstance(value, list):
            stack.extend((item, depth + 1) for item in value[:200])
            continue
        if not isinstance(value, dict):
            continue
        mapped = _normalized_map(value)
        nested = mapped.get("product")
        if isinstance(nested, dict):
            mapped = {**mapped, **{k: v for k, v in _normalized_map(nested).items() if v not in (None, "")}}
        if _identifier(mapped, PRODUCT_KEYS[:-1]) and _field(mapped, NAME_KEYS):
            stats["cards"] += 1
            # Temporary bounded probe: keep the price-ish raw values of the
            # first few cards so a changed platform encoding can be diagnosed
            # (2026-11-11: prices started arriving as negative numbers).
            if len(stats.setdefault("samples", [])) < 3:
                stats["samples"].append({
                    key: (json.dumps(raw, ensure_ascii=False)[:120]
                          if isinstance(raw, (dict, list)) else str(raw)[:40])
                    for key, raw in mapped.items()
                    if key in price_keys or key in {"forcepricemodule", "priceheader", "maxprice"}
                })
            for key in price_keys.intersection(mapped):
                raw = mapped[key]
                kind = "bool" if isinstance(raw, bool) else (
                    "object" if isinstance(raw, dict) else "array" if isinstance(raw, list)
                    else "number" if isinstance(raw, (int, float)) else "text" if isinstance(raw, str)
                    else "other")
                populated = bool(raw.strip()) if isinstance(raw, str) else (
                    raw != 0 if isinstance(raw, (int, float)) and not isinstance(raw, bool)
                    else bool(raw) if isinstance(raw, (dict, list)) else False)
                field = stats["fields"].setdefault(key, {"present": 0, "populated": 0, "types": set(), "nested_keys": set()})
                field["present"] += 1
                field["populated"] += int(populated)
                field["types"].add(kind)
                price_class = _numeric_price_class(raw)
                if price_class:
                    field.setdefault("numeric_classes", {}).setdefault(price_class, 0)
                    field["numeric_classes"][price_class] += 1
                if isinstance(raw, dict):
                    field["nested_keys"].update(str(name)[:48] for name in list(raw)[:30])
            nested_stack = [(value, 0)]
            while nested_stack and price_scan_visited < 12000:
                candidate, nested_depth = nested_stack.pop()
                price_scan_visited += 1
                if nested_depth > 12:
                    continue
                if isinstance(candidate, list):
                    nested_stack.extend((child, nested_depth + 1) for child in candidate[:100]
                                         if isinstance(child, (dict, list)))
                    continue
                if not isinstance(candidate, dict):
                    continue
                for name, child in list(candidate.items())[:150]:
                    token = re.sub(r"[^a-z0-9]", "", str(name).lower())
                    if token.endswith("price") or token in {
                        "minpricestr", "maxpricestr", "pricestr", "pricetext", "showprice",
                        "pricedesc", "salepricetext", "priceheader",
                    }:
                        field = stats["nested_price_fields"].setdefault(
                            token, {"present": 0, "populated": 0, "types": set(), "numeric_classes": {}})
                        field["present"] += 1
                        field["populated"] += int(
                            bool(child.strip()) if isinstance(child, str) else bool(child))
                        kind = "bool" if isinstance(child, bool) else (
                            "object" if isinstance(child, dict) else "array" if isinstance(child, list)
                            else "number" if isinstance(child, (int, float)) else "text" if isinstance(child, str)
                            else "other")
                        field["types"].add(kind)
                        price_class = _numeric_price_class(child)
                        if price_class:
                            field["numeric_classes"].setdefault(price_class, 0)
                            field["numeric_classes"][price_class] += 1
                    if isinstance(child, str) and re.search(r"(?:[¥￥]\s*\d|\d+(?:\.\d{1,2})?\s*元)", child):
                        stats["price_text_candidates"][token] = stats["price_text_candidates"].get(token, 0) + 1
                    if isinstance(child, (dict, list)):
                        nested_stack.append((child, nested_depth + 1))
        stack.extend((child, depth + 1) for child in list(value.values())[:300] if isinstance(child, (dict, list)))
    stats["fields"] = {
        key: {"present": value["present"], "populated": value["populated"],
              "types": sorted(value["types"]),
              "numeric_classes": dict(sorted(value.get("numeric_classes", {}).items())),
              "nested_keys": sorted(value["nested_keys"])[:20]}
        for key, value in sorted(stats["fields"].items())
    }
    stats["nested_price_fields"] = {
        key: {"present": value["present"], "populated": value["populated"],
              "types": sorted(value["types"]),
              "numeric_classes": dict(sorted(value["numeric_classes"].items()))}
        for key, value in sorted(stats["nested_price_fields"].items())
    }
    stats["price_text_candidates"] = dict(sorted(stats["price_text_candidates"].items()))
    return stats


def _format_visible_price(value):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"\s+", "", value).replace(",", "").replace("，", "")
    match = re.search(
        r"(?:[¥￥](\d+(?:\.\d{1,2})?)(?:[-~～至]([¥￥]?\d+(?:\.\d{1,2})?))?(起)?|(\d+(?:\.\d{1,2})?)元)",
        text,
    )
    if not match:
        return ""
    if match.group(4):
        return f"¥{match.group(4)}"
    first, second, starting = match.group(1, 2, 3)
    price = f"¥{first}"
    if second:
        price += f"–¥{second.lstrip('¥￥')}"
    return price + ("起" if starting else "")


def extract_link_product_price(payloads, product_id, expected_product_ids=(), diagnostics=None):
    """Read a current price only from the URL's ID or its stored product IDs."""
    target_ids = set()
    for value in (product_id, *(
            expected_product_ids if isinstance(expected_product_ids, (list, tuple, set, frozenset))
            else (expected_product_ids,))):
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            target_ids.add(str(value).strip())
    if not target_ids:
        return ""
    url_id_keys = {"id", "product_id", "promotion_id", "goods_id", "item_id"}
    cards = extract_products(payloads)
    if diagnostics is not None:
        diagnostics.update(parsed_product_cards=len(cards), matched_product_cards=0,
                           matched_cards_with_price=0)
    for item in cards:
        ids = {item.get("product_id", ""), *item.get("alternate_ids", [])}
        try:
            ids.update(value for key, value in parse_qsl(urlsplit(item.get("product_url", "")).query)
                       if key in url_id_keys)
        except ValueError:
            pass
        if not target_ids.intersection(ids):
            continue
        if diagnostics is not None:
            diagnostics["matched_product_cards"] += 1
        price = _text(item.get("price"))
        if price:
            if diagnostics is not None:
                diagnostics["matched_cards_with_price"] += 1
            return price
    return ""


def extract_visible_product_price(candidates):
    """Choose an explicit, non-struck current price; ambiguous multiple prices stay blank."""
    if not isinstance(candidates, list):
        return ""
    eligible = []
    current_cues = re.compile(r"券后|到手|活动价|直播价|促销价|售价|现价|sale.?price|current.?price|discount.?price", re.I)
    old_cues = re.compile(r"原价|划线价|市场价|吊牌价|日常价|参考价|original.?price|market.?price|list.?price", re.I)
    for candidate in candidates[:100]:
        if not isinstance(candidate, dict) or candidate.get("struck"):
            continue
        labels = str(candidate.get("labels", ""))[:400]
        context = str(candidate.get("context", ""))[:200]
        if old_cues.search(labels):
            continue
        raw_price = str(candidate.get("text", ""))
        price = _format_visible_price(raw_price)
        if price:
            price_at = context.find(raw_price)
            nearby = context[max(0, price_at - 40):price_at] if price_at >= 0 else context
            if old_cues.search(nearby):
                continue
            eligible.append((bool(current_cues.search(labels) or current_cues.search(nearby)), price))
    preferred = [price for marked, price in eligible if marked]
    if preferred:
        return preferred[0]
    return eligible[0][1] if len(eligible) == 1 else ""


def _listed_at(mapping):
    # Generic create_time can describe the API wrapper, not product listing.
    for key in ("listedat", "listingtime", "listtime", "onshelftime", "shelftime", "onlinetime"):
        raw = mapping.get(key)
        if isinstance(raw, bool) or raw in (None, ""):
            continue
        try:
            if isinstance(raw, (int, float)) or str(raw).isdigit():
                stamp = float(raw)
                date = datetime.fromtimestamp(stamp / 1000 if stamp > 1e12 else stamp, timezone.utc)
            else:
                date = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if date.tzinfo is None:
                    continue
            if date.year >= 2000:
                return date.isoformat()
        except (ValueError, TypeError, OverflowError, OSError):
            continue
    return ""


def _product_match_name(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip().casefold()
    text = re.sub(r"^forevercan(?=$|[\s\"“'‘])", "", text)
    return re.sub(r"[\s\"'“”‘’`]+", "", text)


def _product_match_image(value):
    try:
        path = urlsplit(value or "").path
    except ValueError:
        return ""
    path = re.sub(r"~tplv-resize:\d+:\d+(?:\.[a-z0-9]+)?$", "", path, flags=re.I)
    return path.casefold()


def _merge_dom_product_mirrors(products):
    """Fold a synthetic DOM card into one uniquely matching API product card."""
    api_products = [item for item in products if not item.get("product_id", "").startswith("dom:")]
    dom_products = [item for item in products if item.get("product_id", "").startswith("dom:")]
    merged_dom_ids = set()
    for dom in dom_products:
        name_key = _product_match_name(dom.get("name"))
        image_key = _product_match_image(dom.get("image_url"))
        if not name_key or not image_key:
            continue
        matches = []
        for product in api_products:
            if (_product_match_name(product.get("name")) != name_key
                    or _product_match_image(product.get("image_url")) != image_key):
                continue
            matches.append(product)
        if len(matches) != 1:
            continue
        product = matches[0]
        aliases = product.setdefault("alternate_ids", [])
        for alias in [dom.get("product_id"), *dom.get("alternate_ids", [])]:
            if alias and alias != product.get("product_id") and alias not in aliases:
                aliases.append(alias)
        for field in ("price", "original_price", "listed_at", "image_url", "product_url"):
            product[field] = product.get(field) or dom.get(field, "")
        merged_dom_ids.add(dom.get("product_id"))
    return [item for item in products if item.get("product_id") not in merged_dom_ids]


def _price_index_by_product_id(payloads):
    prices = {}
    stack = [(payload, 0, False) for payload in payloads[:30]]
    visited = 0
    while stack and visited < 12000:
        value, depth, promotion_api = stack.pop()
        visited += 1
        if depth > 20 or not isinstance(value, dict):
            if isinstance(value, list) and depth <= 20:
                stack.extend((item, depth + 1, promotion_api) for item in value[:MAX_LIVE_PRODUCTS])
            continue
        mapped = _normalized_map(value)
        nested = mapped.get("product")
        if isinstance(nested, dict):
            mapped = {**mapped, **{k: v for k, v in _normalized_map(nested).items() if v not in (None, "")}}
        has_promotion_price_fields = any(
            key in mapped for key in ("minprice", "minpricestr", "discountprice", "promotionprice"))
        is_promotion_api_item = promotion_api or bool(_identifier(mapped, ("promotion_id", "promotionid"))) or has_promotion_price_fields
        price = _api_price(mapped) if is_promotion_api_item else _field(mapped, PRICE_KEYS)
        if price:
            for key in PRODUCT_KEYS[:-1]:
                product_id = _identifier(mapped, (key,))
                if product_id:
                    prices.setdefault(product_id, set()).add(price)
        for child_key, child in list(value.items())[:300]:
            if isinstance(child, (dict, list)):
                stack.append((child, depth + 1, promotion_api or child_key in {"promotions", "promotion_list"}))
    return {product_id: next(iter(values)) for product_id, values in prices.items() if len(values) == 1}


def extract_products(payloads):
    """Extract small normalized product cards; never return/store raw response bodies."""
    found = {}
    stack = [(payload, 0, False) for payload in payloads[:30]]
    visited = 0
    while stack and visited < 12000:
        value, depth, promotion_api = stack.pop()
        visited += 1
        if depth > 20:
            continue
        if isinstance(value, list):
            stack.extend((item, depth + 1, promotion_api) for item in value[:MAX_LIVE_PRODUCTS])
            continue
        if not isinstance(value, dict):
            continue
        mapped = _normalized_map(value)
        # Promotions wrap product fields and put URLs/prices on the outer card.
        nested = mapped.get("product")
        if isinstance(nested, dict):
            mapped = {**mapped, **{k: v for k, v in _normalized_map(nested).items() if v not in (None, "")}}
        name = _field(mapped, NAME_KEYS)
        product_id = _identifier(mapped, PRODUCT_KEYS[:-1])
        if not product_id and name:
            generic_id = _identifier(mapped, ("id",))
            product_signal_keys = IMAGE_KEYS + PRICE_KEYS + URL_KEYS
            has_product_signal = any(
                re.sub(r"[^a-z0-9]", "", key.lower()) in mapped
                and (safe_image_url(mapped[re.sub(r"[^a-z0-9]", "", key.lower())])
                     if key in IMAGE_KEYS else bool(_text(mapped[re.sub(r"[^a-z0-9]", "", key.lower())])))
                for key in product_signal_keys
            )
            product_id = generic_id if has_product_signal else ""
        if name and product_id and len(name) >= 2:
            image = ""
            for key in IMAGE_KEYS:
                token = re.sub(r"[^a-z0-9]", "", key.lower())
                if token in mapped:
                    image = safe_image_url(mapped[token])
                    if image:
                        break
            link = ""
            for key in URL_KEYS:
                token = re.sub(r"[^a-z0-9]", "", key.lower())
                if token in mapped:
                    link = safe_product_url(_text(mapped[token], 2000))
                    if link:
                        break
            has_promotion_price_fields = any(key in mapped for key in ("minprice", "minpricestr", "discountprice", "promotionprice"))
            is_promotion_api_item = promotion_api or bool(_identifier(mapped, ("promotion_id", "promotionid"))) or has_promotion_price_fields
            price = _api_price(mapped) if is_promotion_api_item else _field(mapped, PRICE_KEYS)
            original_price = _api_price(mapped, True) if is_promotion_api_item else _field(mapped, ORIGINAL_PRICE_KEYS)
            item = {
                "product_id": product_id[:120], "name": name,
                "price": price, "original_price": original_price,
                "listed_at": _listed_at(mapped),
                "image_url": image, "product_url": link,
                "alternate_ids": list(dict.fromkeys(v for v in
                    (_identifier(mapped, (k,)) for k in PRODUCT_KEYS[:-1]) if v and v != product_id)),
            }
            key = product_id[:120]
            previous = found.get(key)
            merged = {k: item[k] or (previous or {}).get(k, "") for k in item}
            previous_aliases = previous.get("alternate_ids", []) if isinstance(previous, dict) else []
            if not isinstance(previous_aliases, list):
                previous_aliases = []
            merged["alternate_ids"] = list(dict.fromkeys([
                *previous_aliases,
                *(item["alternate_ids"] if isinstance(item["alternate_ids"], list) else []),
            ]))
            found[key] = merged
        for child_key, child in list(value.items())[:300]:
            if isinstance(child, (dict, list)):
                stack.append((child, depth + 1, promotion_api or child_key in {"promotions", "promotion_list"}))
    products = _merge_dom_product_mirrors(list(found.values())[:MAX_LIVE_PRODUCTS])
    price_index = _price_index_by_product_id(payloads)
    for product in products:
        if product.get("price"):
            continue
        identifiers = {product.get("product_id", ""), *product.get("alternate_ids", [])}
        related_prices = {price_index[product_id] for product_id in identifiers if product_id in price_index}
        if len(related_prices) == 1:
            product["price"] = next(iter(related_prices))
    return products


class ProductStore:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS live_products (
          broadcast_id TEXT NOT NULL, room_id TEXT NOT NULL, product_id TEXT NOT NULL,
          name TEXT NOT NULL, price TEXT NOT NULL DEFAULT '', original_price TEXT NOT NULL DEFAULT '',
          image_url TEXT NOT NULL DEFAULT '', product_url TEXT NOT NULL DEFAULT '',
          first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
          product_details_checked_at TEXT NOT NULL DEFAULT '',
          product_details_retry_after TEXT NOT NULL DEFAULT '',
          PRIMARY KEY (broadcast_id, product_id)
        );
        CREATE INDEX IF NOT EXISTS live_products_room_seen ON live_products(room_id,broadcast_id,last_seen);
        CREATE TABLE IF NOT EXISTS product_capture_state (
          room_id TEXT NOT NULL, broadcast_id TEXT NOT NULL, checked_at TEXT NOT NULL,
          result TEXT NOT NULL, diagnostics TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(room_id,broadcast_id)
        );
        CREATE TABLE IF NOT EXISTS product_speech_confirmations (
          broadcast_id TEXT NOT NULL, room_id TEXT NOT NULL, product_id TEXT NOT NULL,
          speech_ids TEXT NOT NULL, updated_at TEXT NOT NULL,
          PRIMARY KEY (broadcast_id, product_id)
        );
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(product_capture_state)")}
        if "diagnostics" not in columns:
            self.db.execute("ALTER TABLE product_capture_state ADD COLUMN diagnostics TEXT NOT NULL DEFAULT '{}'")
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(live_products)")}
        for field in ("listed_at", "product_details_checked_at", "product_details_retry_after"):
            if field not in columns:
                self.db.execute(f"ALTER TABLE live_products ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
        self.db.commit()

    def capture(self, room_id, broadcast_id, products, checked_at, diagnostics=None):
        if not broadcast_id:
            return
        capture_products = [dict(product) for product in products[:MAX_LIVE_PRODUCTS] if isinstance(product, dict)]
        safe_diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
        if (not capture_products
                and safe_diagnostics.get("product_capture_skipped") == "outside_window"):
            # Douyin only serves the goods list inside a short per-hour
            # window. A skipped poll proves nothing, so keep the last real
            # result (and its checked_at) instead of overwriting it.
            return
        blocked = bool(safe_diagnostics.get("blocked_statuses"))
        panel_failed = bool(safe_diagnostics.get("product_panel_error"))
        no_entry = not safe_diagnostics.get("cart_entry_found") and not safe_diagnostics.get("commerce_responses")
        failed_response = bool(safe_diagnostics.get("commerce_http_statuses")) and not safe_diagnostics.get("parsed_products")
        empty_commerce = bool(safe_diagnostics.get("empty_commerce_responses"))
        unavailable = not capture_products and (blocked or panel_failed or no_entry or failed_response or empty_commerce)
        result = "detected" if capture_products else ("unavailable" if unavailable else "not_detected")
        if not capture_products:
            # Keep the reason the platform failed so the panel can name it
            # instead of always saying "no product cards".
            if blocked:
                reason = "platform_blocked"
            elif empty_commerce:
                reason = "platform_empty"
            elif panel_failed:
                reason = "panel_error"
            elif failed_response:
                reason = "http_failed"
            elif no_entry:
                reason = "no_cart_entry"
            else:
                reason = "no_products"
            safe_diagnostics["unavailable_reason"] = reason
        diagnostic_related_ids = set()
        if "price_field_stats" in safe_diagnostics:
            for product in capture_products:
                product_id = _text(product.get("product_id"), 120)
                if product_id:
                    diagnostic_related_ids.add(product_id)
                aliases = product.get("alternate_ids", [])
                if isinstance(aliases, list):
                    diagnostic_related_ids.update(alias for alias in aliases[:8] if isinstance(alias, str) and alias)
            related_before = {}
            if diagnostic_related_ids:
                marks = ",".join("?" for _ in diagnostic_related_ids)
                related_before = {
                    row["product_id"]: row["price"] for row in self.db.execute(
                        f"SELECT product_id,price FROM live_products WHERE broadcast_id=? AND room_id=? AND product_id IN ({marks})",
                        (broadcast_id, room_id, *sorted(diagnostic_related_ids)),
                    ).fetchall()
                }
            safe_diagnostics.update({
                "capture_input_products": len(capture_products),
                "capture_input_priced": sum(bool(_text(product.get("price"))) for product in capture_products),
                "capture_existing_related_ids": len(related_before),
                "capture_existing_related_priced": sum(bool(price) for price in related_before.values()),
            })
        self.db.execute("""INSERT INTO product_capture_state(room_id,broadcast_id,checked_at,result,diagnostics) VALUES(?,?,?,?,?)
          ON CONFLICT(room_id,broadcast_id) DO UPDATE SET checked_at=excluded.checked_at,result=excluded.result,diagnostics=excluded.diagnostics""",
          (room_id, broadcast_id, checked_at, result, json.dumps(safe_diagnostics, ensure_ascii=False)))
        for product in capture_products:
            product_id = _text(product.get("product_id"), 120)
            name = _text(product.get("name"))
            if not product_id or not name:
                continue
            first_seen = checked_at
            # The same API card can identify a product and its promotion. Merge
            # previously saved aliases only when that relationship was observed.
            for alias in product.get("alternate_ids", [])[:8]:
                if not isinstance(alias, str) or alias == product_id:
                    continue
                old = self.db.execute("SELECT * FROM live_products WHERE broadcast_id=? AND room_id=? AND product_id=?", (broadcast_id, room_id, alias)).fetchone()
                if old:
                    first_seen = min(first_seen, old["first_seen"])
                    for field in ("price", "original_price", "image_url", "product_url", "listed_at"):
                        product[field] = product.get(field) or old[field]
                    old_match = self.db.execute(
                        "SELECT speech_ids,updated_at FROM product_speech_confirmations WHERE room_id=? AND broadcast_id=? AND product_id=?",
                        (room_id, broadcast_id, alias),
                    ).fetchone()
                    if old_match:
                        new_match = self.db.execute(
                            "SELECT speech_ids FROM product_speech_confirmations WHERE room_id=? AND broadcast_id=? AND product_id=?",
                            (room_id, broadcast_id, product_id),
                        ).fetchone()
                        try:old_ids=json.loads(old_match["speech_ids"])
                        except (TypeError,ValueError):old_ids=[]
                        try:new_ids=json.loads(new_match["speech_ids"]) if new_match else []
                        except (TypeError,ValueError):new_ids=[]
                        merged_ids=sorted({value for value in (old_ids if isinstance(old_ids,list) else [])+(new_ids if isinstance(new_ids,list) else []) if type(value) is int})
                        self.db.execute(
                            "INSERT INTO product_speech_confirmations(broadcast_id,room_id,product_id,speech_ids,updated_at) VALUES(?,?,?,?,?) "
                            "ON CONFLICT(broadcast_id,product_id) DO UPDATE SET speech_ids=excluded.speech_ids,updated_at=excluded.updated_at",
                            (broadcast_id,room_id,product_id,json.dumps(merged_ids),old_match["updated_at"]),
                        )
                        self.db.execute("DELETE FROM product_speech_confirmations WHERE room_id=? AND broadcast_id=? AND product_id=?",(room_id,broadcast_id,alias))
                    self.db.execute("DELETE FROM live_products WHERE broadcast_id=? AND room_id=? AND product_id=?", (broadcast_id, room_id, alias))
            self.db.execute("""INSERT INTO live_products(broadcast_id,room_id,product_id,name,price,original_price,image_url,product_url,first_seen,last_seen,listed_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(broadcast_id,product_id) DO UPDATE SET
              listed_at=CASE WHEN excluded.listed_at<>'' THEN excluded.listed_at ELSE live_products.listed_at END,
              name=excluded.name,price=CASE WHEN excluded.price<>'' THEN excluded.price ELSE live_products.price END,
              original_price=CASE WHEN excluded.original_price<>'' THEN excluded.original_price ELSE live_products.original_price END,
              image_url=CASE WHEN excluded.image_url<>'' THEN excluded.image_url ELSE live_products.image_url END,
              product_url=CASE WHEN excluded.product_url<>'' THEN excluded.product_url ELSE live_products.product_url END,
              first_seen=MIN(live_products.first_seen,excluded.first_seen),last_seen=excluded.last_seen""",
              (broadcast_id, room_id, product_id, name, _text(product.get("price")), _text(product.get("original_price")),
                safe_image_url(product.get("image_url")), safe_product_url(product.get("product_url")), first_seen, checked_at, _listed_at(_normalized_map(product))))
        if capture_products:
            self._estimate_listed_at(room_id, broadcast_id, checked_at)
        if "price_field_stats" in safe_diagnostics:
            if diagnostic_related_ids:
                marks = ",".join("?" for _ in diagnostic_related_ids)
                saved_priced = self.db.execute(
                    f"SELECT COUNT(*) FROM live_products WHERE broadcast_id=? AND room_id=? AND product_id IN ({marks}) AND price<>''",
                    (broadcast_id, room_id, *sorted(diagnostic_related_ids)),
                ).fetchone()[0]
            else:
                saved_priced = 0
            safe_diagnostics["capture_saved_related_priced"] = saved_priced
            self.db.execute(
                "UPDATE product_capture_state SET diagnostics=? WHERE room_id=? AND broadcast_id=?",
                (json.dumps(safe_diagnostics, ensure_ascii=False), room_id, broadcast_id),
            )
        self.db.commit()

    # Widest interval still worth halving: two skipped hourly windows.
    ESTIMATE_MAX_SPAN_MINUTES = 180

    def _estimate_listed_at(self, room_id, broadcast_id, checked_at):
        """Fill listed_at with the least-biased estimate when Douyin exposes none.

        The goods drawer is only readable inside a short per-hour window, so a
        newly listed card is first observed up to an hour late. We do know it
        was absent at the previous successful read (or at go-live) and present
        now; the midpoint of that interval halves the worst-case error and
        removes the systematic late bias. Only empty listed_at values are
        written, and nothing is written when the interval is too wide.
        """
        try:
            moment = datetime.fromisoformat(checked_at)
        except (TypeError, ValueError):
            return
        rows = self.db.execute(
            "SELECT product_id FROM live_products WHERE room_id=? AND broadcast_id=? "
            "AND COALESCE(listed_at,'')='' AND first_seen=?",
            (room_id, broadcast_id, checked_at),
        ).fetchall()
        if not rows:
            return
        previous = self.db.execute(
            "SELECT MAX(last_seen) AS seen FROM live_products WHERE room_id=? AND broadcast_id=? AND last_seen<?",
            (room_id, broadcast_id, checked_at),
        ).fetchone()
        lower = _text(previous["seen"]) if previous else ""
        if not lower:
            broadcast = self.db.execute("SELECT first_seen FROM broadcasts WHERE id=?", (broadcast_id,)).fetchone()
            lower = _text(broadcast["first_seen"]) if broadcast else ""
        try:
            began = datetime.fromisoformat(lower) if lower else None
        except (TypeError, ValueError):
            began = None
        if began is None:
            return
        span = (moment - began).total_seconds() / 60
        if span <= 0 or span > self.ESTIMATE_MAX_SPAN_MINUTES:
            return
        estimate = (began + (moment - began) / 2).isoformat(timespec="seconds")
        self.db.executemany(
            "UPDATE live_products SET listed_at=? WHERE room_id=? AND broadcast_id=? AND product_id=? AND COALESCE(listed_at,'')=''",
            [(estimate, room_id, broadcast_id, row["product_id"]) for row in rows],
        )

    def get(self, room_id, broadcast_id, *, all_items=False):
        if not broadcast_id:
            return {"broadcast_id": None, "checked_at": None, "result": "not_live", "items": []}
        state = self.db.execute("SELECT checked_at,result,diagnostics FROM product_capture_state WHERE room_id=? AND broadcast_id=?", (room_id,broadcast_id)).fetchone()
        query = "SELECT product_id,name,price,original_price,image_url,product_url,first_seen,last_seen,listed_at FROM live_products WHERE room_id=? AND broadcast_id=? ORDER BY julianday(COALESCE(NULLIF(listed_at,''),first_seen)) DESC,product_id"
        items = [dict(row) for row in self.db.execute(query + ("" if all_items else f" LIMIT {MAX_LIVE_PRODUCTS}"), (room_id,broadcast_id))]
        items = _merge_dom_product_mirrors(items)
        return {"broadcast_id": broadcast_id, "checked_at": state["checked_at"] if state else None,
                "result": state["result"] if state else "waiting",
                "diagnostics": json.loads(state["diagnostics"] or "{}") if state else {}, "items": items}

    def get_for_broadcasts(self, room_id, broadcast_ids):
        ids = list(dict.fromkeys(broadcast_ids))
        if not ids:
            return {"broadcast_ids": [], "checked_at": None, "result": "not_detected", "items": []}
        placeholders = ",".join("?" for _ in ids)
        rows = self.db.execute(
            f"SELECT broadcast_id,product_id,name,price,original_price,image_url,product_url,first_seen,last_seen,listed_at "
            f"FROM live_products WHERE room_id=? AND broadcast_id IN ({placeholders}) "
            "ORDER BY julianday(first_seen),name,product_id",
            [room_id, *ids],
        ).fetchall()
        items = [dict(row) for row in rows]
        states = self.db.execute(
            f"SELECT checked_at,result FROM product_capture_state WHERE room_id=? AND broadcast_id IN ({placeholders}) "
            "ORDER BY julianday(checked_at) DESC",
            [room_id, *ids],
        ).fetchall()
        return {
            "broadcast_ids": ids,
            "checked_at": states[0]["checked_at"] if states else None,
            "result": "detected" if items else ("not_detected" if states else "not_captured"),
            "checked_sessions": len(states),
            "items": items,
        }

    def next_product_detail_url(self, now):
        cutoff = (datetime.fromisoformat(now) - timedelta(hours=6)).isoformat(timespec="seconds")
        recent = (datetime.fromisoformat(now) - timedelta(days=7)).isoformat(timespec="seconds")
        row = self.db.execute(
            "SELECT product_url FROM live_products WHERE product_url<>'' GROUP BY product_url "
            "HAVING SUM(CASE WHEN product_details_retry_after<>'' "
            "THEN CASE WHEN julianday(product_details_retry_after)<=julianday(?) THEN 1 ELSE 0 END "
            "WHEN product_details_checked_at='' OR julianday(product_details_checked_at)<=julianday(?) THEN 1 "
            "WHEN price='' AND julianday(last_seen)>=julianday(?) THEN 1 ELSE 0 END)>0 "
            "ORDER BY MAX(CASE WHEN price='' AND julianday(last_seen)>=julianday(?) THEN 1 ELSE 0 END) DESC,"
            "MIN(CASE WHEN product_details_retry_after<>'' THEN julianday(product_details_retry_after) "
            "WHEN product_details_checked_at='' THEN 0 ELSE julianday(product_details_checked_at) END),"
            "MAX(last_seen) DESC,MIN(first_seen) LIMIT 1",
            (now, cutoff, recent, recent),
        ).fetchone()
        return row["product_url"] if row else None

    def product_ids_for_url(self, product_url):
        """Return product IDs already associated with this exact trusted link."""
        product_url = safe_product_url(product_url)
        if not product_url:
            return []
        rows = self.db.execute(
            "SELECT DISTINCT product_id FROM live_products WHERE product_url=? AND product_id<>'' ORDER BY product_id",
            (product_url,),
        ).fetchall()
        return [row["product_id"] for row in rows]

    def defer_product_detail(self, product_url, checked_at, retry_minutes=10):
        product_url = safe_product_url(product_url)
        if not product_url:
            return 0
        retry_after = (datetime.fromisoformat(checked_at) + timedelta(minutes=retry_minutes)).isoformat(timespec="seconds")
        cursor = self.db.execute(
            "UPDATE live_products SET product_details_retry_after=? WHERE product_url=?",
            (retry_after, product_url),
        )
        self.db.commit()
        return cursor.rowcount

    def reset_unresolved_product_details(self):
        cursor = self.db.execute(
            "UPDATE live_products SET product_details_checked_at='',product_details_retry_after='' "
            "WHERE product_url<>'' AND price=''"
        )
        self.db.commit()
        return cursor.rowcount

    def save_product_link_price(self, product_url, price, checked_at):
        product_url = safe_product_url(product_url)
        price = _text(price)
        if not product_url:
            return 0
        cursor = self.db.execute(
            "UPDATE live_products SET product_details_checked_at=?,product_details_retry_after='', "
            "price=CASE WHEN ?<>'' THEN ? ELSE price END "
            "WHERE product_url=?",
            (checked_at, price, price, product_url),
        )
        self.db.commit()
        return cursor.rowcount

    def get_speech_confirmation(self, room_id, broadcast_id, product_id):
        product = self.db.execute(
            "SELECT 1 FROM live_products WHERE room_id=? AND broadcast_id=? AND product_id=?",
            (room_id, broadcast_id, product_id),
        ).fetchone()
        if not product:
            raise ValueError("该场次未找到此商品")
        row = self.db.execute(
            "SELECT speech_ids,updated_at FROM product_speech_confirmations WHERE room_id=? AND broadcast_id=? AND product_id=?",
            (room_id, broadcast_id, product_id),
        ).fetchone()
        if not row:
            return {"confirmed": False, "speech_ids": [], "updated_at": None}
        try:
            saved = json.loads(row["speech_ids"])
        except (TypeError, ValueError):
            saved = []
        if not isinstance(saved, list):
            saved = []
        valid = {item[0] for item in self.db.execute(
            "SELECT id FROM speech_chunks WHERE room_id=? AND broadcast_id=? AND status='done'",
            (room_id, broadcast_id),
        )}
        speech_ids = sorted({value for value in saved if type(value) is int and value in valid})
        return {"confirmed": True, "speech_ids": speech_ids, "updated_at": row["updated_at"],
                "missing_count": len(saved) - len(speech_ids)}

    def save_speech_confirmation(self, room_id, broadcast_id, product_id, speech_ids, updated_at):
        product = self.db.execute(
            "SELECT 1 FROM live_products WHERE room_id=? AND broadcast_id=? AND product_id=?",
            (room_id, broadcast_id, product_id),
        ).fetchone()
        if not product:
            raise ValueError("该场次未找到此商品")
        if not isinstance(speech_ids, list) or len(speech_ids) > 20000:
            raise ValueError("请选择有效的话术范围")
        if any(type(value) is not int or value <= 0 for value in speech_ids):
            raise ValueError("话术编号无效")
        normalized = sorted(set(speech_ids))
        if normalized:
            marks = ",".join("?" for _ in normalized)
            rows = self.db.execute(
                f"SELECT id FROM speech_chunks WHERE room_id=? AND broadcast_id=? AND status='done' AND id IN ({marks})",
                (room_id, broadcast_id, *normalized),
            ).fetchall()
            if {row["id"] for row in rows} != set(normalized):
                raise ValueError("所选话术包含其他场次、未完成或已不存在的片段")
        self.db.execute(
            "INSERT INTO product_speech_confirmations(broadcast_id,room_id,product_id,speech_ids,updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(broadcast_id,product_id) DO UPDATE SET room_id=excluded.room_id,speech_ids=excluded.speech_ids,updated_at=excluded.updated_at",
            (broadcast_id, room_id, product_id, json.dumps(normalized), updated_at),
        )
        self.db.commit()
        return {"confirmed": True, "speech_ids": normalized, "updated_at": updated_at, "missing_count": 0}


class ProductDetailsWorker:
    """Low-rate background reader for current product prices."""
    def __init__(self, products, collector, monitor):
        self.products = products
        self.collector = collector
        self.monitor = monitor
        self.task = None

    async def run(self):
        while True:
            try:
                if getattr(self.collector, "_login_active", False):
                    await asyncio.sleep(1)
                    continue
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                product_url = self.products.next_product_detail_url(now)
                if not product_url:
                    await asyncio.sleep(15)
                    continue
                self.monitor.product_details_waiting = True
                try:
                    while (len(self.monitor.inflight) >= max(
                            1, int(self.monitor.store.capacity_status().get("collection_workers") or 1))
                            and not getattr(self.collector, "_login_active", False)):
                        await asyncio.sleep(.25)
                    if getattr(self.collector, "_login_active", False):
                        continue
                    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    try:
                        expected_product_ids = self.products.product_ids_for_url(product_url)
                        details = await self.collector.fetch_product_link_price(
                            product_url, expected_product_ids)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logging.getLogger("live-monitor.products").info(
                            "Product link price check failed: %s", type(exc).__name__)
                        details = None
                    if details is None:
                        self.products.defer_product_detail(product_url, now)
                    else:
                        price = details.get("price", "")
                        self.products.save_product_link_price(product_url, price, now)
                        if not price:
                            diagnostic = details.get("price_diagnostics") or {}
                            refused = bool(diagnostic.get("platform_refused"))
                            logging.getLogger("live-monitor.products").info(
                                "Product current price unavailable%s: status=%s landing=%s page=%s body_chars=%s json=%s fields=%s api_statuses=%s cards=%s matched=%s matched_with_price=%s visible_price_nodes=%s",
                                " (platform refused)" if refused else "",
                                diagnostic.get("navigation_status", "?"),
                                diagnostic.get("landing", "?"),
                                diagnostic.get("page_state", "?"),
                                diagnostic.get("body_chars", "?"),
                                diagnostic.get("json_payloads", "?"),
                                diagnostic.get("payload_fields", "?"),
                                diagnostic.get("api_statuses", "?"),
                                diagnostic.get("parsed_product_cards", "?"),
                                diagnostic.get("matched_product_cards", "?"),
                                diagnostic.get("matched_cards_with_price", "?"),
                                diagnostic.get("visible_price_candidates", "?"),
                            )
                            self.products.defer_product_detail(product_url, now, retry_minutes=360 if refused else 60)
                finally:
                    self.monitor.product_details_waiting = False
                await asyncio.sleep(4)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("live-monitor.products").exception("Product link price worker failed")
                await asyncio.sleep(15)


def register_products(app, store, archive, products):
    app['product_exports'] = set()
    def resolve_room(request):
        room = store.get(request.match_info["rid"])
        if not room:
            raise KeyError("room")
        broadcast_id = request.query.get("broadcast_id")
        if not broadcast_id:
            current = archive.current(room["id"])
            if current:
                broadcast_id = current["id"]
            else:
                # Keep the most recently completed broadcast's product cards in
                # the live workspace until a new broadcast is detected.
                latest = store.db.execute("SELECT id FROM broadcasts WHERE room_id=? AND deleted_at IS NULL AND legacy=0 ORDER BY first_seen DESC LIMIT 1", (room["id"],)).fetchone()
                broadcast_id = latest["id"] if latest else None
        elif broadcast_id.startswith("history-"):
            raise ValueError("请从具体直播场次读取商品")
        else:
            row = store.db.execute("SELECT id FROM broadcasts WHERE id=? AND room_id=? AND deleted_at IS NULL", (broadcast_id,room["id"])).fetchone()
            if not row:
                raise ValueError("该直播场次不存在")
        return room, broadcast_id

    async def list_products(request):
        room, broadcast_id = resolve_room(request)
        return web.json_response(products.get(room["id"], broadcast_id))

    async def export_products(request):
        import asyncio
        from datetime import timezone
        from export_files import attachment, export_name
        from product_export import fetch_images, product_xlsx

        room, broadcast_id = resolve_room(request)
        # Snapshot the entire saved scene before any network await. Pagination
        # and new polling results cannot truncate or mix the exported products.
        data = products.get(room['id'], broadcast_id, all_items=True)
        if not data['items']:
            raise ValueError('当前场次还没有可导出的商品')
        active = app['product_exports']
        if active:
            raise ValueError('商品正在导出，请等待完成后再试')
        active.add(broadcast_id)
        try:
            exported_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
            images = await fetch_images(data['items'], safe_image_url)
            payload = await asyncio.to_thread(product_xlsx, room, data, images, exported_at)
            missing = sum(bool(item.get('image_url')) and item['image_url'] not in images for item in data['items'])
            name = room.get('name') or (room.get('latest') or {}).get('nickname') or '直播间'
            return web.Response(body=payload, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', headers={
                'Content-Disposition': attachment(export_name(name, exported_at, '小黄车商品', 'xlsx')),
                'Cache-Control': 'no-store', 'X-Product-Count': str(len(data['items'])),
                'X-Product-Images-Missing': str(missing),
                'X-Product-Images-Embedded': str(sum(item.get('image_url') in images for item in data['items'])),
            })
        finally:
            active.discard(broadcast_id)

    async def list_archive_products(request):
        sid = request.match_info["sid"]
        info = archive.get(sid)
        ids = archive.member_ids(sid) if sid.startswith("history-") else [sid]
        return web.json_response(products.get_for_broadcasts(info["room_id"], ids))

    async def get_product_speech_confirmation(request):
        sid = request.match_info["sid"]
        if sid.startswith("history-"):
            raise ValueError("请从具体直播场次校准商品话术")
        info = archive.get(sid)
        product_id = request.query.get("product_id", "")
        if not product_id or len(product_id) > 120:
            raise ValueError("商品编号无效")
        return web.json_response(products.get_speech_confirmation(info["room_id"], sid, product_id))

    async def save_product_speech_confirmation(request):
        sid = request.match_info["sid"]
        if sid.startswith("history-"):
            raise ValueError("请从具体直播场次校准商品话术")
        info = archive.get(sid)
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("校准数据无效")
        product_id = body.get("product_id")
        if not isinstance(product_id, str) or not product_id or len(product_id) > 120:
            raise ValueError("商品编号无效")
        result = products.save_speech_confirmation(info["room_id"], sid, product_id, body.get("speech_ids"), datetime.now(timezone.utc).isoformat(timespec="seconds"))
        return web.json_response(result)

    app.router.add_get("/api/rooms/{rid}/products", list_products)
    app.router.add_get("/api/rooms/{rid}/products/export.xlsx", export_products)
    app.router.add_get("/api/archives/{sid}/products", list_archive_products)
    app.router.add_get("/api/archives/{sid}/product-speech", get_product_speech_confirmation)
    app.router.add_put("/api/archives/{sid}/product-speech", save_product_speech_confirmation)
