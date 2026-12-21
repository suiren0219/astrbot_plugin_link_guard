from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
import socket
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp

_MAX_BODY = 1024 * 1024
_TIMEOUT = aiohttp.ClientTimeout(total=10, connect=4, sock_read=5)
_FEEDS: tuple[tuple[str, str, str], ...] = (
    ("retro_codex", "https://retroaitracker.com/api/public/resets/codex", "codex"),
    ("retro_claude", "https://retroaitracker.com/api/public/resets/claude", "claude"),
    ("codex_resets", "https://codex-resets.com/api/v1/resets", "codex"),
    ("resettoken", "https://resettoken.com/api/v1/resets.json", "other"),
)
_ALLOWED_FETCH_URLS = {url for _, url, _ in _FEEDS}
_ALLOWED_EVIDENCE_HOSTS = {
    "x.com",
    "twitter.com",
    "retroaitracker.com",
    "codex-resets.com",
    "resettoken.com",
}


class _PinnedResolver(aiohttp.abc.AbstractResolver):
    """Resolve one pre-checked hostname only to the addresses checked before request."""

    def __init__(self, hostname: str, addresses: list[tuple[str, int]]):
        self.hostname = hostname
        self.addresses = addresses

    async def resolve(
        self, host: str, port: int = 0, family: int = socket.AF_INET
    ) -> list[dict[str, Any]]:
        if host.lower() != self.hostname:
            raise OSError("hostname not in pinned DNS result")
        results: list[dict[str, Any]] = []
        for address, address_family in self.addresses:
            if family not in (socket.AF_UNSPEC, address_family):
                continue
            results.append(
                {
                    "hostname": host,
                    "host": address,
                    "port": port,
                    "family": address_family,
                    "proto": 0,
                    "flags": 0,
                }
            )
        if not results:
            raise OSError("no validated address for hostname")
        return results

    def close(self) -> None:
        return None


