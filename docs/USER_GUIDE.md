# Shorts Studio User Guide

## Getting started

Run `run_unified_gui.bat` from the project folder. For development use `py -3.13 -m shorts_builder` after installing `requirements.txt`. FFmpeg/FFprobe/FFplay must be available on PATH. If the packaged Windows app is outdated, rebuild with `build_windows_app.bat`.

## 1. Discover

Search YouTube and select a video, or choose an existing local video. Confirm that you are permitted to download and reuse it. The downloader uses `yt-dlp`; some videos may fail with HTTP 403 due to authorizations or playback verification. YouTube may change its requirements.

Downloaded videos default to `source_videos/`. The app's folder chooser can override the destination.

## Auto Top 5 (most replayed)

The fastest way to make a Short. Paste a YouTube link (or select a search result on Discover and click **Top 5 from most replayed**), confirm your reuse rights, then click **Find top moments**.

1. The app reads YouTube's "most replayed" heatmap and picks the hottest non-overlapping moments, each under 30 seconds, with cut points moved to pauses in speech. Videos without a heatmap (usually new or low-view videos) are skipped.
2. Only those moments are downloaded (a few seconds of padding each), in parallel, with a progress bar. Each clip is then checked for hard cuts to an unrelated scene (common in "best of" compilations) and trimmed to one continuous scene, so the Short shows exactly five moments. Clips that are only short scraps between cuts are swapped for the next candidate.
3. The transcript comes from YouTube's own captions. If the video has none, local Whisper transcribes just the five clips.
4. The title at the top is "Top 5 <creator> FUNNIEST Moments", using the creator named in the video title or the channel name. A text model on OpenRouter picks the creator's name and the one-word kind (FUNNIEST, CRAZIEST, ...) and writes one hook caption per clip, such as "He NEVER Saw This Coming" next to #1. Paste a key in the page or set `OPENROUTER_API_KEY` (`setx OPENROUTER_API_KEY "sk-or-..."`, then reopen the app). Free `:free` models are tried automatically; set `SHORTS_TEXT_MODEL` to force one. Without a key you get simple captions to edit.
5. Review: tick exactly five clips, edit the title and captions, use **Preview** and **Play clip** on the side. Ranks follow replay heat (1 = most replayed). Clips play as 3, 5, 2, 4, 1.
6. **Render Short** renders each clip in one FFmpeg pass (NVIDIA, Intel or AMD GPU encoder when available, otherwise CPU), in parallel, and joins them without re-encoding. Output goes to `studio_output/top5_<video id>_<time>/short.mp4` with a `short.json` summary.

Free OpenRouter models are limited to 20 requests a minute and 50 a day, or 1,000 a day once you have bought at least 10 credits. One Short uses one or two requests.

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
- `dist/ShortsStudio/` — locally built Windows executable and dependencies
- `.local_archive/` — prior versions and retired standalone tools, retained on the development computer

All these folders are excluded from Git. The project source directory is not a video backup service.

## Notes

Boundary inference remains imperfect for music-only edits, reaction compilations, repeated camera setups and indistinct transitions. Preview everything before publishing. Use only footage you are authorized to use.
