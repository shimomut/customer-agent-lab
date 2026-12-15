"""Sample fault script (ADR 0011). The harness runs it; the Customer Agent never sees it.

It gets the test account's customer credentials and CAL_RUN_ID, CAL_RUN_ID_SHORT,
CAL_REGION, CAL_TAGS (tag anything you create), CAL_FIXTURES, and CAL_FAULT. Exit 0 once
the fault is in place. This sample only prints what it would do.
"""

import json
import os

fixtures = json.loads(os.environ.get("CAL_FIXTURES", "[]"))
print(f"would deny uploads for run {os.environ['CAL_RUN_ID']} in {os.environ['CAL_REGION']}")
print(f"fixture outputs available: {len(fixtures)}")
