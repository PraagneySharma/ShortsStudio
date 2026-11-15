# Shorts Studio User Guide

## Getting started

Run `run_unified_gui.bat` from the project folder. For development use `py -3.13 -m shorts_builder` after installing `requirements.txt`. FFmpeg/FFprobe/FFplay must be available on PATH. If the packaged Windows app is outdated, rebuild with `build_windows_app.bat`.

## 1. Discover

Search YouTube and select a video, or choose an existing local video. Confirm that you are permitted to download and reuse it. The downloader uses `yt-dlp`; some videos may fail with HTTP 403 due to authorizations or playback verification. YouTube may change its requirements.

Downloaded videos default to `source_videos/`. The app's folder chooser can override the destination.

## 2. Review and find moments

Choose **Fast** or **Smart**:

- **Fast:** scene changes, audio silence and black frames, with duration-weighted grouping. Faster, but may mistake in-moment camera cuts for boundaries.
- **Smart (default):** adds offline Faster-Whisper word-level timestamps, topic overlap, sentence completion, multi-frame visual comparisons and recorded corrections. It deliberately does not invent arbitrary timing cuts. This can leave longer segments uncut when there is insufficient evidence.

Choose a speech model: `base`, `small` (default), or `medium`. The first use may download the chosen model. Subsequent analysis of the same unchanged source uses a local transcript cache. CPU transcription can be slow.

Use **Inspect**, playback preview and the timeline to verify each cut. Remove incorrect suggestions, add a cut at the playhead, or enter a precise timestamp. Smart mode displays up to eight uncertain candidates; manual edits are saved locally and re-used in future analysis of the same video.

### Optional cloud vision review

This checkbox is **off by default**. To enable it, locally configure an image-capable OpenRouter model and `OPENROUTER_API_KEY` environment variable, then explicitly confirm the request. Only two small still frames and brief adjacent transcript text per uncertain candidate are submitted, at most eight candidates. There may be provider charges. The full video and OAuth files are not transmitted by the cloud review feature. Cloud failures preserve the local result.

## 3. Create

Export the reviewed segments. Exports create new output directories rather than overwriting earlier outputs. With five clips, choose the Top 5 rendering option to produce vertical videos with the retained caption and OCR effects. Rendering depends on FFmpeg and installed optional OCR/effects packages.

## 4. Publish

Choose a finished video, enter a title and description, and select the YouTube upload privacy setting. Upload requires local Google OAuth credentials and an explicit upload action. Do not publish OAuth client files or tokens to GitHub.

## Folder reference

- `source_videos/` — downloaded source footage
- `studio_output/` — exported clips, compilations
- `.previews/` — temporary preview frames
- `.analysis_cache/` — speech transcript cache and boundary review feedback
- `dist/Shorts Studio/` — locally built Windows executable and dependencies
- `.local_archive/` — prior versions and retired standalone tools, retained on the development computer

All these folders are excluded from Git. The project source directory is not a video backup service.

## Notes

Boundary inference remains imperfect for music-only edits, reaction compilations, repeated camera setups and indistinct transitions. Preview everything before publishing. Use only footage you are authorized to use.
