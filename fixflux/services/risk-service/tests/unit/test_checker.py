from datetime import UTC, datetime

import pytest

from risk_service.checker import RiskChecker
from risk_service.models import ValidatedOrder
from risk_service.position_store import PositionStore


def _checker(**overrides):
    defaults = {
        "notional_limit": 1_000_000.0,
        "fat_finger_pct": 10.0,
        "gross_position_limit": 10_000,
        "net_position_limit": 5_000,
        "max_open_orders": 10,
    }
    defaults.update(overrides)
    return RiskChecker(**defaults)


def _order(**overrides):
    defaults = {
        "order_id": "O1",
        "symbol": "AAPL",
        "side": "BUY",
        "price": 100.0,
        "quantity": 10,
        "timestamp": datetime.now(UTC),
        "client_id": "C1",
    }
    defaults.update(overrides)
    return ValidatedOrder(**defaults)


class TestNotionalCheck:
    def test_below_limit_is_approved(self):
        d = _checker(notional_limit=1_000_000).check_notional(
            _order(price=100.0, quantity=100)
        )
        assert d.approved

    def test_exactly_at_limit_is_approved(self):
        # 100 * 10000 == 1_000_000 (strict greater-than in checker)
        d = _checker(notional_limit=1_000_000).check_notional(
            _order(price=100.0, quantity=10_000)
        )
        assert d.approved

    def test_above_limit_is_rejected(self):
        d = _checker(notional_limit=1_000_000).check_notional(
            _order(price=100.0, quantity=10_001)
        )
        assert not d.approved

    def test_rejection_reason_contains_notional(self):
        d = _checker(notional_limit=500).check_notional(
            _order(price=100.0, quantity=10)
        )
        assert "notional" in d.reason

    def test_large_price_small_qty_can_breach(self):
        d = _checker(notional_limit=1_000).check_notional(
            _order(price=10_001.0, quantity=1)
        )
        assert not d.approved


class TestFatFingerCheck:
    def test_within_threshold_is_approved(self):
        # last=100, order=105 → 5% deviation, threshold=10%
        d = _checker().check_fat_finger(_order(price=105.0), last_price=100.0)
        assert d.approved

    def test_exactly_at_threshold_is_approved(self):
        # 10% of 100 = 10, order=110 → exactly 10%, strict greater-than
        d = _checker(fat_finger_pct=10.0).check_fat_finger(
            _order(price=110.0), last_price=100.0
        )
        assert d.approved

    def test_above_threshold_is_rejected(self):
        # last=100, order=115 → 15% deviation, threshold=10%
        d = _checker(fat_finger_pct=10.0).check_fat_finger(
            _order(price=115.0), last_price=100.0
        )
        assert not d.approved

    def test_rejection_reason_contains_deviates(self):
        d = _checker(fat_finger_pct=5.0).check_fat_finger(
            _order(price=200.0), last_price=100.0
        )
        assert "deviates" in d.reason

    def test_no_reference_price_skips_check(self):
        # last_price=0 means no reference - should always approve
        d = _checker().check_fat_finger(_order(price=99_999.0), last_price=0.0)
        assert d.approved

    def test_downward_deviation_is_also_checked(self):
        # last=100, order=85 → 15% below, threshold=10%
        d = _checker(fat_finger_pct=10.0).check_fat_finger(
            _order(price=85.0), last_price=100.0
        )
        assert not d.approved


