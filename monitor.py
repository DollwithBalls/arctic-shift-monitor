#!/usr/bin/env python3
"""Scheduled Arctic Shift monitor; media archive is a private Telegram channel."""
from __future__ import annotations

import html
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_USERNAME = "ilove_foxes000"
USERNAME = os.getenv("REDDIT_USERNAME", DEFAULT_USERNAME).strip()


def configured_usernames() -> list[str]:
    """Read a comma-separated user list; retain compatibility with REDDIT_USERNAME."""
    raw = os.getenv("REDDIT_USERNAMES", "").strip()
    if not raw:
        raw = os.getenv("REDDIT_USERNAME", DEFAULT_USERNAME)
    usernames: list[str] = []
    seen: set[str] = set()
    for item in raw.split(","):
        username = item.strip().lstrip("u/").strip()
        key = username.casefold()
        if username and key not in seen:
            usernames.append(username)
            seen.add(key)
    return usernames


RESULT_LIMIT = 5
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
STATE_FILE = Path(os.getenv("MONITOR_STATE_FILE", "monitor_state.json"))
MAX_MEDIA_BYTES = 49_000_000  # Leave a little room below Telegram's 50 MB bot upload limit.
MAX_MEDIA_FILES_PER_POST = 30
MEDIA_RETRY_HOURS = 24
USER_AGENT = "Mozilla/5.0 (compatible; PersonalArcticShiftMonitor/1.0)"
API_URL = "https://arctic-shift.photon-reddit.com/api/posts/search"
API_IDS_URL = "https://arctic-shift.photon-reddit.com/api/posts/ids"
ALLOWED_MEDIA_TYPES = {
    "image/jpeg", "image/png", "image/gif", "image/webp", "image/avif",
    "image/heic", "image/heif", "image/bmp", "video/mp4", "video/webm",
    "video/quicktime", "application/octet-stream",
}
EXTENSION_BY_TYPE = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "image/avif": ".avif", "image/heic": ".heic",
    "image/heif": ".heif", "image/bmp": ".bmp", "video/mp4": ".mp4",
    "video/webm": ".webm", "video/quicktime": ".mov",
}
ALLOWED_MEDIA_HOSTS = {"i.redd.it", "preview.redd.it", "v.redd.it", "external-preview.redd.it"}


def log(message: str) -> None:
    # Workflow logs are public when this repo is public; never log secrets or post titles.
    print(message, flush=True)


def request_bytes(url: str, *, timeout: int = 35, accept: str = "*/*") -> tuple[bytes, Any, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read(), response.headers, response.geturl()


def fetch_json(url: str, timeout: int = 30) -> Any:
    raw, _, _ = request_bytes(url, timeout=timeout, accept="application/json")
    return json.loads(raw.decode("utf-8"))


def fetch_arctic_payload(url: str) -> list[dict[str, Any]]:
    try:
        payload = fetch_json(url)
    except urllib.error.HTTPError as exc:
        detail = exc.read(500).decode("utf-8", "replace")
        raise RuntimeError(f"Arctic Shift HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach Arctic Shift: {exc.reason}") from exc
    if not isinstance(payload, dict) or payload.get("error"):
        raise RuntimeError(f"Unexpected Arctic Shift response: {payload!r}")
    posts = payload.get("data")
    if not isinstance(posts, list):
        raise RuntimeError("Arctic Shift response did not contain a data list")
    return [p for p in posts if isinstance(p, dict) and p.get("id")]


def fetch_latest_posts() -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"author": USERNAME, "limit": RESULT_LIMIT, "sort": "desc"})
    return fetch_arctic_payload(f"{API_URL}?{params}")[:RESULT_LIMIT]


