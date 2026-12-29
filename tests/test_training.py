import json
from pathlib import Path
from unittest.mock import Mock

import mongomock

from src.agents.detail_agent import DetailAgent, Details


def test_training_pairs():
    path = Path(__file__).resolve().parents[1] / "data/training.jsonl"
    examples = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(examples) == len({row["input"] for row in examples}) == 10
    model = Mock()
    agent = DetailAgent(model, mongomock.MongoClient().test)
    for index, row in enumerate(examples):
        assert set(row) == {"input", "output"}
        assert row["input"].strip()
        details = Details.model_validate(row["output"], strict=True)
        assert details.model_dump() == row["output"]
        quotes = [details.appliance_problem, details.landmark, details.preferred_time_slot,
                  *details.customer_questions]
        assert all(q is None or (q and q in row["input"]) for q in quotes)
        model.generate_structured.return_value = details
        actual = agent.extract(str(index), row["input"])
        assert actual.model_dump(include=set(Details.model_fields)) == row["output"]
        assert not actual.extraction_failed
