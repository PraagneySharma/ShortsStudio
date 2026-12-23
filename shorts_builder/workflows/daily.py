"""Daily autopilot: find new videos, make Shorts and upload them to every channel.

    py -3.13 -m shorts_builder daily init        # write automation.json to edit
    py -3.13 -m shorts_builder daily auth        # sign in to YouTube once
    py -3.13 -m shorts_builder daily run         # one day's batch (what the task runs)
    py -3.13 -m shorts_builder daily install     # Windows scheduled task, daily
    py -3.13 -m shorts_builder daily status      # what was made and uploaded
    py -3.13 -m shorts_builder daily review      # weekly winners/losers report (also automatic)
    py -3.13 -m shorts_builder daily channels    # the extra channels and their sign-ins

Add `--channel <Name>` to init/auth/run/status/whoami/review for an extra channel
(see workflows/channels.py); `run` with no flag does every signed-in channel; `auth --all` signs every channel in again.

Every video ever tried is remembered in `.private/automation_history.json`,
so the same source is never turned into a second Short. Rendered Shorts that
could not be uploaded (for example YouTube's daily quota ran out) stay queued
and are uploaded first on the next run.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import DATA_ROOT
from ..services import publishing
from . import copyright, review

PRIVATE = DATA_ROOT / ".private"
CONFIG_FILE = DATA_ROOT / "automation.json"
HISTORY_FILE = PRIVATE / "automation_history.json"
LOCK_FILE = PRIVATE / "daily.lock"
LOG_DIRECTORY = PRIVATE / "logs"
TASK_NAME = "Shorts Studio Daily"

DEFAULT_CONFIG = {
    "videos_per_day": 10,
    "sources": [
        {"channel": "https://www.youtube.com/@StableRonaldo", "recent": 30},
        {"search": "StableRonaldo funny moments", "limit": 15},
    ],
    "min_video_minutes": 4,
    "max_video_minutes": 240,
    "retry_skipped_after_days": 7,
    "upload": True,
    "privacy": "public",
    "made_for_kids": False,
    "publish_interval_minutes": 0,
    "tags": ["shorts", "top5", "funny"],
    "description_footer": "#shorts",
    "delete_source_clips": True,
    "client_secret_file": "",
    # People/games/events the public is searching for today (Google Trends) go to the front
    # of the queue. "watchlist" names jump ahead whenever they trend.
    "trending": {"enabled": True, "geo": "US", "max_topics": 3,
                 "search": "{name} {angle} moments", "limit": 8, "watchlist": []},
    # Once a week the daily run reviews how the Shorts did and adjusts its choices
    # (see workflows/review.py). "learn": false writes the report but changes nothing.
    "weekly_review": {"enabled": True, "learn": True},
    # Fewer copyright claims (see workflows/copyright.py): channels to skip, and
    # royalty-free music instead of a clip's own sound.
    "source_blocklist": dict(copyright.DEFAULT_BLOCKLIST),
    "audio": dict(copyright.DEFAULT_AUDIO),
}

MAX_UPLOAD_ATTEMPTS = 3


# ------------------------------------------------------------------ storage
def load_config(path=CONFIG_FILE):
    path = Path(path)
    if not path.is_file():
        return dict(DEFAULT_CONFIG)
    data = json.loads(path.read_text(encoding="utf-8"))
    return {**DEFAULT_CONFIG, **data}


def write_default_config(path=CONFIG_FILE):
    path = Path(path)
    if path.exists():
        return False
    path.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
    return True


class History:
    """Every source video the autopilot has tried, keyed by YouTube id."""

    def __init__(self, path=HISTORY_FILE):
        self.path = Path(path)
        self.videos = {}
        if self.path.is_file():
            self.videos = json.loads(self.path.read_text(encoding="utf-8")).get("videos", {})

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"videos": self.videos}, indent=2), encoding="utf-8")
        os.replace(temp, self.path)

    def set(self, video_id, **fields):
        entry = self.videos.setdefault(video_id, {})
        entry.update(fields, updated=datetime.now().isoformat(timespec="seconds"))
        self.save()
        return entry

    def usable(self, video_id, retry_days):
        """True when this video has never been tried, or only skipped long ago."""
        entry = self.videos.get(video_id)
        if not entry:
            return True
        if entry.get("status") != "skipped":
            return False
        try:
            when = datetime.fromisoformat(entry["updated"])
        except (KeyError, ValueError):
            return True
        return datetime.now() - when > timedelta(days=retry_days)

    def pending_uploads(self):
        return [(vid, e) for vid, e in self.videos.items()
                if e.get("status") == "rendered" and e.get("short") and Path(e["short"]).is_file()
                and int(e.get("upload_attempts", 0)) < MAX_UPLOAD_ATTEMPTS]

    def recent(self, field, days):
        """Values of `field` on Shorts rendered in the last `days` days."""
        since = (datetime.now() - timedelta(days=days)).isoformat()
        return [e.get(field) for e in self.videos.values()
                if e.get(field) is not None and str(e.get("rendered_at", "")) >= since]

    def uploaded_on(self, day):
        return [e for e in self.videos.values()
                if e.get("status") == "uploaded" and str(e.get("uploaded_at", "")).startswith(day)]


# ---------------------------------------------------------------- discovery
def _flat_entries(target, limit):
    import yt_dlp
    from ..services.discovery import _js_runtime_options
    options = {"extract_flat": "in_playlist", "skip_download": True, "quiet": True,
               "no_warnings": True, "socket_timeout": 20, "ignoreerrors": True,
               "playlistend": limit, **_js_runtime_options()}
    with yt_dlp.YoutubeDL(options) as dl:
        info = dl.extract_info(target, download=False) or {}
    owner = info.get("channel") or info.get("uploader")
    # Searches can return channels and playlists too; keep only videos (11-character IDs).
    entries = [e for e in info.get("entries") or []
               if e and len(str(e.get("id") or "")) == 11 and e.get("ie_key") != "YoutubeTab"]
    for e in entries:
        if owner and not (e.get("channel") or e.get("uploader")):
            e["channel"] = owner
    return entries


def _source_target(source):
    if source.get("channel"):
        channel = source["channel"].rstrip("/")
        if not channel.startswith("http"):
            channel = "https://www.youtube.com/" + channel.lstrip("/")
        if not channel.endswith(("/videos", "/streams")):
            channel += "/videos"
        return channel, int(source.get("recent", 30))
    if source.get("search"):
        limit = max(1, min(50, int(source.get("limit", 15))))
        if source.get("newest"):
            # yt-dlp has no date-sorted search prefix; YouTube's own "upload date" sort (sp=CAI%3D).
            from urllib.parse import quote_plus
            return ("https://www.youtube.com/results?search_query="
                    f"{quote_plus(source['search'])}&sp=CAI%3D"), limit
        return f"ytsearch{limit}:{source['search']}", limit
    if source.get("playlist"):
        return source["playlist"], int(source.get("recent", 50))
    raise ValueError(f"A source needs 'channel', 'search' or 'playlist': {source}")


def trending_sources(config, log=print, finder=None):
    """Search sources for today's trending people and topics (empty if off or Trends fails)."""
    settings = {**DEFAULT_CONFIG["trending"], **(config.get("trending") or {})}
    if not settings.get("enabled"):
        return []
    count = int(settings.get("max_topics", settings.get("max_people", 3)))
    try:
        if finder is None:
            from ..services.trends import trending_topics as finder
        topics = finder(settings.get("geo", "US"), count,
                        watchlist=settings.get("watchlist") or [])
    except Exception as exc:
        log(f"Google Trends unavailable ({type(exc).__name__}: {exc}); using regular sources only")
        return []
    if topics:
        log("Trending today: " + ", ".join(f"{t['name']} ({t['angle']})" for t in topics))
    template = settings.get("search") or "{name} {angle} moments"
    return [{"search": template.format(name=t["name"], angle=t["angle"].lower()),
             "limit": int(settings.get("limit", 8)),
             "topic": t["name"], "angle": t["angle"]} for t in topics]