class TestPositionCheck:
    def setup_method(self):
        self.store = PositionStore()

    def test_flat_position_buy_within_limit_is_approved(self):
        d = _checker(gross_position_limit=10_000).check_position(
            _order(side="BUY", quantity=5_000), self.store
        )
        assert d.approved

    def test_exactly_at_gross_limit_is_approved(self):
        # net_limit matches gross_limit so only the gross boundary is under test
        d = _checker(
            gross_position_limit=10_000, net_position_limit=10_000
        ).check_position(_order(side="BUY", quantity=10_000), self.store)
        assert d.approved

    def test_exceeding_gross_limit_is_rejected(self):
        d = _checker(gross_position_limit=10_000).check_position(
            _order(side="BUY", quantity=10_001), self.store
        )
        assert not d.approved

    def test_gross_rejection_reason_contains_gross_position(self):
        d = _checker(gross_position_limit=100).check_position(
            _order(side="BUY", quantity=101), self.store
        )
        assert "gross position" in d.reason

    def test_exceeding_net_limit_with_large_gross_limit_is_rejected(self):
        # gross_limit=20000 won't trip, but net_limit=4999 will
        d = _checker(
            gross_position_limit=20_000, net_position_limit=4_999
        ).check_position(_order(side="BUY", quantity=5_000), self.store)
        assert not d.approved

    def test_net_rejection_reason_contains_net_position(self):
        d = _checker(
            gross_position_limit=20_000, net_position_limit=4_999
        ).check_position(_order(side="BUY", quantity=5_000), self.store)
        assert "net position" in d.reason

    def test_existing_long_reduces_available_sell_headroom(self):
        # Client is already long 8000; a SELL of 3000 → new_net = +5000, gross = 5000 - OK
        self.store.record_open_order("O-PREV", "C1", "AAPL", "BUY", 8_000)
        self.store.fill_order("O-PREV")
        d = _checker(gross_position_limit=10_000).check_position(
            _order(side="SELL", quantity=3_000), self.store
        )
        assert d.approved

    def test_existing_long_blocks_further_buy_above_limit(self):
        self.store.record_open_order("O-PREV", "C1", "AAPL", "BUY", 9_000)
        self.store.fill_order("O-PREV")
        d = _checker(gross_position_limit=10_000).check_position(
            _order(side="BUY", quantity=1_001), self.store
        )
        assert not d.approved


class TestOpenOrderCheck:
    def setup_method(self):
        self.store = PositionStore()

    def test_below_limit_is_approved(self):
        for i in range(4):
            self.store.record_open_order(f"O{i}", "C1", "AAPL", "BUY", 10)
        d = _checker(max_open_orders=5).check_open_orders(_order(), self.store)
        assert d.approved

    def test_exactly_at_limit_is_rejected(self):
        for i in range(5):
            self.store.record_open_order(f"O{i}", "C1", "AAPL", "BUY", 10)
        d = _checker(max_open_orders=5).check_open_orders(_order(), self.store)
        assert not d.approved

    def test_rejection_reason_contains_open_order_count(self):
        for i in range(3):
            self.store.record_open_order(f"O{i}", "C1", "AAPL", "BUY", 10)
        d = _checker(max_open_orders=3).check_open_orders(_order(), self.store)
        assert "open order count" in d.reason

    def test_other_clients_orders_do_not_count(self):
        for i in range(10):
            self.store.record_open_order(f"O{i}", "C2", "AAPL", "BUY", 10)
        d = _checker(max_open_orders=5).check_open_orders(
            _order(client_id="C1"), self.store
        )
        assert d.approved


class TestCheckAll:
    def setup_method(self):
        self.store = PositionStore()
        self.checker = _checker()

    def test_all_checks_pass_returns_approved(self):
        d = self.checker.check_all(_order(), self.store, {})
        assert d.approved

    def test_notional_failure_stops_at_first_check(self):
        # Notional breaches; fat-finger and position would pass
        d = _checker(notional_limit=1).check_all(
            _order(price=100.0, quantity=10), self.store, {}
        )
        assert not d.approved
        assert "notional" in d.reason

    def test_fat_finger_failure_uses_last_prices_dict(self):
        last_prices = {"AAPL": 100.0}
        # price=200 is 100% deviation on a 10% threshold - fat finger fires
        d = _checker(fat_finger_pct=10.0).check_all(
            _order(price=200.0), self.store, last_prices
        )
        assert not d.approved
        assert "deviates" in d.reason

    def test_position_failure_is_caught_by_check_all(self):
        d = _checker(gross_position_limit=5).check_all(
            _order(quantity=6), self.store, {}
        )
        assert not d.approved
        assert "gross position" in d.reason

    def test_unknown_symbol_in_last_prices_skips_fat_finger(self):
        # "BTCUSD" not in last_prices → fat_finger is skipped
        d = _checker(fat_finger_pct=1.0).check_all(
            _order(symbol="BTCUSD", price=99_999.0), self.store, {}
        )
        assert d.approved


