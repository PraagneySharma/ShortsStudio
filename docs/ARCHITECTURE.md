# Architecture

## Scope

Shorts Studio is a modular, Windows-first Python desktop application. The only supported Python entry point is `python -m shorts_builder`. `run_unified_gui.bat` launches the compiled exe when present, otherwise that entry point.

## Modules

```text
shorts_builder
├── __main__.py
├── config.py
├── models.py
├── ui/
│   ├── app.py                 Navigation, widgets, background jobs
│   ├── theme.py
│   └── pages/
│       ├── discover.py
│       ├── review.py
│       ├── create.py
│       └── publish.py
├── workflows/
│   └── pipeline.py            Application operations, input validation
├── services/
│   ├── discovery.py           yt-dlp search/download
│   └── publishing.py          Google OAuth and YouTube API
├── processing/
│   ├── media.py               ffmpeg/probe helpers
│   ├── boundaries.py          Scene, silence and black cues (Fast)
│   ├── smart.py               Local multimodal cue scoring
│   ├── transcript.py          Faster-Whisper word timestamps/cache
│   ├── visual_context.py      Multiple frame histograms
│   ├── vlm.py                 Explicitly opt-in cloud second opinion
│   ├── feedback.py            Local review corrections
│   ├── clips.py               Non-destructive export
│   └── preview.py             Frame and clip previews
└── rendering/
    ├── top_five.py            Lazy adapter for compilation
    ├── compiler.py            Retained production effects and OCR
    └── fonts.py               Font/FFmpeg text utilities
```

## Design boundaries

- UI controls delegate operations to `StudioWorkflow`, which calls services, processing or rendering.
- Core detection has no UI dependencies; progress callbacks report status to the UI.
- Top 5 imports are lazy: OCR and rendering libraries load only when a render is requested.
- The compiled executable bundles Python dependencies and resource files from `assets/`.
- No browser cookies or user credentials are stored in source code.
- Smart mode runs locally by default, and the optional cloud request is explicit, bounded and sanitized.
- All suggested cuts require review: scores rank heuristic evidence, not probabilities.
- Previous standalone GUIs and obsolete processors were moved to ignored `.local_archive/` on the development machine, not published.

## Output paths

When run from source, user media stays at the project root. The executable in `dist/Shorts Studio/` also uses the existing project data folders; a portable executable moved elsewhere uses a folder in the user's Videos directory. Output and feedback files are excluded from source control.

## Known limitations

Smart mode uses lexical overlap and colour-histogram continuity, **not** a fully trained semantic video model. The optional vision-language provider is a second opinion for uncertain cuts, not a guarantee. Source rights and account authorization are the operator's responsibility. There is no unattended upload scheduler.

## Tests

`python -m unittest discover -q` covers FFmpeg segmentation, smart scoring, correction persistence, downloader guards, export behavior, UI smoke tests, packaging path conventions, and upload validation. Windows smoke test: `scripts/test_windows_app.ps1`.
