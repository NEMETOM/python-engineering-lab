from typing import Any

from fastapi import APIRouter, HTTPException

from trade_store.api.responses import ErrorDetail, HealthResponse, TradeResponse
from trade_store.repository import TradeRepository
from trade_store.utils.logger import get_logger

router = APIRouter()

repo = TradeRepository()

logger = get_logger(__name__)

# Raised by the app-level SQLAlchemyError handler in api/main.py.
_UNAVAILABLE: dict[int | str, dict[str, Any]] = {
    503: {"model": ErrorDetail, "description": "Database unavailable"}
}


@router.get("/health", response_model=HealthResponse)
def health():

    return {"status": "ok"}


@router.get("/trades", response_model=list[TradeResponse], responses=_UNAVAILABLE)
def get_trades(symbol: str | None = None):

    trades = repo.get_all(symbol)

    logger.debug(f"fetched {len(trades)} trade(s) symbol={symbol}")

    return trades


@router.get(
    "/trades/{trade_id}",
    response_model=TradeResponse,
    responses={
        404: {"model": ErrorDetail, "description": "No such trade"},
        **_UNAVAILABLE,
    },
)
def get_trade(trade_id: str):

    trade = repo.get_by_id(trade_id)

    if not trade:

        logger.debug(f"trade not found {trade_id}")

        raise HTTPException(status_code=404, detail="trade not found")

    logger.debug(f"fetched trade {trade_id}")

    return trade