def fetch_latest_posts_with_retry() -> list[dict[str, Any]]:
    """Try up to three times for transient Arctic Shift errors.

    This means one initial attempt plus two retries. Delays increase from
    12 to 24 seconds. If the final attempt fails, the account is left
    untouched and will be checked again on the next scheduled workflow run.
    """
    retry_delays = (12, 24)
    max_attempts = 1 + len(retry_delays)

    for attempt in range(1, max_attempts + 1):
        try:
            return fetch_latest_posts()
        except RuntimeError as exc:
            message = str(exc).lower()
            transient_error = any(
                marker in message
                for marker in (
                    "timeout",
                    "timed out",
                    "slow down",
                    "temporary failure",
                    "temporarily unavailable",
                    "connection reset",
                    "remote end closed connection",
                    "arctic shift http 429",
                    "arctic shift http 502",
                    "arctic shift http 503",
                    "arctic shift http 504",
                )
            )
            if not transient_error or attempt == max_attempts:
                raise

            delay = retry_delays[attempt - 1]
            retry_number = attempt
            log(
                f"Arctic Shift temporarily failed for u/{USERNAME} "
                f"(attempt {attempt}/{max_attempts}); waiting {delay}s "
                f"before retry {retry_number}/{len(retry_delays)}."
            )
            time.sleep(delay)

    raise RuntimeError("Arctic Shift request failed after all attempts")


def fetch_posts_by_ids(ids: list[str]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for i in range(0, len(ids), 100):
        params = urllib.parse.urlencode({"ids": ",".join(ids[i:i + 100])})
        for post in fetch_arctic_payload(f"{API_IDS_URL}?{params}"):
            found[str(post["id"])] = post
    return found


def post_link(post: dict[str, Any]) -> str:
    permalink = post.get("permalink")
    if isinstance(permalink, str) and permalink.strip():
        if permalink.startswith(("http://", "https://")):
            return permalink
        return "https://www.reddit.com" + (permalink if permalink.startswith("/") else "/" + permalink)
    return f"https://www.reddit.com/comments/{post['id']}/"


def fetch_reddit_post(post: dict[str, Any]) -> dict[str, Any] | None:
    """Read Reddit's post JSON, including gallery_data and media_metadata."""
    link = post_link(post)
    parsed = urllib.parse.urlparse(link)
    if parsed.hostname not in {"reddit.com", "www.reddit.com", "old.reddit.com", "redd.it"}:
        return None
    path = parsed.path.rstrip("/")
    if not path:
        return None
    url = f"https://www.reddit.com{path}.json?raw_json=1&limit=1"
    try:
        payload = fetch_json(url, timeout=25)
        if isinstance(payload, list) and payload:
            children = (payload[0].get("data") or {}).get("children") or []
            if children and isinstance(children[0], dict):
                data = children[0].get("data")
                return data if isinstance(data, dict) else None
    except Exception as exc:
        log(f"Reddit JSON lookup not available yet for post {post.get('id')}: {type(exc).__name__}")
    return None


def is_allowed_media_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(html.unescape(str(url).strip()))
        host = (parsed.hostname or "").lower().rstrip(".")
        return parsed.scheme in {"http", "https"} and host in ALLOWED_MEDIA_HOSTS
    except Exception:
        return False


def is_direct_media_url(url: str) -> bool:
    if not is_allowed_media_url(url):
        return False
    parsed = urllib.parse.urlparse(html.unescape(url.strip()))
    return parsed.hostname in ALLOWED_MEDIA_HOSTS


def collect_media_urls(post: dict[str, Any]) -> list[str]:
    urls: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str):
            value = html.unescape(value.strip())
            if value and is_allowed_media_url(value) and value not in urls:
                urls.append(value)

    # Direct Reddit-hosted media and video fallback.
    add(post.get("url_overridden_by_dest"))
    add(post.get("url"))
    for key in ("secure_media", "media"):
        media = post.get(key)
        if isinstance(media, dict):
            rv = media.get("reddit_video")
            if isinstance(rv, dict):
                add(rv.get("fallback_url"))
    # Reddit gallery items. Prefer original-resolution source, then preview source.
    gallery = post.get("gallery_data")
    metadata = post.get("media_metadata")
    if isinstance(gallery, dict) and isinstance(metadata, dict):
        items = gallery.get("items", [])
        if isinstance(items, list):
            for item in items[:MAX_MEDIA_FILES_PER_POST]:
                if not isinstance(item, dict):
                    continue
                detail = metadata.get(item.get("media_id"))
                if not isinstance(detail, dict):
                    continue
                for source_key in ("o", "s"):
                    source = detail.get(source_key)
                    if isinstance(source, dict):
                        add(source.get("u"))
                        add(source.get("gif"))
                        add(source.get("mp4"))
                    elif isinstance(source, list):
                        for entry in source[:3]:
                            if isinstance(entry, dict):
                                add(entry.get("u"))
                                add(entry.get("gif"))
                                add(entry.get("mp4"))
    # Some single-image posts expose only a preview object.
    preview = post.get("preview")
    if not urls and isinstance(preview, dict):
        for image in (preview.get("images") or [])[:MAX_MEDIA_FILES_PER_POST]:
            if isinstance(image, dict):
                source = image.get("source")
                if isinstance(source, dict):
                    add(source.get("url"))

    return [u for u in urls if is_direct_media_url(u)][:MAX_MEDIA_FILES_PER_POST]