def order_sources(sources, history, learned):
    """Regular sources, best first, with (source, weight) pairs.

    The weekly review gives each source a weight (how many times the channel's
    typical views its Shorts get). Sources used in the last 3 days step back so
    every source gets turns across the week instead of the first few filling
    every day.
    """
    used = {}
    for label in history.recent("source", 3):
        used[label] = used.get(label, 0) + 1
    rated = []
    for index, source in enumerate(sources):
        label = review.source_label(source)
        weight = max(0.1, review.source_weight(learned, label))
        rated.append((-(weight / (1 + 0.5 * used.get(label, 0))), index, source, weight))
    rated.sort(key=lambda r: (r[0], r[1]))
    return [(source, weight) for _, _, source, weight in rated]


def discover(config, history, lister=None, log=print, trend_finder=None, learned=None,
             claimed=()):
    """Candidate videos from every source, interleaved so no source dominates.

    Trending people come first: each round takes one video per trending person
    before the regular sources. A source the weekly review rated 2x gets two
    videos per round, one rated 0.5x gets one every other round.
    """
    lister = lister or _flat_entries
    learned = learned if learned is not None else {}
    trending = [(s, 1.0) for s in trending_sources(config, log, trend_finder)]
    sources = trending + order_sources(list(config["sources"]), history, learned)
    lo = float(config["min_video_minutes"]) * 60
    hi = float(config["max_video_minutes"]) * 60
    retry = float(config["retry_skipped_after_days"])
    per_source = []
    for source, weight in sources:
        try:
            target, limit = _source_target(source)
            entries = lister(target, limit)
            if not entries and source.get("channel") and target.endswith("/videos"):
                # Streamers often have only a Live tab (no uploaded videos).
                target = target[:-len("/videos")] + "/streams"
                entries = lister(target, limit)
        except Exception as exc:
            log(f"Source {source} failed: {type(exc).__name__}: {exc}")
            continue
        found, blocked = [], {}
        for e in entries:
            duration = e.get("duration")
            if duration is not None and not lo <= float(duration) <= hi:
                continue
            if e.get("live_status") in ("is_live", "is_upcoming"):
                continue
            if not history.usable(e["id"], retry):
                continue
            owner = e.get("channel") or e.get("uploader") or ""
            reason = copyright.block_reason(owner, config.get("source_blocklist"), claimed)
            if reason:
                blocked[owner] = reason
                continue
            found.append({"id": e["id"], "title": e.get("title") or "Untitled",
                          "channel": e.get("channel") or e.get("uploader") or "",
                          "url": "https://www.youtube.com/watch?v=" + e["id"],
                          "topic": source.get("topic"), "angle": source.get("angle"),
                          "name": source.get("name") or search_name(source.get("search")),
                          "source": review.source_label(source)})
        log(f"Source {target}: {len(found)} new of {len(entries)} listed"
            + (f" (weight {weight:.1f}x)" if weight != 1.0 else ""))
        for owner, reason in blocked.items():
            log(f"  skipping {owner}: {reason}")
        per_source.append([found, weight, 0.0])
    seen, ordered = set(), []
    while any(found for found, _, _ in per_source):
        for slot in per_source:
            found, weight = slot[0], slot[1]
            slot[2] += weight
            while slot[2] >= 1.0 - 1e-9 and found:
                slot[2] -= 1.0
                item = found.pop(0)
                if item["id"] not in seen:
                    seen.add(item["id"])
                    ordered.append(item)
    return ordered


