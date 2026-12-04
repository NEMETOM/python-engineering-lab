import math

from order_service.schemas import RawOrderEvent
from shared.exceptions import ValidationError


class OrderValidator:

    def validate(self, event: RawOrderEvent):

        # isfinite first: inf and NaN both compare False to `<= 0`.
        if not math.isfinite(event.price) or event.price <= 0:
            raise ValidationError("price must be positive and finite")

        if event.quantity <= 0:
            raise ValidationError("quantity must be positive")

        if event.side not in ["BUY", "SELL"]:
            raise ValidationError("invalid side")

        return True