def media_likely_present(post: dict[str, Any]) -> bool:
    hint = str(post.get("post_hint") or "").lower()
    url = str(post.get("url") or post.get("url_overridden_by_dest") or "")
    path = urllib.parse.urlparse(url).path.lower()
    return (
        hint in {"image", "gallery", "hosted:video", "rich:video", "video"}
        or bool(post.get("is_gallery")) or bool(post.get("is_video"))
        or "/gallery/" in path or "v.redd.it" in url or bool(post.get("gallery_data"))
    )


def download_media(url: str) -> tuple[bytes, str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*,video/*,*/*;q=0.5"})
    with urllib.request.urlopen(req, timeout=50) as response:
        final_url = response.geturl()
        if not is_allowed_media_url(final_url):
            raise ValueError("media request redirected outside approved Reddit media hosts")
        content_type = response.headers.get_content_type().lower()
        data = response.read(MAX_MEDIA_BYTES + 1)
    if len(data) > MAX_MEDIA_BYTES:
        raise ValueError("file exceeds Telegram bot upload limit; not archived")
    if not data:
        raise ValueError("empty media response")
    if content_type not in ALLOWED_MEDIA_TYPES:
        guessed, _ = mimetypes.guess_type(urllib.parse.urlparse(final_url).path)
        if guessed not in ALLOWED_MEDIA_TYPES:
            raise ValueError(f"unsupported media type: {content_type}")
        content_type = guessed
    return data, content_type, final_url


def telegram_api(method: str, data: bytes, content_type: str) -> dict[str, Any]:
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram secrets are not configured")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    req = urllib.request.Request(url, data=data, headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        # Telegram includes a useful JSON description (e.g. 'chat not found') in
        # the response body. Surface that text, but never print the token/URL.
        raw = exc.read(2000).decode("utf-8", "replace")
        try:
            detail = json.loads(raw).get("description", raw)
        except (json.JSONDecodeError, AttributeError):
            detail = raw or "no response body"
        raise RuntimeError(f"Telegram {method} failed (HTTP {exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach Telegram: {exc.reason}") from exc
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Telegram {method} returned invalid JSON") from exc
    if not result.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {result.get('description', 'unknown error')}")
    return result


def send_telegram(message: str) -> None:
    boundary = "----ArcticShift" + str(int(time.time() * 1000))
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{CHAT_ID}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"text\"\r\n\r\n{message[:4000]}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"disable_web_page_preview\"\r\n\r\ntrue\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    telegram_api("sendMessage", body, f"multipart/form-data; boundary={boundary}")


def send_telegram_photo(data: bytes, filename: str, caption: str, content_type: str) -> None:
    """Send an image as a Telegram photo so it is visible inline with the post alert."""
    boundary = "----ArcticShiftPhoto" + str(int(time.time() * 1000))
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", filename)
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{CHAT_ID}\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption[:1000]}\r\n").encode("utf-8"),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"{safe_name}\"\r\nContent-Type: {content_type}\r\n\r\n").encode(),
        data,
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    telegram_api("sendPhoto", b"".join(parts), f"multipart/form-data; boundary={boundary}")