# ------------------------------------------------------------------ text
# Words in a search that describe the clips rather than name the person.
SEARCH_WORDS = {
    "funny", "funniest", "moments", "moment", "best", "highlights", "highlight",
    "compilation", "clips", "clip", "rage", "raging", "crazy", "craziest", "wildest",
    "wild", "insane", "scariest", "scary", "cringe", "cringiest", "smartest", "clutch",
    "stream", "streams", "live", "top", "most", "viral", "new", "newest", "latest",
    "of", "the", "all", "time", "ever", "fails", "reactions", "reaction", "shorts",
}


def search_name(query):
    """The person or game a search is about: 'kai cenat funny moments' -> 'Kai Cenat'."""
    words = [w for w in str(query or "").split()
             if w.lower().strip(".,!?") not in SEARCH_WORDS and not w.isdigit()]
    if not words:
        return ""
    name = " ".join(words)
    return name if any(c.isupper() for c in name) else name.title()


def _squash(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def creator_title(title, name, video_title):
    """Swap the creator in 'Top 5 <creator> <KIND> Moments' for the searched name.

    Only when that name is in the video title, so a compilation channel's name
    ("Laugh Lobby") never replaces the streamer the clips are of ("Kai Cenat").
    """
    if not name or _squash(name) not in _squash(video_title):
        return title
    match = re.fullmatch(r"Top 5 (.+) ([A-Z]+) Moments", (title or "").strip())
    kind = match.group(2) if match else "FUNNIEST"
    from ..services.ai_text import make_title
    return make_title(name, kind)


def upload_title(title):
    title = " ".join((title or "").split()) or "Top 5 Moments"
    tagged = f"{title} #shorts"
    return tagged if len(tagged) <= 100 else title[:100]


def upload_description(project, config):
    lines = []
    ranked = sorted(project.selected, key=lambda m: m.rank)
    for moment in ranked:
        if moment.caption:
            lines.append(f"#{moment.rank} {moment.caption}")
    channel = getattr(project, "channel", "") or ""
    credit = f"Clips from \"{project.video_title}\""
    if channel:
        credit += f" by {channel}"
    lines += ["", credit + f": {project.url}"]
    if getattr(project, "music_credit", ""):
        lines.append(f"Music: {project.music_credit}")
    lines += ["", config.get("description_footer") or ""]
    return "\n".join(lines).strip()


# ------------------------------------------------------------------ the run
class Runner:
    def __init__(self, config=None, history=None, workflow=None, log=print,
                 uploader=publishing.upload_video, now=None, token_file=None, channel=None,
                 learned=None, reviewer=None, rng=None):
        from .pipeline import StudioWorkflow
        self.config = config or load_config()
        self.history = history or History()
        self.workflow = workflow or StudioWorkflow(DATA_ROOT)
        self.log = log
        self.uploader = uploader
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.upload_blocked = None
        self.uploads_this_run = 0
        # An extra channel's own sign-in (None = the main channel's).
        self.token_file = token_file
        self.channel = channel          # extra channel name, None for the main channel
        self.format = (self.config.get("format") or "top5").lower()
        self.learned_file = review.learned_path(channel)
        self.learned = learned if learned is not None else review.load_learned(self.learned_file)
        self.reviewer = reviewer
        self.rng = rng

    def maybe_review(self):
        """Run the weekly review when one is due. Never stops the daily run."""
        settings = {**DEFAULT_CONFIG["weekly_review"], **(self.config.get("weekly_review") or {})}
        if not settings.get("enabled") or not review.review_due(self.learned):
            return None
        # Wait until at least one Short is old enough to judge.
        ready = (datetime.now() - timedelta(days=review.MIN_AGE_DAYS)).isoformat()
        if not any(e.get("status") == "uploaded" and str(e.get("uploaded_at", "9")) <= ready
                   for e in self.history.videos.values()):
            return None
        try:
            if self.reviewer:
                path = self.reviewer(self.history, log=self.log)
            else:
                path = review.run_review(self.history, log=self.log, channel=self.channel,
                                         token_file=self.token_file, layout=self.format)
        except Exception as exc:
            self.log(f"Weekly review skipped: {type(exc).__name__}: {exc}")
            return None
        learned = review.load_learned(self.learned_file)
        if settings.get("learn", True):
            self.learned = learned
        return path

    def plan(self, candidate):
        """What this Short tries: clip length (an experiment) and caption guidance."""
        clip = review.choose_clip_seconds(self.learned, self.history.recent("clip_seconds", 14),
                                          self.rng, review.clip_arms(self.format))
        plan = {"clip_seconds": clip, "guidance": review.caption_guidance(self.learned)}
        if self.format == "top5":
            plan["clips"] = review.TOP5_CLIPS
        return plan

    def _client_file(self):
        configured = self.config.get("client_secret_file")
        return Path(configured) if configured else publishing.DEFAULT_CLIENT_FILE

    def upload(self, video_id, entry):
        """Upload one rendered Short. Returns True on success."""
        if self.upload_blocked or not self.config.get("upload", True):
            return False
        interval = float(self.config.get("publish_interval_minutes") or 0)
        publish_at = None
        if interval > 0:
            publish_at = self.now() + timedelta(minutes=interval * (self.uploads_this_run + 1))
        extra = {"token_file": self.token_file} if self.token_file else {}
        try:
            url = self.uploader(entry["short"], entry["upload_title"], entry["description"],
                                self._client_file(), privacy=self.config["privacy"],
                                made_for_kids=self.config["made_for_kids"],
                                tags=self.config.get("tags"), publish_at=publish_at,
                                interactive=False, progress=None, **extra)
        except (publishing.UploadLimitReached, publishing.AuthorizationRequired) as exc:
            self.upload_blocked = str(exc)
            self.log(f"Uploads paused for this run: {exc}")
            return False
        except Exception as exc:
            attempts = int(entry.get("upload_attempts", 0)) + 1
            self.history.set(video_id, upload_attempts=attempts,
                             last_error=f"{type(exc).__name__}: {exc}"[:500])
            self.log(f"Upload of {video_id} failed (attempt {attempts}): {exc}")
            return False
        self.uploads_this_run += 1
        self.history.set(video_id, status="uploaded", youtube_url=url,
                         uploaded_at=datetime.now().isoformat(timespec="seconds"))
        self.log(f"Uploaded {entry['upload_title']!r}: {url}")
        return True

    def make_short(self, candidate):
        """Prepare, render and record one Short. Returns the history entry or None."""
        from ..services.heatmap import NoHeatmapError
        vid = candidate["id"]
        self.log(f"Working on {candidate['title']!r} ({candidate['url']})")
        self.history.set(vid, status="working", title=candidate["title"],
                         channel=candidate["channel"], url=candidate["url"])
        plan = self.plan(candidate)
        self.log(f"Plan: {plan['clip_seconds']}s clips"
                 + (", with lessons from the weekly review" if plan["guidance"] else ""))
        try:
            project = self.workflow.auto_prepare(candidate["url"], **plan)
            if hasattr(self.workflow, "title_for"):
                # One-clip formats (speech, split screen) write their own hook title.
                project.title = self.workflow.title_for(project, candidate)
            elif candidate.get("topic"):
                # Name the Short after what is trending, e.g. "Top 5 GTA 6 RAGE Moments".
                from ..services.ai_text import make_title
                project.title = make_title(candidate["topic"], candidate.get("angle"))
            elif candidate.get("name"):
                project.title = creator_title(project.title, candidate["name"],
                                              candidate["title"])
            audio = copyright.choose_audio(project, self.config.get("audio"), DATA_ROOT,
                                           self.rng, self.log)
            short = self.workflow.auto_render(project)
        except NoHeatmapError as exc:
            self.history.set(vid, status="skipped", reason=str(exc)[:300])
            self.log(f"Skipped: {exc}")
            return None
        except Exception as exc:
            self.history.set(vid, status="failed",
                             reason=f"{type(exc).__name__}: {exc}"[:500])
            self.log(f"Failed: {type(exc).__name__}: {exc}")
            self.log(traceback.format_exc())
            return None
        if self.config.get("delete_source_clips", True):
            for moment in project.candidates:
                try:
                    if moment.file and Path(moment.file).is_file():
                        Path(moment.file).unlink()
                except OSError:
                    pass
        ranked = sorted(project.selected, key=lambda m: m.rank)
        creator, kind = review.parse_title(project.title)
        creator = creator or candidate.get("name") or None
        entry = self.history.set(
            vid, status="rendered", short=str(short),
            short_title=project.title,
            # What this Short tried, for the weekly review.
            audio=audio, source=candidate.get("source"), topic=candidate.get("topic"),
            creator=creator, kind=kind, clip_seconds=plan["clip_seconds"],
            captions=[m.caption for m in ranked],
            clips=[{"rank": m.rank, "seconds": round(m.duration, 2), "heat": round(m.heat, 4)}
                   for m in ranked],
            source_seconds=getattr(project, "duration", None),
            caption_model=getattr(project, "model", None),
            upload_title=upload_title(project.title),
            description=upload_description(project, self.config),
            rendered_at=datetime.now().isoformat(timespec="seconds"))
        self.log(f"Rendered {short}")
        return entry

    def run(self, count=None, dry_run=False):
        count = int(count or self.config["videos_per_day"])
        summary = {"uploaded": [], "rendered": [], "skipped": 0, "failed": 0}

        if not dry_run:
            self.maybe_review()

        pending = self.history.pending_uploads()
        if pending:
            self.log(f"{len(pending)} Short(s) from earlier runs are waiting to upload")
        for vid, entry in pending:
            if dry_run:
                break
            if self.upload(vid, entry):
                summary["uploaded"].append(vid)

        histories = [self.history.videos] + copyright.load_histories(history_files())
        candidates = discover(self.config, self.history, log=self.log, learned=self.learned,
                              claimed=copyright.claimed_channels(histories))
        self.log(f"{len(candidates)} candidate video(s) found")
        if dry_run:
            for c in candidates[:count]:
                self.log(f"  would try: {c['title']} [{c['channel']}] {c['url']}")
            return summary

        made = 0
        for candidate in candidates:
            if made >= count:
                break
            # Don't build an endless backlog if YouTube keeps refusing uploads.
            if self.upload_blocked and len(self.history.pending_uploads()) >= count:
                self.log("Upload queue is full; stopping until uploads work again.")
                break
            entry = self.make_short(candidate)
            if entry is None:
                status = self.history.videos[candidate["id"]]["status"]
                summary["skipped" if status == "skipped" else "failed"] += 1
                continue
            made += 1
            summary["rendered"].append(candidate["id"])
            if self.upload(candidate["id"], entry):
                summary["uploaded"].append(candidate["id"])
        if made < count:
            self.log(f"Only {made} of {count} Shorts could be made; add more sources "
                     "in automation.json for a fuller day.")
        self.log(f"Done: {len(summary['rendered'])} rendered, {len(summary['uploaded'])} "
                 f"uploaded, {summary['skipped']} skipped, {summary['failed']} failed")
        return summary


# --------------------------------------------------------------- single run
def history_files():
    """The main channel's history file and every extra channel's."""
    from . import channels
    return [HISTORY_FILE] + [channels.history_file(n) for n in channels.known_channels()]


class _Lock:
    def __init__(self, path=LOCK_FILE, stale_hours=12):
        self.path, self.stale = Path(path), stale_hours * 3600

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and time.time() - self.path.stat().st_mtime < self.stale:
            raise RuntimeError("Another daily run is still going (remove "
                               f"{self.path} if it crashed).")
        self.path.write_text(str(os.getpid()), encoding="utf-8")
        return self

    def __exit__(self, *exc):
        try:
            self.path.unlink()
        except OSError:
            pass


def _file_logger():
    LOG_DIRECTORY.mkdir(parents=True, exist_ok=True)
    path = LOG_DIRECTORY / f"daily_{datetime.now():%Y%m%d}.log"

    def log(message):
        line = f"[{datetime.now():%H:%M:%S}] {message}"
        if sys.stdout:  # pythonw (the scheduled task) has no console
            print(line, flush=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    return log, path


# ------------------------------------------------------- Windows scheduling
def task_xml(command, arguments, workdir, at="10:00"):
    hour, minute = (int(x) for x in at.split(":"))
    start = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    from xml.sax.saxutils import escape
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Makes and uploads the day's Top 5 Shorts.</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start:%Y-%m-%dT%H:%M:%S}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <WakeToRun>true</WakeToRun>
    <ExecutionTimeLimit>PT8H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(command))}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(str(workdir))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def install_task(at="10:00"):
    if os.name != "nt":
        raise RuntimeError("The scheduled task can only be installed on Windows.")
    project = Path(__file__).resolve().parents[2]
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    xml = task_xml(pythonw if pythonw.is_file() else python,
                   "-m shorts_builder daily run", project, at)
    PRIVATE.mkdir(parents=True, exist_ok=True)
    xml_file = PRIVATE / "daily_task.xml"
    xml_file.write_text(xml, encoding="utf-16")
    subprocess.run(["schtasks", "/Create", "/F", "/TN", TASK_NAME, "/XML", str(xml_file)],
                   check=True)
    return TASK_NAME


