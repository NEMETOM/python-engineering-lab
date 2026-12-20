"""Layer B: what each producer really publishes is accepted, unchanged and
complete, by every consumer of the topic."""

import pytest

from contract_check import check_message
from contract_registry import CONSUMERS, PRODUCERS

_CASES = [
    pytest.param(topic, producer, consumer, id=f"{topic}:{producer}->{consumer.name}")
    for topic, producers in sorted(PRODUCERS.items())
    for producer in producers
    for consumer in CONSUMERS[topic]
]


@pytest.mark.parametrize("topic, producer, consumer", _CASES)
def test_consumer_accepts_what_the_producer_publishes(
    captured, topic, producer, consumer
):
    payloads = captured.get((topic, producer), [])
    assert payloads, f"{producer} published nothing on {topic}"

    problems = [
        f"message {i}: {problem}"
        for i, payload in enumerate(payloads)
        for problem in check_message(consumer, payload)
    ]

    assert not problems, (
        f"{consumer.name} cannot correctly read {producer}'s {topic} messages:\n  "
        + "\n  ".join(problems)
    )


def test_every_producer_in_the_registry_published(captured):
    missing = [
        f"{producer} -> {topic}"
        for topic, producers in PRODUCERS.items()
        for producer in producers
        if not captured.get((topic, producer))
    ]
    assert not missing, f"registered but nothing captured: {missing}"


def test_nothing_is_published_without_a_registered_contract(captured):
    # A new topic, or a new producer on an existing one, must be registered
    # (with its consumers) before it can ship. dead_letter_orders is excluded:
    # its only readers are operators, and the capture sends valid input only.
    unregistered = sorted(
        f"{producer} -> {topic}"
        for topic, producer in captured
        if producer not in PRODUCERS.get(topic, [])
    )
    assert not unregistered, f"published without a contract: {unregistered}"


def test_every_produced_topic_has_a_consumer_contract():
    assert set(PRODUCERS) <= set(CONSUMERS)
    assert all(CONSUMERS[topic] for topic in PRODUCERS)


def test_no_message_carries_a_placeholder_value(captured):
    # Every input has a real client ID. "UNKNOWN" downstream means some stage
    # dropped it and a model default filled it in: the key is present, so the
    # per-consumer check above cannot see it.
    placeholders = sorted(
        f"{producer} -> {topic}: {key}"
        for (topic, producer), payloads in captured.items()
        for payload in payloads
        for key, value in payload.items()
        if value == "UNKNOWN"
    )
    assert not placeholders, f"default placeholder published: {placeholders}"


def test_order_values_survive_every_hop(captured):
    # The buy order from the FIX file, followed to the trade it produced.
    def only(topic, producer, **match):
        found = [
            p
            for p in captured[(topic, producer)]
            if all(p.get(k) == v for k, v in match.items())
        ]
        assert len(found) == 1, f"{topic} from {producer} matching {match}: {found}"
        return found[0]

    order = {"symbol": "AAPL", "side": "BUY", "price": 100.5, "quantity": 10}
    raw = only("raw_orders", "fix-filedrop-client", client_id="CT_BUYER", **order)
    validated = only("validated_orders", "order-service", client_id="CT_BUYER", **order)
    approved = only(
        "risk_approved_orders",
        "risk-service",
        order_id=validated["order_id"],
        client_id="CT_BUYER",
        **order,
    )
    trade = only("trades", "matching-engine", buy_order_id=approved["order_id"])
    fill = only("execution_reports", "matching-engine", order_id=approved["order_id"])

    assert raw["timestamp"]
    assert (trade["symbol"], trade["price"], trade["quantity"]) == ("AAPL", 100.5, 10)
    assert (trade["buy_client_id"], trade["sell_client_id"]) == (
        "CT_BUYER",
        "CT_SELLER",
    )
    assert (fill["client_id"], fill["exec_type"], fill["last_qty"]) == (
        "CT_BUYER",
        "F",
        10,
    )


def test_the_capture_follows_the_order_through_the_pipeline(captured):
    # Guards the capture itself: if a stage stopped producing, layer B would
    # check fewer messages without anyone noticing.
    count = {key: len(v) for key, v in captured.items()}
    assert count[("raw_orders", "fix-filedrop-client")] == 3  # BUY, SELL, TOO_BIG
    assert count[("validated_orders", "order-service")] == 3
    assert count[("risk_approved_orders", "risk-service")] == 2
    assert count[("risk_rejected_orders", "risk-service")] == 1
    assert count[("trades", "matching-engine")] == 1
    assert count[("execution_reports", "risk-service")] == 3  # 2 New, 1 Rejected
    assert count[("execution_reports", "matching-engine")] == 2  # one Fill per side
    assert count[("market_data", "market-data-service")] == 1
