"""Read how our uploaded Shorts performed, from the YouTube APIs.

Two sources, both read-only:

* YouTube Data API (`youtube.readonly`, already part of the sign-in): public
  views, likes and comments, the Short's length, when it went public and
  whether YouTube kept it private. Live, no delay.
* YouTube Analytics API (`yt-analytics.readonly`): engaged views (viewers who
  stayed instead of swiping away), average view percentage, subscribers
  gained, shares and the audience retention curve. YouTube fills these in
  with a delay of about two days.

When the sign-in has no analytics permission yet, or the Analytics API is
not enabled in the Google Cloud project, only the public numbers are used
and `AnalyticsUnavailable` explains what to do.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from . import publishing

# The first days decide a Short's reach; compare every Short over the same window.
WINDOW_DAYS = 7
CORE_METRICS = ("views", "engagedViews", "averageViewPercentage", "averageViewDuration",
                "likes", "subscribersGained", "shares", "comments")


class AnalyticsUnavailable(RuntimeError):
    """Analytics numbers can't be read; the message says what to do."""


def video_id(url):
    """'abc' from https://www.youtube.com/watch?v=abc (or a bare id)."""
    text = str(url or "")
    if "v=" in text:
        return text.split("v=", 1)[1].split("&", 1)[0]
    if "youtu.be/" in text or "/shorts/" in text:
        return text.rstrip("/").rsplit("/", 1)[1].split("?", 1)[0]
    return text or None


def iso_seconds(value):
    """Seconds in an ISO 8601 duration such as PT1M58S."""
    import re
    match = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?",
                         str(value or ""))
    if not match:
        return None
    d, h, m, s = (float(x) if x else 0.0 for x in match.groups())
    return d * 86400 + h * 3600 + m * 60 + s


def _error_reason(exc):
    try:
        body = json.loads(exc.content.decode("utf-8"))["error"]
        reasons = [e.get("reason") for e in body.get("errors") or []]
        return (reasons[0] if reasons else None), body.get("message", "")
    except Exception:
        return None, str(exc)


