---
name: Inventory Policy v1
updated: 2024-06-01
author: Operations Architecture
version: "1.0"
---

# Inventory & Safety Stock Policy (v1)

## Safety Stock Threshold
- The system must maintain a minimum SafetyStock buffer equal to 2 days of average daily demand for every active SKU.
- Orders that drop stock below the SafetyStock floor must trigger a replenishment alert.

## Batch Production Limits
- Standard production batches must not exceed 1000 kg per production line shift.
