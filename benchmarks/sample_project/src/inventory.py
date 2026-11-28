"""Inventory management and safety stock calculations."""

from cold_chain import ColdChainValidator

SAFETY_STOCK_DAYS = 3


class InventoryService:
    """Computes safety stock buffers and usable dispatchable stock."""

    def __init__(self) -> None:
        self.validator = ColdChainValidator()

    def compute_safety_stock(self, avg_daily_demand: float) -> float:
        """Enforce 3-day SafetyStock multiplier per Inventory Policy v2 (INV-101)."""
        return avg_daily_demand * SAFETY_STOCK_DAYS

    def get_dispatchable_stock(self, lots: list[dict]) -> float:
        total = 0.0
        for lot in lots:
            if self.validator.check_shelf_life(lot["id"], lot["remaining_hours"]):
                total += float(lot["qty"])
        return total
