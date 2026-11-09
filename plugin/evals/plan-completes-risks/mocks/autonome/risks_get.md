[
  {
    "id": 31,
    "title": "Wrong amount charged",
    "where": "Billing: invoices and balances shown to customers",
    "what_can_go_wrong": "A rounding or sum mistake charges or shows the wrong amount",
    "features": ["billing", "balance"],
    "paths": ["src/ledger/billing/**"],
    "level": "shows",
    "controls": [{"kind": "gate", "name": "context"}],
    "gaps": ["no deterministic gate checks rounding"]
  }
]
