"""Types shared by UI, processing and workflows."""
from dataclasses import dataclass

@dataclass(frozen=True)
class Boundary:
    seconds: float
    score: int
    evidence: str
