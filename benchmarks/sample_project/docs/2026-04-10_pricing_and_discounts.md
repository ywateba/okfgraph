---
name: Pricing and Discount Rules
updated: 2026-04-10
author: Commercial Finance
version: "1.2"
---

# Commercial Pricing & Discount Rules

## Minimum Margin Floor
- PricingEngine must enforce a strict 12% minimum gross margin floor after all discounts are applied.
- Any quote falling below the 12% margin floor must be clamped or rejected.

## Volume Discounts & Promo Stacking
- Orders above 500 units qualify for a 5% volume discount.
- Promotional coupon codes must never stack with contractual volume discounts.
