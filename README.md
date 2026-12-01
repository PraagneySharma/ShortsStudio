# Shorts Studio

Desktop app for finding video moments, reviewing the cuts, creating vertical Top 5 compilations, and uploading them to YouTube.

**Platform:** Windows · **Language:** Python 3.13 · **Interface:** Desktop (no web server required)

## Quick start (Windows)

### 1. Install the prerequisites

- [Python 3.13](https://www.python.org/downloads/) (include the Windows Python launcher)
- [FFmpeg](https://ffmpeg.org/download.html), with `ffmpeg`, `ffprobe` and `ffplay` on your PATH
- [Node.js](https://nodejs.org/) or [Deno](https://deno.com/) for YouTube's current player checks

### 2. Download the source and install dependencies

Open **PowerShell** and run:

```powershell
git clone https://github.com/PraagneySharma/ShortsStudio.git
cd ShortsStudio
py -3.13 -m pip install -r requirements.txt
```

### 3. Start Shorts Studio

Double-click **`run_unified_gui.bat`**, or run:

```powershell
py -3.13 -m shorts_builder
```

This opens the desktop window. You do **not** need an API key to use local clip detection, editing, or rendering. The first Smart Detection run may download a speech-recognition model.

**Prefer a Windows `.exe`?** Double-click `build_windows_app.bat` to build one locally, then run `dist\ShortsStudio\Shorts Studio.exe`. The repository contains source code, not a prebuilt installer. Keep the `_internal` folder next to the executable. The exe is not code-signed.

## Make your first Short

1. **Discover:** Search for a video, click **Select**, confirm you have permission to reuse the footage, and choose **Download selected**. Or click **Use local video**.
2. **Review:** Choose **Smart** (recommended) or **Fast**, then **Analyze moments**. Preview the suggested boundaries, remove incorrect cuts, add missing ones, and click **Export clips**.
3. **Create:** Choose your exported clip folder and click **Generate Top 5**. At least five clips are required.
4. **Publish (optional):** Select the finished MP4, enter the title and description, select your local Google OAuth client JSON, and explicitly click **Upload to YouTube**.

Smart Detection combines visual changes and speech continuity; it **does not always know where a complete moment ends**. Check the cuts before exporting. The app never uploads on its own; uploads happen only when you click **Upload to YouTube** or turn on the daily autopilot.

## Daily autopilot (optional)

`py -3.13 -m shorts_builder daily run` finds new videos from the channels and searches in `automation.json`, makes a Top 5 Short from each, and uploads them. `daily install` schedules it every day. It also posts to extra channels with their own niche: speech clips, and split-screen funny moments over original physics animations (`daily auth --channel <Name>` signs each in). Once a week the run also reviews how each channel's Shorts did, writes a report to `reports/` and adjusts its sources, clip length and captions. Setup, settings and YouTube's upload limits are in [Daily autopilot](docs/AUTOMATION.md).

For feature details and troubleshooting, see the [User Guide](docs/USER_GUIDE.md).

## Where your files go

| Folder | Contents |
|---|---|
| `source_videos/` | Downloaded video files |
| `studio_output/` | Exported clips and compilations |
| `.previews/` | Temporary preview images |
| `.analysis_cache/` | Local transcripts and reviewed boundary corrections |
| `dist/` and `build/` | Locally compiled Windows application |
| `.local_archive/` | Retired tools kept locally when upgrading an older workspace |

These folders are ignored by Git and are **not** uploaded to GitHub. A local import or folder selection may save files elsewhere.

## Project structure

```text
shorts_builder/
  ui/            Desktop interface and four workflow pages
  workflows/     Orchestrates search, analysis, rendering and upload
  services/      YouTube downloading and publishing
  processing/    Fast/Smart detection, transcripts and clip exports
  rendering/     Top 5 video renderer, captions and fonts
assets/          App icon, version information, licensed fonts
docs/            User guide, architecture and security notes
scripts/         Release safety audit and Windows smoke test
tests/           Automated tests
```

**Single Python entry point:** `py -3.13 -m shorts_builder`. Earlier GUIs, duplicate downloaders, and prototypes are not part of the active application.

## For developers

```powershell
py -3.13 -m unittest discover -q
py -3.13 -m ruff check shorts_builder tests scripts --select F,E4,E7,E9
py -3.13 scripts/audit_public.py
```

Smart Detection runs locally by default. The **optional** OpenRouter review requires an `OPENROUTER_API_KEY` in your local environment and your explicit consent before sending selected small frames and transcript excerpts. Never commit credentials, OAuth tokens, personal videos, or downloaded content.

Read [Architecture](docs/ARCHITECTURE.md) and [Security](docs/SECURITY.md) for more details. Source license: [LICENSE](LICENSE). The two bundled Montserrat fonts retain their [Open Font License](assets/fonts/OFL.txt).
