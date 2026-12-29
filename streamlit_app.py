"""Run with streamlit run streamlit_app.py from the repository root."""

from datetime import datetime, timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import make_url

from src.agents.calling_agent import IST, PROMPTS
from src.agents.decision_agent import Slot
from src.config import Settings
from src.dashboard import Desk, full_slot, local, mongo_store, practice_stores, reviews, snapshot
from src.models.schema import BookingStatus, VisitStatus

st.set_page_config(page_title="Relay · Repair operations", page_icon=":material/graphic_eq:", layout="wide")

PRESETS = [
    ("Custom call", "1", "", ""),
    ("01 · Invalid key", "7", "", ""),
    ("02 · No answer", "", "", ""),
    ("03 · Change of plans", "1", "Actually, I will not be home.", "असल में मैं घर पर नहीं रहूँगा।"),
    ("04 · Unclear timing", "3", "Come sometime after lunch, maybe.", "शायद दोपहर के खाने के बाद कभी आना।"),
    ("05 · Fully booked", "3", "Please come at {slot}.", "कृपया {slot} पर आएँ।"),
    ("06 · Burning smell", "1", "There is a burning smell from the appliance.", "मशीन से जलने की गंध आ रही है।"),
    ("07 · Unknown price", "1", "How much will the repair cost?", "मरम्मत में कितना खर्च आएगा?"),
    ("08 · Do not call", "1", "Do not call me again.", "मुझे दोबारा फ़ोन मत करना।"),
]
STAGES = {"call": "Keypad", "detail": "Extraction", "rag": "Knowledge search",
          "decision": "Decision", "handoff": "Human review", "close_review": "Resolved"}


def stamp(value):
    return local(value).strftime("%d %b %Y · %H:%M") if value else "Unspecified"


def display_rows(rows):
    if not rows:
        st.caption("No matching reservations.")
        return
    st.dataframe([{"Start · IST": stamp(r.starts_at), "End": local(r.ends_at).strftime("%H:%M"),
                   "Technician": r.name, "Appliance": r.appliance, "Visit": r.id,
                   "Status": r.status.value.replace("_", " ").title()} for r in rows],
                 hide_index=True, alt="Active reservations ordered by start time in India")


def results(desk):
    data = desk.last
    if not data:
        st.caption("Run a call to inspect the executed stages and decision.")
        return
    decision = data["decision"]
    st.badge(decision["decision"].replace("_", " ").title(),
             color="orange" if decision["human_escalation"] else "green")
    st.text(decision["reason"])
    st.caption(f"Call {data['call_id']} · {data['attempts']} keypad attempts")
    with st.container(horizontal=True):
        for i, name in enumerate(desk.steps, 1):
            st.badge(f"{i}  {STAGES.get(name, name)}", color="gray")
    if decision["allocated_visit_ids"]:
        st.write("Assigned from waiting list", decision["allocated_visit_ids"])
    if data.get("resolution"):
        st.text(data["resolution"])
    for question, answer in zip(data.get("details", {}).get("customer_questions", []), data["answers"]):
        st.text(question)
        st.text(answer["answer"] or "No supported answer. Sent for review.")
        if answer["source"]:
            st.caption("Source · " + answer["source"])
    if data.get("details"):
        if data["details"].get("extraction_failed"):
            st.warning("No validated extraction was available. Review the original response.")
        with st.expander("Extracted JSON", expanded=True):
            st.json(data["details"])
    with st.expander("Call record"):
        st.json(decision)
        st.text(data.get("transcript", ""))


state = st.session_state
with st.sidebar:
    st.title(":material/graphic_eq: Relay")
    st.caption("APPLIANCE REPAIR   /   OPERATIONS")
    mode = st.segmented_control("Workspace", ["Live", "Practice"], default="Live",
                                key="mode", width="stretch", required=True)
    practice = mode == "Practice"
    st.caption("Session-only databases · Gemini for text" if practice else "Configured databases · IST")
    page = st.radio("Workspace views", ["Overview", "Call simulator", "Dispatch", "Human review"],
                    key="page", label_visibility="collapsed")
    if st.button("Refresh data", icon=":material/refresh:", width="stretch"):
        state.pop("mongo", None)
    if practice and st.button("Reset practice data", icon=":material/restart_alt:", width="stretch"):
        state.pop("practice", None)
        state.pop("desk_Practice", None)

st.title(page)
st.caption({"Overview": "Current workload and visit readiness", "Dispatch": "Reservations and FIFO availability windows",
            "Call simulator": "Keypad and customer speech · No phone calls are placed",
            "Human review": "Unresolved decisions · Oldest first"}[page])

try:
    settings = Settings()
except Exception:
    st.warning("Local configuration is invalid. Check .env or switch to practice.")
    settings = Settings.model_construct()

