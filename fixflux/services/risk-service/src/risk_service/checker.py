import math

from risk_service.models import RiskDecision, ValidatedOrder
from risk_service.position_store import PositionStore


class RiskChecker:
    def __init__(
        self,
        notional_limit: float,
        fat_finger_pct: float,
        gross_position_limit: int,
        net_position_limit: int,
        max_open_orders: int,
    ):
        self.notional_limit = notional_limit
        self.fat_finger_pct = fat_finger_pct
        self.gross_position_limit = gross_position_limit
        self.net_position_limit = net_position_limit
        self.max_open_orders = max_open_orders

    def check_order_values(self, order: ValidatedOrder) -> RiskDecision:
        """Fail closed on prices/quantities no other check can judge. NaN
        compares False to everything, so without this a NaN price passed
        notional and fat-finger and was approved."""
        if not math.isfinite(order.price) or order.price <= 0:
            return RiskDecision(
                approved=False,
                reason=f"price {order.price} is not a positive finite number",
            )
        if order.quantity <= 0:
            return RiskDecision(
                approved=False, reason=f"quantity {order.quantity} is not positive"
            )
        return RiskDecision(approved=True)

    def check_notional(self, order: ValidatedOrder) -> RiskDecision:
        notional = order.price * order.quantity
        if notional > self.notional_limit:
            return RiskDecision(
                approved=False,
                reason=f"notional {notional:.2f} exceeds limit {self.notional_limit:.2f}",
            )
        return RiskDecision(approved=True)

    def check_fat_finger(
        self, order: ValidatedOrder, last_price: float
    ) -> RiskDecision:
        if last_price <= 0:
            return RiskDecision(approved=True)
        deviation_pct = abs(order.price - last_price) / last_price * 100
        if deviation_pct > self.fat_finger_pct:
            return RiskDecision(
                approved=False,
                reason=(
                    f"price {order.price} deviates {deviation_pct:.1f}% from "
                    f"last {last_price} (limit {self.fat_finger_pct}%)"
                ),
            )
        return RiskDecision(approved=True)

    @staticmethod
    def _worst_case(
        store: PositionStore,
        client_id: str,
        symbol: str,
        extra_buy: int = 0,
        extra_sell: int = 0,
    ) -> tuple[int, int]:
        """(longest, shortest) position the client could reach in `symbol` if
        every open order on that side filled, plus any extra quantity."""
        net = store.get_net_position(client_id, symbol)
        longest = net + store.get_open_quantity(client_id, symbol, "BUY") + extra_buy
        shortest = net - store.get_open_quantity(client_id, symbol, "SELL") - extra_sell
        return longest, shortest

    def check_position(
        self, order: ValidatedOrder, store: PositionStore
    ) -> RiskDecision:
        """Limits apply to the worst case, assuming every open order fills.

        Counting only filled trades let a client stack open orders: ten
        resting BUYs of 4,999 each all passed a 5,000 net limit.

        - net: this symbol's worst-case position in the order's direction.
        - gross: summed over ALL the client's symbols, each counted at its
          larger worst-case side. Per symbol, gross was just abs(net), so with
          the default limits the gross check never decided anything.
        """
        buying = order.side == "BUY"
        longest, shortest = self._worst_case(
            store,
            order.client_id,
            order.symbol,
            extra_buy=order.quantity if buying else 0,
            extra_sell=0 if buying else order.quantity,
        )
        new_net = longest if buying else shortest
        new_gross = max(abs(longest), abs(shortest))
        for symbol in store.get_symbols(order.client_id) - {order.symbol}:
            other_long, other_short = self._worst_case(store, order.client_id, symbol)
            new_gross += max(abs(other_long), abs(other_short))
        if new_gross > self.gross_position_limit:
            return RiskDecision(
                approved=False,
                reason=f"gross position {new_gross} would exceed limit {self.gross_position_limit}",
            )
        if abs(new_net) > self.net_position_limit:
            return RiskDecision(
                approved=False,
                reason=f"net position {new_net} would exceed limit {self.net_position_limit}",
            )
        return RiskDecision(approved=True)

    def check_open_orders(
        self, order: ValidatedOrder, store: PositionStore
    ) -> RiskDecision:
        count = store.get_open_order_count(order.client_id)
        if count >= self.max_open_orders:
            return RiskDecision(
                approved=False,
                reason=f"open order count {count} at limit {self.max_open_orders}",
            )
        return RiskDecision(approved=True)

    def check_all(
        self, order: ValidatedOrder, store: PositionStore, last_prices: dict
    ) -> RiskDecision:
        last_price = last_prices.get(order.symbol, 0.0)
        for check in (
            lambda: self.check_order_values(order),
            lambda: self.check_notional(order),
            lambda: self.check_fat_finger(order, last_price),
            lambda: self.check_position(order, store),
            lambda: self.check_open_orders(order, store),
        ):
            decision = check()
            if not decision.approved:
                return decision
        return RiskDecision(approved=True)
