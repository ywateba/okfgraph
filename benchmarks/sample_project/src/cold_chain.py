"""Cold-chain shelf-life validation for perishable inventory lots."""

MIN_SHELF_LIFE_HOURS = 48


class ColdChainValidator:
    """Validates remaining shelf life and quarantines lots below 48 hours."""

    def check_shelf_life(self, lot_id: str, remaining_hours: float) -> bool:
        if remaining_hours < MIN_SHELF_LIFE_HOURS:
            self.quarantine_lot(lot_id, reason="below_48h_shelf_life")
            return False
        return True

    def quarantine_lot(self, lot_id: str, reason: str) -> dict:
        return {"lot_id": lot_id, "status": "quarantined", "reason": reason}
