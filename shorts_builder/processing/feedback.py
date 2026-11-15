"""Local, review-driven learning from rejected and added moment boundaries.

Stores no video frames, transcript text, source URL, or account credentials.
This is adaptive cue ranking, not neural-network training.
"""
import hashlib
import json
from pathlib import Path

from ..config import DATA_ROOT

FEATURE_NAMES = ("visual change", "audio pause", "black frame",
                 "topic shift", "visual context shift", "speech continues",
                 "sentence end", "ai review")


def fingerprint(source):
    path = Path(source).resolve()
    stat = path.stat()
    return hashlib.sha256(
        f"{path}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8")).hexdigest()


def cue_tags(evidence):
    value = evidence.casefold()
    return tuple(key for key in FEATURE_NAMES if key in value)


class FeedbackStore:
    def __init__(self, root=None):
        self.path = Path(root or DATA_ROOT) / ".analysis_cache" / "corrections.jsonl"

    def record(self, source, second, evidence, accepted):
        """Store explicit review feedback. Never infer approval from an export."""
        entry = {"video": fingerprint(source),
                 "second": round(float(second), 2),
                 "accepted": bool(accepted),
                 "features": list(cue_tags(evidence))}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")

    def entries(self):
        if not self.path.is_file():
            return []
        results = []
        try:
            with self.path.open(encoding="utf-8") as handle:
                for line in handle:
                    try:
                        item = json.loads(line)
                        if isinstance(item.get("features"), list) and isinstance(
                                item.get("accepted"), bool):
                            results.append(item)
                    except (ValueError, TypeError):
                        continue
        except OSError:
            return []
        return results[-1500:]

    def overrides(self, source):
        """Return explicit same-video corrections; last choice wins."""
        identity = fingerprint(source)
        overrides = {}
        for sample in self.entries():
            if sample.get("video") == identity and "second" in sample:
                overrides[float(sample["second"])] = sample["accepted"]
        return overrides

    def learned_bias(self, evidence):
        """Conservative 0..12 point cue-pattern correction after >=4 labels."""
        features = set(cue_tags(evidence))
        if not features:
            return 0
        samples = [sample for sample in self.entries()
                   if features & set(sample["features"])]
        if len(samples) < 4:
            return 0
        positive = sum(1 for sample in samples if sample["accepted"])
        # Shrink toward neutral for small datasets; avoid self-fulfilling 100s.
        adjustment = (positive - (len(samples)-positive)) * 15 / (len(samples)+8)
        return int(round(max(-12, min(12, adjustment))))