class Client:
    """Thin wrapper over the two APIs so tests can swap it for a fake."""

    def __init__(self, credentials):
        from googleapiclient.discovery import build
        self.credentials = credentials
        self.data = build("youtube", "v3", credentials=credentials, cache_discovery=False)
        self.analytics = None
        if publishing.has_scope(credentials, publishing.ANALYTICS_SCOPE):
            self.analytics = build("youtubeAnalytics", "v2", credentials=credentials,
                                   cache_discovery=False)

    # ---------------------------------------------------------- Data API
    def public_stats(self, ids):
        """{id: {...}} public numbers, 1 quota unit per 50 videos."""
        found = {}
        ids = [i for i in ids if i]
        for start in range(0, len(ids), 50):
            chunk = ids[start:start + 50]
            reply = self.data.videos().list(part="snippet,statistics,contentDetails,status",
                                            id=",".join(chunk)).execute()
            for item in reply.get("items") or []:
                stats = item.get("statistics") or {}
                status = item.get("status") or {}
                regions = (item.get("contentDetails") or {}).get("regionRestriction") or {}
                found[item["id"]] = {
                    "title": (item.get("snippet") or {}).get("title"),
                    "published_at": (item.get("snippet") or {}).get("publishedAt"),
                    "privacy": status.get("privacyStatus"),
                    "scheduled_for": status.get("publishAt"),
                    "rejection": status.get("rejectionReason"),
                    "blocked_in": regions.get("blocked"),
                    "allowed_in": regions.get("allowed"),
                    "public_views": int(stats.get("viewCount", 0)),
                    "public_likes": int(stats.get("likeCount", 0)),
                    "public_comments": int(stats.get("commentCount", 0)),
                    "length_seconds": iso_seconds((item.get("contentDetails") or {})
                                                  .get("duration")),
                }
        return found

    # ----------------------------------------------------- Analytics API
    def _query(self, **params):
        if self.analytics is None:
            raise AnalyticsUnavailable(
                "The YouTube sign-in is missing the analytics permission. Run "
                "`py -3.13 -m shorts_builder daily auth` once to add it.")
        from googleapiclient.errors import HttpError
        try:
            return self.analytics.reports().query(ids="channel==MINE", **params).execute()
        except HttpError as exc:
            reason, message = _error_reason(exc)
            if reason in ("accessNotConfigured", "SERVICE_DISABLED") or "has not been used" in message:
                raise AnalyticsUnavailable(
                    "The YouTube Analytics API is not enabled in your Google Cloud project. "
                    "Open console.cloud.google.com > APIs & Services > Library, enable "
                    "'YouTube Analytics API', and the next review will have full numbers.") from exc
            if reason in ("insufficientPermissions", "forbidden"):
                raise AnalyticsUnavailable(
                    "YouTube refused the analytics request (" + str(reason) + "). Run "
                    "`py -3.13 -m shorts_builder daily auth` and allow every permission.") from exc
            raise

    def video_metrics(self, vid, start, end):
        """Totals for one video between two dates (inclusive), or {} if none yet."""
        metrics = list(CORE_METRICS)
        while metrics:
            try:
                reply = self._query(startDate=start.isoformat(), endDate=end.isoformat(),
                                    metrics=",".join(metrics), filters=f"video=={vid}")
                break
            except AnalyticsUnavailable:
                raise
            except Exception as exc:
                # engagedViews is newer than the rest; retry without it once.
                if "engagedViews" in metrics:
                    metrics.remove("engagedViews")
                    continue
                raise exc
        rows = reply.get("rows") or []
        if not rows:
            return {}
        names = [h["name"] for h in reply.get("columnHeaders") or []]
        return {n: v for n, v in zip(names, rows[0])}

    def retention(self, vid, start, end):
        """[(fraction of the Short, share of viewers still watching)], or []."""
        reply = self._query(startDate=start.isoformat(), endDate=end.isoformat(),
                            metrics="audienceWatchRatio", dimensions="elapsedVideoTimeRatio",
                            filters=f"video=={vid}")
        return [(float(r[0]), float(r[1])) for r in reply.get("rows") or []]


def _published_day(info, fallback):
    for value in (info.get("published_at"), info.get("scheduled_for"), fallback):
        if not value:
            continue
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
        except ValueError:
            continue
    return None


def collect(entries, client, today=None, log=print):
    """Numbers for each uploaded Short.

    `entries` maps our YouTube video id to its history entry. Returns
    ({id: stats}, warning or None). Every Short is measured over its first
    WINDOW_DAYS days (or as many as it has had), so old and new Shorts compare
    fairly. `age_days` says how many days that was.
    """
    today = today or datetime.now(timezone.utc).date()
    public = client.public_stats(list(entries))
    stats, warning = {}, None
    # Analytics is about two days behind; the last day it can have is yesterday.
    last_day = today - timedelta(days=1)
    for vid, entry in entries.items():
        info = dict(public.get(vid) or {})
        if not info:
            info["missing"] = True  # deleted, or not ours any more
            stats[vid] = info
            continue
        day = _published_day(info, entry.get("uploaded_at"))
        info["age_days"] = (today - day).days if day else None
        if warning is None and day and day <= last_day and info.get("privacy") != "private":
            end = min(last_day, day + timedelta(days=WINDOW_DAYS - 1))
            try:
                info.update(client.video_metrics(vid, day, end))
                curve = client.retention(vid, day, end)
                if curve:
                    info["retention"] = curve
            except AnalyticsUnavailable as exc:
                warning = str(exc)
                log(f"Analytics: {exc}")
            except Exception as exc:
                log(f"Analytics for {vid} failed: {type(exc).__name__}: {exc}")
        stats[vid] = info
    return stats, warning