def send_telegram_document(data: bytes, filename: str, caption: str) -> None:
    boundary = "----ArcticShiftFile" + str(int(time.time() * 1000))
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", filename)
    chunks = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{CHAT_ID}\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption[:1000]}\r\n").encode("utf-8"),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{safe_name}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode(),
        data,
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    telegram_api("sendDocument", b"".join(chunks), f"multipart/form-data; boundary={boundary}")


def safe_post_name(post: dict[str, Any]) -> str:
    pid = re.sub(r"[^A-Za-z0-9_-]", "", str(post.get("id") or "post"))[:30]
    return f"reddit_{pid}"


def archive_post_media(post: dict[str, Any], notification_caption: str = "") -> dict[str, Any] | None:
    # Arctic Shift can index the post before its media. Resolve the Reddit permalink JSON.
    urls = collect_media_urls(post)
    resolved = dict(post)
    if not urls:
        reddit_data = fetch_reddit_post(post)
        if reddit_data:
            resolved.update(reddit_data)
            urls = collect_media_urls(resolved)
    if not urls:
        if media_likely_present(resolved):
            return {"saved": 0, "pending": True, "errors": [], "notification_sent": False}
        return None
    saved = 0
    errors: list[str] = []
    notification_sent = False
    base_name = safe_post_name(post)
    total = len(urls)
    for index, url in enumerate(urls, 1):
        try:
            data, content_type, final_url = download_media(url)
            extension = EXTENSION_BY_TYPE.get(content_type) or mimetypes.guess_extension(content_type) or ".bin"
            filename = f"{base_name}_{index:02d}{extension}"
            # Put the first image directly in the post notification as a Telegram photo.
            # A separate document upload below preserves the downloaded original file.
            if index == 1 and content_type.startswith("image/") and notification_caption:
                if len(data) <= 10 * 1024 * 1024:
                    try:
                        send_telegram_photo(data, filename, notification_caption, content_type)
                        notification_sent = True
                    except Exception as exc:
                        log(f"Inline photo send failed for post {post.get('id')}; will send text alert and archive as file: {type(exc).__name__}")
            # Keep the full-resolution original in Telegram as a document.
            caption = f"u/{USERNAME} | {post.get('title') or 'Reddit post'} | media {index}/{total}\n{post_link(post)}"
            send_telegram_document(data, filename, caption)
            saved += 1
            log(f"Archived media {index}/{total} for post {post.get('id')} to Telegram.")
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            log(f"Media archive failed for post {post.get('id')}, item {index}: {type(exc).__name__}: {str(exc)[:180]}")
    return {
        "saved": saved,
        "pending": bool(errors) and saved == 0,
        "errors": errors,
        "notification_sent": notification_sent,
    }


def safe_archive_post_media(post: dict[str, Any], notification_caption: str = "") -> dict[str, Any] | None:
    """Keep media-archiving exceptions from preventing a post text notification."""
    try:
        return archive_post_media(post, notification_caption=notification_caption)
    except Exception as exc:
        detail = f"{type(exc).__name__}: {str(exc)[:180]}"
        log(f"Unexpected media-archiving error for post {post.get('id')}: {detail}")
        try:
            pending = media_likely_present(post)
        except Exception:
            pending = False
        return {
            "saved": 0,
            "pending": pending,
            "errors": [detail],
            "notification_sent": False,
        }


