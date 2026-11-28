"""Fair Share shortage allocation prioritizing Tier-1 strategic customers."""

from inventory import InventoryService


class FairShareAllocator:
    """Allocates constrained inventory across Tier-1 and Tier-2 customer orders."""

    def __init__(self, inventory: InventoryService) -> None:
        self.inventory = inventory

    def allocate_orders(self, orders: list[dict], lots: list[dict], avg_daily_demand: float) -> dict[str, float]:
        usable = self.inventory.get_dispatchable_stock(lots)
        safety = self.inventory.compute_safety_stock(avg_daily_demand)
        allocatable = max(0.0, usable - safety)

        allocations: dict[str, float] = {}
        tier1 = [o for o in orders if o.get("tier") == 1]
        tier2 = [o for o in orders if o.get("tier") != 1]

        for order in tier1:
            qty = min(float(order["qty"]), allocatable)
            allocations[order["id"]] = qty
            allocatable -= qty

        total_t2 = sum(float(o["qty"]) for o in tier2)
        ratio = min(1.0, allocatable / total_t2) if total_t2 > 0 else 0.0
        for order in tier2:
            allocations[order["id"]] = round(float(order["qty"]) * ratio, 2)

        return allocations
