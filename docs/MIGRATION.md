# Repository reorganization (November 2026)

Old root-level standalone tools were retired from the active project:

- Original combined GUI and legacy Python entry points
- Separate YouTube downloader GUI and transition-detector application
- Prior parallel/batch processor prototypes
- Previous studio compatibility shims and duplicate implementation snapshots
- Generated videos from those older tools

**None of those local files was deleted.** They were moved to an ignored directory:

`.local_archive/2026-11-project-cleanup/`

Current source code is in `shorts_builder/`. The original working Top 5 renderer was retained as `shorts_builder/rendering/compiler.py`, with its unused standalone GUI removed. Fonts were consolidated into `assets/fonts/` with the original OFL license. Unit tests are located under `tests/`.

Old paths and previous Git history are not supported application entry points. Local source videos, previews, rendered clips and earlier archived data are excluded from the public Git repository.
