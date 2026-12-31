"""Presentation of the current public matches. Personal choices are local only."""

from datetime import UTC, datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

import httpx
import streamlit as st

from app.source_websites import website_host

VIEWS = {
    "picks": "Top picks",
    "verified": "Verified",
    "recent": "Past 72h",
    "interested": "Interested",
    "passed": "Passed",
}
EMPTY = {
    "picks": "No eligible strong or priority picks. Try Verified or browse all opportunities.",
    "verified": "No eligible roles confirmed active in the past seven days.",
    "recent": "No eligible matches posted in the past 72 hours.",
    "interested": "Use the bookmark beside a role to mark it Interested.",
    "passed": "Choose Pass in Review to move a role here. You can undo it any time.",
}


def local_date(value: str, zone: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC).astimezone(ZoneInfo(zone))


def summary_html(data: dict, zone: str) -> str:
    end = datetime.fromisoformat(data["as_of"]).replace(tzinfo=UTC)
    counts = data["counts"]
    bars = data["distribution"]
    peak = max(1, *bars)
    parts = []
    for i, count in enumerate(bars):
        start = (end - timedelta(days=2 * (len(bars) - i))).astimezone(ZoneInfo(zone))
        finish = (end - timedelta(days=2 * (len(bars) - i - 1))).astimezone(ZoneInfo(zone))
        label = f"{start:%d %b %H:%M} – {finish:%d %b %H:%M} · {count} matches"
        parts.append(f'<span title="{label}"><i style="height:{100 * count / peak:.2f}%"></i></span>')
    stats = (
        ("Matched roles", data["total"], "Past 30 days"),
        ("Top picks", counts.get("picks", 0), "Strong or priority"),
        ("Verified picks", counts.get("verified_picks", 0), "Checked within 7 days"),
    )
    numbers = "".join(
        f'<div class="focus-number"><span>{title}</span><b>{value:,}</b><small>{note}</small></div>'
        for title, value, note in stats
    )
    return (
        f'<div class="focus-summary">{numbers}<div class="focus-chart">'
        "<span>Matches by posting date</span>"
        f'<div class="focus-bars" role="img" aria-label="Matches per two days, oldest first. '
        f'{", ".join(map(str, bars))}">{"".join(parts)}</div>'
        "<small><span>30 days ago</span><span>Today</span></small></div></div>"
    )


def card_html(job: dict, zone: str) -> str:
    title = escape(job["position"])
    url = job.get("url") or ""
    if website_host(url):
        title = (
            f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">'
            f'{title} <span aria-hidden="true">↗</span></a>'
        )
    posted = local_date(job["published"], zone)
    company = job["company"] or ""
    if company.count("(") > company.count(")"):
        company = company.rsplit("(", 1)[0].strip() or company
    details = " · ".join(filter(None, (company, job["location"], f"{posted:%d %b}")))
    score = job["score"]
    pct = max(0, min(100, score or 0))
    mark = f"{score:g}" if score is not None else "–"
    tier = {"review": "Needs review", "lower": "Below band"}.get(job["tier"], job["tier"].capitalize())
    status = {
        "employer_listed": "Employer listing",
        "recruiter_listed": "Recruiter listing",
        "verified_active": "Recheck due",
    }.get(job["status"], "Listed")
    badge = '<em class="checked">✓ Verified</em>' if job["verified"] else f"<em>{status}</em>"
    hint = ""
    if job["affinity"]:
        preference = "More interest" if job["affinity"] > 0 else "Less interest"
        hint = f'<small class="focus-hint">{preference} in {escape(job["topic"])} from your feedback</small>'
    return (
        '<div class="focus-card">'
        f'<div class="focus-ring" style="--pct:{pct}%" title="Match score out of 100"><b>{mark}</b></div>'
        f'<div class="focus-text"><strong>{title}</strong><small>{escape(details)}</small>{hint}</div>'
        f'<div class="focus-state">{badge}<small>{escape(tier)}</small></div></div>'
    )


def change_page(page: int):
    st.session_state["focus-page"] = page


