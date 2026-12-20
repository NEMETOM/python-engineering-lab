"""Layer A: each Kafka message model still matches its committed snapshot."""

import pytest

from contract_registry import MESSAGE_MODELS
from schema_snapshot import SNAPSHOT_DIR, classify, normalize, render, snapshot_path

_HOW_TO_UPDATE = (
    "If the change is intended, run `python schema_snapshot.py --update` from "
    "fixflux/tests/contracts and commit the snapshot with the change. For a "
    "BREAKING change, update every producer and consumer of the topic first."
)


@pytest.mark.parametrize("name", sorted(MESSAGE_MODELS))
def test_model_matches_its_snapshot(name):
    import json

    spec = MESSAGE_MODELS[name]
    path = snapshot_path(name)
    assert path.exists(), f"no snapshot for {name}. {_HOW_TO_UPDATE}"

    current = normalize(spec.load())
    recorded = json.loads(path.read_text(encoding="utf-8"))

    if current != recorded:
        changes = "\n".join(
            f"  {label:<10} {what}" for label, what in classify(recorded, current)
        )
        pytest.fail(
            f"{name} ({spec.role}) differs from its snapshot:\n{changes}\n{_HOW_TO_UPDATE}"
        )
    # Byte-identical too, so `--update` never rewrites an unchanged file.
    assert path.read_text(encoding="utf-8") == render(current)


def test_every_snapshot_belongs_to_a_registered_model():
    orphans = sorted(
        p.stem for p in SNAPSHOT_DIR.glob("*.json") if p.stem not in MESSAGE_MODELS
    )
    assert not orphans, f"snapshots without a model in contract_registry: {orphans}"
