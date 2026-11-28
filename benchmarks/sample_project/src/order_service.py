"""Top-level order fulfillment orchestrating allocation, inventory, and pricing."""

from allocation import FairShareAllocator
from inventory import InventoryService
from pricing import PricingEngine


class OrderService:
    """Entrypoint coordinating stock allocation, pricing, and shortage telemetry."""

    def __init__(self) -> None:
        self.inventory = InventoryService()
        self.allocator = FairShareAllocator(self.inventory)
        self.pricing = PricingEngine()

    def process_order(self, orders: list[dict], lots: list[dict], avg_daily_demand: float) -> list[dict]:
        allocations = self.allocator.allocate_orders(orders, lots, avg_daily_demand)
        results = []
        for order in orders:
            alloc_qty = allocations.get(order["id"], 0.0)
            if alloc_qty < float(order["qty"]):
                self.emit_shortage_telemetry(order["id"], float(order["qty"]) - alloc_qty)
            final_price = self.pricing.calculate_final_price(
                unit_cost=float(order["unit_cost"]),
                list_price=float(order["list_price"]),
                units=int(alloc_qty),
                promo_rate=float(order.get("promo_rate", 0.0)),
            )
            results.append({"order_id": order["id"], "allocated": alloc_qty, "unit_price": final_price})
        return results

    def emit_shortage_telemetry(self, order_id: str, shortage_qty: float) -> dict:
        """Emit telemetry event per INFRA-42 when allocation shortage triggers rationing."""
        return {"event": "allocation_shortage", "order_id": order_id, "shortage_qty": shortage_qty}
