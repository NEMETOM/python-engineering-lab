from sqlalchemy.exc import IntegrityError

from shared.infrastructure.db import SessionLocal
from trade_store.models import TradeModel


class TradeRepository:

    def save(self, trade_event) -> bool:
        """Store the trade. Returns False if it was already stored.

        Kafka delivers at least once, so a redelivered trade is expected, not
        an error: its primary-key conflict is absorbed here. It used to reach
        the consumer as "failed to store trade".
        """

        session = SessionLocal()

        try:

            trade = TradeModel(
                trade_id=trade_event.trade_id,
                symbol=trade_event.symbol,
                buy_order_id=trade_event.buy_order_id,
                sell_order_id=trade_event.sell_order_id,
                price=trade_event.price,
                quantity=trade_event.quantity,
                timestamp=trade_event.timestamp,
            )

            session.add(trade)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                # trade_id is the only constraint, but check rather than assume.
                if session.get(TradeModel, trade_event.trade_id) is None:
                    raise
                return False
            return True

        finally:
            session.close()

    def get_all(self, symbol=None):

        session = SessionLocal()

        try:

            query = session.query(TradeModel)

            if symbol:

                query = query.filter(TradeModel.symbol == symbol)

            return [self._to_dict(t) for t in query.all()]

        finally:
            session.close()

    def get_by_id(self, trade_id):

        session = SessionLocal()

        try:

            trade = session.query(TradeModel).get(trade_id)

            return self._to_dict(trade) if trade else None

        finally:
            session.close()

    def _to_dict(self, trade):

        return {
            "trade_id": trade.trade_id,
            "symbol": trade.symbol,
            "price": trade.price,
            "quantity": trade.quantity,
            # The column is nullable; a NULL used to raise AttributeError (500).
            "timestamp": trade.timestamp.isoformat() if trade.timestamp else None,
        }