engine = db = None
if practice:
    if "practice" not in state:
        state.practice = practice_stores()
    engine, db = state.practice
    settings = settings.model_copy(update={"langsmith_tracing": False})
else:
    try:
        secret = settings.require_postgres().database_url
        if secret is None:
            raise ValueError("Missing database URL")
        url = make_url(secret.get_secret_value())
        engine = st.connection("relay", type="sql", url=url.set(drivername="postgresql+psycopg"),
                               connect_args={"connect_timeout": 4}, hide_parameters=True,
                               pool_pre_ping=True).engine
    except Exception:
        pass
    try:
        if "mongo" not in state:
            state.mongo = mongo_store(settings)
        db = state.mongo
    except Exception:
        pass

rows, waiting, active, queue = [], [], {}, []
with st.spinner("Reading reservations and handoffs…"):
    if engine is not None:
        try:
            rows, waiting, active = snapshot(engine)
        except Exception:
            engine = None
    if db is not None:
        try:
            queue = reviews(db)
        except Exception:
            db = None
if engine is None:
    st.warning("PostgreSQL unavailable. Check the connection and schema, or choose Practice.")
if db is None:
    st.warning("MongoDB unavailable. Call recording and review are paused. Refresh to reconnect.")
with st.sidebar:
    st.divider()
    for label, online in [("Schedule", engine is not None), ("Call records", db is not None)]:
        st.badge(label + (" · Connected" if online else " · Offline"), color="green" if online else "orange")
    st.caption(datetime.now(IST).strftime("Last read · %H:%M:%S IST"))
    st.caption("Use Settings → Appearance to change theme.")

eligible = [r for r in rows if not r.blocked and r.status == VisitStatus.PENDING
            and r.booking == BookingStatus.SCHEDULED]
if page == "Overview":
    with st.grid(4):
        for label, value in [("Reserved visits", len(rows)), ("Ready to call", len(eligible)),
                             ("Waiting", len(waiting)), ("Open reviews", len(queue))]:
            available = db is not None if label == "Open reviews" else engine is not None
            st.metric(label, value if available else "—", border=True)
    if engine is not None:
        left, right = st.columns([3, 2])
        with left, st.card("Technician workload", icon=":material/engineering:", caption="Reservations per active technician"):
            if active:
                frame = pd.DataFrame([{"Technician": name, "Visits": sum(r.tech == tid for r in rows)}
                                      for tid, name in active.items()])
                st.echarts_chart({"dataset": {"source": frame}, "grid": {"left": 8, "right": 32,
                    "top": 8, "bottom": 8, "containLabel": True}, "xAxis": {"type": "value", "minInterval": 1},
                    "yAxis": {"type": "category"}, "series": [{"type": "bar", "barMaxWidth": 25,
                    "encode": {"x": "Visits", "y": "Technician"}, "label": {"show": True, "position": "right"},
                    "itemStyle": {"borderRadius": [0, 6, 6, 0]}}]}, height=205,
                    alt="Number of reserved visits for each active technician")
            else:
                st.caption("No active technicians.")
        with right, st.card("Visit readiness", icon=":material/checklist:", caption="Across all reserved visits"):
            confirmed = sum(r.status == VisitStatus.CONFIRMED for r in rows)
            st.progress(confirmed / max(len(rows), 1), text=f"{confirmed} of {len(rows)} visits confirmed")
            st.divider()
            st.write(f"**{sum(r.blocked for r in rows)}**   Contact blocked")
            st.write(f"**{sum(r.status == VisitStatus.RESCHEDULE_REQUESTED for r in rows)}**   Reschedule requested")
            st.write(f"**{len(active)}**   Active technicians")
        with st.card("Schedule preview", icon=":material/calendar_month:", caption="First six reservations · India time"):
            display_rows(rows[:6])

elif page == "Dispatch":
    if engine is not None:
        with st.card("Technician schedule", icon=":material/calendar_month:"):
            techs = st.multiselect("Filter by technician", sorted({r.name for r in rows}))
            display_rows([r for r in rows if not techs or r.name in techs])
        with st.card("Waiting list", icon=":material/format_list_numbered:", caption="Oldest eligible request gets the next opening"):
            if waiting:
                st.dataframe([{"Position": i, "Visit": r.id, "Appliance": r.appliance,
                               "From · IST": stamp(r.requested_at), "Until · IST": stamp(r.available_until)}
                              for i, r in enumerate(waiting, 1)], hide_index=True,
                             alt="Waiting visits ranked by queue position with their availability windows")
            else:
                st.caption("No visits waiting.")
