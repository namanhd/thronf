"""Mirrors the dataclasses of the motivating project: numpy arrays, PEP 604 unions in string
annotations (python >= 3.10 to evaluate), Literal fields, unions of dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]


@dataclass(frozen=True)
class CreaseParams:
    angle_deg: float = 30.0
    low_deg: float | None = None


@dataclass
class PointAnchor:
    point: FloatArray | list[float] | tuple[float, ...]
    arcs: list[int] | None = None


@dataclass
class PlaneAnchor:
    normal: FloatArray | list[float] | tuple[float, ...] = (0.0, 0.0, 1.0)
    offset: float = 0.0
    arcs: list[int] | None = None


@dataclass
class QuadParams:
    target_length: float | None = None
    counts: dict[int, int] = field(default_factory=dict)
    arcs: Literal["free", "slide"] = "free"
    anchors: list[PointAnchor | PlaneAnchor] = field(default_factory=list)
    crease: CreaseParams = field(default_factory=CreaseParams)
