"""Conservative, independent Douyin live-page collector.

Only browser-visible platform responses / page data are read. No cookie import,
private API signing, CAPTCHA solver, or third-party executable is used. The
parser fixtures are synthetic; they do not establish production compatibility.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit
from products import (extract_link_product_price, extract_products, extract_visible_product_price,
                      product_price_field_stats, product_shapes, safe_product_url)


EMPTY_FIELDS = ("nickname", "title", "room_id", "web_rid", "online", "online_display",
                "likes", "total_viewers", "followers", "started_at", "stream_url", "avatar_url")
_LIVE_PATH = re.compile(r"/[A-Za-z0-9_-]{1,80}/?$")
_PROFILE_PATH = re.compile(r"/user/[A-Za-z0-9_.=-]{1,200}/?$")
_SHORT_PATH = re.compile(r"/[A-Za-z0-9_-]{1,100}/?$")
_NUMBER = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*([万亿kKwWmM]?)\s*(\+?)$")
_SKIP_BRANCHES = {"recommend", "recommendations", "recommend_rooms", "recommendRooms",
                  "feed", "feed_data", "related", "related_rooms", "aweme_list", "awemeList"}
_ROOM_KEYS = {"room", "room_info", "roomInfo", "room_data", "roomData", "live_room", "liveRoom"}
_ROOM_RESPONSE_PATHS = {"/webcast/room/web/enter/", "/webcast/room/info/"}
# Minute-of-hour range (inclusive) in which Douyin currently serves the live
# goods list. Measured from every successful capture since 2026-11-08.
_PRODUCT_WINDOW = (49, 59)
# Minutes that always get one probe per hour so a moved window is noticed.
_PRODUCT_PROBE_MINUTES = (10, 30)
# No successful read for this long means the learned window is not working.
_PRODUCT_EXPLORE_MINUTES = 100


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def empty_snapshot(url: str, error: str | None = None, status: str = "unknown") -> dict:
    return {**dict.fromkeys(EMPTY_FIELDS), "status": status, "url": url,
            "source": "douyin-browser", "error": error, "observed_at": utc_now(),
            "approx_fields": []}


def normalize_url(value: str) -> str:
    """Accept only HTTPS Douyin room/profile/short links, including pasted shares."""
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise ValueError("请填写抖音直播间或主播主页链接。")
    value = value.strip()
    if not value.startswith("https://") or any(c.isspace() for c in value):
        matches = re.findall(r"https://[^\s<>\"'，。；！）】]+", value)
        if len(matches) != 1:
            raise ValueError("请只提供一个 https:// 开头的抖音链接。")
        value = matches[0]
    if any(ord(c) < 33 for c in value) or "\\" in value:
        raise ValueError("链接包含不允许的字符。")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise ValueError("链接格式不正确。") from exc
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443):
        raise ValueError("仅支持标准 HTTPS 抖音链接。")
    path = parsed.path
    if host in ("www.iesdouyin.com", "iesdouyin.com") and path.startswith("/share/user/"):
        path = path.replace("/share/user/", "/user/", 1)
        host = "www.douyin.com"
    valid = ((host == "live.douyin.com" and bool(_LIVE_PATH.fullmatch(path))) or
             (host in ("www.douyin.com", "douyin.com") and bool(_PROFILE_PATH.fullmatch(path))) or
             (host == "v.douyin.com" and bool(_SHORT_PATH.fullmatch(path))))
    if not valid:
        raise ValueError("仅支持 live.douyin.com 直播间、抖音主播主页或 v.douyin.com 短链接。")
    # Share/tracking parameters are unnecessary, but short links may rely on them.
    query = parsed.query if host == "v.douyin.com" else ""
    return urlunsplit(("https", host, path.rstrip("/") + ("/" if host == "v.douyin.com" else ""), query, ""))


def parse_count(value: Any) -> tuple[int | None, bool]:
    """Return count + whether the website rounded/abbreviated the value."""
    if isinstance(value, bool) or value is None:
        return None, False
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value < 0 or int(value) != value:
            return None, False
        return int(value), False
    if not isinstance(value, str):
        return None, False
    value = value.strip().replace(",", "").replace("，", "")
    match = _NUMBER.fullmatch(value)
    if not match:
        return None, False
    number, suffix, plus = match.groups()
    scale = {"万": 10_000, "亿": 100_000_000, "k": 1000, "w": 10_000, "m": 1_000_000}.get(suffix.lower(), 1)
    result = float(number) * scale
    if not math.isfinite(result) or result > 10**15:
        return None, False
    return int(result), bool(suffix or plus or "." in number)


def summarize_commerce_response(path: str, status: int, method: str,
                                query: str, post_data: str, payload: Any) -> dict:
    """Keep enough response shape to diagnose product failures without values."""
    query_keys = sorted(parse_qs(query, keep_blank_values=True))[:32]
    body_keys = []
    if post_data:
        try:
            body_value = json.loads(post_data)
            if isinstance(body_value, dict):
                body_keys = sorted(str(key)[:48] for key in body_value)[:32]
        except (ValueError, TypeError):
            body_keys = sorted(parse_qs(post_data, keep_blank_values=True))[:32]

    root_keys = sorted(str(key)[:48] for key in payload)[:40] if isinstance(payload, dict) else []
    codes = set()
    product_lists = set()
    pending = [(payload, "", 0)]
    visited = 0
    while pending and visited < 3000:
        node, parent_key, depth = pending.pop()
        visited += 1
        if depth > 16:
            continue
        if isinstance(node, list):
            if parent_key and re.search(r"product|goods|promotion|item|sku", parent_key, re.I):
                product_lists.add((parent_key[:80], len(node)))
            pending.extend((child, parent_key, depth + 1) for child in node[:120]
                           if isinstance(child, (dict, list)))
            continue
        if not isinstance(node, dict):
            continue
        for key, value in list(node.items())[:160]:
            key_text = str(key)
            normalized = re.sub(r"[^a-z0-9]", "", key_text.lower())
            if normalized in {"statuscode", "substatuscode", "errorcode", "errcode", "errno", "code"}:
                if isinstance(value, (str, int)) and not isinstance(value, bool):
                    code = str(value)[:24]
                    if re.fullmatch(r"[-A-Za-z0-9_]{1,24}", code):
                        codes.add((normalized, code))
            if isinstance(value, (dict, list)):
                pending.append((value, key_text, depth + 1))

    return {
        "path": str(path)[:160], "status": int(status), "method": str(method)[:8].upper(),
        "query_keys": query_keys, "body_keys": body_keys, "payload_keys": root_keys,
        "business_codes": sorted(codes)[:12],
        "product_arrays": [{"field": key, "count": count}
                           for key, count in sorted(product_lists)[:20]],
    }


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _first(obj: dict, *keys: str) -> Any:
    for key in keys:
        if obj.get(key) is not None:
            return obj[key]
    return None


def _id(value: Any) -> str | None:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        text = str(value).strip()
        if text and text != "0" and re.fullmatch(r"[A-Za-z0-9_.=-]{1,200}", text):
            return text
    return None


def _image_url(value: Any) -> str | None:
    """Extract a public HTTPS avatar URL from Douyin's nested image shapes."""
    if isinstance(value, str):
        try:
            parsed = urlsplit(value.strip())
        except ValueError:
            return None
        host = (parsed.hostname or "").lower()
        allowed = ("byteimg.com", "pstatp.com", "ibytedtos.com", "douyincdn.com", "douyinpic.com", "snssdk.com")
        # Douyin rotates avatar CDN hosts (including tos-cn-* image hosts).
        trusted_host = any(host == d or host.endswith("." + d) for d in allowed) or host.startswith("tos-cn-")
        if parsed.scheme == "https" and not parsed.username and not parsed.password and trusted_host:
            return value.strip()
        return None
    if isinstance(value, dict):
        for key in ("url_list", "urlList", "urls", "url", "uri", "avatar_url", "avatarUrl"):
            result = _image_url(value.get(key))
            if result:
                return result
    if isinstance(value, (list, tuple)):
        for item in value:
            result = _image_url(item)
            if result:
                return result
    return None


