"""Commercial pricing, volume discounts, and minimum gross margin enforcement."""

MIN_MARGIN_FLOOR = 0.12
VOLUME_THRESHOLD_UNITS = 500
VOLUME_DISCOUNT_RATE = 0.05


class PricingEngine:
    """Calculates final order prices while blocking promo stacking and enforcing 12% margin floor."""

    def apply_discounts(self, units: int, promo_rate: float = 0.0) -> float:
        """Never stack promo codes with volume discounts (PRC-202); pick highest single discount."""
        vol_rate = VOLUME_DISCOUNT_RATE if units > VOLUME_THRESHOLD_UNITS else 0.0
        return max(vol_rate, promo_rate)

    def calculate_final_price(self, unit_cost: float, list_price: float, units: int, promo_rate: float = 0.0) -> float:
        """Enforce strict 12% minimum gross margin floor (PRC-201)."""
        discount = self.apply_discounts(units, promo_rate)
        candidate_price = list_price * (1.0 - discount)
        min_allowed_price = unit_cost / (1.0 - MIN_MARGIN_FLOOR)
        return round(max(candidate_price, min_allowed_price), 4)
