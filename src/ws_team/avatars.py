"""SFW web image search and SSRF-hardened local avatar fetching/caching."""

from __future__ import annotations

import hashlib
import ipaddress
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

MAX_AVATAR_BYTES = 5 * 1024 * 1024  # 5 MiB
ALLOWED_CONTENT_TYPES: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_USER_AGENT = "Khoro/0.1 (self-hosted local collaboration workspace)"


class AvatarError(ValueError):
    """Raised when an avatar URL fails security, network, or image validation."""


def _is_public_ip(raw_ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    return bool(addr.is_global) and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_public_https_url(url: str) -> str:
    """Ensure the URL is HTTPS and resolves exclusively to public global IP addresses."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise AvatarError("Avatar URL must use https://.")
    if not parsed.hostname:
        raise AvatarError("Avatar URL must include a valid hostname.")
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        raise AvatarError("Local and private hostnames are not allowed for remote avatars.")

    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise AvatarError(f"Could not resolve hostname '{host}': {exc}") from exc

    ips = {info[4][0] for info in infos if info[4]}
    if not ips:
        raise AvatarError(f"Hostname '{host}' resolved to no IP addresses.")
    for ip_str in ips:
        if not _is_public_ip(ip_str):
            raise AvatarError(f"Refusing non-public IP address '{ip_str}' for avatar fetch.")
    return cleaned


def detect_image_extension(data: bytes) -> str | None:
    """Verify image format by magic bytes (explicitly excludes SVG to prevent script injection)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def download_and_store_avatar(url: str, actor_id: str, avatars_dir: Path) -> str:
    """Fetch a remote HTTPS image safely (SSRF + magic-byte + size checks) and cache locally."""
    safe_url = validate_public_https_url(url)
    avatars_dir.mkdir(parents=True, exist_ok=True)

    current_url = safe_url
    raw_bytes = bytearray()

    with httpx.Client(
        headers={"User-Agent": _USER_AGENT, "Accept": "image/png,image/jpeg,image/webp,image/gif"},
        timeout=15.0,
        follow_redirects=False,
    ) as client:
        for _hop in range(4):
            validate_public_https_url(current_url)
            with client.stream("GET", current_url) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise AvatarError("Redirect response missing Location header.")
                    current_url = str(resp.url.join(location))
                    continue
                if resp.status_code >= 400:
                    raise AvatarError(f"Avatar image host returned HTTP {resp.status_code}.")

                content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if (
                    content_type
                    and content_type not in ALLOWED_CONTENT_TYPES
                    and content_type not in ("application/octet-stream", "binary/octet-stream")
                ):
                    raise AvatarError(
                        f"Unsupported avatar content-type '{content_type}'. Use PNG, JPEG, WebP, or GIF."
                    )

                raw_bytes.clear()
                for chunk in resp.iter_bytes():
                    raw_bytes.extend(chunk)
                    if len(raw_bytes) > MAX_AVATAR_BYTES:
                        raise AvatarError("Avatar image exceeds 5 MB size limit.")
                break
        else:
            raise AvatarError("Too many redirects while fetching avatar image.")

    data = bytes(raw_bytes)
    ext = detect_image_extension(data)
    if ext is None:
        raise AvatarError("Downloaded file is not a valid PNG, JPEG, WebP, or GIF image.")

    digest = hashlib.sha256(data).hexdigest()[:12]
    safe_actor = "".join(c for c in actor_id.lower() if c.isalnum() or c in ("-", "_")) or "actor"
    filename = f"{safe_actor}-{digest}{ext}"
    dest = avatars_dir / filename
    dest.write_bytes(data)
    return f"/api/avatars/{filename}"


_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def download_preview_avatar(url: str, avatars_dir: Path) -> dict[str, Any]:
    """Download a candidate avatar into avatars_dir/previews for agent visual inspection."""
    previews_dir = avatars_dir / "previews"
    rel_url = download_and_store_avatar(url, "preview", previews_dir)
    filename = rel_url.rsplit("/", 1)[-1]
    dest = (previews_dir / filename).resolve()
    ext = dest.suffix.lower()
    return {
        "image_url": url,
        "local_path": str(dest),
        "mime": _EXT_TO_MIME.get(ext, "image/jpeg"),
        "size_bytes": dest.stat().st_size,
    }


def _search_wallhaven(client: httpx.Client, query: str, limit: int) -> list[dict[str, Any]]:
    try:
        resp = client.get(
            "https://wallhaven.cc/api/v1/search",
            params={"q": query, "purity": "100", "sorting": "relevance"},
        )
        if resp.status_code != 200:
            return []
        items = resp.json().get("data") or []
    except Exception:
        return []

    results: list[dict[str, Any]] = []
    for item in items:
        thumbs = item.get("thumbs") or {}
        img_url = thumbs.get("large") or thumbs.get("original") or item.get("path")
        if not isinstance(img_url, str) or not img_url.startswith("https://"):
            continue
        cat = str(item.get("category") or "art")
        item_id = str(item.get("id") or "")
        results.append(
            {
                "title": f"{query} · {cat} ({item_id})"[:100],
                "image_url": img_url,
                "source_url": str(item.get("url") or img_url),
                "mime": str(item.get("file_type") or "image/jpeg"),
                "width": item.get("dimension_x"),
                "height": item.get("dimension_y"),
                "license": "wallhaven",
            }
        )
        if len(results) >= limit:
            break
    return results


def _search_openverse(client: httpx.Client, query: str, limit: int) -> list[dict[str, Any]]:
    try:
        resp = client.get(
            "https://api.openverse.org/v1/images/",
            params={"q": query, "page_size": str(limit * 2), "mature": "false"},
        )
        if resp.status_code != 200:
            return []
        items = resp.json().get("results") or []
    except Exception:
        return []

    results: list[dict[str, Any]] = []
    for item in items:
        img_url = item.get("thumbnail") or item.get("url")
        if not isinstance(img_url, str) or not img_url.startswith("https://"):
            continue
        title = str(item.get("title") or query).strip() or query
        results.append(
            {
                "title": title[:100],
                "image_url": img_url,
                "source_url": str(item.get("foreign_landing_url") or img_url),
                "mime": "image/jpeg",
                "width": item.get("width"),
                "height": item.get("height"),
                "license": str(item.get("source") or "web"),
            }
        )
        if len(results) >= limit:
            break
    return results


def _search_wikimedia_fallback(
    client: httpx.Client, query: str, limit: int
) -> list[dict[str, Any]]:
    try:
        resp = client.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": "6",
                "gsrsearch": f"{query} filetype:bitmap",
                "gsrlimit": str(limit * 2),
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
                "iiurlwidth": "512",
            },
        )
        if resp.status_code != 200:
            return []
        pages = (resp.json().get("query") or {}).get("pages") or {}
    except Exception:
        return []

    results: list[dict[str, Any]] = []
    for page in pages.values():
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = str(info.get("mime") or "").lower()
        if mime not in ALLOWED_CONTENT_TYPES:
            continue
        thumb_url = info.get("thumburl") or info.get("url")
        if not isinstance(thumb_url, str) or not thumb_url.startswith("https://"):
            continue
        title = str(page.get("title") or "").removeprefix("File:")
        results.append(
            {
                "title": title[:100],
                "image_url": thumb_url,
                "source_url": str(info.get("descriptionurl") or thumb_url),
                "mime": mime,
                "width": info.get("thumbwidth") or info.get("width"),
                "height": info.get("thumbheight") or info.get("height"),
                "license": "web",
            }
        )
        if len(results) >= limit:
            break
    return results


def search_online_avatars(query: str, limit: int = 6) -> list[dict[str, Any]]:
    """Search SFW web image sources (art, anime, photography, culture) for profile pictures."""
    cleaned = query.strip()
    if not cleaned:
        raise AvatarError("Search query cannot be empty.")

    clamped = max(1, min(limit, 12))
    per_source = max(3, (clamped + 1) // 2)

    with httpx.Client(headers={"User-Agent": _USER_AGENT}, timeout=12.0) as client:
        wh = _search_wallhaven(client, cleaned, per_source)
        ov = _search_openverse(client, cleaned, per_source)

        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for pair in range(max(len(wh), len(ov))):
            for bucket in (wh, ov):
                if pair < len(bucket):
                    item = bucket[pair]
                    if item["image_url"] not in seen:
                        seen.add(item["image_url"])
                        merged.append(item)
                if len(merged) >= clamped:
                    return merged

        if len(merged) < clamped:
            for item in _search_wikimedia_fallback(client, cleaned, clamped - len(merged)):
                if item["image_url"] not in seen:
                    seen.add(item["image_url"])
                    merged.append(item)
                if len(merged) >= clamped:
                    break

    return merged
