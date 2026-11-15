"""Fail-closed public-release audit of Git history and files proposed for commit.

Only reports path/rule/line number, NEVER secret values. Intended for a
pre-publication review, not a guarantee against every possible disclosure.
Run: py -3.13 scripts/audit_public.py
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
MAX_TEXT_SIZE = 2_000_000
BINARY_SUFFIXES = {
    ".png", ".jpeg", ".jpg", ".gif", ".ico", ".zip", ".mp4", ".mov",
    ".mp3", ".wav", ".webm", ".mkv", ".ttf", ".otf", ".woff", ".webp",
    ".dll", ".exe", ".pdf", ".db", ".sqlite", ".onnx", ".pt", ".pth",
}

# Strict signals block release. The patterns do not inspect or print any
# credentials during reporting; diagnostics contain rule names only.
SECRETS = {
    "private_key_header": rb"-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----",
    "github_token": rb"(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,})",
    "openai_token": rb"sk-(?:proj-)?[A-Za-z0-9_-]{24,}",
    "anthropic_token": rb"sk-ant-[A-Za-z0-9_-]{24,}",
    "stripe_live_key": rb"sk_live_[A-Za-z0-9]{18,}",
    "slack_token": rb"xox[baprs]-[0-9A-Za-z-]{18,}",
    "aws_access_key": rb"(?:AKIA|ASIA)[0-9A-Z]{16}",
    "google_api_key": rb"AIza[0-9A-Za-z_-]{30,}",
    "jwt_value": rb"eyJ[A-Za-z0-9_-]{25,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{12,}",
    "password_bearing_url": rb"https?://[^/\s:@]+:[^@\s/]{5,}@[A-Za-z0-9.-]+",
    "pem_key": rb"-----BEGIN (?:ENCRYPTED )?PRIVATE KEY-----",
}
PRIVATE_NAMES = re.compile(
    r"(?:^|[/\\])(?:\.env(?:\.[^/]*)?|id_rsa|id_ed25519|"
    r"credentials(?:\.json)?|token(?:s)?\.json|"
    r"(?:client_)?secrets?(?:[._-].*)?\.json|"
    r"(?:oauth|youtube)_client.*\.json|"
    r".*\.(?:pem|p12|pfx|key|keystore|kdbx)|cookies(?:\.txt)?)$",
    flags=re.IGNORECASE,
)
# These need human review; not counted as leaked secrets automatically.
PRIVACY_HINTS = {
    "local_windows_user_path": rb"[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/][^\\/\s\"']+",
    "personal_email": rb"[A-Za-z0-9._%+-]+@(?:gmail\.com|outlook\.com|hotmail\.com|yahoo\.com)",
}
KNOWN_EXAMPLE_MARKERS = (b"example", b"your_", b"replace_me", b"placeholder")
issues = []
warnings = []
visited = 0


def git(*args, data=None):
    return subprocess.run(
        ["git", *args], input=data, capture_output=True, cwd=ROOT,
        check=True,
    ).stdout


def check_path(path, content, context):
    global visited
    normalized = path.replace("\\", "/")
    suffix = Path(normalized).suffix.lower()
    if suffix in BINARY_SUFFIXES:
        return
    if not content or len(content) > MAX_TEXT_SIZE or b"\x00" in content[:4096]:
        return
    visited += 1
    if PRIVATE_NAMES.search(normalized):
        issues.append((context, normalized, 0, "private_or_credential_filename"))
    for rule, regex in SECRETS.items():
        for found in re.finditer(regex, content, re.I if rule == "password_bearing_url" else 0):
            line = content[:found.start()].count(b"\n")+1
            issues.append((context, normalized, line, rule))
    for rule, regex in PRIVACY_HINTS.items():
        for found in re.finditer(regex, content, re.I):
            line = content[:found.start()].count(b"\n")+1
            warnings.append((context, normalized, line, rule))


def audit_history():
    records = git("rev-list", "--objects", "--all").splitlines()
    objects = {}
    for record in records:
        if len(record) < 40:
            continue
        sha = record[:40].decode("ascii", errors="ignore")
        path = record[41:].decode("utf-8", errors="replace") or "[root]"
        objects.setdefault(sha, path)
    if not objects:
        return 0
    shas = list(objects)
    types = git("cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
                data=("\n".join(shas)+"\n").encode()).decode().splitlines()
    blobs = []
    for item in types:
        parts = item.split()
        if len(parts) == 3 and parts[1] == "blob" and int(parts[2]) <= MAX_TEXT_SIZE:
            blobs.append(parts[0])
    # Stream blobs in batches; only small Git content and rule IDs are processed.
    for index in range(0, len(blobs), 100):
        batch = blobs[index:index+100]
        result = git("cat-file", "--batch", data=("\n".join(batch)+"\n").encode())
        offset = 0
        for sha in batch:
            end = result.index(b"\n", offset)
            header = result[offset:end].split()
            size = int(header[2])
            data = result[end+1:end+1+size]
            check_path(objects[sha], data, "history")
            offset = end+1+size+1
    return len(blobs)


def audit_candidates():
    names = (git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
             .split(b"\x00"))
    count = 0
    for item in names:
        if not item:
            continue
        path = item.decode("utf-8", errors="replace")
        target = ROOT / path
        try:
            if not target.is_file() or target.stat().st_size > MAX_TEXT_SIZE:
                continue
            data = target.read_bytes()
        except (OSError, PermissionError):
            continue
        count += 1
        check_path(path, data, "candidate")
    return count


def main():
    history = audit_history()
    candidates = audit_candidates()
    # Deduplicate without printing secrets, matches, surrounding lines, or tokens.
    uniq = sorted(set(issues))
    review = sorted(set(warnings))
    print(f"History blobs audited: {history}; candidate files: {candidates}; "
          f"text files inspected: {visited}")
    for context, path, line, rule in uniq[:120]:
        print(f"BLOCK {context} {path}:{line} [{rule}]")
    for context, path, line, rule in review[:60]:
        print(f"REVIEW {context} {path}:{line} [{rule}]")
    print(f"Potential secrets/private filenames: {len(uniq)}; "
          f"personal-context review items: {len(review)}")
    if uniq:
        print("BLOCKED: Do not make this Git repository public.")
        return 1
    print("Secret-pattern audit passed. Review privacy warnings before publishing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
