from __future__ import annotations

import time
from dataclasses import replace

import pytest
from conftest import make_scenario

from rescuemind.belief import DEFAULT_MIN_OBSERVATION_CONFIDENCE, BeliefMap
from rescuemind.models import CellObservation, HazardKind, HazardSighting, Observation, Terrain
from rescuemind.sim.world import GridWorld


def _make_belief(min_confidence: float = DEFAULT_MIN_OBSERVATION_CONFIDENCE) -> BeliefMap:
    return BeliefMap(
        width=8,
        height=8,
        base=(0, 0),
        expected_victims=1,
        sensor_radius=3,
        risk_limit=40,
        min_confidence=min_confidence,
    )


def _observation(
    *,
    tick: int = 1,
    timestamp: float = 100.0,
    expires_at: float | None = 101.0,
    confidence: float = 0.95,
    position: tuple[int, int] = (1, 1),
    cells: tuple[CellObservation, ...] = (
        CellObservation(x=1, y=1, terrain=Terrain.FLOOR, risk=0),
        CellObservation(x=2, y=1, terrain=Terrain.FLOOR, risk=0),
    ),
) -> Observation:
    return Observation(
        tick=tick,
        position=position,
        battery=50,
        kits=2,
        steps_left=20,
        cells=cells,
        hazards=(),
        comms_up=True,
        command_complete=False,
        timestamp=timestamp,
        source="test",
        confidence=confidence,
        expires_at=expires_at,
    )


def test_gridworld_observation_carries_monotonic_metadata() -> None:
    world = GridWorld(make_scenario())
    before = time.monotonic()
    observation = world.observe()
    after = time.monotonic()
    assert before <= observation.timestamp <= after
    assert observation.source == "grid_sim"
    assert observation.confidence == 1.0
    assert observation.expires_at is None
    assert not observation.is_expired()


def test_observation_metadata_validation_and_expiry_boundary() -> None:
    obs = _observation(expires_at=101.0)
    assert not obs.is_expired(now=100.99)
    assert obs.is_expired(now=101.0)
    assert obs.is_expired(now=102.0)
    assert "expires_at" in obs.to_dict()

    with pytest.raises(ValueError, match="confidence"):
        _observation(confidence=1.5)
    with pytest.raises(ValueError, match="source"):
        _observation_from_kwargs(source="  ")
    with pytest.raises(ValueError, match="timestamp"):
        _observation_from_kwargs(timestamp=float("nan"))


def _observation_from_kwargs(**kwargs: object) -> Observation:
    return replace(_observation(), **kwargs)


def test_expired_observation_is_unknown_not_safe_and_drops_footprint() -> None:
    belief = _make_belief()
    fresh = _observation()
    belief.update(fresh, now=100.5)
    assert belief.safe_passable((2, 1))

    stale_floor = CellObservation(x=3, y=3, terrain=Terrain.FLOOR, risk=0)
    stale = _observation(
        tick=2,
        timestamp=102.0,
        expires_at=102.5,
        position=(4, 4),
        cells=(*fresh.cells, stale_floor),
    )
    belief.update(stale, now=103.0)  # now >= expires_at

    assert belief.last_rejection == "expired"
    assert belief.rejected_observations == 1
    # New cell from stale observation must NOT be adopted as safe floor.
    assert (3, 3) not in belief.cells
    assert not belief.safe_passable((3, 3))
    assert belief.risk_at((3, 3)) is None
    # Previously-known cells inside the stale footprint are invalidated to unknown.
    assert (1, 1) not in belief.cells
    assert (2, 1) not in belief.cells
    assert not belief.safe_passable((2, 1))
    # Pose, tick and telemetry are not overwritten by expired telemetry.
    assert belief.position == fresh.position
    assert belief.tick == fresh.tick


def test_low_confidence_observation_is_unknown_and_keeps_known_hazards() -> None:
    belief = _make_belief(min_confidence=0.8)
    sighting = HazardSighting(
        id="H1",
        kind=HazardKind.FIRE,
        x=2,
        y=1,
        radius=1,
        intensity=60,
        decay_per_tick=1,
    )
    first = replace(_observation(timestamp=10.0, expires_at=20.0), hazards=(sighting,))
    belief.update(first, now=11.0)
    assert belief.safe_passable((1, 1))
    assert "H1" in belief.hazards

    low_conf = _observation(
        tick=2,
        timestamp=11.0,
        expires_at=20.0,
        confidence=0.3,
        cells=(CellObservation(x=1, y=1, terrain=Terrain.FLOOR, risk=0),),
    )
    belief.update(low_conf, now=12.0)

    assert belief.last_rejection == "low_confidence"
    assert (1, 1) not in belief.cells
    assert not belief.safe_passable((1, 1))
    assert belief.risk_at((1, 1)) is None
    # Known danger is retained (never relaxed by a low-confidence update).
    assert "H1" in belief.hazards

    # A fresh, high-confidence observation recovers and clears last_rejection.
    recovery = _observation(tick=3, timestamp=12.0, expires_at=20.0, confidence=0.99)
    belief.update(recovery, now=13.0)
    assert belief.last_rejection is None
    assert belief.safe_passable((1, 1))


def test_out_of_order_observation_does_not_rewind_belief() -> None:
    belief = _make_belief()
    first = _observation(tick=10, timestamp=50.0, expires_at=60.0, position=(2, 2))
    belief.update(first, now=51.0)
    assert belief.position == (2, 2)

    older = _observation(
        tick=9,
        timestamp=49.0,
        expires_at=60.0,
        position=(5, 5),
        cells=(CellObservation(x=5, y=5, terrain=Terrain.FLOOR, risk=0),),
    )
    belief.update(older, now=51.5)
    assert belief.last_rejection == "out_of_order"
    assert belief.position == (2, 2)
    assert belief.tick == 10
    assert (5, 5) not in belief.cells

    # Equal timestamp with lower tick is also out-of-order.
    tick_rewind = _observation(tick=8, timestamp=50.0, expires_at=60.0, position=(6, 6))
    belief.update(tick_rewind, now=51.6)
    assert belief.last_rejection == "out_of_order"
    assert belief.position == (2, 2)


def test_belief_checkpoint_roundtrip_preserves_freshness_metadata() -> None:
    belief = _make_belief(min_confidence=0.7)
    belief.update(_observation(timestamp=5.0, expires_at=10.0), now=6.0)
    belief.update(_observation(tick=0, timestamp=4.0, expires_at=10.0), now=6.1)
    state = belief.to_state()
    restored = BeliefMap.from_state(
        {
            "width": belief.width,
            "height": belief.height,
            "base": list(belief.base),
            "expected_victims": belief.expected_victims,
            "sensor_radius": belief.sensor_radius,
            "risk_limit": belief.risk_limit,
        },
        state,
    )
    assert restored.to_state() == state
    assert restored.min_confidence == 0.7
    assert restored.rejected_observations == 1
