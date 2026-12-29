"""Publisher analytics and sourcing views. Keep network actions on explicit buttons."""

from hashlib import sha256

import pandas as pd
import streamlit as st

from app.reporting import export_table


def local_time(value, zone):
    return (
        pd.to_datetime(value, utc=True).tz_convert(zone).strftime("%d %b %Y · %H:%M") if value else "—"
    )


def approved_accounts_view(rows, names, zone):
    approved = [r for r in rows if r.get("approved_advertiser")]
    if not approved:
        return
    operational = sum(r["approved_advertiser"]["operational"] for r in approved)
    with st.expander(f"Approved accounts · {operational} of {len(approved)} operational"):
        st.caption(
            "An account counts as operational after a successful collection. "
            f"See Full registry for individual check histories. Times shown in {zone}."
        )
        attention = st.checkbox("Only show accounts awaiting a successful collection")
        table = []
        for r in approved:
            account = r["approved_advertiser"]
            if attention and account["operational"]:
                continue
            table.append(
                {
                    "Advertiser": account["employer"],
                    "Board": names.get(account["board"], account["board"]),
                    "Status": "Operational"
                    if account["operational"]
                    else r["status"].replace("_", " ").capitalize(),
                    "Last success": local_time(r["last_success_utc"], zone),
                    "Approved": local_time(account["approved_utc"], zone),
                    "Account": account["url"],
                    "Details": r["next_action"],
                }
            )
        if table:
            st.dataframe(
                table,
                hide_index=True,
                width="stretch",
                column_config={"Account": st.column_config.LinkColumn(display_text="View account")},
            )
        else:
            st.info("All approved accounts are operational.")


