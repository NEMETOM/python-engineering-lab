from sqlalchemy import BigInteger, Column, DateTime, Float, String

from shared.infrastructure.db import Base


class TradeModel(Base):

    __tablename__ = "trades"

    trade_id = Column(String, primary_key=True)

    symbol = Column(String)

    buy_order_id = Column(String)

    sell_order_id = Column(String)

    price = Column(Float)

    # BIGINT: Postgres INTEGER stops at 2,147,483,647 and a larger quantity
    # failed the INSERT. Existing tables: see migrations.py.
    quantity = Column(BigInteger)

    timestamp = Column(DateTime)