def _safe_stream(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return None
    # The returned address is data only; collect() never downloads the stream.
    # douyinliving.com is also returned by the room's native web/enter response.
    allowed = ("douyincdn.com", "douyinliving.com", "douyinvod.com", "bytecdn.cn", "pstatp.com", "ibytedtos.com", "byteimg.com")
    protocol_ok = ((parsed.scheme == "https" and port in (None, 443)) or
                   (parsed.scheme == "http" and port in (None, 80)))
    if (protocol_ok and not parsed.username and
            not parsed.password and any(host == d or host.endswith("." + d) for d in allowed)):
        return value
    return None


def stream_choices(room: dict) -> dict:
    stream = _dict(_first(room, "stream_url", "streamUrl"))
    result = {}
    for key in ("flv_pull_url", "flvPullUrl", "hls_pull_url_map", "hlsPullUrlMap"):
        for quality, value in _dict(stream.get(key)).items():
            url = _safe_stream(value)
            if url and quality not in result:
                result[str(quality)] = url
    return result


def _stream(room: dict) -> str | None:
    stream = _dict(_first(room, "stream_url", "streamUrl"))
    for key in ("flv_pull_url", "flvPullUrl", "hls_pull_url_map", "hlsPullUrlMap"):
        choices = _dict(stream.get(key))
        for quality in ("FULL_HD1", "HD1", "SD1", "SD2", "ORIGIN"):
            result = _safe_stream(choices.get(quality))
            if result:
                return result
        for value in choices.values():
            result = _safe_stream(value)
            if result:
                return result
    return _safe_stream(_first(stream, "hls_pull_url", "hlsPullUrl"))


def _timestamp(value: Any) -> str | None:
    try:
        value = float(value)
        if value > 10**12:
            value /= 1000
        # A missing / bogus timestamp must never become a Unix-epoch start.
        if value < 1_500_000_000 or value > datetime.now(timezone.utc).timestamp() + 86400:
            return None
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _profile_room(profile: dict) -> dict | None:
    """A profile's room_data inherits its room identity from the parent user.

    The current website serializes room_data as JSON without its own room ID;
    generic room discovery cannot safely identify it without this parent bind.
    """
    raw = _first(profile, "room_data", "roomData")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    if not isinstance(raw, dict):
        return None
    parent_id = _id(_first(profile, "room_id", "roomId"))
    nested_id = _id(_first(raw, "id_str", "id", "room_id", "roomId"))
    if parent_id and nested_id and parent_id != nested_id:
        return None
    if not (parent_id or nested_id):
        return None
    owner = _dict(raw.get("owner"))
    parent_sec = _first(profile, "sec_uid", "secUid")
    nested_sec = _first(owner, "sec_uid", "secUid")
    if parent_sec and nested_sec and parent_sec != nested_sec:
        return None
    trusted_owner = {k: profile[k] for k in ("uid", "sec_uid", "nickname", "follower_count", "follow_info", "avatar_thumb", "avatar_medium", "avatar_larger", "avatar_url", "avatarUrl") if k in profile}
    web_rid = _id(_first(owner, "web_rid", "webRid") or _first(raw, "web_rid", "webRid") or _first(profile, "web_rid", "webRid"))
    if web_rid and re.fullmatch(r"\d{3,30}", web_rid):
        trusted_owner["web_rid"] = web_rid
    room = dict(raw, id_str=parent_id or nested_id, owner=trusted_owner)
    if str(_first(profile, "live_status", "liveStatus")) == "0":
        room["status"] = 4  # Do not revive a closed broadcast from cached room_data.
    candidate = _room_candidate(room)
    candidate["source"] = "douyin-profile-room-data"
    return candidate


def _room_candidate(room: dict, owner_fallback: dict | None = None) -> dict:
    owner = _dict(_first(room, "owner", "anchor", "user")) or owner_fallback or {}
    stats = _dict(room.get("stats"))
    result = empty_snapshot("")
    result.update(nickname=_first(owner, "nickname", "nick_name", "nickName"),
                  title=room.get("title"), room_id=_id(_first(room, "id_str", "id", "room_id", "roomId")),
                  web_rid=_id(_first(room, "web_rid", "webRid") or _first(owner, "web_rid", "webRid")),
                  stream_url=_stream(room), stream_choices=stream_choices(room),
                  started_at=_timestamp(_first(room, "start_time", "startTime", "create_time", "createTime")))
    result["avatar_url"] = _image_url(_first(owner, "avatar_url", "avatarUrl", "avatar_thumb", "avatarThumb", "avatar_medium", "avatarMedium", "avatar_larger", "avatarLarger", "avatar"))
    owner_sec = _id(_first(owner, 'sec_uid', 'secUid'))
    if owner_sec:
        result['_avatar_profile_url'] = 'https://www.douyin.com/user/' + owner_sec
    # status=2/4 is the web room schema, not the separate profile live_status.
    state = room.get("status")
    if str(state) == "2":
        result["status"] = "live"
    elif str(state) == "4":
        result["status"] = "offline"
    elif result["stream_url"]:
        result["status"] = "live"
    metrics = {
        "online": [_first(room, "user_count", "userCount"), _first(stats, "user_count", "userCount"),
                   _first(stats, "user_count_str", "userCountStr"), _first(room, "user_count_str", "userCountStr")],
        "likes": [_first(room, "like_count", "likeCount"), _first(stats, "like_count", "likeCount")],
        "total_viewers": [_first(stats, "total_user", "totalUser", "total_user_str", "totalUserStr"),
                          _first(room, "total_user", "totalUser")],
        "followers": [_first(_dict(_first(owner, "follow_info", "followInfo")), "follower_count", "followerCount"),
                      _first(owner, "follower_count", "followerCount")],
    }
    for field, candidates in metrics.items():
        for value in candidates:
            parsed, approximate = parse_count(value)
            if parsed is not None:
                result[field] = parsed
                if approximate:
                    result["approx_fields"].append(field)
                if field == "online":
                    result["online_display"] = str(value)
                break
    # display_value without its label is ambiguous (often cumulative reach).
    view_stats = _dict(_first(room, "room_view_stats", "roomViewStats"))
    label = str(_first(view_stats, "display_long", "displayLong", "display_str", "displayStr") or "")
    if result["total_viewers"] is None and ("看过" in label or "累计观看" in label):
        number, approx = parse_count(_first(view_stats, "display_value", "displayValue"))
        result["total_viewers"] = number
        if approx:
            result["approx_fields"].append("total_viewers")
    if result["online"] is None and ("在线观众" in label or "人在线" in label):
        number, approx = parse_count(_first(view_stats, "display_value", "displayValue"))
        result["online"] = number
        result["online_display"] = str(_first(view_stats, "display_short", "displayShort") or number) if number is not None else None
        if approx:
            result["approx_fields"].append("online")
    if result["status"] == "offline":
        # Historical room payloads often still contain their last online count.
        result["online"] = result["online_display"] = result["stream_url"] = None
        result["approx_fields"] = [f for f in result["approx_fields"] if f != "online"]
    return result


def decode_page_json(script_texts: list[str]) -> list[Any]:
    """Decode JSON state / percent encoding and Next flight string envelopes."""
    result: list[Any] = []
    decoder = json.JSONDecoder()
    for original in script_texts[:80]:
        if not isinstance(original, str) or len(original) > 4_000_000:
            continue
        text = unquote(original.strip()) if original.lstrip().startswith(("%7B", "%5B", "%7b", "%5b")) else original.strip()
        try:
            result.append(json.loads(text))
            continue
        except (ValueError, RecursionError):
            pass
        # Decode JSON literals as data. Never eval or execute captured script.
        for match in list(re.finditer(r"(?:push\(|=)\s*([\[{])", text))[:30]:
            try:
                obj, _ = decoder.raw_decode(text[match.start(1):])
                if isinstance(obj, list) and len(obj) == 2 and isinstance(obj[1], str):
                    flight = obj[1]
                    for start in list(re.finditer(r"[\[{]", flight))[:100]:
                        try:
                            inner, _ = decoder.raw_decode(flight[start.start():])
                            if isinstance(inner, (dict, list)):
                                result.append(inner)
                                break
                        except (ValueError, RecursionError):
                            continue
                else:
                    result.append(obj)
            except (ValueError, RecursionError):
                continue
    return result


def _collect_candidates(payload: Any, source: str) -> tuple[list[dict], list[dict]]:
    rooms: list[dict] = []
    profiles: list[dict] = []
    source_path = urlsplit(source).path
    room_response = source_path in _ROOM_RESPONSE_PATHS
    if source.startswith("https://") and not room_response and "/user/profile/other/" not in source_path:
        return rooms, profiles
    if room_response:
        envelope = _dict(_dict(payload).get("data"))
        raw_rooms = envelope.get("data")
        if not isinstance(raw_rooms, list):
            raw_rooms = [envelope.get("room") or envelope.get("room_info") or envelope]
        bound_id = _id(envelope.get("enter_room_id"))
        requested_rid = _id(parse_qs(urlsplit(source).query).get("web_rid", [None])[0])
        for room in raw_rooms[:10]:
            room = _dict(room)
            room_id = _id(_first(room, "id_str", "id", "room_id", "roomId"))
            if not room_id or (bound_id and room_id != bound_id):
                continue
            if "status" not in room or not any(k in room for k in ("owner", "stream_url", "streamUrl")):
                continue
            candidate = _room_candidate(room)
            if candidate["web_rid"] and requested_rid and candidate["web_rid"] != requested_rid:
                continue
            candidate["web_rid"] = candidate["web_rid"] or requested_rid
            candidate["source"] = urlunsplit(("https", urlsplit(source).netloc, source_path, "", ""))
            if candidate["stream_url"] is None and candidate["status"] != "offline":
                candidate["stream_url"] = _stream({"stream_url": envelope.get("web_stream_url")})
                candidate["stream_choices"] = stream_choices({"stream_url": envelope.get("web_stream_url")})
            rooms.append(candidate)
        return rooms, profiles
    seen: set[int] = set()
    stack = [(payload, "", 0)]
    visited = 0
    while stack and visited < 5000:
        obj, parent, depth = stack.pop()
        visited += 1
        if depth > 18 or id(obj) in seen:
            continue
        if isinstance(obj, (dict, list)):
            seen.add(id(obj))
        if isinstance(obj, list):
            stack.extend((v, parent, depth + 1) for v in reversed(obj[:100]))
            continue
        if not isinstance(obj, dict):
            continue
        room_id = _id(_first(obj, "id_str", "id", "room_id", "roomId"))
        has_room_structure = ("status" in obj and ("owner" in obj or "title" in obj or "stream_url" in obj or "streamUrl" in obj))
        if room_id and has_room_structure and (parent in _ROOM_KEYS or (room_response and parent == "data") or "roomStore" in source):
            candidate = _room_candidate(obj)
            candidate["source"] = source
            if candidate["stream_url"] is None and room_response:
                # Some web versions supply playback URLs beside data.data[0].
                outer_stream = _dict(_dict(payload).get("data")).get("web_stream_url")
                candidate["stream_url"] = _stream({"stream_url": outer_stream})
                candidate["stream_choices"] = stream_choices({"stream_url": outer_stream})
                if candidate["status"] == "offline":
                    candidate["stream_url"] = None
            rooms.append(candidate)
            # Do not accidentally treat nested owner data as another room.
            continue
        if parent in {"user", "userInfo", "user_info"} and ("nickname" in obj and
                any(k in obj for k in ("sec_uid", "secUid", "uid", "unique_id", "live_status", "liveStatus"))):
            profiles.append(obj)
        for key, value in reversed(list(obj.items())):
            if key in _SKIP_BRANCHES or "recommend" in key.lower():
                continue
            if isinstance(value, (dict, list)):
                stack.append((value, key, depth + 1))
            elif key in ("room_data", "roomData") and isinstance(value, str):
                try:
                    stack.append((json.loads(value), key, depth + 1))
                except ValueError:
                    pass
    return rooms, profiles


def extract_snapshot(payloads: list[tuple[str, Any]], text: str, url: str, dom_metrics: list[str] | None = None) -> dict:
    """Pure parser; source must identify browser response URL or page-state origin."""
    result = empty_snapshot(url)
    host = urlsplit(url).hostname
    expected_rid = urlsplit(url).path.strip("/") if host == "live.douyin.com" else None
    rooms: list[dict] = []
    profiles: list[dict] = []
    for source, payload in payloads:
        candidates, users = _collect_candidates(payload, source)
        rooms.extend(candidates)
        profiles.extend(users)
    if host != "live.douyin.com" and "/user/" in urlsplit(url).path:
        expected_sec = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        profiles = [p for p in profiles if not _first(p, "sec_uid", "secUid") or _first(p, "sec_uid", "secUid") == expected_sec]
        # On a user page accept only the room bound to that user, not other
        # room-shaped objects or recommendation payloads in the same document.
        rooms = []
        for profile in profiles:
            candidate = _profile_room(profile)
            if candidate:
                rooms.append(candidate)
    matching = [room for room in rooms if not expected_rid or not room["web_rid"] or room["web_rid"] == expected_rid]
    if matching:
        # Prefer a known matching room and API data; never merge metrics from
        # several room IDs, including a recommended room embedded on the page.
        def score(room: dict) -> tuple:
            return (bool(expected_rid and room["web_rid"] == expected_rid),
                    "/webcast/room/" in room["source"] or room["source"] == "douyin-profile-room-data", room["status"] != "unknown",
                    sum(room.get(f) is not None for f in EMPTY_FIELDS))
        best = max(enumerate(matching), key=lambda pair: (score(pair[1]), pair[0]))[1]
        result.update(best, url=url, observed_at=utc_now())
        if expected_rid:
            result["web_rid"] = expected_rid
    if profiles and host != "live.douyin.com":
        # The user profile endpoint is an explicit single-user source.
        profile = profiles[0]
        if result["nickname"] is None:
            result["nickname"] = profile.get("nickname")
        if not result.get("avatar_url"):
            result["avatar_url"] = _image_url(_first(profile, "avatar_url", "avatarUrl", "avatar_thumb", "avatarThumb", "avatar_medium", "avatarMedium", "avatar_larger", "avatarLarger", "avatar"))
        if result["followers"] is None:
            result["followers"], approx = parse_count(_first(profile, "follower_count", "followerCount"))
            if approx:
                result["approx_fields"].append("followers")
        if host != "live.douyin.com" and result["status"] == "unknown":
            live_status = _first(profile, "live_status", "liveStatus")
            if str(live_status) == "0":
                result["status"] = "offline"
                result["source"] = "douyin-profile-live_status"
            elif str(live_status) == "1":
                result["status"] = "live"
                result["source"] = "douyin-profile-live_status"
            result["web_rid"] = _id(_first(profile, "web_rid", "webRid"))
            result["room_id"] = _id(_first(profile, "room_id", "roomId"))
    # Text outside the current room can describe recommendations. Use it only
    # as a fallback on a room page, with labels that explicitly name the metric.
    if host == "live.douyin.com":
        patterns = {
            "online": [r"(?:在线观众|当前在线|在线人数|正在观看)\s*[·:：]?\s*([\d,.]+\s*[万亿wWkKmM]?\+?)",
                       r"([\d,.]+\s*[万亿wWkKmM]?\+?)\s*人(?:在线|正在观看)"],
            "total_viewers": [r"([\d,.]+\s*[万亿wWkKmM]?\+?)\s*人看过", r"累计观看\s*[:：]?\s*([\d,.]+\s*[万亿wWkKmM]?\+?)"],
        }
        for field, expressions in patterns.items():
            if (field != "online" and result[field] is not None) or (field == "online" and result["status"] == "offline"):
                continue
            for expression in expressions:
                # Online counts must come from one compact, visible DOM node;
                # never scan body text across unrelated labels or blank lines.
                metric_text = "\n".join(dom_metrics or []) if field == "online" else text[:60_000]
                match = re.search(expression, metric_text)
                if match:
                    result[field], approx = parse_count(match.group(1))
                    result["approx_fields"] = [f for f in result["approx_fields"] if f != field]
                    if approx:
                        result["approx_fields"].append(field)
                    if field == "online":
                        result["online_display"] = match.group(1).strip()
                        # Visible DOM is read after the initial room-enter API
                        # and includes the page's newer live audience updates.
                        result["source"] = "douyin-page-dom"
                    break
        likes_match = re.search(r"([\d,.]+\s*[万亿wWkKmM]?\+?)\s*本场点赞", text[:60_000])
        if likes_match:
            result["likes"], approx = parse_count(likes_match.group(1))
            result["approx_fields"] = [f for f in result["approx_fields"] if f != "likes"]
            if approx:
                result["approx_fields"].append("likes")
        if result["status"] == "unknown" and re.search(r"(?:本场直播已结束|直播已结束|主播暂未开播|主播暂未开播|主播未开播)", text):
            result["status"] = "offline"
            result["online"] = result["online_display"] = None
            result["source"] = "douyin-page-status-text"
    if result["status"] == "unknown":
        if re.search(r"请完成.{0,12}验证|拖动滑块|安全验证|验证码|验证后继续|访问过于频繁", text):
            result["status"] = "blocked"
            result["error"] = "抖音页面要求安全验证，请点击“打开抖音登录”在独立浏览器中人工完成。"
        elif re.search(r"登录后(?:继续|观看|查看)|请先登录|扫码登录后", text):
            result["status"] = "blocked"
            result["error"] = "抖音要求登录后访问，请点击“打开抖音登录”完成登录后重试。"
        else:
            result["error"] = "页面没有提供可确认的直播状态；可能仍在加载或当前页面结构不受支持。"
    result["approx_fields"] = sorted(set(result["approx_fields"]))
    return result


class DouyinCollector:
    """Hardware-sized page reads; context changes stay serialized and login is preserved."""
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.profile_dir = self.data_dir / "chrome-profile"
        self._lock = asyncio.Lock()
        self._playwright = None
        self._context = None
        self._headless = True
        self._login_page = None
        self._consecutive_errors = 0
        self._consecutive_unknown = 0
        self._last_recovery = -1e9
        # Automatic recovery replaces the browser instance, which also discards
        # any challenge the operator just solved. Cap it so a platform-side
        # verification loop cannot keep swapping instances all day.
        self._recoveries = 0
        # A pending Douyin challenge is never resolved by swapping the browser
        # instance; that is exactly what cuts the media writers. Surface the
        # window and wait for the operator instead.
        self._challenge_active = False
        self._challenge_page = None
        self._challenge_since = None
        self._last_challenge_alert = -1e9
        from monitor_capacity import hardware_profile
        self._slots = asyncio.Semaphore(hardware_profile()["poll_workers"])
        self._active_pages = set()
        self._chat_pages = set()
        self._failures_by_url = {}
        self._login_active = False
        self._context_lock = asyncio.Lock()
        self._browser_user_agent = None
        self._startup_task = None
        self._browser_failure = None
        self._driver_cleanup_required = False
        self._product_details_lock = asyncio.Lock()
        self._last_unknown_log = {}
        # Per-room backoff for the goods drawer. Douyin answers 200 with an
        # empty body when it refuses the request; retrying every poll only
        # deepens that refusal, so back off instead of hammering it.
        self._product_cooldown = {}
        # Learned per-minute success history, so the serving window follows the
        # platform instead of one hard-coded guess.
        self._product_window_file = self.data_dir / "product-window.json"
        self._product_window_state = None

    @staticmethod
    def _observe_startup(task):
        # A timed-out HTTP/collection caller may no longer await this task.
        if not task.cancelled():
            task.exception()

    async def _settle_startup(self):
        task = self._startup_task
        if task is not None:
            try:
                await asyncio.shield(task)
            except Exception:
                pass  # The next attempt retries after the owned driver was cleaned up.
            finally:
                if task.done() and self._startup_task is task:
                    self._startup_task = None

    async def _stop_browser_driver(self):
        # Stop only this collector's Playwright driver and its owned browsers.
        # Never kill arbitrary Chrome processes or remove a profile/lock file.
        if self._playwright is not None:
            await asyncio.wait_for(self._playwright.stop(), timeout=10)
            self._playwright = None
        self._context = None
        self._browser_user_agent = None
        self._driver_cleanup_required = False

    async def _start_context(self, target_headless):
        try:
            if self._driver_cleanup_required:
                await self._stop_browser_driver()
            # This task is shielded from request timeouts; native Chrome launch
            # must finish or be cleaned up before another launch uses the profile.
            async with asyncio.timeout(45):
                context = await self._ensure_context_locked(target_headless)
            self._browser_failure = None
            return context
        except BaseException:
            self._browser_failure = '浏览器启动或连接失败，正在清理本工作台的连接并重试'
            # A retained context can itself be the broken handle (e.g. close
            # timed out while changing modes). Never reuse it after failure.
            self._driver_cleanup_required = True
            try:
                await self._stop_browser_driver()
            except Exception:
                # Retain ownership until cleanup succeeds; do not launch twice.
                self._browser_failure = '浏览器连接清理未完成，请在活动任务结束后运行修复采集'
            raise

    def _default_headless(self):
        # Binding a content-agent browser must not expose periodic monitor tabs.
        # Interactive login explicitly requests a visible context separately.
        configured = os.environ.get('LIVE_MONITOR_HEADLESS', '1').strip().lower()
        return configured not in {'0', 'false', 'no', 'off'}

    async def _ensure_context(self, headless: bool | None = None):
        async with self._context_lock:
            await self._settle_startup()
            if headless is None and self._login_active:
                if self._login_page is not None and self._login_page.is_closed():
                    self._login_active = False
                else:
                    raise RuntimeError("正在人工登录，后台页面等待登录完成")
            # Background collection uses its configured display mode.
            if headless is None:
                target_headless = self._default_headless()
            else:
                target_headless = headless
            task = asyncio.create_task(self._start_context(target_headless))
            self._startup_task = task
            task.add_done_callback(self._observe_startup)
            try:
                return await asyncio.shield(task)
            finally:
                if task.done() and self._startup_task is task:
                    self._startup_task = None

    @staticmethod
    def _chrome_launch_options():
        # The release includes Google Chrome for Testing, with its own profile.
        # Do not pick up arbitrary executables or fall back to Microsoft Edge.
        explicit = os.environ.get('LIVE_MONITOR_BROWSER_EXE')
        if explicit:
            executable = Path(explicit).expanduser()
            if not executable.is_absolute() or not executable.is_file():
                raise ValueError('配置的 Chrome 路径不存在，请运行对应系统的环境检查')
            if os.name != 'nt' and (executable.suffix.lower() == '.exe' or not os.access(executable, os.X_OK)):
                raise ValueError('Chrome 路径必须指向本机可执行的原生浏览器')
            return {'executable_path': str(executable)}
        bundled = Path(__file__).resolve().parent.parent / 'runtime/browser/chrome-win64/chrome.exe'
        return {'executable_path': str(bundled)} if os.name == 'nt' and bundled.is_file() else {'channel': 'chrome'}

    async def _chrome_user_agent(self):
        """Use installed Chrome's version/platform consistently in both display modes.

        The site's IM transport differs for the HeadlessChrome product token. Keep
        native headless operation; do not change webdriver, sign requests or bypass
        login/challenges. Never hard-code a stale browser version.
        """
        if self._browser_user_agent is None:
            probe = await self._playwright.chromium.launch(**self._chrome_launch_options(), headless=True, timeout=12000)
            try:
                session = await probe.new_browser_cdp_session()
                version = await session.send("Browser.getVersion")
                self._browser_user_agent = version["userAgent"].replace("HeadlessChrome/", "Chrome/")
            finally:
                await probe.close()
        return self._browser_user_agent

    async def _ensure_context_locked(self, target_headless):
        if self._context is not None and target_headless != self._headless:
            await asyncio.wait_for(self._context.close(), timeout=5)
            self._context = None
        if self._context is not None:
            try:
                # Access to pages itself does not touch any user's other browser.
                if self._context.browser and self._context.browser.is_connected():
                    return self._context
            except Exception:
                pass
            # Don't drop the only handle while its process still owns the profile.
            try:
                await asyncio.wait_for(self._context.close(), timeout=5)
            except Exception:
                await self._stop_browser_driver()
            self._context = None
        if self._playwright is None:
            from playwright.async_api import async_playwright
            self._playwright = await async_playwright().start()
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        last_error = None
        portable_browser = self._chrome_launch_options().get('executable_path')
        for channel in ((None,) if portable_browser else ("chrome",)):
            options = {"user_data_dir": str(self.profile_dir), "headless": target_headless,
                       # BrowserSkill runs in this same profile with the saved login.
                       # Retain Playwright's other defaults; only allow installed extensions.
                       "ignore_default_args": ["--disable-extensions"],
                       "viewport": {"width": 1365, "height": 900}, "locale": "zh-CN",
                       "accept_downloads": False, "timeout": 12_000,
                       "user_agent": await self._chrome_user_agent()}
            if channel:
                options["channel"] = channel
            if portable_browser:
                options["executable_path"] = portable_browser
            try:
                self._context = await self._playwright.chromium.launch_persistent_context(**options)
                self._headless = target_headless
                self._context.set_default_timeout(5000)
                return self._context
            except Exception as exc:
                last_error = exc
        detail = str(last_error).lower()
        if any(token in detail for token in ('executable doesn\'t exist', 'executable does not exist', 'distribution \'chrome\' is not found')):
            message = '未找到 Google Chrome，请运行安装或环境检查后重试。'
        elif any(token in detail for token in ('exitcode=21', 'processsingleton', 'singletonlock', 'profile in use', 'user data directory is already in use')):
            message = '采集浏览器资料目录正在被占用；正在清理本工作台的连接并重试。若持续失败，请运行“修复采集”，不要删除登录资料。'
        elif 'timeout' in detail or 'timed out' in detail:
            message = '采集浏览器启动超时，正在清理本工作台的连接并重试；若持续失败，请运行“修复采集”。'
        else:
            message = '采集浏览器启动失败，正在清理本工作台的连接并重试；请运行环境检查或“修复采集”查看原因。'
        raise RuntimeError(message) from last_error

    @staticmethod
    def _navigation_allowed(url: str, login: bool = False) -> bool:
        if url == "about:blank":
            return True
        try:
            if login and url in ("https://live.douyin.com/", "https://live.douyin.com", "https://www.douyin.com/"):
                return True
            normalize_url(url)
            return True
        except ValueError:
            return False

    async def _guard_route(self, route, login: bool = False):
        request = route.request
        parsed = urlsplit(request.url)
        host = (parsed.hostname or "").lower()
        private = host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".localhost", ".internal"))
        try:
            private = private or not ipaddress.ip_address(host).is_global
        except ValueError:
            pass
        main_navigation = request.is_navigation_request() and request.frame == request.frame.page.main_frame
        if private or (main_navigation and not self._navigation_allowed(request.url, login=login)):
            await route.abort()
        elif not login and request.resource_type in {"media", "font"}:
            # Monitoring does not need to download video or audio.
            await route.abort()
        else:
            await route.continue_()

    async def _guard_product_route(self, route):
        request = route.request
        parsed = urlsplit(request.url)
        host = (parsed.hostname or "").lower()
        private = host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".localhost", ".internal"))
        try:
            private = private or not ipaddress.ip_address(host).is_global
        except ValueError:
            pass
        main_navigation = request.is_navigation_request() and request.frame == request.frame.page.main_frame
        if private or (main_navigation and not safe_product_url(request.url)):
            await route.abort()
        elif request.resource_type in {"media", "font"}:
            await route.abort()
        else:
            await route.continue_()

    def _load_product_window_state(self):
        if self._product_window_state is None:
            state = {"minutes": {}, "last_success": ""}
            try:
                data = json.loads(self._product_window_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                minutes = data.get("minutes")
                if isinstance(minutes, dict):
                    state["minutes"] = {k: dict(v) for k, v in minutes.items() if isinstance(v, dict)}
                if isinstance(data.get("last_success"), str):
                    state["last_success"] = data["last_success"]
            # Only the last three days describe today's platform behaviour.
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat(timespec="seconds")
            state["minutes"] = {minute: entry for minute, entry in state["minutes"].items()
                                if isinstance(entry.get("last"), str) and entry["last"] >= cutoff}
            self._product_window_state = state
        return self._product_window_state

    def _record_product_window(self, minute, delivered):
        """Remember which minute-of-hour actually delivered goods data."""
        state = self._load_product_window_state()
        key = str(int(minute))
        entry = dict(state["minutes"].get(key) or {})
        field = "ok" if delivered else "fail"
        entry[field] = int(entry.get(field) or 0) + 1
        entry["last"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        state["minutes"][key] = entry
        if delivered:
            state["last_success"] = entry["last"]
        try:
            self._product_window_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _product_window(self):
        """Minute-of-hour range that is actually serving data right now."""
        state = self._load_product_window_state()
        served = sorted(int(minute) for minute, entry in state["minutes"].items()
                        if str(minute).isdigit() and int(entry.get("ok") or 0) > 0)
        if served:
            return max(0, served[0] - 2), min(59, served[-1] + 2)
        return _PRODUCT_WINDOW

    def _product_exploring(self):
        """No recent success means the learned window may have moved."""
        state = self._load_product_window_state()
        last = state.get("last_success") or ""
        if not last:
            return True
        try:
            moment = datetime.fromisoformat(last)
        except ValueError:
            return True
        return (datetime.now(timezone.utc) - moment).total_seconds() > _PRODUCT_EXPLORE_MINUTES * 60

    def _dump_price_sample(self, payloads):
        """Keep one sanitized response sample when cards arrive without prices.

        Diagnostics only carry field names, which is not enough to tell a
        changed price encoding from a payload that simply has no price. This
        writes one scrubbed sample (credentials dropped, values truncated) to
        the data directory, at most every 30 minutes.
        """
        now = time.monotonic()
        if now - getattr(self, "_last_price_dump", -1e9) < 1800:
            return

        def scrub(node, depth=0):
            if depth > 12:
                return "…"
            if isinstance(node, dict):
                cleaned = {}
                for key, value in list(node.items())[:120]:
                    token = str(key).lower()
                    if any(bad in token for bad in ("token", "cookie", "signature", "bogus", "session")):
                        continue
                    cleaned[str(key)[:60]] = scrub(value, depth + 1)
                return cleaned
            if isinstance(node, list):
                return [scrub(item, depth + 1) for item in node[:20]]
            if isinstance(node, str):
                return node[:200]
            return node

        try:
            chosen = []
            for payload in payloads[:8]:
                probe = json.dumps(payload, ensure_ascii=False)[:40000]
                if re.search(r'"(?:product|promotion|goods)[^"]*"', probe, re.I):
                    chosen.append(payload)
                if len(chosen) >= 2:
                    break
            text = json.dumps([scrub(payload) for payload in chosen], ensure_ascii=False)
        except (TypeError, ValueError):
            return
        try:
            (self.data_dir / "product-price-sample.json").write_text(text[:400000], encoding="utf-8")
        except OSError:
            return
        self._last_price_dump = now
        logging.getLogger('live-monitor.collector').info(
            'Wrote a sanitized product price sample (%s chars)', min(len(text), 400000))

    async def _read_page(self, page, url: str) -> tuple[dict, str | None]:
        # Give DOM/commerce work a smaller budget than the outer collection.
        # A slow renderer must not discard fresh, room-scoped responses already
        # received in this same navigation. Never reuse a previous poll here.
        progress = {}
        # Inside the serving window the drawer is retried in-page, which needs a
        # wider budget than an ordinary status read.
        low, high = self._product_window()
        budget = 62 if low <= datetime.now().minute <= high else 26
        try:
            return await asyncio.wait_for(self._read_page_full(page, url, progress), budget)
        except TimeoutError:
            result = progress.get('result')
            if result is None and not progress.get('blocked'):
                result = extract_snapshot(progress.get('payloads', []), '', url)
            if result and result['status'] in {'live', 'offline'}:
                result = dict(result)
                result['collection_partial'] = True
                result['collection_warning'] = '页面补充信息超时，已保留本轮确认的直播状态'
                return result, None
            raise

    async def _read_page_full(self, page, url: str, progress) -> tuple[dict, str | None]:
        payloads: list[tuple[str, Any]] = []
        progress['payloads'] = payloads
        product_payloads: list[Any] = []
        product_diagnostics = {"cart_entry_found": False, "cart_candidates": 0, "commerce_responses": 0, "empty_commerce_responses": 0, "commerce_endpoint_statuses": [], "commerce_request_summaries": [], "json_payloads": 0, "dom_cards": 0, "parsed_products": 0, "blocked_statuses": [], "commerce_http_statuses": [], "product_panel_error": False, "product_panel_refresh_attempted": False, "product_panel_retry_label": "", "visible_entry_labels": []}
        response_tasks: set[asyncio.Task] = set()
        http_blocked: list[int] = []
        primary_response = asyncio.Event()

        async def handle_response(response):
            try:
                parsed = urlsplit(response.url)
                host = (parsed.hostname or "").lower()
                douyin_host = host == "douyin.com" or host.endswith(".douyin.com")
                commerce_host = any(host == root or host.endswith("." + root) for root in (
                    "jinritemai.com", "snssdk.com", "bytedance.com", "bytegoofy.com", "amemv.com"))
                if not (douyin_host or commerce_host):
                    return
                commerce_response = bool(re.search(r"(?:product|goods|promotion|ecom|commerce|cart|sku|commodity|item)", parsed.path, re.I)) and not parsed.path.rstrip("/").endswith("/getUserAuth")
                room_response = douyin_host and parsed.path in _ROOM_RESPONSE_PATHS
                profile_response = douyin_host and "/user/profile/other/" in parsed.path
                if not room_response and not commerce_response and not profile_response:
                    return
                if commerce_response and len(product_diagnostics["commerce_endpoint_statuses"]) < 12:
                    product_diagnostics["commerce_endpoint_statuses"].append({"path": parsed.path[:160], "status": response.status})
                if response.status in (401, 403, 429):
                    http_blocked.append(response.status)
                    if room_response:
                        progress['blocked'] = True
                    if commerce_response:
                        product_diagnostics["blocked_statuses"].append(response.status)
                    return
                if response.status != 200:
                    if commerce_response and len(product_diagnostics["commerce_http_statuses"]) < 8:
                        product_diagnostics["commerce_http_statuses"].append(response.status)
                    return
                response_rid = parse_qs(parsed.query).get("web_rid", [None])[0]
                current = urlsplit(page.url)
                if profile_response and "/user/" not in current.path:
                    return
                if profile_response and "/user/" in current.path:
                    expected_sec = current.path.rstrip("/").rsplit("/", 1)[-1]
                    response_sec = parse_qs(parsed.query).get("sec_user_id", [None])[0]
                    if response_sec != expected_sec:
                        return
                expected_rid = current.path.strip("/") if current.hostname == "live.douyin.com" else None
                if response_rid and expected_rid and response_rid != expected_rid:
                    return
                body = await response.body()
                if commerce_response and not body:
                    # Douyin returns 200 with a zero-byte body when it declines
                    # to serve goods data to this session. Count it so the UI can
                    # name the real reason instead of guessing a parse failure.
                    product_diagnostics["empty_commerce_responses"] += 1
                request = response.request
                if commerce_response and len(product_diagnostics["commerce_request_summaries"]) < 12:
                    summary = summarize_commerce_response(
                        parsed.path, response.status, request.method, parsed.query,
                        request.post_data or "", None)
                    summary["response_bytes"] = len(body)
                    summary["content_type"] = response.headers.get("content-type", "").split(";", 1)[0][:80]
                    summary["json_parsed"] = False
                    try:
                        payload = json.loads(body) if len(body) <= 1_500_000 else None
                    except (ValueError, TypeError, UnicodeDecodeError):
                        payload = None
                    if payload is None:
                        product_diagnostics["commerce_request_summaries"].append(summary)
                        return
                    summary.update(summarize_commerce_response(
                        parsed.path, response.status, request.method, parsed.query,
                        request.post_data or "", payload))
                    summary["response_bytes"] = len(body)
                    summary["content_type"] = response.headers.get("content-type", "").split(";", 1)[0][:80]
                    summary["json_parsed"] = True
                    product_diagnostics["commerce_request_summaries"].append(summary)
                else:
                    payload = json.loads(body)
                if len(body) <= (1_500_000 if commerce_response else 4_000_000):
                    if room_response or commerce_response:
                        if len(product_payloads) < 24:
                            product_payloads.append(payload)
                            product_diagnostics["json_payloads"] += 1
                    if commerce_response:
                        product_diagnostics["commerce_responses"] += 1
                    if not room_response and not profile_response:
                        return
                    # Keep only the public room identity from the response URL;
                    # signatures and all other query values are discarded.
                    identity_query = "web_rid=" + response_rid if response_rid and _id(response_rid) else ""
                    payloads.append((urlunsplit((parsed.scheme, parsed.netloc, parsed.path, identity_query, "")), payload))
                    primary_response.set()
            except Exception:
                return

        def on_response(response):
            task = asyncio.create_task(handle_response(response))
            response_tasks.add(task)
            task.add_done_callback(response_tasks.discard)

        page.on("response", on_response)
        try:
            nav_error = None
            document_status = None
            try:
                response = await page.goto(url, wait_until="domcontentloaded", timeout=18_000)
                document_status = response.status if response else None
                if response and response.status in (401, 403, 429):
                    http_blocked.append(response.status)
                    progress['blocked'] = True
            except Exception as exc:
                nav_error = type(exc).__name__
            if urlsplit(page.url).hostname in {"www.iesdouyin.com", "iesdouyin.com"}:
                # Official short shares can land on the mobile user share page.
                # Move the same sec_uid to its desktop profile, not a guessed room.
                canonical = normalize_url(page.url)
                await page.goto(canonical, wait_until="domcontentloaded", timeout=12_000)
            if not self._navigation_allowed(page.url):
                return empty_snapshot(url, "链接跳转到了不支持的地址；请直接提供 live.douyin.com 直播间地址。", "error"), None
            # Bounded settling allows ordinary page requests to complete. This is
            # not an attempt to bypass challenges or continuously retry them.
            await page.wait_for_timeout(2200)
            if not primary_response.is_set():
                try:
                    await asyncio.wait_for(primary_response.wait(), timeout=4)
                except TimeoutError:
                    pass
            scripts = await page.locator("script").evaluate_all("els => els.map(e => e.textContent || '').filter(t => /roomStore|roomInfo|room_info|room_data|live_status|userInfo|RENDER_DATA|goods|product|promotion|ecom|commerce|cart/.test(t) || t.startsWith('%7B')).slice(0, 80)")
            for state in decode_page_json(scripts):
                payloads.append(("douyin-page-state", state))
                if len(product_payloads) < 30:
                    product_payloads.append(state)
            visible = await page.evaluate(r"""() => ({
                text: document.body?.innerText || '',
                avatar: [...document.querySelectorAll(location.hostname === 'live.douyin.com'
                    ? '[data-e2e="user-live-avatar"] img'
                    : '[data-e2e="user-info"] img')]
                    .map(img => img.currentSrc || img.src || '').find(Boolean) || '',
                metrics: [...document.querySelectorAll('span, div, p')].slice(0, 6000).map(el => {
                    // Avoid repeatedly laying out and reading every ancestor's
                    // full subtree on a large live page.
                    if (el.childElementCount > 3) return '';
                    const t = (el.textContent || '').replace(/\s+/g, ' ').trim();
                    return t.length <= 50 && el.getClientRects().length ? t : '';
                }).filter(t => /^(?:在线观众|当前在线|在线人数|正在观看)\s*[·:：]?\s*[\d,.]+\s*[万亿wWkKmM]?\+?$/.test(t)
                    || /^[\d,.]+\s*[万亿wWkKmM]?\+?\s*人(?:在线|正在观看)$/.test(t)).slice(0, 30)
            })""")
            # Verification interstitials may have an empty body. The visible
            # browser title still identifies the challenge; never try to solve it.
            title = await page.title()
            text = visible["text"]
            if response_tasks:
                await asyncio.wait(response_tasks, timeout=1.5)
            result = extract_snapshot(payloads, text, page.url, visible["metrics"])
            if result['status'] in {'live', 'offline'}:
                progress['result'] = dict(result)
            if not result.get("avatar_url"):
                result["avatar_url"] = _image_url(visible.get("avatar"))
            result["products"] = extract_products(product_payloads)
            product_diagnostics["parsed_products"] = len(result["products"])
            # Optional commerce enrichment must never discard a confirmed room status.
            try:
                cooldown_until, cooldown_streak = self._product_cooldown.get(url, (0.0, 0))
                cooling = time.monotonic() < cooldown_until
                if cooling:
                    product_diagnostics["product_capture_cooling_down"] = round(cooldown_until - time.monotonic())
                # Real-time mode: every poll tries the drawer. The learned
                # minute range is still recorded (and shown) for analysis, but
                # it no longer gates attempts, so a new card shows up within one
                # poll instead of waiting for an hourly window.
                minute_now = datetime.now().minute
                low, high = self._product_window()
                within = low <= minute_now <= high
                product_diagnostics["product_window"] = f"{low:02d}-{high:02d}"
                product_diagnostics["product_window_hit"] = within
                skip_reason = "cooldown" if cooling else ""
                async with asyncio.timeout(46):
                    if result["status"] == "live" and urlsplit(page.url).hostname == "live.douyin.com" and not skip_reason:
                        # The room response may contain only the currently explained
                        # card. Expand the read-only goods drawer to collect the full
                        # list, even when that partial response already had products.
                        # Never trigger purchase or add-to-cart controls here.
                        try:
                            product_diagnostics["visible_entry_labels"] = await page.evaluate(r"""() => {
                              const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
                              return [...document.querySelectorAll('button,[role="button"],a,[aria-label],[title],[data-e2e],[data-testid]')]
                                .filter(visible).map(el => [el.getAttribute('aria-label'), el.getAttribute('title'), el.getAttribute('data-e2e'), el.getAttribute('data-testid'), el.innerText]
                                  .filter(Boolean).join(' ').replace(/\s+/g,' ').trim()).filter(Boolean).filter((v,i,a) => a.indexOf(v) === i).slice(0,80);
                            }""")
                            cart_result = await page.evaluate(r"""() => {
                              const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
                              const selectors = 'button,[role="button"],a,[aria-label],[title],[data-e2e],[data-testid],[class*="cart" i],[class*="goods" i],[class*="product" i]';
                              const candidates = [...document.querySelectorAll(selectors)].filter(visible);
                              const matches = candidates.map(el => {
                                const label = [el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('data-e2e'),el.getAttribute('data-testid'),typeof el.className === 'string' ? el.className : '',el.innerText]
                                  .filter(Boolean).join(' ').replace(/\s+/g,' ').trim();
                                const commerceEntry = /小黄车|全部商品|购物袋|购物车|商品列表|商品橱窗|直播商品|讲解商品|查看商品|查看橱窗|选品列表|商品\s*\d+\s*件|\d+\s*件商品|yellow.?cart|shop.?cart|goods.?list|product.?list/i.test(label);
                                const unsafe = /购买|加购|下单|支付|去看看|立即抢|立即购买|checkout|add.?to.?cart/i.test(label);
                                const clickable = el.matches('button,a,[role="button"]') || getComputedStyle(el).cursor === 'pointer';
                                return {el,label,commerceEntry,unsafe,clickable};
                              }).filter(item => item.commerceEntry && !item.unsafe);
                              const target = matches.find(item => item.clickable && item.label.length <= 180);
                              if (!target) return {opened:false,candidates:matches.length};
                              target.el.click();
                              return {opened:true,candidates:matches.length};
                            }""")
                            product_diagnostics["cart_entry_found"] = bool(cart_result.get("opened"))
                            product_diagnostics["cart_candidates"] = int(cart_result.get("candidates", 0))
                            if cart_result.get("opened"):
                                await page.wait_for_timeout(1600)
                                if response_tasks:
                                    await asyncio.wait(response_tasks, timeout=2)
                                result["products"] = extract_products(product_payloads)
                            # A failed Douyin goods drawer exposes a local retry action.
                            # Retry that panel once without reloading the live page.
                            refresh_result = await page.evaluate(r"""() => {
                              const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
                              const errors = [...document.querySelectorAll('div,section,aside,[role="dialog"]')].filter(el =>
                                visible(el) && /服务异常/.test(el.innerText || '') && (el.innerText || '').length < 1200)
                                .sort((a,b) => (a.innerText || '').length - (b.innerText || '').length);
                              if (!errors.length) return {failed:false,clicked:false};
                              const retryText = /(?:刷新|重试|重新加载|再试一次|再次尝试|重新获取)/;
                              const unsafeText = /购买|加购|下单|支付|立即抢|立即购买|checkout|add.?to.?cart/i;
                              for (const errorNode of errors.slice(0,8)) {
                                let scope = errorNode;
                                for (let depth=0; scope && depth<8; depth++,scope=scope.parentElement) {
                                  const scopeText = (scope.innerText || '').trim();
                                  if (scopeText.length > 1200) break;
                                  const candidates = [...scope.querySelectorAll('button,[role="button"],a,[onclick],[class*="refresh" i],[class*="retry" i],span,div')]
                                    .filter(visible).map(el => {
                                      const classes = typeof el.className === 'string' ? el.className : '';
                                      const identity = [el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('data-e2e'),el.getAttribute('data-testid'),classes].filter(Boolean).join(' ');
                                      return {el,label:(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').replace(/\s+/g,'').trim(),identity};
                                    })
                                    .filter(item => item.label.length <= 32 && !unsafeText.test(item.label)
                                      && (retryText.test(item.label) || /(?:refresh|retry|reload)/i.test(item.identity)));
                                  candidates.sort((a,b) => {
                                    const ra=a.el.getBoundingClientRect(), rb=b.el.getBoundingClientRect();
                                    return a.label.length-b.label.length || (ra.width*ra.height)-(rb.width*rb.height);
                                  });
                                  for (const item of candidates) {
                                    let target=item.el;
                                    for (let n=0; target && n<3 && !target.matches('button,a,[role="button"],[onclick]') && getComputedStyle(target).cursor!=='pointer'; n++) target=target.parentElement;
                                    if (!target || !scope.contains(target)) continue;
                                    target.click();
                                    return {failed:true,clicked:true,label:item.label || 'refresh-control'};
                                  }
                                }
                              }
                              return {failed:true,clicked:false};
                            }""")
                            product_diagnostics["product_panel_error"] = bool(refresh_result.get("failed"))
                            product_diagnostics["product_panel_refresh_attempted"] = bool(refresh_result.get("clicked"))
                            product_diagnostics["product_panel_retry_label"] = str(refresh_result.get("label") or "")[:24]
                            if refresh_result.get("clicked"):
                                await page.wait_for_timeout(1800)
                                if response_tasks:
                                    await asyncio.wait(response_tasks, timeout=2)
                                result["products"] = extract_products(product_payloads)
                            dom_products = await page.evaluate(r"""() => {
                              const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
                              const cards = [...document.querySelectorAll('[data-product-id],[data-goods-id],[data-item-id],[data-promotion-id],[data-e2e*="product" i],[data-e2e*="goods" i],[class*="product-card" i],[class*="product-item" i],[class*="goods-item" i],[class*="goods-card" i]')]
                                .filter(visible).slice(0, 120).map(el => {
                                  const attr = ['data-product-id','data-goods-id','data-item-id','data-promotion-id','data-id'].map(k => el.getAttribute(k)).find(Boolean);
                                  const link = el.matches('a[href]') ? el.href : el.querySelector('a[href]')?.href || '';
                                  const image = el.querySelector('img');
                                  const lines = (el.innerText || '').split(/\n+/).map(s => s.trim()).filter(Boolean);
                                  const title = el.getAttribute('title') || el.getAttribute('aria-label') || image?.alt || lines.find(s => s.length >= 2 && !/[¥￥￥]|\d+(?:\.\d+)?\s*元/.test(s)) || '';
                                  const price = lines.find(s => /[¥￥]|\d+(?:\.\d+)?\s*元/.test(s)) || '';
                                  const idFromLink = link.match(/[?&](?:product_id|goods_id|item_id|promotion_id)=([^&#]+)/i)?.[1] || '';
                                  const id = attr || idFromLink || (title ? 'dom:' + title.slice(0, 90) : '');
                                  return id && title ? {product_id:id,name:title.slice(0,240),price,image_url:image?.currentSrc || image?.src || '',product_url:link} : null;
                                }).filter(Boolean);
                              const money = /(?:[¥￥]\s*[\d,.]+|[\d,.]+(?:\.\d+)?\s*元)/;
                              const trustedImage = raw => {
                                try {
                                  const host = new URL(raw, location.href).hostname.toLowerCase();
                                  return ['ecombdimg.com','douyinpic.com','douyincdn.com','byteimg.com','ibytedtos.com','pstatp.com','jinritemai.com']
                                    .some(suffix => host === suffix || host.endsWith('.' + suffix));
                                } catch { return false; }
                              };
                              const imageNodes = [...document.images].filter(visible).slice(0, 500);
                              for (const image of imageNodes) {
                                const imageUrl = image.currentSrc || image.src || '';
                                if (!trustedImage(imageUrl)) continue;
                                let node = image;
                                for (let depth = 0; node && depth < 7; depth++, node = node.parentElement) {
                                  const rawText = (node.innerText || '').trim();
                                  if (!rawText || rawText.length > 520 || node.querySelectorAll('img').length > 3) continue;
                                  const lines = rawText.split(/\n+/).map(s => s.trim()).filter(Boolean);
                                  const price = lines.find(s => money.test(s));
                                  if (!price) continue;
                                  const title = image.alt || node.getAttribute('title') || lines.find(s =>
                                    s.length >= 3 && s.length <= 180 && !money.test(s) &&
                                    !/^(?:商品详情|全部商品|加入购物车|立即购买|领券|优惠券|已售|销量)/.test(s));
                                  if (!title) continue;
                                  const attr = ['data-product-id','data-goods-id','data-item-id','data-promotion-id','data-id'].map(k => node.getAttribute(k)).find(Boolean);
                                  const link = node.matches('a[href]') ? node.href : node.querySelector('a[href]')?.href || '';
                                  const idFromLink = link.match(/[?&](?:id|product_id|goods_id|item_id|promotion_id)=([^&#]+)/i)?.[1] || '';
                                  const id = attr || idFromLink || 'dom:' + title.slice(0, 90);
                                  const found = cards.find(item => item.product_id === id || item.name === title);
                                  const candidate = {product_id:id,name:title.slice(0,240),price,image_url:imageUrl,product_url:link};
                                  if (found) {
                                    found.price ||= candidate.price;
                                    found.image_url ||= candidate.image_url;
                                    found.product_url ||= candidate.product_url;
                                  } else {
                                    cards.push(candidate);
                                  }
                                  break;
                                }
                              }
                              return cards;
                            }""")
                            product_diagnostics["dom_cards"] = len(dom_products)
                            if dom_products:
                                product_payloads.append({"dom_product_cards": dom_products})
                                result["products"] = extract_products(product_payloads)
                                product_diagnostics["parsed_products"] = len(result["products"])
                        except Exception:
                            pass
                    # Read-only API fallback uses the current browser session and the
                    # confirmed real room ID, never the public web_rid as a substitute.
                    def products_complete():
                        return bool(result["products"]) and all(
                            p.get("price") and p.get("image_url")
                            for p in result["products"]
                        )

                    incomplete = not products_complete()
                    if result["status"] == "live" and incomplete and not skip_reason and result.get("room_id") and urlsplit(page.url).hostname == "live.douyin.com" and not product_diagnostics["blocked_statuses"]:
                        author_id = ""
                        pending = [(payload, 0) for _, payload in payloads]
                        scanned = 0
                        while pending and scanned < 12000:
                            node, depth = pending.pop()
                            scanned += 1
                            if depth > 20:
                                continue
                            if isinstance(node, list):
                                pending.extend((n, depth + 1) for n in node[:200])
                            elif isinstance(node, dict):
                                if _id(_first(node, "id_str", "id", "room_id", "roomId")) == result["room_id"]:
                                    owner = _dict(_first(node, "owner", "anchor"))
                                    author_id = _id(_first(owner, "id_str", "id", "user_id")) or author_id
                                pending.extend((n, depth + 1) for n in list(node.values())[:300] if isinstance(n, (dict, list)))
                        product_diagnostics["api_fallback"] = []
                        for path, method in (("/live/promotions/page/", "POST"),):
                            try:
                                response = await page.evaluate(r"""async ({path,method,roomId,authorId}) => {
                                  const controller = new AbortController();
                                  const timer = setTimeout(() => controller.abort(), 2500);
                                  try {
                                    const browserVersion = navigator.userAgent.match(/(?:Chrome|Edg)\/([\d.]+)/)?.[1] || '';
                                    const params = new URLSearchParams({aid:'6383',device_platform:'webapp',channel:'channel_pc_web',
                                      room_id:roomId,offset:'0',limit:'50',pc_client_type:'1',cookie_enabled:'true',
                                      browser_language:navigator.language || 'zh-CN',browser_platform:navigator.platform || 'Win32',
                                      browser_name:/Edg\//.test(navigator.userAgent) ? 'Edge' : 'Chrome',browser_version:browserVersion});
                                    if(authorId) params.set('author_id', authorId);
                                    if(method === 'GET') {params.set('app_name','douyin_web');params.set('device_platform','web');}
                                    const res = await fetch(path + '?' + params, {method,credentials:'same-origin',signal:controller.signal,
                                      headers:{Accept:'application/json',...(method === 'POST' ? {'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8'} : {})},
                                      ...(method === 'POST' ? {body:''} : {})});
                                    if(!res.ok) return {status:res.status};
                                    const body = await res.text();
                                    return {status:res.status,payload:body.length <= 1500000 ? JSON.parse(body) : null};
                                  } catch {return {status:0};} finally {clearTimeout(timer);}
                                }""", {"path": path, "method": method, "roomId": result["room_id"], "authorId": author_id})
                                status = response.get("status", 0)
                                product_diagnostics["api_fallback"].append({"path": path, "status": status})
                                if status in (401, 403, 429):
                                    product_diagnostics["blocked_statuses"].append(status)
                                    break
                                payload = response.get("payload")
                                if isinstance(payload, dict):
                                    product_payloads.append(payload)
                                    result["products"] = extract_products(product_payloads)
                                    if products_complete():
                                        break
                            except Exception:
                                break
                if (result["status"] == "live" and not skip_reason
                        and not result["products"] and not product_diagnostics["blocked_statuses"]
                        and urlsplit(page.url).hostname == "live.douyin.com"):
                    # Polls are frequent now, so one short in-place retry is
                    # enough: long in-page waits made every collection overrun
                    # and pushed rooms past their interval.
                    await page.wait_for_timeout(4500)
                    if response_tasks:
                        await asyncio.wait(response_tasks, timeout=2)
                    result["products"] = extract_products(product_payloads)
                    if not result["products"]:
                        retried = await page.evaluate(r"""() => {
                          const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
                          const retry = [...document.querySelectorAll('button,[role="button"],span,div')]
                            .filter(visible).find(el => /^(?:刷新|重试|重新加载)$/.test((el.innerText || '').replace(/\s+/g,'').trim()));
                          if (retry) { retry.click(); return 'retry'; }
                          const cart = document.querySelector('[data-e2e="yellowCart-container"]') || document.querySelector('[class*="yellowCart" i]');
                          if (cart) { cart.click(); return 'cart'; }
                          return '';
                        }""")
                        if retried:
                            await page.wait_for_timeout(2500)
                            if response_tasks:
                                await asyncio.wait(response_tasks, timeout=2)
                            result["products"] = extract_products(product_payloads)
                if result["status"] == "live" and not skip_reason:
                    delivered = bool(result["products"]) and (
                        product_diagnostics["commerce_responses"] > 0 or product_diagnostics["dom_cards"] > 0)
                    self._record_product_window(minute_now, delivered)
                if result["products"]:
                    self._product_cooldown.pop(url, None)
                elif (result["status"] == "live"
                      and not skip_reason
                      and not product_diagnostics["blocked_statuses"]
                      and product_diagnostics["empty_commerce_responses"]):
                    # Inside the serving window, allow a few quick retries (the
                    # window is short); fall back to a long pause afterwards.
                    streak = cooldown_streak + 1
                    # 45s → 90 → 180 → 360 → 480s cap: back off only while the
                    # refusal lasts, and never slower than that cap.
                    pause = min(480, 45 * (2 ** min(streak - 1, 4)))
                    self._product_cooldown[url] = (time.monotonic() + pause, streak)
                    product_diagnostics["product_capture_cooldown_seconds"] = pause
            except TimeoutError:
                product_diagnostics["enrichment_timeout"] = True
            product_diagnostics["product_shapes"] = product_shapes(product_payloads)
            product_diagnostics["price_field_stats"] = product_price_field_stats(product_payloads)
            product_diagnostics["parsed_products"] = len(result["products"])
            product_diagnostics["parsed_products_with_price"] = sum(bool(p.get("price")) for p in result["products"])
            # Temporary: when cards arrive without any usable price, keep one
            # sanitized payload sample so the current price encoding can be
            # inspected offline. Written at most once every 30 minutes.
            if result["products"] and not product_diagnostics["parsed_products_with_price"]:
                self._dump_price_sample(product_payloads)
            result["product_diagnostics"] = product_diagnostics
            if result["status"] == "unknown" and re.search(r"验证码|安全验证|验证中间页|Security Verification|Verify (?:you|your)", title, re.I):
                result.update(status="blocked", error="抖音要求完成安全验证，请点击右上角“抖音登录”人工完成；完成后自动继续监控。")
            elif result["status"] == "unknown" and http_blocked:
                result.update(status="blocked", error=f"抖音返回访问限制（HTTP {http_blocked[-1]}），请人工登录或稍后重试。")
            elif result["status"] == "unknown" and nav_error:
                result.update(error="直播页面加载未完成或网络连接失败，请稍后重试。")
            elif result["status"] == "unknown" and not text and not title and not scripts and not payloads:
                result.update(error="直播页面返回空白内容，无法确认直播状态；请检查页面加载或平台访问限制。")
            result['collection_diagnostics'] = {
                'document_status': document_status,
                'blank_page': not text and not title and not scripts and not payloads,
                'navigation_failed': nav_error is not None,
                'payload_count': len(payloads),
            }
            if result["status"] in {"unknown", "blocked"}:
                import logging
                # Empty/partially hydrated pages can repeat while Douyin is
                # loading or presenting a challenge. Rate-limit identical
                # warnings so logging cannot add avoidable event-loop work.
                log_key = (urlsplit(url).path, result['status'])
                now = time.monotonic()
                if now - self._last_unknown_log.get(log_key, 0) >= 60:
                    self._last_unknown_log[log_key] = now
                    logging.getLogger('live-monitor.collector').warning(
                        'Unconfirmed room=%s status=%s title=%r text_length=%s scripts=%s payloads=%s navigation_error=%s',
                        urlsplit(url).path, result['status'], title[:100], len(text), len(scripts), len(payloads), nav_error)
            next_url = None
            if urlsplit(page.url).hostname != "live.douyin.com" and result.get("web_rid"):
                try:
                    next_url = normalize_url("https://live.douyin.com/" + result["web_rid"])
                except ValueError:
                    pass
            if urlsplit(page.url).hostname != "live.douyin.com" and not next_url and result["status"] != "offline":
                # These selectors scope live links to the profile's own avatar.
                links = await page.locator('[data-e2e="user-live-avatar"] a[href], a[data-e2e="user-live-avatar"][href], [data-e2e="user-info"] a[href*="live.douyin.com"]').evaluate_all("els => els.map(e => e.href)")
                for link in links[:5]:
                    try:
                        candidate = normalize_url(link)
                        if urlsplit(candidate).hostname == "live.douyin.com":
                            next_url = candidate
                            break
                    except ValueError:
                        pass
            return result, next_url
        finally:
            page.remove_listener("response", on_response)
            pending = list(response_tasks)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    async def collect(self, url: str) -> dict:
        import time, logging
        began=time.monotonic()
        result=await self._collect(url)
        elapsed=time.monotonic()-began
        errors, unknown = self._failures_by_url.get(url, (0, 0))
        self._consecutive_errors = errors + 1 if result['status'] == 'error' else 0
        self._consecutive_unknown = unknown + 1 if result['status'] == 'unknown' else 0
        if len(self._failures_by_url) >= 1000 and url not in self._failures_by_url:
            self._failures_by_url.pop(next(iter(self._failures_by_url)))
        self._failures_by_url[url] = (self._consecutive_errors, self._consecutive_unknown)
        if elapsed>20 or self._consecutive_errors:
            logging.getLogger('live-monitor.collector').info('Collection status=%s duration=%.1fs consecutive_errors=%s',result['status'],elapsed,self._consecutive_errors)
        # A verification challenge is a waiting state, not a broken browser:
        # surface it once, keep the instance alive, and let chat/audio continue.
        if self._looks_like_challenge(result):
            await self._raise_challenge(result)
        elif self._challenge_active and result['status'] in ('live', 'offline'):
            await self._clear_challenge()
        # Preserve interactive login and media writers. Repeated unknown is not proof of offline.
        if (self._consecutive_errors>=3 or self._consecutive_unknown>=5) and time.monotonic()-self._last_recovery>=300:
            if self._challenge_active and time.monotonic() - (self._challenge_since or 0) < 3600:
                if not getattr(self, '_challenge_wait_logged', False):
                    self._challenge_wait_logged = True
                    logging.getLogger('live-monitor.collector').warning(
                        'Auto-recovery paused: a Douyin verification challenge is waiting for the operator. '
                        'The browser instance is kept so chat and audio writers stay connected.')
            elif self._recoveries >= 2:
                if not getattr(self, '_recovery_exhausted_logged', False):
                    self._recovery_exhausted_logged = True
                    logging.getLogger('live-monitor.collector').error(
                        'Collector stopped auto-recovery after %s restarts: pages keep coming back empty. '
                        'This is normally a Douyin verification challenge; open the login window and solve it by hand.',
                        self._recoveries)
                    self._record_event('challenge',
                                       '抖音要求人工验证：采集页面连续返回空白，已停止自动重启。'
                                       '请点右上角“抖音登录”完成验证，完成后会自动恢复采集。')
            else:
                async with self._lock:
                    login_open=self._login_page is not None and not self._login_page.is_closed()
                    # Long-lived chat tabs must not veto recovery forever. They
                    # reconnect after context closure; in-flight reads still finish.
                    readers = self._active_pages - self._chat_pages
                    if not self._login_active and not login_open and not readers and self._context is not None:
                        try:
                            # Closing only the context left the same browser process
                            # (and a possibly wedged renderer) alive, and every later
                            # page still came back empty. Stop the whole driver so the
                            # next launch is a genuinely fresh browser.
                            await self._stop_browser_driver()
                            self._login_page=None
                            self._headless=self._default_headless()
                            self._recoveries += 1
                            logging.getLogger('live-monitor.collector').warning(
                                'Collector browser driver restarted after repeated unavailable observations (restart %s of 2); media writers retained',
                                self._recoveries)
                        except Exception:
                            logging.getLogger('live-monitor.collector').warning('Collector reset did not complete; retained context for later recovery')
                        self._last_recovery=time.monotonic()
                        self._consecutive_errors=0
                        self._consecutive_unknown=0
                        self._failures_by_url.clear()
        return result

    async def _collect(self, url: str) -> dict:
        try:
            url = normalize_url(url)
        except ValueError as exc:
            return empty_snapshot(str(url)[:300], str(exc), "error")
        page = None
        began = asyncio.get_running_loop().time()
        try:
            async with self._slots:
                began = asyncio.get_running_loop().time()
                async with asyncio.timeout(32):
                    async with self._lock:
                        context = await self._ensure_context()
                        page = await context.new_page()
                        self._active_pages.add(page)
                    await page.route("**/*", self._guard_route)
                    result, next_url = await self._read_page(page, url)
                    # Offline rooms can omit the avatar while still identifying
                    # their owner. Read that exact owner's public profile, never
                    # a recommendation or the logged-in viewer's profile.
                    profile_url = result.pop('_avatar_profile_url', None)
                    remaining = 30 - (asyncio.get_running_loop().time() - began)
                    if (result['status'] == 'offline' and not result.get('avatar_url')
                            and profile_url and remaining >= 8):
                        try:
                            profile, _ = await asyncio.wait_for(
                                self._read_page(page, profile_url), timeout=min(10, remaining - 1))
                            if profile.get('avatar_url'):
                                result['avatar_url'] = profile['avatar_url']
                        except Exception:
                            pass  # Preserve the confirmed offline observation.
                    # A blank/partially hydrated page is not an offline signal.
                    # Retry once in a fresh page, without resetting the shared
                    # context used by chat or touching the saved login profile.
                    remaining = 30 - (asyncio.get_running_loop().time() - began)
                    if result["status"] == "unknown" and remaining >= 8:
                        async with self._lock:
                            old_page = page
                            page = await context.new_page()
                            self._active_pages.add(page)
                            try:
                                await asyncio.wait_for(old_page.close(), timeout=2)
                            finally:
                                self._active_pages.discard(old_page)
                        await page.route("**/*", self._guard_route)
                        try:
                            retry_result, retry_url = await asyncio.wait_for(
                                self._read_page(page, url), timeout=remaining - 1)
                            result, next_url = retry_result, retry_url
                        except TimeoutError:
                            # Preserve the first observation and the outer
                            # collection deadline; never turn a timeout offline.
                            pass
                    if next_url and result["status"] != "offline":
                        profile_result = result
                        try:
                            live_result, _ = await asyncio.wait_for(self._read_page(page, next_url), timeout=12)
                        except Exception:
                            if profile_result.get("stream_url"):
                                return profile_result
                            raise
                        same_room = not (profile_result.get("room_id") and live_result.get("room_id")) or profile_result["room_id"] == live_result["room_id"]
                        if live_result["status"] in {"live", "offline"} and same_room:
                            if live_result.get("followers") is None:
                                live_result["followers"] = profile_result.get("followers")
                            if live_result["status"] == "live":
                                for field in ("stream_url", "stream_choices", "online", "online_display"):
                                    if live_result.get(field) is None:
                                        live_result[field] = profile_result.get(field)
                                if not live_result.get("products"):
                                    live_result["products"] = profile_result.get("products", [])
                            result = live_result
                        elif profile_result.get("stream_url"):
                            # The profile supplied a real room-scoped stream;
                            # a slower live-page load must not discard it.
                            result = profile_result
                        else:
                            result = live_result
                    return result
        except TimeoutError:
            return {**empty_snapshot(url, "本轮页面响应超时，正在自动重试；上次确认结果保留。", "error"),
                    "error_code": "collection_timeout"}
        except ImportError:
            return empty_snapshot(url, "采集依赖 Playwright 尚未安装，请运行本项目安装脚本。", "error")
        except RuntimeError as exc:
            return empty_snapshot(url, str(exc)[:300], "error")
        except Exception:
            return empty_snapshot(url, "采集浏览器访问失败，请重试；若要求登录或验证，请打开抖音登录。", "error")
        finally:
            if page is not None:
                self._active_pages.discard(page)
                try:
                    await asyncio.wait_for(page.close(), timeout=3)
                except Exception:
                    pass

    async def fetch_product_link_price(self, raw_url: str, expected_product_ids=()) -> dict | None:
        """Read only this product's confirmed current price from its detail page."""
        url = safe_product_url(raw_url)
        if not url or self._login_active:
            return None
        query = parse_qs(urlsplit(url).query)
        product_id = next((query[key][0] for key in
                           ("id", "product_id", "promotion_id", "goods_id", "item_id")
                           if query.get(key)), "")
        async with self._product_details_lock:
            if self._login_active:
                return None
            page = None
            try:
                async with asyncio.timeout(12):
                    async with self._lock:
                        context = await self._ensure_context()
                        page = await context.new_page()
                        self._active_pages.add(page)
                    await page.route("**/*", self._guard_product_route)
                    json_price = {"value": ""}
                    json_payloads = []
                    response_tasks = set()

                    async def inspect_response(response):
                        try:
                            parsed = urlsplit(response.url)
                            host = (parsed.hostname or "").lower()
                            trusted = (host == "douyin.com" or host.endswith(".douyin.com")
                                       or host == "jinritemai.com" or host.endswith(".jinritemai.com"))
                            headers = response.headers
                            content_type = headers.get("content-type", "").lower()
                            length = int(headers.get("content-length", "0") or 0)
                            if (not trusted or response.status != 200
                                    or response.request.resource_type not in {"xhr", "fetch"}
                                    or "json" not in content_type or length > 1_500_000):
                                return
                            body = await response.text()
                            if len(body) <= 1_500_000:
                                payload = json.loads(body)
                                if len(json_payloads) < 40:
                                    json_payloads.append(payload)
                                if not json_price["value"]:
                                    json_price["value"] = extract_link_product_price(
                                        [payload], product_id, expected_product_ids)
                        except Exception:
                            return

                    def capture_response(response):
                        if len(response_tasks) >= 40:
                            return
                        task = asyncio.create_task(inspect_response(response))
                        response_tasks.add(task)
                        task.add_done_callback(response_tasks.discard)

                    page.on("response", capture_response)
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=8000)
                    if not response or response.status != 200:
                        return None
                    navigation_status = response.status
                    await page.wait_for_timeout(900)
                    try:
                        scripts = await page.locator("script").evaluate_all(
                            "els => els.map(e => e.textContent || '').filter(Boolean).slice(0, 80)")
                        json_payloads.extend(decode_page_json(scripts)[:40])
                    except Exception:
                        pass
                    title = await page.title()
                    body = page.locator("body")
                    visible_price = ""
                    visible_price_candidates = 0
                    body_text = ""
                    for _ in range(7):
                        body_text = await body.inner_text(timeout=1500)
                        if re.search(r"验证码|安全验证|人机验证|访问受限|Security Verification|Verify (?:you|your)",
                                      f"{title} {body_text[:1200]}", re.I):
                            return None
                        if not json_price["value"] and product_id:
                            json_price["value"] = extract_link_product_price(
                                json_payloads, product_id, expected_product_ids)
                        if not visible_price:
                            try:
                                candidates = await page.evaluate(r"""() => {
                                  const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
                                  const nodes = [...document.querySelectorAll('body *')].filter(el =>
                                    visible(el) && el.children.length === 0 && /[¥￥]\s*\d|\d+(?:\.\d{1,2})?\s*元/.test(el.innerText || ''));
                                  return nodes.slice(0, 100).map(el => {
                                    let struck = false, labels = [];
                                    for (let node = el, depth = 0; node && depth < 5; node = node.parentElement, depth++) {
                                      const style = getComputedStyle(node);
                                      struck ||= style.textDecorationLine.includes('line-through');
                                      labels.push(typeof node.className === 'string' ? node.className : '');
                                      labels.push(node.getAttribute('aria-label') || '', node.getAttribute('title') || '');
                                    }
                                    return {text:(el.innerText || '').trim(), struck, labels:labels.join(' ').slice(0, 400),
                                      context:(el.parentElement?.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 160)};
                                  });
                                }""")
                                visible_price_candidates = max(visible_price_candidates, len(candidates))
                                visible_price = extract_visible_product_price(candidates)
                            except Exception:
                                pass
                        if json_price["value"] or visible_price:
                            break
                        if _ + 1 < 7:
                            await page.wait_for_timeout(500)
                    if response_tasks:
                        await asyncio.gather(*list(response_tasks), return_exceptions=True)
                    price_diagnostics = {}
                    if not json_price["value"] and product_id:
                        json_price["value"] = extract_link_product_price(
                            json_payloads, product_id, expected_product_ids,
                            diagnostics=price_diagnostics)
                    landing = urlsplit(page.url)
                    page_probe = f"{title} {body_text[:1200]}"
                    if re.search(r"登录|扫码登录|login|sign in", page_probe, re.I):
                        page_state = "login"
                    elif re.search(r"商品不存在|商品已下架|页面不存在|not found|unavailable", page_probe, re.I):
                        page_state = "unavailable"
                    elif not body_text.strip():
                        page_state = "empty"
                    else:
                        page_state = "content"
                    payload_fields = set()
                    api_statuses = set()
                    payload_stack = list(json_payloads)
                    payload_nodes = 0
                    while payload_stack and payload_nodes < 3000:
                        node = payload_stack.pop()
                        payload_nodes += 1
                        if isinstance(node, dict):
                            normalized = {re.sub(r"[^a-z0-9]", "", str(key).lower()): child
                                          for key, child in list(node.items())[:120]}
                            status_code = normalized.get("statuscode")
                            sub_status_code = normalized.get("substatuscode")
                            fatal_ids = normalized.get("fatalitemids")
                            if (isinstance(status_code, (str, int)) and not isinstance(status_code, bool)
                                    or isinstance(sub_status_code, (str, int)) and not isinstance(sub_status_code, bool)
                                    or isinstance(fatal_ids, (list, dict))):
                                code = lambda value: str(value)[:24] if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
                                fatal_count = len(fatal_ids) if isinstance(fatal_ids, (list, dict)) else 0
                                api_statuses.add((code(status_code), code(sub_status_code), fatal_count))
                            for key, child in list(node.items())[:120]:
                                key_text = str(key)
                                if re.search(r"product|goods|item|promotion|price|sku|error|status|code|detail", key_text, re.I):
                                    payload_fields.add(key_text[:48])
                                if isinstance(child, (dict, list)):
                                    payload_stack.append(child)
                        elif isinstance(node, list):
                            payload_stack.extend(node[:120])
                    price_diagnostics.update({
                        "navigation_status": navigation_status,
                        "landing": f"{landing.hostname or ''}{landing.path[:160]}",
                        "page_state": page_state,
                        "json_payloads": len(json_payloads),
                        "body_chars": len(body_text),
                        "payload_fields": ",".join(sorted(payload_fields)[:30]),
                        "api_statuses": sorted(api_statuses)[:8],
                        "visible_price_candidates": visible_price_candidates,
                        # 2001/2002/2003/1009 or fatal_item_ids means Douyin
                        # itself rejected the item for this session; retrying in
                        # minutes only adds traffic to a refusing endpoint.
                        "platform_refused": any(
                            fatal_count > 0 or sub_status in {"2001", "2002", "2003", "1009"}
                            for _, sub_status, fatal_count in api_statuses),
                    })
                    return {"price": json_price["value"] or visible_price,
                            "price_diagnostics": price_diagnostics}
            except asyncio.CancelledError:
                raise
            except Exception:
                return None
            finally:
                if page is not None:
                    self._active_pages.discard(page)
                    try:
                        await asyncio.wait_for(page.close(), timeout=2)
                    except Exception:
                        pass

    async def has_saved_login(self) -> bool:
        """Inspect presence only; never return credentials or claim platform acceptance."""
        if self._context is not None and self._context.browser is not None and not self._context.browser.is_connected():
            await self.finish_login()
        context = self._context or await self._ensure_context()
        cookies = await context.cookies("https://live.douyin.com/")
        now = datetime.now(timezone.utc).timestamp()
        return any(c.get("name") in {"sessionid", "sessionid_ss"}
                   and bool(c.get("value")) and (c.get("expires", -1) == -1 or c.get("expires", 0) > now)
                   for c in cookies)

    async def prepare_login_panel(self, page):
        await page.goto("https://live.douyin.com/", wait_until="domcontentloaded", timeout=30000)
        # Douyin changes the login button text between desktop and responsive
        # layouts. Treat an existing session as success and leave the visible
        # page available for manual verification when the panel is delayed.
        cookies = await page.context.cookies("https://live.douyin.com/")
        now = datetime.now(timezone.utc).timestamp()
        if any(c.get("name") in {"sessionid", "sessionid_ss"} and c.get("value")
               and (c.get("expires", -1) == -1 or c.get("expires", 0) > now) for c in cookies):
            return "已检测到抖音登录资料，可直接继续监控"
        entry = page.get_by_text(re.compile(r"^(?:登录|登录抖音|立即登录)$"), exact=True).first
        try:
            await entry.wait_for(state="visible", timeout=20000)
            await entry.click(timeout=5000)
            await page.get_by_text("扫码登录", exact=False).first.wait_for(state="visible", timeout=15000)
            return "已打开官方登录面板，可选择验证码登录或扫码登录"
        except Exception:
            # Do not report a hard failure merely because the panel is rendered
            # with a new label; the user can finish login in this visible page.
            return "已打开抖音专用浏览器，请在页面中完成登录或验证"

    async def open_login(self, url: str | None = None) -> dict:
        """User-triggered only: open a visible independent browser for manual login."""
        target = "https://live.douyin.com/"  # Authentication never navigates to a live room.
        async with self._lock:
            self._login_active = True
            try:
                context = await self._ensure_context(headless=False)
            except BaseException:
                self._login_active = False
                raise
            page = self._login_page
            if page is None or page.is_closed():
                page = await context.new_page()
                await page.route("**/*", lambda route: self._guard_route(route, login=True))
                self._login_page = page
            try:
                await self.prepare_login_panel(page)
            except Exception as exc:
                await self._reveal_window(page)
                await page.bring_to_front()
                raise RuntimeError("官方登录面板未能完整加载，请在Chrome首页点击登录；若出现验证请人工处理。") from exc
            await self._reveal_window(page)
            await page.bring_to_front()
            return {"ok": True, "status": "opened", "message": "已打开独立抖音浏览器，请在该窗口人工登录或验证，完成后回到监控台重试。"}

    @staticmethod
    async def _reveal_window(page):
        """Bring the parked collection window on screen for manual work.

        Collection keeps a visible-but-off-screen window so a solved challenge
        stays valid; it has to be moved back before the operator can touch it.
        """
        await DouyinCollector._set_window_bounds(page, {"left": 80, "top": 60,
                                                        "width": 1365, "height": 900,
                                                        "windowState": "normal"})

    @staticmethod
    async def _park_window(page):
        """Send the collection window back off-screen after manual work."""
        await DouyinCollector._set_window_bounds(page, {"left": -32000, "top": -32000})

    @staticmethod
    async def _set_window_bounds(page, bounds: dict):
        try:
            session = await page.context.new_cdp_session(page)
            info = await session.send("Browser.getWindowForTarget")
            await session.send("Browser.setWindowBounds", {
                "windowId": info["windowId"], "bounds": bounds})
            await session.detach()
        except Exception:
            pass

    @staticmethod
    def _looks_like_challenge(result: dict) -> bool:
        """Douyin answers a live-room navigation with a challenge page."""
        if result.get("status") == "blocked":
            return True
        title = str(result.get("title") or "")
        if "验证" in title:
            return True
        lowered = title.lower()
        return "captcha" in lowered or "verify" in lowered

    def _record_event(self, kind: str, message: str):
        """Append an operator-visible event (shown in the activity list)."""
        try:
            db = sqlite3.connect(str(self.data_dir / "monitor.sqlite3"), timeout=3)
            try:
                db.execute("INSERT INTO events(room_id,kind,message,created_at) VALUES(?,?,?,?)",
                           ("", kind, message, utc_now()))
                db.commit()
            finally:
                db.close()
        except Exception:
            pass

    async def _raise_challenge(self, result: dict):
        """Pop the window up so the operator can solve the challenge by hand.

        Collection keeps running in this same instance, so chat and audio keep
        flowing while the challenge waits.
        """
        import time, logging
        log = logging.getLogger('live-monitor.collector')
        if not self._challenge_active:
            self._challenge_since = time.monotonic()
        self._challenge_active = True
        now = time.monotonic()
        if now - self._last_challenge_alert < 180:
            return
        self._last_challenge_alert = now
        log.warning('Douyin challenge detected (title=%r); surfacing the browser window for manual verification',
                    str(result.get("title") or "")[:40])
        self._record_event('challenge', '抖音要求人工验证：浏览器窗口已自动弹出，请拖动滑块完成验证，完成后无需其它操作')
        context = self._context
        if context is None:
            return
        try:
            page = self._challenge_page
            if page is None or page.is_closed():
                page = await context.new_page()
                await page.route("**/*", lambda route: self._guard_route(route, login=True))
                self._challenge_page = page
            if 'douyin.com' not in (page.url or ''):
                await page.goto('https://live.douyin.com/', timeout=20000)
            await self._reveal_window(page)
            await page.bring_to_front()
        except Exception:
            log.warning('Could not surface the challenge window; use the 抖音登录 button instead')

    async def _clear_challenge(self):
        """Close the challenge helper page and park the window again."""
        self._challenge_active = False
        self._challenge_wait_logged = False
        self._challenge_since = None
        page = self._challenge_page
        self._challenge_page = None
        if page is not None and not page.is_closed():
            try:
                await page.close()
            except Exception:
                pass
        context = self._context
        if context is not None:
            try:
                pages = [p for p in context.pages if not p.is_closed()]
                if pages:
                    await self._park_window(pages[0])
            except Exception:
                pass

    async def finish_login(self):
        async with self._lock:
            async with self._context_lock:
                await self._settle_startup()
                # Visible collection keeps the very instance the operator just
                # verified. Closing it here used to throw the challenge result
                # away and the next headless instance came back blank again.
                keep_instance = not self._default_headless()
                if self._context is not None and not keep_instance:
                    await self._context.close()
                    self._context = None
                self._login_active = False
                self._login_page = None
                self._headless = False if keep_instance else True
                if keep_instance:
                    # Manual work is over: send the window back off-screen so
                    # periodic collection tabs never cover the desktop.
                    try:
                        pages = [p for p in self._context.pages if not p.is_closed()] if self._context else []
                        if pages:
                            await self._park_window(pages[0])
                    except Exception:
                        pass

    async def close(self):
        async with self._lock:
            async with self._context_lock:
                await self._settle_startup()
                try:
                    if self._context is not None:
                        await asyncio.wait_for(self._context.close(), timeout=5)
                except TimeoutError:
                    # Driver shutdown below also closes this collector's browser.
                    # A slow page must not prevent other services from cleaning up.
                    pass
                finally:
                    await self._stop_browser_driver()
