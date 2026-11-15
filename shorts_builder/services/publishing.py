"""YouTube publishing adapter using interactive Google authorization."""
from pathlib import Path

def upload_video(filename, title, description, client_file, privacy="private", made_for_kids=False, progress=None):
    if privacy not in ("private", "unlisted", "public"):
        raise ValueError("Invalid visibility setting.")
    if not title.strip() or len(title) > 100:
        raise ValueError("Title must be 1 to 100 characters.")
    if not Path(filename).is_file() or not Path(client_file).is_file():
        raise FileNotFoundError("Provide an existing video and a Desktop OAuth configuration.")
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    flow = InstalledAppFlow.from_client_secrets_file(
        str(client_file), ["https://www.googleapis.com/auth/youtube.upload"])
    authorized = flow.run_local_server(port=0, open_browser=True)
    youtube = build("youtube", "v3", credentials=authorized, cache_discovery=False)
    media = MediaFileUpload(str(filename), resumable=True, chunksize=8*1024*1024)
    request = youtube.videos().insert(
        part="snippet,status",
        body={"snippet": {"title": title.strip(), "description": description, "categoryId": "24"},
              "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(made_for_kids)}},
        media_body=media)
    response = None
    while response is None:
        state, response = request.next_chunk(num_retries=3)
        if state is not None and progress:
            progress(f"Upload {state.progress()*100:.0f}%")
    if "id" not in response:
        raise RuntimeError("YouTube did not return a video ID.")
    return "https://www.youtube.com/watch?v=" + response["id"]
