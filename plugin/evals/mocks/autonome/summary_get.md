{
  "text": "Customers can now pay by card and see their receipts; the refund flow was decided by the team and needs nothing from you.",
  "ready": [
    {"task_id": 301, "title": "Card payment", "what": "The checkout accepts cards.", "feature": "checkout"},
    {"task_id": 302, "title": "Receipts", "what": "Each payment gets a receipt page.", "feature": "checkout"}
  ],
  "decided": {
    "shows": [
      {"risk_id": 9, "risk": "Wrong amount charged", "decisions": [
        {"decision_id": 77, "title": "Round to the cent per item", "status": "accepted", "judged_by": "jev"}
      ]}
    ],
    "decides": 2,
    "no_risk": 1
  },
  "undone": [],
  "escaped": [],
  "needs_you": [
    {"kind": "after_merge", "id": 302, "title": "Receipts"}
  ]
}