class ResetFeed:
    """Fetch and normalize public reset-related events from fixed HTTPS feeds."""

    def __init__(self) -> None:
        self.last_status: dict[str, str] = {}

    async def fetch(self) -> list[dict[str, Any]]:
        """Return normalized events; individual source failures are intentionally silent."""
        results = await asyncio.gather(*(self._fetch_json(url) for _, url, _ in _FEEDS))
        events: list[dict[str, Any]] = []
        self.last_status = {}

        for (feed_name, url, provider), (payload, status) in zip(_FEEDS, results, strict=True):
            self.last_status[feed_name] = status
            if payload is None:
                continue
            if feed_name == "resettoken":
                candidates = self._parse_resettoken(payload, url)
            else:
                candidates = self._parse_feed(payload, provider, url, feed_name)
            events.extend(candidates)

        return self._deduplicate(events)

    async def _fetch_json(self, url: str) -> tuple[Any | None, str]:
        hostname = self._validated_fetch_host(url)
        if hostname is None:
            return None, "unavailable"

        try:
            loop = asyncio.get_running_loop()
            infos = await asyncio.wait_for(
                loop.getaddrinfo(
                    hostname,
                    443,
                    family=socket.AF_UNSPEC,
                    type=socket.SOCK_STREAM,
                ),
                timeout=4,
            )
            addresses: list[tuple[str, int]] = []
            for _, _, family, _, sockaddr in infos:
                address = sockaddr[0]
                ip = ipaddress.ip_address(address)
                if (
                    "%" in address
                    or not ip.is_global
                    or ip.is_loopback
                    or ip.is_private
                    or ip.is_reserved
                    or ip.is_unspecified
                    or ip.is_link_local
                    or ip.is_multicast
                ):
                    return None, "unavailable"
                entry = (str(ip), family)
                if entry not in addresses:
                    addresses.append(entry)
            if not addresses or len(addresses) > 32:
                return None, "unavailable"

            connector = aiohttp.TCPConnector(
                resolver=_PinnedResolver(hostname, addresses),
                use_dns_cache=False,
            )
            async with aiohttp.ClientSession(
                connector=connector,
                timeout=_TIMEOUT,
                trust_env=False,
                headers={"Accept": "application/json"},
            ) as session:
                async with session.get(url, allow_redirects=False) as response:
                    if response.status != 200:
                        return None, "http_error"
                    content_length = response.headers.get("Content-Length")
                    if content_length is not None:
                        try:
                            if int(content_length) > _MAX_BODY:
                                return None, "too_large"
                        except ValueError:
                            return None, "unavailable"

                    body = bytearray()
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        if len(body) + len(chunk) > _MAX_BODY:
                            return None, "too_large"
                        body.extend(chunk)
            return json.loads(body), "ok"
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, TypeError):
            return None, "unavailable"
        except Exception:
            return None, "unavailable"

    @staticmethod
    def _validated_fetch_host(url: str) -> str | None:
        if url not in _ALLOWED_FETCH_URLS:
            return None
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or parsed.username is not None
                or parsed.port not in (None, 443)
                or parsed.query
                or parsed.fragment
            ):
                return None
            hostname = parsed.hostname
        except ValueError:
            return None
        if hostname not in {"retroaitracker.com", "codex-resets.com", "resettoken.com"}:
            return None
        return hostname

    @classmethod
    def _parse_feed(
        cls, payload: Any, default_provider: str, source_url: str, feed_name: str
    ) -> list[dict[str, Any]]:
        records = cls._records(payload)
        output: list[dict[str, Any]] = []
        for record in records:
            event = cls._normalize_record(record, default_provider, source_url, feed_name)
            if event is not None:
                output.append(event)
        return output

    @classmethod
    def _records(cls, payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload[:500] if isinstance(item, dict)]
        if not isinstance(payload, dict):
            return []

        # Feed wrappers are deliberately limited to the common JSON envelope names.
        for key in ("events", "resets", "items", "records", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value[:500] if isinstance(item, dict)]
            if isinstance(value, dict):
                nested = cls._records(value)
                if nested:
                    return nested
        return []

    @classmethod
    def _normalize_record(
        cls, record: dict[str, Any], default_provider: str, source_url: str, feed_name: str
    ) -> dict[str, Any] | None:
        provider = cls._provider(record.get("provider") or record.get("platform"), default_provider)
        label = cls._text(record.get("label"), 300)
        title = cls._first_text(record, ("title", "label", "name", "headline"), 300)
        summary = cls._first_text(
            record, ("summary", "description", "message", "details", "text"), 2000
        )
        title = title or summary[:300] or "Reset update"
        if not summary:
            summary = title

        source_value = record.get("source")
        source_type = ""
        evidence_candidate = ""
        if isinstance(source_value, dict):
            source_type = cls._text(source_value.get("type"), 80).casefold()
            evidence_candidate = cls._first_text(
                source_value, ("url", "evidence_url", "post_url"), 2048
            )
        elif isinstance(source_value, str):
            evidence_candidate = source_value.strip()
        if not evidence_candidate:
            evidence_candidate = cls._first_text(
                record, ("evidence_url", "post_url", "source_url", "url"), 2048
            )
        evidence_url = cls._canonical_evidence_url(evidence_candidate)

        scope_value = record.get("scope")
        scope_text = cls._text(scope_value, 300).casefold()
        scope = cls._scope(scope_text)
        kind_text = " ".join(
            cls._text(record.get(key), 300) for key in ("kind", "type", "category", "event_type")
        )
        kind = cls._kind(kind_text + " " + title + " " + summary)
        state_text = " ".join(
            cls._text(record.get(key), 200) for key in ("state", "status", "verification", "label")
        )
        state = cls._state(state_text, title + " " + summary)
        event_at = cls._event_time(record)

        if evidence_url and cls._is_x_post(evidence_url):
            evidence_kind = "tracker_record" if source_type == "observed" else "linked_post"
        else:
            evidence_kind = "tracker_record"

        evidence = {
            "source": "Retro AI Tracker" if feed_name.startswith("retro_") else "Codex Resets",
            "source_url": source_url,
            "evidence_url": evidence_url,
            "evidence_kind": evidence_kind,
            "scope": scope,
            "label": label or title,
        }
        return cls._event(provider, kind, state, scope, event_at, title, summary, evidence)

    @classmethod
    def _parse_resettoken(cls, payload: Any, source_url: str) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or not isinstance(payload.get("platforms"), list):
            return []
        output: list[dict[str, Any]] = []
        for platform in payload["platforms"][:200]:
            if not isinstance(platform, dict):
                continue
            provider = cls._provider(
                platform.get("platform") or platform.get("name") or platform.get("id"), "other"
            )
            notes = platform.get("notes")
            if not isinstance(notes, list):
                continue
            for note_value in notes[:200]:
                note = cls._text(note_value, 2000)
                if not note:
                    continue
                global_reset = re.match(
                    r"^\s*global\s+reset\s+(20\d{2}-\d{2}-\d{2})\s*:\s*(.*)$",
                    note,
                    flags=re.IGNORECASE | re.DOTALL,
                )
                if global_reset:
                    try:
                        event_at = date.fromisoformat(global_reset.group(1)).isoformat()
                    except ValueError:
                        continue
                    title = f"Global reset {event_at}"
                    kind = cls._kind(note)
                elif cls._is_explicit_limit_change(note):
                    event_at = ""
                    title = note.split(":", 1)[0].strip()[:300] or "Limit change"
                    kind = "limit_change"
                else:
                    # Generic static notes are rules, not independently verifiable events.
                    continue

                scope = "unspecified"
                evidence = {
                    "source": "ResetToken",
                    "source_url": source_url,
                    "evidence_url": "",
                    "evidence_kind": "rules_reference",
                    "scope": scope,
                    "label": title,
                }
                output.append(
                    cls._event(
                        provider,
                        kind,
                        "reported",
                        scope,
                        event_at,
                        title,
                        note,
                        evidence,
                    )
                )
        return output

    @staticmethod
    def _is_explicit_limit_change(note: str) -> bool:
        return bool(
            re.search(
                r"\b(?:limit|quota|capacity|usage)\b.{0,80}\b(?:increase|decrease|change|changed|"
                r"raised|reduced|updated|new|reset)\b|"
                r"\b(?:increase|decrease|change|changed|raised|reduced|updated|new)\b"
                r".{0,80}\b(?:limit|quota|capacity|usage)\b",
                note,
                flags=re.IGNORECASE,
            )
        )

    @staticmethod
    def _provider(value: Any, default: str) -> str:
        text = ResetFeed._text(value, 120).casefold()
        if "claude" in text or "anthropic" in text:
            return "claude"
        if "codex" in text or "openai" in text or text == "chatgpt":
            return "codex"
        return default if default in {"codex", "claude", "other"} else "other"

    @staticmethod
    def _scope(scope_text: str) -> str:
        # Only an explicit scope field can grant broad scope; title/body wording is not enough.
        normalized = re.sub(r"[_-]+", " ", scope_text).strip()
        if normalized in {"all", "all users", "all paid users", "everyone"}:
            return "all"
        if re.search(r"\b(?:plan specific|specific plan|plus|pro|team|enterprise)\b", normalized):
            return "plan_specific"
        return "unspecified"

    @staticmethod
    def _kind(text: str) -> str:
        normalized = text.casefold().replace("-", "_").replace(" ", "_")
        if "banked_reset" in normalized or "banked reset" in text.casefold():
            return "banked_reset"
        if "limit_change" in normalized or "limit change" in text.casefold():
            return "limit_change"
        if re.search(r"\bbanked\s+reset\b|\breset\s+bank\b", text, flags=re.IGNORECASE):
            return "banked_reset"
        if re.search(
            r"\b(?:limit|quota|capacity|usage)\b.{0,60}\b(?:increase|decrease|change|changed|"
            r"raised|reduced|updated|new)\b|"
            r"\b(?:increase|decrease|change|changed|raised|reduced|updated|new)\b"
            r".{0,60}\b(?:limit|quota|capacity|usage)\b",
            text,
            flags=re.IGNORECASE,
        ):
            return "limit_change"
        if "temporary_reset" in normalized or "temporary reset" in text.casefold():
            return "temporary_reset"
        if re.search(r"\breset\b", text, flags=re.IGNORECASE):
            return "temporary_reset"
        return "unknown"

    @staticmethod
    def _state(state_text: str, event_text: str) -> str:
        state = state_text.casefold()
        if re.search(r"\b(?:confirmed|verified)\b", state):
            return "confirmed"
        if re.search(r"\b(?:announced|scheduled|upcoming)\b", state):
            return "announced"
        if re.search(
            r"\b(?:announced|scheduled|upcoming|will reset|next reset)\b", event_text, re.I
        ):
            return "announced"
        if re.search(r"\b(?:reported|completed|complete|finished|restored|done)\b", state):
            return "reported"
        if re.search(
            r"\b(?:reset completed|reset finished|usage restored|back to 100%)\b",
            event_text,
            re.I,
        ):
            return "reported"
        return "unknown"

    @staticmethod
    def _event_time(record: dict[str, Any]) -> str:
        # Deliberately ignore generic `at`/`created_at`: these are often post timestamps.
        for key in ("event_at", "reset_at", "effective_at", "starts_at", "next_reset_at"):
            value = record.get(key)
            if not isinstance(value, str):
                continue
            candidate = value.strip()
            if not candidate:
                continue
            try:
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", candidate):
                    return date.fromisoformat(candidate).isoformat()
                parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
                return parsed.isoformat()
            except ValueError:
                continue
        return ""

    @staticmethod
    def _canonical_evidence_url(value: str) -> str:
        candidate = value.strip()
        if not candidate or len(candidate) > 2048 or any(ord(char) < 32 for char in candidate):
            return ""
        try:
            parsed = urlsplit(candidate)
            hostname = (parsed.hostname or "").lower()
            if (
                parsed.scheme.lower() != "https"
                or parsed.username is not None
                or parsed.port not in (None, 443)
                or hostname.removeprefix("www.") not in _ALLOWED_EVIDENCE_HOSTS
                or not parsed.path
                or parsed.path == "/"
            ):
                return ""
        except ValueError:
            return ""

        canonical_host = hostname.removeprefix("www.")
        if canonical_host == "twitter.com":
            canonical_host = "x.com"
        path = parsed.path.rstrip("/")
        return urlunsplit(("https", canonical_host, path, "", ""))

    @staticmethod
    def _is_x_post(url: str) -> bool:
        parsed = urlsplit(url)
        return parsed.hostname == "x.com" and bool(
            re.search(r"/(?:[^/]+/)?status/\d+(?:/|$)", parsed.path, flags=re.IGNORECASE)
        )

    @staticmethod
    def _text(value: Any, limit: int) -> str:
        if not isinstance(value, str):
            return ""
        cleaned = "".join(char if char.isprintable() else " " for char in value)
        return " ".join(cleaned.split())[:limit]

    @classmethod
    def _first_text(cls, record: dict[str, Any], keys: tuple[str, ...], limit: int) -> str:
        for key in keys:
            value = cls._text(record.get(key), limit)
            if value:
                return value
        return ""

    @staticmethod
    def _event(
        provider: str,
        kind: str,
        state: str,
        scope: str,
        event_at: str,
        title: str,
        summary: str,
        evidence: dict[str, str],
    ) -> dict[str, Any]:
        return {
            "event_id": "",
            "provider": provider,
            "kind": kind,
            "state": state,
            "scope": scope,
            "event_at": event_at,
            "title": title,
            "summary": summary,
            "evidence": [evidence],
        }

    @classmethod
    def _deduplicate(cls, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for event in events:
            first_evidence = event["evidence"][0]
            canonical_url = first_evidence["evidence_url"]
            if canonical_url:
                key = "url:" + canonical_url
            else:
                fallback = "\x1f".join(
                    (
                        event["provider"],
                        event["kind"],
                        event["scope"],
                        event["event_at"],
                        event["title"].casefold(),
                        event["summary"].casefold(),
                    )
                )
                key = "content:" + hashlib.sha256(fallback.encode("utf-8")).hexdigest()

            current = merged.get(key)
            if current is None:
                event = dict(event)
                event["evidence"] = list(event["evidence"])
                merged[key] = event
                continue

            if not current["event_at"] and event["event_at"]:
                current["event_at"] = event["event_at"]
            if current["kind"] == "unknown" and event["kind"] != "unknown":
                current["kind"] = event["kind"]
            if not current["summary"] and event["summary"]:
                current["summary"] = event["summary"]
            existing_evidence = {
                (
                    item["source"],
                    item["source_url"],
                    item["evidence_url"],
                    item["evidence_kind"],
                    item["scope"],
                    item["label"],
                )
                for item in current["evidence"]
            }
            for item in event["evidence"]:
                signature = (
                    item["source"],
                    item["source_url"],
                    item["evidence_url"],
                    item["evidence_kind"],
                    item["scope"],
                    item["label"],
                )
                if signature not in existing_evidence:
                    current["evidence"].append(item)
                    existing_evidence.add(signature)

        output: list[dict[str, Any]] = []
        for key, event in merged.items():
            event_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
            event["event_id"] = "reset-" + event_id
            output.append(event)
        output.sort(key=lambda item: (item["event_at"] or "9999", item["event_id"]))
        return output
