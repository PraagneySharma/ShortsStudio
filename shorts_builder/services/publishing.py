"""YouTube publishing adapter using Google OAuth.

The first authorization opens the browser. The resulting token is saved
under `.private/` (ignored by Git) so the daily automation can upload
without anyone at the keyboard. Delete the token file to sign out.
"""
from datetime import timezone
from pathlib import Path

from ..config import DATA_ROOT

ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          # Read-only: which channel the sign-in picked, and public view counts.
          "https://www.googleapis.com/auth/youtube.readonly",
          # Read-only: retention, average view % and engaged views for the weekly review.
          ANALYTICS_SCOPE]
PRIVATE_DIRECTORY = DATA_ROOT / ".private"
TOKEN_FILE = PRIVATE_DIRECTORY / "youtube_token.json"
DEFAULT_CLIENT_FILE = PRIVATE_DIRECTORY / "client_secret.json"


class AuthorizationRequired(RuntimeError):
    """No usable saved sign-in and the caller asked not to open a browser."""


class UploadLimitReached(RuntimeError):
    """YouTube refused the upload because a daily quota or upload cap was hit."""


def _save(credentials, token_file):
    token_file = Path(token_file)
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(credentials.to_json(), encoding="utf-8")


def get_credentials(client_file=None, *, token_file=TOKEN_FILE, interactive=True, force=False):
    """Return valid credentials, refreshing or re-authorizing when needed.

    `force` ignores the saved sign-in and asks again (to grant new permissions).
    """
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_file = Path(token_file)
    credentials = None
    if token_file.is_file() and not force:
        try:
            credentials = Credentials.from_authorized_user_file(str(token_file))
        except ValueError:
            credentials = None
    if credentials and credentials.valid:
        return credentials
    if credentials and credentials.expired and credentials.refresh_token:
        try:
            credentials.refresh(Request())
            _save(credentials, token_file)
            return credentials
        except Exception:  # revoked, or a "Testing" app's 7-day refresh token expired
            credentials = None
    if not interactive:
        raise AuthorizationRequired(
            f"The saved YouTube sign-in ({token_file.name} in {token_file.parent}) is missing "
            "or expired. Run `py -3.13 -m shorts_builder daily auth` (add `--channel <Name>` "
            "for an extra channel) once to sign in again.")
    client_file = Path(client_file or DEFAULT_CLIENT_FILE)
    if not client_file.is_file():
        raise FileNotFoundError(
            f"Google OAuth Desktop client JSON not found at {client_file}.")
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES)
    # select_account makes Google show the account and channel picker every
    # time, so each channel's sign-in can pick its own brand account.
    credentials = flow.run_local_server(port=0, open_browser=True, access_type="offline",
                                        prompt="select_account consent")
    _save(credentials, token_file)
    return credentials


def has_scope(credentials, scope):
    """True when the saved sign-in includes `scope` (older sign-ins lack analytics)."""
    granted = getattr(credentials, "scopes", None) or getattr(credentials, "granted_scopes", None)
    return bool(granted) and scope in set(granted)


def channel_title(credentials):
    """Name of the channel these credentials upload to, or None if unknown."""
    try:
        from googleapiclient.discovery import build
        youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
        items = youtube.channels().list(part="snippet", mine=True).execute().get("items") or []
        return items[0]["snippet"]["title"] if items else None
    except Exception:
        return None


def _quota_reason(exc):
    """The YouTube error reason when it is a quota/upload-cap refusal, else None."""
    import json
    try:
        details = json.loads(exc.content.decode("utf-8"))["error"]["errors"]
        reasons = {d.get("reason") for d in details}
    except Exception:
        return None
    limits = {"quotaExceeded", "uploadLimitExceeded", "dailyLimitExceeded", "rateLimitExceeded"}
    found = reasons & limits
    return next(iter(found)) if found else None


def upload_video(filename, title, description, client_file=None, privacy="private",
                 made_for_kids=False, progress=None, *, tags=None, publish_at=None,
                 interactive=True, token_file=TOKEN_FILE):
    """Upload a video and return its URL.

    `publish_at` (an aware datetime) schedules a private upload to go public
    at that time. Raises UploadLimitReached when YouTube's daily limit is hit.
    """
    if privacy not in ("private", "unlisted", "public"):
        raise ValueError("Invalid visibility setting.")
    if not title.strip() or len(title) > 100:
        raise ValueError("Title must be 1 to 100 characters.")
    if not Path(filename).is_file():
        raise FileNotFoundError("Provide an existing video file.")
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    credentials = get_credentials(client_file, token_file=token_file, interactive=interactive)
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
    status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(made_for_kids)}
    if publish_at is not None:
        status["privacyStatus"] = "private"
        status["publishAt"] = publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    snippet = {"title": title.strip(), "description": description[:5000], "categoryId": "24"}
    if tags:
        snippet["tags"] = list(tags)[:30]
    media = MediaFileUpload(str(filename), resumable=True, chunksize=8 * 1024 * 1024)
    request = youtube.videos().insert(part="snippet,status",
                                      body={"snippet": snippet, "status": status},
                                      media_body=media)
    response = None
    try:
        while response is None:
            state, response = request.next_chunk(num_retries=3)
            if state is not None and progress:
                progress(f"Upload {state.progress() * 100:.0f}%")
    except HttpError as exc:
        reason = _quota_reason(exc)
        if reason:
            raise UploadLimitReached(f"YouTube refused the upload ({reason}).") from exc
        raise
    if "id" not in response:
        raise RuntimeError("YouTube did not return a video ID.")
    return "https://www.youtube.com/watch?v=" + response["id"]
