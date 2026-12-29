from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from src.rag.pipeline import Selection
from tests.test_workflow import extracted


def app(page="Call simulator"):
    ui = AppTest.from_file("../streamlit_app.py", default_timeout=40)
    ui.session_state["mode"] = "Practice"
    ui.session_state["page"] = page
    ui.run()
    assert not ui.exception
    return ui


def test_dashboard_overview_dispatch():
    ui = app("Overview")
    assert [m.value for m in ui.metric] == ["10", "10", "4", "0"]
    ui.radio[0].set_value("Dispatch").run()
    assert not ui.exception
    assert [len(t.value) for t in ui.dataframe] == [10, 4]
    ui.multiselect[0].select("Neeraj Kapoor").run()
    assert len(ui.dataframe[0].value) == 4


@pytest.mark.parametrize("index,flags,expected", [
    (1, {}, "review"), (2, {}, "review"),
    (3, {"changed_intent": "reschedule"}, "review"),
    (4, {"ambiguous_timing": True}, "review"),
    (5, {}, "waitlisted"), (6, {"safety_hazard": True}, "review"),
    (7, {"customer_questions": ["How much will the repair cost?"]}, "review"),
    (8, {"do_not_call": True}, "do_not_call"),
])
def test_presets(index, flags, expected):
    ui = app()
    ui.selectbox(key="preset").set_value(index).run()
    with patch("src.dashboard.LazyGemini.generate_structured", return_value=extracted(**flags)) as model:
        ui.button(key="run_call").click().run()
    assert not ui.exception and not ui.error
    desk = ui.session_state["desk_Practice"]
    assert desk.last["decision"]["decision"] == expected
    assert model.call_count == int(index > 2)
    if index == 7:
        assert "rag" in desk.steps and desk.last["answers"][0]["human_escalation"]
    if index == 6:
        del ui.session_state["desk_Practice"]
        ui.radio[0].set_value("Human review").run()
        ui.text_area[0].input("Safety team took over")
        next(b for b in ui.button if b.label == "Save and resume").click().run()
        assert not ui.exception and not ui.error and ui.success
        assert desk.db.agent_decision_logs.count_documents({"agent": "decision_agent"}) == 1
        assert desk.db.agent_decision_logs.count_documents({"agent": "human"}) == 1


def test_hindi_and_rag():
    ui = app()
    ui.selectbox(key="preset").set_value(8).run()
    ui.segmented_control(key="language").set_value("Hindi").run()
    assert "फ़ोन" in ui.text_area[0].value
    ui.selectbox(key="preset").set_value(0).run()
    question = "जाँच का शुल्क कितना है?"
    ui.text_area[0].input("AC leaks, park, Monday. " + question)
    with patch("src.dashboard.LazyGemini.generate_structured", side_effect=[
        extracted(appliance_problem="AC leaks", landmark="park", preferred_time_slot="Monday",
                  customer_questions=[question]), Selection(source="prices.json#inspection", language="hi"),
    ]):
        ui.button(key="run_call").click().run()
    assert not ui.error and not ui.exception
    assert any("prices.json#inspection" in c.value for c in ui.caption)
    assert ui.json


def test_unavailable():
    with patch("streamlit.connection", side_effect=RuntimeError("private")), patch(
        "src.dashboard.mongo_store", side_effect=RuntimeError("private")
    ):
        ui = AppTest.from_file("../streamlit_app.py", default_timeout=40).run()
        assert not ui.exception
        assert len(ui.warning) == 2 and all("private" not in w.value for w in ui.warning)
        assert all(m.value == "—" for m in ui.metric)
