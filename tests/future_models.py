"""Dataclasses in a module with postponed (string) annotations, nested types and aliases."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional, Tuple

# type aliases defined in this module (not visible from thronf's namespace)
Pair = Tuple[int, int]
Pairs = List[Pair]


@dataclass(frozen=True)
class Leaf:
    name: str
    weight: float = 1.0


@dataclass
class Branch:
    leaves: List[Leaf] = field(default_factory=list)
    pairs: Pairs = field(default_factory=list)
    best: Optional[Leaf] = None


@dataclass
class Tree:
    root: Branch
    counts: Dict[int, int] = field(default_factory=dict)
    kind: Literal["oak", "pine"] = "oak"


@dataclass
class Node:
    """self-referential through a string annotation"""

    value: int
    children: List[Node] = field(default_factory=list)
