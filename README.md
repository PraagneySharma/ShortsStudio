# Shorts Studio

Windows-first desktop application for building short-form video compilations.

**Features:** find videos, download approved sources, identify candidate moments, review cuts, export clips, create Top 5 compilations, and upload to YouTube using your own OAuth credentials. Downloading, exporting and publishing require explicit user actions.

## Launch

Run `run_unified_gui.bat` to start the packaged desktop app if present, or the Python development version if not.

Alternatively:

```powershell
py -3.13 -m pip install -r requirements.txt
py -3.13 -m shorts_builder
```

The computer also needs `ffmpeg`, `ffprobe` and `ffplay` installed on PATH. For YouTube extraction, install Node.js or Deno as required by your `yt-dlp` version.

To create **Shorts Studio.exe** (with the original supplied Shorts-style icon), run `build_windows_app.bat`. Keep the entire `dist/Shorts Studio/` folder together; the compiled Python app is not a native-code rewrite. The executable is not code-signed.

## Workflow

1. **Discover:** Search YouTube or import your own video. Confirm you have permission to download and reuse a source.
2. **Review:** Choose **Fast** for visual/audio heuristic boundaries, or **Smart** for offline speech transcription and multi-frame context. Inspect cuts, remove incorrect suggestions and add missing ones.
3. **Create:** Render a Top 5 vertical compilation using the existing caption/OCR effects. At least five exported clips are required.
4. **Publish:** Review upload metadata and explicitly upload with Google OAuth. Uploading is never automatic.

Smart Detection is intentionally conservative and does not force cuts solely to satisfy a target duration. It can still miss boundaries, particularly in compilations with similar scenes, rapid edits or music-only footage. Always review before publishing.

**AI privacy:** Smart Detection runs locally by default. Optional OpenRouter vision review sends a few small frames and short transcript excerpts only after you opt in and confirm. Set `OPENROUTER_API_KEY` in your local environment if you want to enable it; do **not** put credentials in this repository.

## Active code layout

```text
shorts_builder/
  __main__.py               Application entry point
  config.py                  Resource paths and validated settings
  models.py                  Shared data objects
  ui/app.py                  Desktop shell and background jobs
  ui/pages/                  Discover, Review, Create, Publish
  workflows/pipeline.py      User-facing operations
  services/                  YouTube search/download and upload
  processing/                Video analysis, transcription, splitting and previews
  rendering/                 Top 5 compiler and font handling
assets/                      App icon, version info, OFL-licensed fonts
docs/                        User guide, architecture, security
scripts/                     Icon validation, release audit, Windows smoke test
tests/                       Automated unit and media smoke tests
```

One primary Python entry point (`py -3.13 -m shorts_builder`) replaces the old root-level launchers. The original Top 5 rendering behavior is retained in `shorts_builder/rendering/compiler.py`, with its unused standalone GUI removed.

## Local data (never publish)

- `source_videos/` — downloaded or imported videos
- `studio_output/` — exported clips and compilations
- `.analysis_cache/` — local speech transcripts and manual cut feedback
- `.previews/` — temporary preview frames
- `dist/`, `build/` — compiled application artifacts
- `.local_archive/` — retired tools, earlier GUIs, their files and generated media; preserved locally during cleanup

These are ignored by Git. Do not force-add them. Existing files and video outputs were not deleted as part of the reorganization.

## Validation

```powershell
py -3.13 -m unittest discover -q
py -3.13 -m ruff check shorts_builder tests --select F,E4,E7,E9
py -3.13 scripts/audit_public.py
```

See [User Guide](docs/USER_GUIDE.md), [Architecture](docs/ARCHITECTURE.md), and [Security](docs/SECURITY.md).

## Licensing

Main application: see [LICENSE](LICENSE). Bundled Montserrat font files retain their own Open Font License in `assets/fonts/OFL.txt`.