def load_state() -> dict[str, Any]:
    """Load per-user state, migrating the old single-user format automatically."""
    if not STATE_FILE.exists():
        return {"users": {}}
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not read {STATE_FILE}: {exc}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError("Monitor state is not a JSON object")
    users = raw.get("users")
    if isinstance(users, dict):
        cleaned: dict[str, Any] = {}
        for name, value in users.items():
            if isinstance(value, dict):
                cleaned[str(name).casefold()] = {
                    "initialized": bool(value.get("initialized")),
                    "seen_ids": [str(x) for x in value.get("seen_ids", []) if x],
                    "pending_media": [x for x in value.get("pending_media", []) if isinstance(x, dict)],
                }
        return {"users": cleaned}
    # Older builds stored one global initialized/seen_ids/pending_media set.
    # Preserve it for the original monitored account so no baseline is lost.
    legacy = {
        "initialized": bool(raw.get("initialized")),
        "seen_ids": [str(x) for x in raw.get("seen_ids", []) if x],
        "pending_media": [x for x in raw.get("pending_media", []) if isinstance(x, dict)],
    }
    return {"users": {DEFAULT_USERNAME.casefold(): legacy}}


def load_user_state(root: dict[str, Any], username: str) -> dict[str, Any]:
    users = root.setdefault("users", {})
    key = username.casefold()
    value = users.get(key, {})
    if not isinstance(value, dict):
        value = {}
    return {
        "initialized": bool(value.get("initialized")),
        "seen_ids": [str(x) for x in value.get("seen_ids", []) if x],
        "pending_media": [x for x in value.get("pending_media", []) if isinstance(x, dict)],
    }


