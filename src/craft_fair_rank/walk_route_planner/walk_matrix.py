"""Deterministic walking-time matrix with explicit zone proximity and cross-zone cost."""

from __future__ import annotations

from typing import Sequence

from ..booth_attr_bundler.contracts import BoothProfile


class WalkTimeMatrix:
    """Origin/booth walking-time model.

    Booth-to-booth walking time blends the two booths' origin-relative walk estimates
    and adds an explicit cross-zone transition cost, so that sequencing across the
    four fair zones is never free and the same inputs always reproduce the same matrix.
    """

    def __init__(
        self,
        booths: Sequence[BoothProfile],
        origin_zone: str,
        cross_zone_penalty_min: float,
        intra_zone_factor: float = 0.55,
    ) -> None:
        self.origin_zone = str(origin_zone)
        self.cross_zone_penalty_min = float(max(0.0, cross_zone_penalty_min))
        self.intra_zone_factor = float(intra_zone_factor)
        self._walk_by_id: dict[str, float] = {}
        self._zone_by_id: dict[str, str] = {}
        for booth in booths:
            if booth.is_padding:
                continue
            self._walk_by_id[booth.booth_id] = float(booth.walk_minutes)
            self._zone_by_id[booth.booth_id] = str(booth.zone_code)

    def zone_of(self, booth_id: str) -> str:
        return self._zone_by_id.get(booth_id, self.origin_zone)

    def origin_walk_minutes(self, booth_id: str) -> float:
        """Walking time from the visitor's current position to the given booth."""
        return float(self._walk_by_id.get(booth_id, 0.0))

    def walk_minutes_between(self, from_id: str | None, to_id: str) -> float:
        """Walking time between two stops (``from_id=None`` means the visitor origin)."""
        if from_id is None:
            return self.origin_walk_minutes(to_id)
        if from_id == to_id:
            return 0.0
        w_from = self.origin_walk_minutes(from_id)
        w_to = self.origin_walk_minutes(to_id)
        # Geometric-style blend of radial walk estimates; same-zone moves stay compact.
        blended = self.intra_zone_factor * (w_from + w_to)
        cross = 0.0
        if self.zone_of(from_id) != self.zone_of(to_id):
            cross = self.cross_zone_penalty_min
        value = blended + cross
        return round(max(0.0, value), 6)

    def is_cross_zone(self, from_id: str | None, to_id: str) -> bool:
        if from_id is None:
            return self.origin_zone != self.zone_of(to_id)
        return self.zone_of(from_id) != self.zone_of(to_id)
