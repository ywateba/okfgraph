---
name: Inventory Policy v2
updated: 2026-03-15
author: Supply Chain Architecture
version: "2.0"
---

# Inventory, Cold-Chain & Fair Share Policy (v2)

## Updated Safety Stock Threshold
- Effective 2026-03-15, SafetyStock must be raised from 2 days to 3 days of average daily demand for all perishable SKUs to absorb weekend transport volatility.
- InventoryService.compute_safety_stock must enforce the 3-day multiplier.

## Cold-Chain Shelf Life Constraint
- ColdChainValidator must reject any lot whose remaining shelf life is under 48 hours before scheduled dispatch.
- Expired or sub-48h lots must be quarantined and excluded from available stock.

## Fair Share Allocation
- When total demand exceeds available stock, FairShareAllocator must prioritize Tier-1 strategic customers before proportional rationing of Tier-2 orders.