def save_user_state(root: dict[str, Any], username: str, state: dict[str, Any]) -> None:
    root.setdefault("users", {})[username.casefold()] = state
    STATE_FILE.write_text(json.dumps(root, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def format_post_time(post: dict[str, Any]) -> str:
    try:
        return datetime.fromtimestamp(float(post.get("created_utc")), tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    except Exception:
        return "Time unavailable"


def queue_pending(state: dict[str, Any], post: dict[str, Any]) -> None:
    pid = str(post.get("id") or "")
    if not pid or any(str(x.get("post_id")) == pid for x in state.get("pending_media", [])):
        return
    state.setdefault("pending_media", []).append({
        "post_id": pid, "created_utc": post.get("created_utc"), "title": post.get("title"),
        "subreddit": post.get("subreddit"), "permalink": post.get("permalink"),
        "url": post.get("url"), "url_overridden_by_dest": post.get("url_overridden_by_dest"),
        "post_hint": post.get("post_hint"), "is_gallery": post.get("is_gallery"),
        "is_video": post.get("is_video"), "queued_at": int(time.time()),
    })


def process_pending(state: dict[str, Any], latest: list[dict[str, Any]]) -> None:
    pending = state.get("pending_media", [])
    if not pending:
        return
    latest_map = {str(p.get("id")): p for p in latest}
    missing = [str(x.get("post_id")) for x in pending if str(x.get("post_id")) not in latest_map]
    hydrated: dict[str, dict[str, Any]] = {}
    if missing:
        try:
            hydrated = fetch_posts_by_ids(missing)
        except Exception as exc:
            log(f"Could not refresh pending posts from Arctic Shift: {type(exc).__name__}")
    still_pending = []
    now = int(time.time())
    for item in pending:
        pid = str(item.get("post_id"))
        post = latest_map.get(pid) or hydrated.get(pid) or {"id": pid, **{k: v for k, v in item.items() if k != "post_id"}}
        if now - int(item.get("queued_at", now)) > MEDIA_RETRY_HOURS * 3600:
            log(f"Media retry window expired for post {pid}.")
            continue
        recovered_caption = (
            f"Media recovered for a previously detected post by u/{USERNAME}\n"
            f"{post.get('title') or '(No title)'}\n{post_link(post)}"
        )
        result = safe_archive_post_media(post, notification_caption=recovered_caption)
        if result and result.get("saved", 0) > 0 and not result.get("pending"):
            if not result.get("notification_sent"):
                send_telegram(
                    f"Media archive completed for a previously detected post by u/{USERNAME}.\n"
                    f"{post.get('title') or '(No title)'}\n{post_link(post)}\n"
                    f"Saved {result['saved']} file(s) to this Telegram archive."
                )
        elif result and (result.get("pending") or result.get("errors")):
            still_pending.append(item)
        else:
            log(f"No supported Reddit-hosted media found for pending post {pid}.")
    state["pending_media"] = still_pending


def run_monitor() -> None:
    global USERNAME
    usernames = configured_usernames()
    if not usernames:
        raise RuntimeError("No Reddit usernames configured. Set REDDIT_USERNAMES.")
    root_state = load_state()
    errors: list[str] = []
    for user_index, username in enumerate(usernames):
        # Keep requests serial and spaced out to be considerate of Arctic Shift.
        if user_index:
            time.sleep(5)
        USERNAME = username
        try:
            state = load_user_state(root_state, username)
            posts = fetch_latest_posts_with_retry()
            ids = [str(p["id"]) for p in posts]
            if not state["initialized"]:
                state["initialized"] = True
                state["seen_ids"] = ids
                save_user_state(root_state, username, state)
                send_telegram(
                    f"Arctic Shift monitor is active for u/{USERNAME}.\n"
                    "Baseline saved: existing posts will not trigger alerts.\n"
                    "Checking the newest five posts every 5 minutes. New Reddit-hosted media will be sent here."
                )
                log(f"Initial baseline saved for u/{USERNAME}: {len(posts)} post(s).")
                continue
            process_pending(state, posts)
            known = set(state["seen_ids"])
            new_posts = [p for p in posts if str(p["id"]) not in known]
            new_posts.reverse()
            for post in new_posts:
                message = (
                    f"New Reddit post by u/{USERNAME}\n"
                    f"r/{post.get('subreddit') or 'unknown'}\n"
                    f"{post.get('title') or '(No title)'}\n"
                    f"Posted: {format_post_time(post)}\n{post_link(post)}"
                )
                # Media failures are returned as a result, so the text alert still goes out.
                media_result = safe_archive_post_media(post, notification_caption=message)
                if media_result and media_result.get("pending"):
                    queue_pending(state, post)
                if not (media_result and media_result.get("notification_sent")):
                    if media_result and media_result.get("saved", 0) > 0:
                        message += f"\n\nArchived {media_result['saved']} media file(s) in this Telegram channel."
                    elif media_result and media_result.get("pending"):
                        message += "\n\nReddit media is not available yet; it will be retried on future checks for up to 24 hours."
                    elif media_result and media_result.get("errors"):
                        message += f"\n\nMedia archiving issue: {media_result['errors'][0]}"
                    else:
                        message += "\n\nNo Reddit-hosted media was detected."
                    send_telegram(message)
                log(f"New post detected for u/{USERNAME}: {post.get('id')}")
            combined = ids + state["seen_ids"]
            deduped: list[str] = []
            for pid in combined:
                if pid not in deduped:
                    deduped.append(pid)
                if len(deduped) >= 50:
                    break
            state["seen_ids"] = deduped
            save_user_state(root_state, username, state)
            if not new_posts:
                log(f"No new posts for u/{USERNAME}; checked {len(posts)} result(s).")
        except Exception as exc:
            errors.append(f"u/{username}: {type(exc).__name__}: {exc}")
            log(f"Monitoring failed for u/{USERNAME}: {type(exc).__name__}: {str(exc)[:250]}")
    if errors:
        # Keep the run marked as failed so the issue is visible in Actions. The
        # workflow's state-save step uses `if: always()` so successful accounts
        # are still persisted. Failed accounts are not advanced and retry next run.
        raise RuntimeError("One or more monitored accounts failed: " + " | ".join(errors))


def main() -> int:
    if not configured_usernames():
        log("REDDIT_USERNAMES is empty")
        return 2
    if not BOT_TOKEN or not CHAT_ID:
        log("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in GitHub Actions Secrets first.")
        return 2
    try:
        run_monitor()
        return 0
    except Exception as exc:
        log(f"Monitor run failed: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
