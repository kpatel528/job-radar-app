"""Skills a profile lists as gaps: the resume writer must never claim them."""
from __future__ import annotations

import re

from .config import load_profile

GAP_SKILL_RX = {"Java": r"\bjava\b(?!script)", "Spring Boot": r"spring boot", "C#": r"\bc#", "C++": r"\bc\+\+", "Angular": r"\bangular\b",
                "Docker": r"\bdocker\b", "Kubernetes": r"\bkubernetes\b|\bk8s\b", "CI/CD": r"\bci/cd\b", "Bloomberg Terminal": r"bloomberg",
                "French": r"\bfrench\b"}


def _gaps_mentioned(text: str, also: list[str] | tuple = ()) -> list[str]:
    """Skills you don't have (profile gaps + `also`, e.g. the fact library's gaps) that the text names."""
    gaps = {g.lower() for g in [*load_profile().get("skills", {}).get("gaps", []), *also]}
    return [name for name, rx in GAP_SKILL_RX.items() if name.lower() in gaps and re.search(rx, text, re.I)]
