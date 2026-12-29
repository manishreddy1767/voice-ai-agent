// Run in mongosh with the voice_ai_agent database selected.
// Report final escalations once per call, including their current resolution status.
db.agent_decision_logs.aggregate([
  { "$match": { "agent": "decision_agent", "human_escalation": true } },
  { "$lookup": {
      "from": "agent_decision_logs",
      "localField": "call_id",
      "foreignField": "call_id",
      "as": "history"
  } },
  { "$project": {
      "_id": 0, "call_id": 1, "visit_id": 1, "reason": 1, "created_at": 1,
      "resolved": { "$in": ["resolved", "$history.decision"] }
  } },
  { "$sort": { "created_at": -1, "call_id": 1 } }
])