else:
    if engine is None or db is None:
        st.stop()
    key = "desk_" + mode
    if key not in state:
        try:
            state[key] = Desk(engine, db, settings)
        except Exception:
            st.error("Workflow setup failed. Check tracing settings and knowledge files.")
            st.stop()
    desk = state[key]
    if page == "Human review":
        if state.pop("resolved_" + mode, False):
            st.success("Resolution saved. The workflow has finished.")
        if not queue:
            st.info("No open reviews.")
        for item in queue:
            cid = item["call_id"]
            with st.card(f"Visit {item['visit_id']}", icon=":material/support_agent:", caption=cid):
                st.text(item["reason"])
                with st.expander("Review evidence"):
                    try:
                        for record in db.call_transcripts.find({"call_id": cid}):
                            st.text(record["transcript"])
                        for record in db.extracted_json.find({"call_id": cid}):
                            st.json(record["payload"])
                        for record in db.agent_decision_logs.find({"call_id": cid, "agent": "rag"}):
                            st.json(record["payload"])
                    except Exception:
                        st.warning("Evidence could not be loaded.")
                with st.form("review_" + cid, border=False):
                    note = st.text_area("Human resolution", key="note_" + cid)
                    if st.form_submit_button("Save and resume", icon=":material/play_arrow:", type="primary"):
                        if not note.strip():
                            st.error("Enter the review outcome first.")
                        else:
                            try:
                                desk.resume(item, note)
                                state["resolved_" + mode] = True
                                st.rerun()
                            except Exception:
                                st.error("Unable to resume. Refresh the queue and try again.")
    else:
        left, right = st.columns([1, 1])
        with left, st.card("Simulate a call", icon=":material/dialpad:"):
            if desk.pending:
                st.warning("The last call was interrupted. Retry with its original call ID.")
                if st.button("Retry call", key="retry"):
                    try:
                        desk.run()
                        st.rerun()
                    except Exception:
                        st.error("Recovery failed. Check service availability.")
            elif not eligible:
                st.info("No pending reservations are available for contact.")
            else:
                preset = st.selectbox("Scenario", range(len(PRESETS)), format_func=lambda i: PRESETS[i][0], key="preset")
                slot = full_slot(rows, active) if preset == 5 else None
                candidates = [r for r in eligible if not slot or local(r.ends_at) <= slot.start
                              or local(r.starts_at) >= slot.end]
                if preset == 5 and (not slot or not candidates):
                    st.warning("No full future slot with a different reservation. Try fresh practice data.")
                    st.stop()
                by_id = {r.id: r for r in candidates}
                visit = by_id[st.selectbox("Pending visit", list(by_id), key=f"visit_{mode}_{preset == 5}",
                    format_func=lambda v: f"{v} · {by_id[v].appliance} · {stamp(by_id[v].starts_at)}")]
                lang = st.segmented_control("Customer response language", ["English", "Hindi"],
                                            default="English", key="language", required=True)
                voice = "Hindi" if visit.preferred_language == "Hindi" else "English"
                st.info(PROMPTS[voice].format(slot=local(visit.starts_at).strftime("%d/%m/%Y %H:%M")))
                if preset == 0 and st.toggle("Specify a verified replacement slot"):
                    day = st.date_input("Date · IST", value=datetime.now(IST).date() + timedelta(days=1),
                                        min_value=datetime.now(IST).date())
                    start = datetime.combine(day, st.time_input("Start · IST", value=local(visit.starts_at).time()), IST)
                    slot = Slot(start, start + timedelta(minutes=90))
                if slot:
                    st.caption(f"Requested · {stamp(slot.start)} – {slot.end:%H:%M} IST")
                default = PRESETS[preset][3 if lang == "Hindi" else 2].format(slot=stamp(slot.start) if slot else "")
                with st.form(f"call_{mode}_{preset}_{lang}_{visit.id}", border=False):
                    keys = st.text_input("Keypad · Leave blank for no answer", PRESETS[preset][1], max_chars=3)
                    transcript = st.text_area("Customer response · ग्राहक का जवाब", default, max_chars=2000)
                    st.caption("Text is sent to Gemini for extraction. Use synthetic data. Keypad-only calls skip Gemini.")
                    acknowledge = practice or st.checkbox("I understand this updates live records.")
                    if st.form_submit_button("Run simulation", type="primary", width="stretch",
                                             icon=":material/play_arrow:", key="run_call"):
                        if not acknowledge:
                            st.error("Confirm the live update first.")
                        elif preset == 5 and not slot or slot and slot.start <= datetime.now(IST):
                            st.error("Select a valid future interval.")
                        elif transcript.strip() and not any(k in "123" for k in keys):
                            st.error("Select 1, 2 or 3 to include a spoken response.")
                        else:
                            request = dict(visit_id=visit.id, responses=list(keys))
                            if transcript.strip():
                                request["transcript"] = transcript.strip()
                            if slot:
                                request["slot"] = slot
                            try:
                                with st.spinner("Running the call workflow…"):
                                    desk.run(request)
                                st.rerun()
                            except Exception:
                                st.error("Call interrupted. Refresh and retry the original call.")
        with right, st.card("Latest execution", icon=":material/account_tree:"):
            results(desk)