class TestOrderValuesCheck:
    @pytest.mark.parametrize(
        ("fields", "reason"),
        [
            ({"price": float("nan")}, "price nan is not a positive finite number"),
            ({"price": float("inf")}, "price inf is not a positive finite number"),
            ({"price": -1.0}, "price -1.0 is not a positive finite number"),
            ({"quantity": 0}, "quantity 0 is not positive"),
        ],
        ids=["nan", "inf", "negative-price", "zero-qty"],
    )
    def test_bad_values_are_rejected_with_reason(self, fields, reason):
        d = _checker().check_order_values(_order(**fields))

        assert not d.approved
        assert d.reason == reason

    def test_normal_order_passes(self):
        assert _checker().check_order_values(_order()).approved

    def test_nan_price_is_rejected_by_check_all_before_other_checks(self):
        # The bug: NaN slipped past notional (nan > limit is False) and
        # fat-finger (nan > pct is False), so check_all approved it.
        d = _checker().check_all(
            _order(price=float("nan")), PositionStore(), {"AAPL": 100.0}
        )

        assert not d.approved
        assert "not a positive finite number" in d.reason


class TestWorstCaseExposure:
    """Positions are checked as if every open order fills (default limits:
    gross 10,000 across all symbols, net 5,000 per symbol)."""

    def setup_method(self):
        self.store = PositionStore()

    def _open(self, order_id, side, qty, symbol="AAPL", client="C1"):
        self.store.record_open_order(order_id, client, symbol, side, qty)

    # Regression: only filled trades counted, so stacked open orders could
    # take a client far past the net limit.
    def test_open_orders_count_towards_the_net_limit(self):
        self._open("O-1", "BUY", 4_999)

        d = _checker().check_position(_order(side="BUY", quantity=2), self.store)

        assert not d.approved
        assert d.reason == "net position 5001 would exceed limit 5000"

    def test_second_of_ten_stacked_orders_is_rejected(self):
        checker = _checker()
        decisions = []
        for i in range(10):
            order = _order(order_id=f"O-{i}", side="BUY", quantity=4_999)
            d = checker.check_position(order, self.store)
            decisions.append(d.approved)
            if d.approved:
                self._open(order.order_id, "BUY", order.quantity)

        assert decisions == [True] + [False] * 9

    def test_open_orders_on_the_other_side_do_not_block(self):
        # A resting SELL can only reduce a long; it must not eat BUY headroom.
        self._open("O-1", "SELL", 4_000)

        d = _checker().check_position(_order(side="BUY", quantity=5_000), self.store)

        assert d.approved

    @pytest.mark.parametrize("filled", [None, 1_000], ids=["fully", "partly"])
    def test_a_fill_does_not_change_the_worst_case(self, filled):
        # Open quantity moves into the filled position; exposure is the same.
        self._open("O-1", "BUY", 3_000)
        checker = _checker()
        before = checker.check_position(_order(quantity=2_001), self.store)

        self.store.fill_order("O-1", filled)
        after = checker.check_position(_order(quantity=2_001), self.store)

        assert (
            before.reason
            == after.reason
            == ("net position 5001 would exceed limit 5000")
        )

    def test_gross_sums_every_symbol(self):
        self._open("O-1", "BUY", 4_000, symbol="AAPL")
        self._open("O-2", "SELL", 4_000, symbol="MSFT")

        over = _checker().check_position(
            _order(symbol="EURUSD", quantity=2_001), self.store
        )
        at_limit = _checker().check_position(
            _order(symbol="EURUSD", quantity=2_000), self.store
        )

        assert over.reason == "gross position 10001 would exceed limit 10000"
        assert at_limit.approved

    def test_gross_counts_each_symbol_at_its_larger_side(self):
        # AAPL: long 3,000 filled with a resting SELL of 1,000 -> worst cases
        # +3,000 / +2,000 -> counts 3,000 towards gross.
        self._open("O-1", "BUY", 3_000)
        self.store.fill_order("O-1")
        self._open("O-2", "SELL", 1_000)

        # Larger side: 3,000 + 5,000 = 8,000 > 7,999. Had the smaller side
        # (2,000) been used, the total would be 7,000 and pass.
        d = _checker(gross_position_limit=7_999).check_position(
            _order(symbol="MSFT", quantity=5_000), self.store
        )

        assert d.reason == "gross position 8000 would exceed limit 7999"

    def test_flat_symbols_add_nothing_to_gross(self):
        self._open("O-1", "BUY", 3_000, symbol="MSFT")
        self.store.fill_order("O-1")
        self._open("O-2", "SELL", 3_000, symbol="MSFT")
        self.store.fill_order("O-2")

        d = _checker(gross_position_limit=5_000).check_position(
            _order(quantity=5_000), self.store
        )

        assert d.approved

    def test_other_clients_exposure_is_ignored(self):
        self._open("O-1", "BUY", 5_000, client="C2")

        d = _checker().check_position(_order(quantity=5_000), self.store)

        assert d.approved
