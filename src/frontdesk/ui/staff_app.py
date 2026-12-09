"""Streamlit staff console. A thin client of the HTTP API.

    API_URL=http://localhost:8000 streamlit run src/frontdesk/ui/staff_app.py

Sign in with a staff token. Approvals, handoffs, leads (with the verified brief and
the transcript) and the guard-event log. The approver recorded on a decision is
whoever the token belongs to; this page never sends a name.
"""

import os

import pandas as pd
import streamlit as st

from frontdesk.ui.client import ApiError, StaffClient
from frontdesk.ui.format import budget, when

API_URL = os.environ.get("API_URL", "http://localhost:8000")
REFRESH_SECONDS = 15


def client() -> StaffClient | None:
    token = st.session_state.get("token")
    return StaffClient(API_URL, token) if token else None


def sign_in() -> None:
    st.title("Staff console")
    token = st.text_input("Staff token", type="password", value=os.environ.get("STAFF_TOKEN", ""))
    if st.button("Sign in", type="primary") and token:
        try:
            who = StaffClient(API_URL, token).me()
        except ApiError as e:
            st.error(e.friendly())
            return
        st.session_state.update(token=token, who=who)
        st.rerun()


def show_error(e: ApiError) -> None:
    if e.status == 401:
        st.session_state.pop("token", None)
        st.error("Session expired or token disabled. Sign in again.")
    else:
        st.error(e.friendly())


@st.fragment(run_every=REFRESH_SECONDS)
def approvals_tab(c: StaffClient) -> None:
    try:
        rows = c.approvals()
    except ApiError as e:
        return show_error(e)
    st.caption(f"{len(rows)} waiting. Refreshes every {REFRESH_SECONDS}s.")
    for a in rows:
        with st.container(border=True):
            st.markdown(
                f"**{a['lead_name'] or 'Unnamed lead'}** ({a['lead_phone'] or 'no phone'}) · "
                f"{a['project']} · visit {when(a['starts_at'])}"
            )
            st.caption(f"Decide by {when(a['decide_by'])}")
            note = st.text_input("Note (optional)", key=f"note{a['visit_id']}", max_chars=500)
            ok, no = st.columns(2)
            for col, approve, label in ((ok, True, "Approve"), (no, False, "Reject")):
                if col.button(
                    label, key=f"{label}{a['visit_id']}", type="primary" if approve else "secondary"
                ):
                    try:
                        c.decide(a["visit_id"], approve, note)
                        st.toast(f"{label}d. The buyer has been told.")
                        st.rerun(scope="fragment")
                    except ApiError as e:
                        show_error(e)


def handoffs_tab(c: StaffClient) -> None:
    try:
        rows = c.handoffs()
    except ApiError as e:
        return show_error(e)
    st.caption(f"{len(rows)} open")
    for h in rows:
        with st.container(border=True):
            st.markdown(
                f"**{h['reason'].replace('_', ' ')}** · lead {h['lead_id']} · {when(h['created_at'])}"
            )
            if h["summary"]:
                st.write(h["summary"])
            if st.button("Mark resolved", key=f"res{h['id']}"):
                try:
                    c.resolve_handoff(h["id"])
                    st.rerun()
                except ApiError as e:
                    show_error(e)


def leads_tab(c: StaffClient) -> None:
    try:
        leads = c.leads()
    except ApiError as e:
        return show_error(e)
    if not leads:
        return st.info("No leads yet.")
    df = pd.DataFrame(
        [
            {
                "id": x["id"],
                "name": x["name"],
                "status": x["status"],
                "bhk": x["bhk"],
                "budget": budget(x),
                "updated": when(x["updated_at"]),
            }
            for x in leads
        ]
    )
    st.dataframe(df, hide_index=True, use_container_width=True)
    pick = st.selectbox(
        "Open a lead",
        [x["id"] for x in leads],
        format_func=lambda i: next(
            f"{x['name'] or 'Unnamed'} (#{i})" for x in leads if x["id"] == i
        ),
    )
    try:
        d = c.lead(pick)
    except ApiError as e:
        return show_error(e)

    left, right = st.columns(2)
    with left:
        st.subheader("Brief")
        if d["brief"]:
            st.text(d["brief"]["body"])
            st.caption(
                "Numbers verified against the lead record."
                if d["brief"]["verified"]
                else "Unverified"
            )
        else:
            st.caption("No brief yet.")
        if st.button("Generate / refresh brief", key=f"brief{pick}"):
            with st.spinner("Writing brief..."):
                try:
                    r = c.make_brief(pick)
                    st.toast("New brief written." if r["created"] else "Already up to date.")
                    st.rerun()
                except ApiError as e:
                    show_error(e)
        st.subheader("Visits")
        st.dataframe(pd.DataFrame(d["visits"]), hide_index=True) if d["visits"] else st.caption(
            "None"
        )
    with right:
        st.subheader("Transcript")
        for m in c.lead_messages(pick):
            with st.chat_message("user" if m["role"] == "buyer" else "assistant"):
                st.write(m["content"])


def guard_tab(c: StaffClient) -> None:
    try:
        ev = c.guard_events(100)
    except ApiError as e:
        return show_error(e)
    if not ev:
        return st.info("No guard events.")
    df = pd.DataFrame(ev)
    df["at"] = df["at"].map(when)
    st.dataframe(df[["at", "guard", "stage", "action", "thread_id", "detail"]], hide_index=True)


def main() -> None:
    st.set_page_config(page_title="Staff console", layout="wide")
    c = client()
    if c is None:
        return sign_in()
    who = st.session_state["who"]
    with st.sidebar:
        st.markdown(f"**{who['name']}**  \n`{who['tenant_id']}`")
        if st.button("Sign out"):
            st.session_state.clear()
            st.rerun()
    t1, t2, t3, t4 = st.tabs(["Approvals", "Handoffs", "Leads", "Guard events"])
    with t1:
        approvals_tab(c)
    with t2:
        handoffs_tab(c)
    with t3:
        leads_tab(c)
    with t4:
        guard_tab(c)


main()