def uninstall_task():
    subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], check=True)


# ---------------------------------------------------------------------- CLI
def hide_console_windows():
    """Run every child process (ffmpeg, ffprobe, yt-dlp) without a window.

    The scheduled task runs under pythonw, which has no console, so Windows
    would otherwise open a new terminal window for each ffmpeg call.
    """
    import subprocess
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    original = subprocess.Popen.__init__
    if not flag or getattr(original, "_hides_window", False):
        return

    def init(self, *args, **kwargs):
        kwargs["creationflags"] = (kwargs.get("creationflags") or 0) | flag
        original(self, *args, **kwargs)
    init._hides_window = True
    subprocess.Popen.__init__ = init


MAIN_CHANNEL = "Top5_P"   # label in logs for the original channel and its files


def _status(history):
    counts = {}
    for entry in history.videos.values():
        counts[entry.get("status")] = counts.get(entry.get("status"), 0) + 1
    print("Totals:", ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "nothing yet")
    recent = sorted(history.videos.items(), key=lambda kv: kv[1].get("updated", ""))[-15:]
    for vid, e in recent:
        print(f"{e.get('updated', '')}  {e.get('status', ''):<16} {e.get('title', vid)[:60]}"
              f"  {e.get('youtube_url', '')}")


def _auth_channel(name, client):
    from . import channels
    token = channels.token_file(name)
    print(f"Signing in for {name}. In the browser, pick your Google account and then "
          f"the {name} channel (brand account).")
    # Always a fresh sign-in, so new permissions (analytics) are asked for.
    credentials = publishing.get_credentials(client, token_file=token, interactive=True,
                                             force=True)
    _scope_note(credentials, f" --channel {name}")
    title = publishing.channel_title(credentials)
    if title and not channels.title_matches(name, title):
        print(f"That sign-in uploads to the channel '{title}', not '{name}'.")
        answer = input(f"Keep it for {name} anyway? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            token.unlink(missing_ok=True)
            print(f"Sign-in removed. Run `daily auth --channel {name}` again and pick {name}.")
            return 1
    print(f"Signed in. Token saved to {token}")
    print(f"{name} uploads will go to the YouTube channel: {title}" if title else
          "Could not read the channel name; check YouTube Studio after the first upload.")
    return 0


def _scope_note(credentials, flag=""):
    if not publishing.has_scope(credentials, publishing.ANALYTICS_SCOPE):
        print("Note: the analytics permission was not granted, so the weekly review will only "
              f"see public view counts. Run `daily auth{flag}` again and tick every box.")


def _auth_all(client):
    """Sign the main channel and every extra channel in again, one after another."""
    from . import channels
    print("Signing in the main Top 5 channel first. Pick its Google account / channel.")
    credentials = publishing.get_credentials(client, interactive=True, force=True)
    _scope_note(credentials)
    print(f"Main channel: {publishing.channel_title(credentials) or 'unknown'}")
    failed = 0
    for name in channels.known_channels():
        config = channels.load_config(name, DEFAULT_CONFIG)
        if config.get("enabled") is False:
            continue
        input(f"\nPress Enter to sign in {name} (or Ctrl+C to stop)...")
        failed += _auth_channel(name, config.get("client_secret_file") or client)
    return 1 if failed else 0


def review_all(args, log):
    """Weekly review for the main channel and every signed-in extra channel, now."""
    from . import channels
    if getattr(args, "channel", None):
        targets = [channels.resolve(args.channel)]
    elif getattr(args, "main", False):
        targets = [None]
    else:
        targets = [None] + [n for n in channels.known_channels() if channels.signed_in(n)]
    paths = {}
    for name in targets:
        label = name or MAIN_CHANNEL
        history = History(channels.history_file(name)) if name else History()
        config = channels.load_config(name, DEFAULT_CONFIG) if name else load_config()
        try:
            paths[label] = review.run_review(
                history, log=lambda m, label=label: log(f"[{label}] {m}"), channel=name,
                token_file=channels.token_file(name) if name else None,
                layout=config.get("format") or "top5", use_ai=not getattr(args, "no_ai", False))
        except Exception as exc:
            log(f"[{label}] Review failed: {type(exc).__name__}: {exc}")
    return paths


def run_all(args, log, runner=None):
    """Run the main channel and every signed-in extra channel, one after another.

    `--channel` runs just that one; `--main` just the original Top 5 channel.
    A failure in one channel is logged and the others still run.
    """
    from . import channels, formats
    runner = runner or Runner
    if args.channel:
        targets = [channels.resolve(args.channel)]
    elif args.main:
        targets = [None]
    else:
        targets = [None] + channels.known_channels()
    results = {}
    for name in targets:
        label = name or MAIN_CHANNEL

        def prefixed(message, label=label):
            log(f"[{label}] {message}")
        try:
            if name is None:
                config = load_config()
                if args.no_upload:
                    config["upload"] = False
                prefixed("Starting")
                results[label] = runner(config, log=prefixed).run(count=args.count,
                                                                   dry_run=args.dry_run)
                continue
            config = channels.load_config(name, DEFAULT_CONFIG)
            if config.get("enabled") is False:
                prefixed("Turned off (\"enabled\": false); skipped")
                continue
            if args.no_upload:
                config["upload"] = False
            if not channels.signed_in(name) and config.get("upload", True) and not args.dry_run:
                prefixed(f"Not signed in yet; skipped. Run `daily auth --channel {name}` once.")
                continue
            prefixed(f"Starting ({config.get('format', 'top5')} format)")
            results[label] = runner(
                config, history=History(channels.history_file(name)),
                workflow=formats.workflow_for(config, DATA_ROOT), log=prefixed,
                token_file=channels.token_file(name), channel=name).run(count=args.count, dry_run=args.dry_run)
        except Exception as exc:
            prefixed(f"Stopped: {type(exc).__name__}: {exc}")
            prefixed(traceback.format_exc())
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(prog="shorts_builder daily",
                                     description="Daily Shorts autopilot for every channel.")
    sub = parser.add_subparsers(dest="command", required=True)
    channel_help = "an extra channel (see `daily channels`); default: the main Top 5 channel"
    init = sub.add_parser("init", help="write automation.json (or a channel's settings) to edit")
    init.add_argument("--channel", help=channel_help)
    auth = sub.add_parser("auth", help="sign in to YouTube and save the token")
    auth.add_argument("--client", help="Google OAuth Desktop client JSON")
    auth.add_argument("--channel", help=channel_help)
    auth.add_argument("--all", action="store_true",
                      help="sign in the main channel and every extra channel again")
    run = sub.add_parser("run", help="make (and upload) today's Shorts for every channel")
    run.add_argument("--count", type=int, help="override videos_per_day")
    run.add_argument("--dry-run", action="store_true", help="only list what would be tried")
    run.add_argument("--no-upload", action="store_true", help="render but keep them queued")
    only = run.add_mutually_exclusive_group()
    only.add_argument("--channel", help="run only this extra channel")
    only.add_argument("--main", action="store_true", help="run only the main Top 5 channel")
    install = sub.add_parser("install", help="create the Windows daily scheduled task")
    install.add_argument("--time", default="10:00", help="local time, HH:MM (default 10:00)")
    sub.add_parser("uninstall", help="remove the scheduled task")
    status = sub.add_parser("status", help="show recent results")
    status.add_argument("--channel", help=channel_help)
    whoami = sub.add_parser("whoami", help="show which YouTube channel uploads go to")
    whoami.add_argument("--channel", help=channel_help)
    sub.add_parser("channels", help="list the channels, their niche and sign-in state")
    rev = sub.add_parser("review", help="weekly review of how the Shorts did (runs weekly by itself)")
    rev.add_argument("--channel", help="only this extra channel; default: every signed-in channel")
    rev.add_argument("--main", action="store_true", help="only the main Top 5 channel")
    rev.add_argument("--no-ai", action="store_true", help="skip the AI-written summary")
    claim = sub.add_parser("claim", help="record uploads that got a copyright claim, so their "
                                         "source channel is skipped")
    claim.add_argument("links", nargs="+", help="links to our claimed Shorts")
    claim.add_argument("--clear", action="store_true", help="the claim is gone; use the channel again")
    args = parser.parse_args(argv)

    from . import channels
    name = channels.resolve(args.channel) if getattr(args, "channel", None) else None

    if args.command == "init":
        if name:
            path, created = channels.write_config(name, DEFAULT_CONFIG)
            print(("Wrote " if created else "Already exists: ") + str(path))
            return 0
        created = write_default_config()
        print(("Wrote " if created else "Already exists: ") + str(CONFIG_FILE))
        return 0
    if args.command == "auth":
        config = channels.load_config(name, DEFAULT_CONFIG) if name else load_config()
        client = args.client or config.get("client_secret_file") or publishing.DEFAULT_CLIENT_FILE
        if getattr(args, "all", False):
            return _auth_all(client)
        if name:
            return _auth_channel(name, client)
        # Always a fresh sign-in, so new permissions (analytics) are asked for.
        credentials = publishing.get_credentials(client, interactive=True, force=True)
        print(f"Signed in. Token saved to {publishing.TOKEN_FILE}")
        _scope_note(credentials)
        title = publishing.channel_title(credentials)
        print(f"Uploads will go to the YouTube channel: {title}" if title else
              "Could not read the channel name; check YouTube Studio after the first upload.")
        return 0
    if args.command == "install":
        task = install_task(args.time)
        print(f"Scheduled task '{task}' runs every channel every day at {args.time}.")
        return 0
    if args.command == "uninstall":
        uninstall_task()
        print("Scheduled task removed.")
        return 0
    if args.command == "whoami":
        token = channels.token_file(name) if name else publishing.TOKEN_FILE
        credentials = publishing.get_credentials(token_file=token, interactive=False)
        print(publishing.channel_title(credentials) or "Unknown (sign in again with `daily auth`)")
        return 0
    if args.command == "review":
        log, _ = _file_logger()
        paths = review_all(args, log)
        for label, path in paths.items():
            print(f"{label}: {path}")
        return 0 if paths else 1
    if args.command == "claim":
        unknown = copyright.report_claims(history_files(), args.links, clear=args.clear)
        print(f"{'Cleared' if args.clear else 'Recorded'} {len(args.links) - len(unknown)} claim(s).")
        for link in unknown:
            print(f"Not one of our uploads: {link}")
        return 1 if unknown else 0
    if args.command == "status":
        _status(History(channels.history_file(name)) if name else History())
        return 0
    if args.command == "channels":
        main_config = load_config()
        print(f"{MAIN_CHANNEL:<26} {'top5':<20} {main_config['videos_per_day']}/day  "
              f"{'signed in' if publishing.TOKEN_FILE.is_file() else 'NOT signed in'}")
        for extra in channels.known_channels():
            config = channels.load_config(extra, DEFAULT_CONFIG)
            state = "signed in" if channels.signed_in(extra) else "NOT signed in"
            if config.get("enabled") is False:
                state += ", turned off"
            layout = config.get("format", "top5")
            if layout == "split":
                layout += f" + {config.get('animation', 'ring_escape')}"
            print(f"{extra:<26} {layout:<20} {config['videos_per_day']}/day  {state}")
        return 0

    hide_console_windows()
    log, log_path = _file_logger()
    try:
        with _Lock():
            log(f"Daily run started (log: {log_path})")
            run_all(args, log)
    except Exception as exc:
        log(f"Daily run stopped: {type(exc).__name__}: {exc}")
        log(traceback.format_exc())
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
