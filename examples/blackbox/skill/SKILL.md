---
name: count-items
description: Check a CSV inventory and report the number of rows and the total quantity.
---

Read /input/sample.csv using Python's csv.DictReader. Require exactly the item and quantity headers. Validate every item has a name and every quantity is a non-negative integer. If validation fails, identify the row and stop.

Write /output/summary.json with integer fields rows and total. Read it back before reporting the result. Keep the source unchanged.
