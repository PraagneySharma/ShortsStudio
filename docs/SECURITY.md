# Security and public repository checklist

The repository contains **source code and non-secret assets only**. It does not contain usable YouTube OAuth credentials, API keys, browser cookies, downloaded videos, or generated compilations.

## Local-only paths

`.env`, `.env.*` (except `.env.example`), `*credentials*.json`, `*token*.json`, browser cookies, user videos, transcript caches, local archives, and build outputs are ignored by Git. Do not use `git add -f` on them. A Git ignore rule cannot remove a secret that has already been committed: affected keys must be revoked and Git history cleaned before publication.

## Third-party access

- Download functionality accesses YouTube through `yt-dlp` after the user confirms rights.
- Publishing uses local OAuth credentials to access the user's YouTube channel and requires an explicit upload action.
- Smart transcription and visual-context analysis are local by default.
- Optional OpenRouter review requires explicit user approval, sends at most eight pairs of small frames and short transcripts, and may incur usage fees.

## Before releasing

```powershell
py -3.13 scripts/audit_public.py
py -3.13 -m unittest discover -q
py -3.13 -m ruff check shorts_builder tests --select F,E4,E7,E9
git status --short
git diff --cached --stat
```

The automated audit checks candidate files and all available local Git history blobs for common credential formats and dangerous filenames, reporting only rule IDs and locations; it does not reveal matching values. It also flags potential personal file paths for review. **No pattern scanner can guarantee a repository is free of all secrets.** Review staged changes and commit history before making the repository public.

Please report security issues privately rather than opening issues with live credential values.