def save_choice(request, job_id, choice):
    try:
        request("PUT", f"/insights/feedback/{job_id}", json={"choice": choice})
    except httpx.RequestError:
        st.error("Could not confirm the change. Refresh before trying again.")
    else:
        st.toast("Added to Interested" if choice == "interested" else "Feedback cleared")
    st.session_state.pop("shortlist-snapshot", None)


def render_shortlist(get, request, review, browse, zone):
    # Keep one page per session. The parent refreshes it with each scheduled
    # update. A bookmark invalidates it without reloading the publisher report.
    view = st.session_state.get("focus-view") or "picks"
    page = st.session_state.get("focus-page", 0)
    data = st.session_state.get("shortlist-snapshot")
    if not data or (view, page) != (data["view"], data["page"]):
        try:
            data = get("/shortlist", params={"view": view, "page": page})
        except httpx.RequestError:
            st.error("Could not refresh the shortlist. Check the local API and reload Overview.")
            return
        st.session_state["shortlist-snapshot"] = data
    page = data["page"]
    change_page(page)
    st.html(summary_html(data, zone))
    with st.container(key="focus-heading"):
        heading, all_jobs = st.columns([4, 1.25], vertical_alignment="center")
        heading.subheader("Your shortlist")
        if all_jobs.button("All opportunities", icon=":material/arrow_forward:", width="stretch"):
            browse(days=3 if view == "recent" else 30)
    labels = list(VIEWS) if data["personal"] else list(VIEWS)[:3]
    counts = data["counts"]
    st.segmented_control(
        "Shortlist view",
        labels,
        format_func=lambda k: f"{VIEWS[k]}  ·  {counts.get(k, 0)}",
        default="picks",
        required=True,
        key="focus-view",
        label_visibility="collapsed",
        on_change=change_page,
        args=(0,),
    )
    if not data["cards"]:
        st.info(EMPTY[view])
    with st.container(key="focus-list"):
        for job in data["cards"]:
            job_id = job["id"]
            with st.container(key=f"focus-row-{job_id}"):
                cols = st.columns(
                    [6, 0.48, 1] if data["personal"] else [6, 1],
                    vertical_alignment="center",
                    gap="small",
                )
                cols[0].html(card_html(job, zone))
                if data["personal"]:
                    choice = job["choice"]
                    implicit = choice == "interested" and not job["explicit"]
                    icon = "undo" if choice == "pass" else "bookmark" if choice else "bookmark_add"
                    help_text = (
                        "Undo pass"
                        if choice == "pass"
                        else "Clear interest"
                        if choice
                        else "Mark interested"
                    )
                    cols[1].button(
                        f":material/{icon}:",
                        key=f"save-{job_id}",
                        type="tertiary",
                        help="Saved in Applications" if implicit else help_text,
                        disabled=implicit,
                        width="stretch",
                        on_click=save_choice,
                        args=(request, job_id, "clear" if choice else "interested"),
                    )
                if cols[-1].button("Review", key=f"review-{job_id}", width="stretch"):
                    review(job_id)
    with st.container(horizontal=True, vertical_alignment="center"):
        if page or data["more"]:
            st.button(
                "Previous",
                key="focus-prev",
                icon=":material/chevron_left:",
                disabled=not page,
                on_click=change_page,
                args=(page - 1,),
            )
            st.caption(f"Page {page + 1}", width="content")
            st.button(
                "Next",
                key="focus-next",
                icon=":material/chevron_right:",
                disabled=not data["more"],
                on_click=change_page,
                args=(page + 1,),
            )
        with st.popover("How picks work", icon=":material/info:"):
            st.write(
                "Matched roles include active, dated public matches in Greece over 30 days. "
                "Shortlist views require eligibility, no known qualification gaps and no application in progress. "
                "Verified means confirmed active within seven days."
            )
            st.write(
                "Recently verified roles come first, then higher match tiers. "
                "Repeated titles appear later within similar results. Review the original requirements before acting."
            )
            if data["personal"]:
                st.write(
                    "Interested moves a role up within its group. Pass moves it to Passed. "
                    "Two more positive than negative votes in a technical field, or the reverse, "
                    "adjust the order of similar roles. Scores and qualification checks never change."
                )
