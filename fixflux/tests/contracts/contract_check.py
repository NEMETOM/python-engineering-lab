"""Check one real Kafka payload against one consumer of its topic (layer B)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import ValidationError

from contract_registry import Consumer


def _same_value(parsed: Any, sent: Any) -> bool:
    if isinstance(parsed, datetime) and isinstance(sent, str):
        return parsed == datetime.fromisoformat(sent)
    # JSON has one number type: a whole-number price may arrive as an int.
    if isinstance(parsed, float) and type(sent) is int:
        return parsed == sent
    # Exact type, so True == 1 or "10" -> 10 do not pass as unchanged.
    return type(parsed) is type(sent) and parsed == sent


def check_message(consumer: Consumer, payload: dict) -> list[str]:
    """Problems this consumer would have with this payload; [] if none.

    1. Every key the consumer uses is present. A missing key is not always a
       rejection: models fill defaults ("UNKNOWN", None) and dict readers get
       None, so the data is silently wrong instead of failing.
    2. The consumer's model accepts the payload.
    3. Each field keeps its value through parsing: a lax coercion (the string
       "10" becoming 10) means the producer and consumer disagree on the type.
    4. The consumer's own parse function, if it has one, accepts the payload.
    """
    problems = [
        f"missing key '{key}' (consumer would use a default or None)"
        for key in consumer.required_keys()
        if key not in payload
    ]

    model = consumer.load_model()
    if model is not None:
        try:
            parsed = model.model_validate(payload)
        except ValidationError as exc:
            problems.append(f"{model.__name__} rejects it: {exc}")
        else:
            for name, info in model.model_fields.items():
                key = info.alias or name
                if key in payload and not _same_value(
                    getattr(parsed, name), payload[key]
                ):
                    problems.append(
                        f"'{key}' changes when parsed: sent {payload[key]!r}, "
                        f"consumer sees {getattr(parsed, name)!r}"
                    )

    if consumer.parse is not None:
        try:
            consumer.parse(payload)
        except Exception as exc:  # noqa: BLE001 - any failure is the finding
            problems.append(f"parse function fails: {exc!r}")

    return problems