def performance_view(get, request):
    title, window = st.columns([3, 1], vertical_alignment="center")
    title.subheader("Source performance")
    days = window.selectbox("Period", [7, 30, 90], format_func=lambda d: f"{d} days")
    result = get("/publishers/performance", params={"days": days})
    zone = result["timezone"]
    remaining = result["target"] - result["operational"]
    goal = (
        f"{remaining} to reach {result['target']}"
        if remaining > 0
        else f"Goal of {result['target']} reached"
    )
    st.caption(
        f"{result['from_date']} to {result['to_date']} · {zone} · "
        f"{result['operational']} of {result['enabled']} enabled publishers operational · "
        f"{goal}"
    )
    st.button(
        "Discover publishers",
        on_click=st.session_state.update,
        args=({"advanced_tool": "Publisher discovery"},),
    )
    rows = result["rows"]
    find, sectors, state = st.columns([2, 1, 1.5])
    term = find.text_input("Find a publisher").strip().casefold()
    sector = sectors.selectbox(
        "Sector",
        ["all", *sorted({r["sector"] for r in rows})],
        format_func=str.capitalize,
        key="performance-sector",
    )
    view = state.selectbox("Show", ["All", "Enabled", "New matches", "Needs attention", "Paused"])
    rows = [
        row
        for row in rows
        if term in row["name"].casefold()
        and (sector == "all" or sector == row["sector"])
        and {
            "All": True,
            "Enabled": row["enabled"],
            "New matches": row["matches"] > 0,
            "Needs attention": row["enabled"] and not row["operational"],
            "Paused": not row["enabled"],
        }[view]
    ]
    if not rows:
        st.info("No publishers match these filters.")
        return
    new, matches, strong, priority = (
        sum(r[key] for r in rows) for key in ("new", "matches", "strong", "priority")
    )
    for column, label, value in zip(
        st.columns(4),
        ["New Greek vacancies", "Profile matches", "Strong", "Priority"],
        [new, matches, strong, priority],
        strict=True,
    ):
        column.metric(label, f"{value:,}")
    st.caption(
        "Each new vacancy counts once, under the first publisher that supplied it. "
        "Match levels use current scores. Historical totals include roles that have since closed."
    )
    attempts, completed, checked, verified = (
        sum(r[key] for r in rows) for key in ("attempts", "completed", "checked", "verified")
    )
    if attempts:
        st.caption(
            f"Search reliability · {completed / attempts:.2%} ({completed:,} of {attempts:,} attempts)"
            + (
                f" · Verified active · {verified / checked:.2%} ({verified:,} of {checked:,} checks)"
                if checked
                else ""
            )
        )
    st.markdown("**Publishers ranked by new profile matches**")
    records = [
        {
            "Publisher": r["name"],
            "Matches": r["matches"],
            "Strong": r["strong"],
            "Priority": r["priority"],
            "New": r["new"],
            "Distinct": r["distinct"],
            "Overlap": r["overlap_pct"],
            "Verified": r["verified"],
            "Checked": r["checked"],
            "Verification": r["verification_pct"],
            "Reliability": r["reliability_pct"],
            "Searches": r["attempts"],
            "Avg seconds": r["mean_seconds"],
            "Status": "Operational"
            if r["operational"]
            else "Needs attention"
            if r["enabled"]
            else "Paused",
        }
        for r in rows
    ]
    st.dataframe(
        records,
        hide_index=True,
        width="stretch",
        height=min(460, 40 + 36 * len(records)),
        column_config={
            "Publisher": st.column_config.TextColumn(width="medium", pinned=True),
            "Matches": st.column_config.ProgressColumn(
                min_value=0, max_value=max(1, max(r["matches"] for r in rows)), format="%d"
            ),
            **{
                name: st.column_config.NumberColumn(format="%.1f%%")
                for name in ("Overlap", "Verification", "Reliability")
            },
        },
    )
    st.download_button(
        "Download filtered performance",
        export_table(rows, "csv"),
        file_name=f"source-performance-{days}d-{result['to_date']}.csv",
    )
    with st.expander("How to read these numbers"):
        st.write(
            "Distinct counts each Greek vacancy seen by that publisher once, including repeat sightings. "
            "Overlap is the share also seen at another publisher during the period. "
            "New counts first discoveries across all publishers, even when filters are applied."
        )
        st.write(
            "Verification uses the most recent direct check per vacancy and publisher in the period. "
            "Only verified active results count as successful. Reliability is the share of finished "
            "collection attempts that succeeded, including explicit zero results. Skips and interrupted "
            "runs are excluded. Blank rates mean there was no evidence to calculate them."
        )
    st.markdown("**Collection diagnostics**")
    names = {row["id"]: row for row in rows}
    sid = st.selectbox(
        "Inspect publisher",
        sorted(names, key=lambda k: (names[k]["operational"], not names[k]["enabled"])),
        format_func=lambda k: names[k]["name"],
        key="performance-detail",
    )
    row = names[sid]
    st.text(
        f"Last result in this period · {(row['last_outcome'] or 'no completed attempt').replace('_', ' ')}"
        f" · {local_time(row['last_finished_utc'], zone)}"
    )
    if row["last_error"]:
        st.text(row["last_error"])
    if not row["enabled"]:
        st.caption("Paused. Earlier results remain in the history.")
    elif row["retry_utc"]:
        st.caption(f"Next check due · {local_time(row['retry_utc'], zone)} · {zone}")
    if row["last_run"] and row["enabled"] and not row["operational"]:
        issues = get(f"/runs/{row['last_run']}/issues")
        if any(issue["source_id"] == sid and issue["can_retry"] for issue in issues):
            if st.button("Retry this publisher"):
                queued = request("POST", "/runs", json={"source_id": sid})
                st.success(f"Search #{queued['run_id']} queued.")


def discovery_view(get, request):
    st.subheader("Publisher discovery")
    st.caption(
        "Built from stored Greek vacancies, advertiser lists, reviewed directories and the registry. "
        "Sector and platform hints help guide research. No site is contacted when you open this view."
    )
    rows = get("/publishers/discovery")
    if notice := st.session_state.pop("discovery-added", None):
        st.success("Added to review. Collection remains disabled.")
        st.text(notice)
    if not rows:
        st.info("No prospects yet.")
        return
    names = {r["key"]: r["name"] for r in rows}
    a, b, c, d = st.columns(4)
    a.metric("Review candidates", f"{len(rows):,}")
    b.metric("Outside registry", sum(r["status"] == "unregistered" for r in rows))
    c.metric("Pending accounts", sum(r["origin"] == "Advertiser" for r in rows))
    d.metric("Possible overlaps", sum(bool(r["possible_overlap"]) for r in rows))
    a, b, c = st.columns([1.6, 1, 1])
    term = a.text_input("Find a name or platform").strip().casefold()
    sector = b.selectbox(
        "Sector",
        ["all", *sorted({r["sector"] for r in rows})],
        format_func=str.capitalize,
        key="discovery-sector",
    )
    origin = c.selectbox("Evidence", ["All", *sorted({r["origin"] for r in rows})])
    focus = st.radio(
        "Focus",
        ["All", "New leads", "Profile matches", "Recruiters", "Possible overlaps", "Known platform"],
        horizontal=True,
    )
    a, b = st.columns(2)
    greek = a.checkbox(
        "Greek market only", help="Uses the source market or a reviewed Greek directory record."
    )
    linked = b.checkbox(
        "Review links without flagged overlaps",
        help="Requires a recorded website or account link. Excludes identity conflicts and possible overlaps.",
    )
    rows = [
        r
        for r in rows
        if term in f"{r['name']} {r['platform']}".casefold()
        and (sector == "all" or sector == r["sector"])
        and (origin == "All" or origin == r["origin"])
        and (not greek or r.get("market") == "GR")
        and (not linked or (r.get("has_review_link") and not r["possible_overlap"]))
        and {
            "All": True,
            "New leads": r["status"] == "unregistered",
            "Profile matches": r["matches"],
            "Recruiters": r["recruiter"],
            "Possible overlaps": r["possible_overlap"],
            "Known platform": r["platform"],
        }[focus]
    ]
    if not rows:
        st.info("No candidates match these filters.")
        return
    st.caption(
        f"{len(rows):,} candidates · Select a row to inspect the evidence. "
        "Counts cover past Greek vacancies by employer name across public publishers."
    )
    records = [
        {
            "Publisher": r["name"],
            "Sector": r["sector"].capitalize(),
            "Market": r.get("market") or "—",
            "Evidence": r["origin"],
            "Matches": r["matches"],
            "Vacancies": r["vacancies"],
            "Platform hint": r["platform"],
            "Stage": r["status"].replace("_", " ").capitalize(),
            "Compare with": names.get(r["possible_overlap"], r["possible_overlap"]),
        }
        for r in rows
    ]
    key = sha256(",".join(r["key"] for r in rows).encode()).hexdigest()[:16]
    selected = st.dataframe(
        records,
        hide_index=True,
        width="stretch",
        height=410,
        selection_mode="single-row",
        on_select="rerun",
        key=f"discovery-{key}",
    )
    st.download_button(
        "Download filtered candidates", export_table(rows, "csv"), file_name="publisher-discovery.csv"
    )
    if not selected.selection.rows or selected.selection.rows[0] >= len(rows):
        return
    row = rows[selected.selection.rows[0]]
    st.text(row["name"])
    st.text(row["evidence"])
    if other := row["possible_overlap"]:
        st.warning("Check the existing name or website before adding a separate source.")
        st.text(names.get(other, other))
    if row["status"] == "unregistered":
        st.caption("Adds a disabled entry for individual review. This grants no permission to collect.")
        if st.button("Add to review", key=f"stage-{row['key']}"):
            request("POST", f"/publishers/discovery/{row['key']}/stage", json={"name": row["name"]})
            st.session_state["discovery-added"] = row["name"]
            st.rerun()
    else:
        advertiser = row["origin"] == "Advertiser"
        state = {
            "advanced_tool": "Source onboarding",
            "onboarding_view": "Advertiser accounts" if advertiser else "Publishers awaiting a route",
            "advertiser-name" if advertiser else "registry-name": row["name"],
        }
        st.button("Review this publisher", on_click=st.session_state.update, args=(state,))
