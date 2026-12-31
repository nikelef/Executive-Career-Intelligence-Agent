"""Publisher analytics and sourcing views. Keep network actions on explicit buttons."""

from datetime import UTC, datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import streamlit as st

from app.source_websites import website_host


def local_time(value, zone):
    if not value:
        return "—"
    instant = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant.astimezone(ZoneInfo(zone)).strftime("%d %b %Y · %H:%M")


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
    from app.reporting import export_table

    title, window = st.columns([3, 1], vertical_alignment="center")
    title.subheader("Source performance")
    days = window.selectbox("Period", [7, 30, 90], index=1, format_func=lambda d: f"{d} days")
    result = get("/publishers/performance", params={"days": days})
    zone = result["timezone"]
    st.caption(
        f"{result['from_date']} to {result['to_date']} · {zone} · "
        f"{result['operational']} of {result['enabled']} enabled publishers operational"
    )
    if "executive_publishers" not in result:
        st.info("Restart the local API to load executive publisher priorities.")
        return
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
    view = state.selectbox(
        "Show", ["All", "Executive sources", "Enabled", "New matches", "Needs attention", "Paused"]
    )
    direct = st.checkbox(
        "Direct employers only",
        help="Includes employers’ own hiring platforms. Excludes recruiter feeds, job boards and advertiser accounts.",
        disabled=bool(rows and "direct_employer" not in rows[0]),
    )
    rows = [
        row
        for row in rows
        if term in row["name"].casefold()
        and (sector == "all" or sector == row["sector"])
        and (not direct or row.get("direct_employer"))
        and {
            "All": True,
            "Executive sources": row["executive_rank"] is not None,
            "Enabled": row["enabled"],
            "New matches": row["matches"] > 0,
            "Needs attention": row["enabled"] and not row["operational"],
            "Paused": not row["enabled"],
        }[view]
    ]
    if not rows:
        st.info("No publishers match these filters.")
        return
    if direct:
        enabled = sum(r["enabled"] for r in rows)
        operational = sum(r["operational"] for r in rows)
        st.caption(
            f"{operational} of {enabled} enabled direct employer feeds in this selection are operational. "
            "First discoveries still use the full publisher history."
        )
    ranked = sorted(
        (r for r in rows if r["executive_rank"] is not None), key=lambda r: r["executive_rank"]
    )
    if ranked:
        executives = sum(r["executive"] for r in ranked)
        seniors = sum(r["strong_senior"] for r in ranked)
        summary, action = st.columns([3, 1], vertical_alignment="center")
        summary.markdown(
            f"**{len(ranked)} ranked publishers** · {executives} executive matches · {seniors} Strong or Priority senior matches"
        )
        summary.caption(
            "Only eligible Greek profile matches count for this order. Full searches prioritise the last 30 days. "
            "The focused search uses ranked publishers in the current filters and period."
        )
        if len(ranked) > 100:
            action.info("Filter to 100 ranked publishers or fewer.")
        elif action.button("Search ranked publishers", icon=":material/search:", width="stretch"):
            queued = request(
                "POST", "/publishers/executive", json={"days": days, "ids": [r["id"] for r in ranked]}
            )
            st.success(
                f"Search #{queued['run_id']} queued for {queued['selected']} publishers. Track progress on Overview."
            )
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
    sort = st.radio(
        "Rank publishers by",
        [
            "Executive opportunities",
            "Review score",
            "New matches",
            "Strong and Priority",
            "Exclusive listings",
        ],
        horizontal=True,
    )
    if sort == "Executive opportunities":
        rows.sort(key=lambda r: r["executive_rank"] or float("inf"))
    elif sort != "Review score":
        rows.sort(
            key=lambda r: (
                -{
                    "New matches": r["matches"],
                    "Strong and Priority": r["strong"] + r["priority"],
                    "Exclusive listings": r["exclusive"],
                }[sort]
            )
        )
    st.caption(
        f"{sum(r['matches'] > 0 for r in rows):,} publishers supplied new matches. The score sets a review order only."
    )
    with st.expander("Compare indexed and other publishers"):
        st.dataframe(
            [
                {
                    "Group": label,
                    "Publishers": len(group),
                    **{
                        field.title(): sum(r[field] for r in group)
                        for field in ("new", "matches", "strong", "priority", "exclusive")
                    },
                }
                for label, flag in (("Indexed", True), ("Other", False))
                for group in [[r for r in rows if r["indexed"] == flag]]
            ],
            hide_index=True,
            width="stretch",
        )

    records = [
        {
            "Publisher": r["name"],
            "Rank": r["executive_rank"],
            "Executive": r["executive"],
            "Top executive": r["executive_top"],
            "Strong senior": r["strong_senior"],
            "Leadership share": r["leadership_pct"],
            "Score": r["review_score"],
            "Matches": r["matches"],
            "Strong": r["strong"],
            "Priority": r["priority"],
            "New": r["new"],
            "Exclusive": r["exclusive"],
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
                for name in ("Leadership share", "Overlap", "Verification", "Reliability")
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
            "Rank orders approved, operational publishers by Strong or Priority executive discoveries, "
            "then all executive discoveries, then Strong or Priority senior discoveries. Leadership share "
            "breaks ties using these eligible executive and senior matches as a percentage of new Greek vacancies. "
            "Each vacancy counts once. Blank ranks stay outside the focused search."
        )
        st.write(
            "The score awards 6 points per new profile match (up to 30), plus 10 per Strong and 15 per Priority (up to 25). "
            "Exclusive listings earn 3 each (up to 15) and verified active checks earn 5 each (up to 10). "
            "Reliability earns up to 10, using at least three attempts as the denominator. A focus sector adds 10."
        )
        st.caption(
            "Focus sectors · "
            + ", ".join(result["focus_sectors"])
            + ". Missing evidence earns zero. Exclusive means seen at just one publisher in this period."
        )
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
    st.markdown(f"**Review score · {row['review_score']:g} / 100**")
    st.caption(" · ".join(f"{key} {value:g}" for key, value in row["points"].items()))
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
    from app.reporting import export_table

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
    if "review_score" not in rows[0]:
        st.info("Restart the local API to load employer priorities.")
        return
    names = {r["key"]: r["name"] for r in rows}
    with st.expander("How leads are prioritised"):
        st.write(
            "Past profile matches contribute up to 30 points and Greek listings up to 10. "
            "The hiring radar adds 20 for comparable growth, 8 for a cluster or up to 6 for other recent postings across two 14-day periods. "
            "An attributed development in 30 days adds 15. Focus sector and watchlist add 10 each, Greek market adds 5."
        )
        st.caption(
            "Ambiguous names and possible overlaps are held for identity review. "
            "Saved local AI suggestions have a separate filter and do not change scores. "
            "Neither a posting increase nor an announcement confirms a new vacancy."
        )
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
    age = "All"
    if origin == "Board":
        age = st.radio(
            "Directory evidence", ["All", "Latest directory", "Earlier evidence only"], horizontal=True
        )
        st.caption(
            "The list retains account links seen in the last 14 days. A missing link in the latest "
            "directory does not tell us whether any vacancies have closed."
        )
    focus = st.radio(
        "Focus",
        [
            "All",
            "New leads",
            "Profile matches",
            "Recruiters",
            "Identity review",
            "Known platform",
            "Hiring radar",
            "Local AI evidence",
        ],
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
        and (age == "All" or r.get("directory_current") == (age == "Latest directory"))
        and (not greek or r.get("market") == "GR")
        and (not linked or (r.get("has_review_link") and not r["identity_review"]))
        and {
            "All": True,
            "New leads": r["status"] == "unregistered",
            "Profile matches": r["matches"],
            "Recruiters": r["recruiter"],
            "Identity review": r["identity_review"],
            "Hiring radar": r["recent"] or r["developments"],
            "Local AI evidence": r["local_signals"],
            "Known platform": r["platform"],
        }[focus]
    ]
    if focus == "Local AI evidence":
        rows.sort(key=lambda r: -r["local_signals"])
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
            "Score": None if r["identity_review"] else r["review_score"],
            "Postings · 14d": r["recent"],
            "Trend": r["momentum"],
            "Events": len(r["developments"]),
            "Local AI": r["local_signals"],
            "Sector": r["sector"].capitalize(),
            "Market": r.get("market") or "—",
            "Evidence": r["origin"],
            "Last listed (UTC)": (r.get("directory_seen_utc") or "")[:10] or "—",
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
    if row.get("directory_run"):
        label = "Latest directory" if row["directory_current"] else "Earlier directory only"
        st.caption(f"{label} · Last seen in search #{row['directory_run']}")
    st.text(row["next_step"])
    if row["points"]:
        st.caption(
            " · ".join(f"{key} {value}" for key, value in row["points"].items() if value)
            or "No scoring evidence"
        )
    if row["employer_id"]:
        from dashboard.briefing import watch_button

        watch_button(request, row["employer_id"], row["watched"], "prospect")
    if row["recent"] is not None:
        st.markdown("**Dated Greek postings**")
        st.caption(
            f"Last 14 days · {row['recent']} · Prior 14 days · {row['previous']} · Comparable current postings · {row['comparable']}"
        )
        for job in row["postings"]:
            st.text(job["title"])
            st.link_button(f"View posting #{job['id']}", job["url"])
    if row["developments"]:
        st.markdown("**Separate announcements · 30 days**")
        for event in row["developments"]:
            st.text(event["headline"])
            st.link_button(f"{event['attribution']} · #{event['id']}", event["url"])
    if row["local_examples"]:
        st.markdown("**Saved local AI evidence · advisory**")
        for item in row["local_examples"]:
            st.text(f"{item['basis']} · {item['field']} · Vacancy #{item['id']}")
            if item.get("url"):
                st.link_button(f"Open source for #{item['id']}", item["url"])
    if other := row["possible_overlap"]:
        st.warning("Check the existing name or website before adding a separate source.")
        st.text(names.get(other, other))
    if row["identity_review"] and row["status"] == "unregistered":
        st.caption("Resolve identity before staging a new publisher.")
        return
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


def expansion_view(get, request):
    from app.reporting import export_table

    head, refresh, discover = st.columns([2.6, 1, 1.3], vertical_alignment="center")
    head.subheader("Publisher expansion")
    refresh.button("Refresh list", icon=":material/refresh:")
    discover.button(
        "Discover publishers",
        on_click=st.session_state.update,
        args=({"advanced_tool": "Publisher discovery"},),
    )
    result = get("/publishers/expansion")
    rows = result["rows"]
    zone = result["timezone"]
    if notice := st.session_state.pop("publisher-notice", None):
        st.success(notice)
    if not rows:
        st.info("All registered vacancy publishers are operational.")
        return
    st.caption(
        "Work through failed collections and publishers outside automatic search. Opening this list makes no external requests."
    )
    for col, (label, count) in zip(
        st.columns(4),
        [
            ("Enabled with issues", sum(r["enabled"] for r in rows)),
            ("Feeds to review", sum(r["status"] == "feed_review" for r in rows)),
            ("Websites to review", sum(r["status"] == "review_website" for r in rows)),
            ("Greek gaps", sum(r["market"] == "GR" for r in rows)),
        ],
        strict=True,
    ):
        col.metric(label, count)
    a, b, c, d = st.columns([1.3, 1.4, 1.1, 1.1])
    term = a.text_input("Publisher name").strip().casefold()
    group = b.selectbox("Next action", ["All", *dict.fromkeys(r["group"] for r in rows)])
    market = c.selectbox("Market", ["All", "Greece", "Other / unknown"])
    sector = d.selectbox("Sector", ["All", *sorted({r["sector"] for r in rows})], key="expansion-sector")
    evidence = st.radio(
        "Review evidence",
        [
            "All",
            "First-party sources",
            "No website check yet",
            "Checked websites",
            "Route reviews",
            "Careers link found",
            "Possible overlaps",
        ],
        horizontal=True,
    )
    rows = [
        r
        for r in rows
        if term in r["name"].casefold()
        and {
            "All": True,
            "First-party sources": r["evidence_type"] == "first_party",
            "No website check yet": r["status"] == "review_website" and not r["review_outcome"],
            "Checked websites": r["review_outcome"],
            "Route reviews": r.get("route_check"),
            "Careers link found": r["careers_hint"],
            "Possible overlaps": r["compare"],
        }[evidence]
        and (group == "All" or group == r["group"])
        and (market == "All" or (market == "Greece") == (r["market"] == "GR"))
        and (sector == "All" or sector == r["sector"])
    ]
    if not rows:
        st.info("No publishers match this selection.")
        return
    st.caption(
        f"{len(rows):,} publishers · Select a row to see the evidence, check history and next step."
    )
    records = [
        {
            "Publisher": r["name"],
            "Group": r["group"],
            "Market": r["market"] or "—",
            "Sector": r["sector"],
            "Status": r["status"].replace("_", " "),
            "Website check": (r["review_outcome"] or "—").replace("_", " "),
            "Route review": (r.get("route_check") or {}).get("outcome", "—").replace("_", " "),
            "Feed method": r["feed_method"],
            "Next step": r["next_step"],
        }
        for r in rows
    ]
    key = sha256(",".join(r["id"] for r in rows).encode()).hexdigest()[:16]
    choice = st.dataframe(
        records,
        hide_index=True,
        width="stretch",
        height=365,
        selection_mode="single-row",
        on_select="rerun",
        key=f"expand-{key}",
    )
    st.download_button(
        "Download review list", export_table(rows, "csv"), file_name="publisher-expansion.csv"
    )
    commands = {
        "retry": "Retry due temporary failures",
        "onboarding": "Run due approved checks",
        "site_review": "Check website evidence once",
    }
    for action, label in commands.items():
        options = {r["id"]: r for r in rows if r["action"] == action}
        if not options:
            continue
        with st.expander(f"{label} · {len(options):,} available"):
            if action == "site_review":
                st.write(
                    "Select each website you authorise for a single robots-checked homepage read and one linked terms page on the same origin. Careers links are recorded without opening them. No recurring approval is granted."
                )
            else:
                st.caption(
                    "Only individually approved routes that are due are eligible. A validated feed can enter vacancy collection."
                )
            selected = st.multiselect(
                "Choose publishers",
                list(options),
                format_func=lambda k: (
                    f"{options[k]['name']} · {options[k]['website'] if action == 'site_review' else k}"
                ),
                key=f"expand-{action}-{key}",
                max_selections=30 if action == "site_review" else 50,
            )
            if selected:
                if action == "site_review":
                    for sid in selected:
                        st.text(
                            f"{options[sid]['name']} · Permitted hosts · "
                            + ", ".join(options[sid]["allowed_hosts"])
                        )
                if st.button(label, key=f"queue-{action}"):
                    if action == "site_review":
                        queued = request(
                            "POST",
                            "/publishers/review",
                            json=[
                                dict(source_id=k, url=options[k]["website"], confirmed=True)
                                for k in selected
                            ],
                        )
                    else:
                        queued = request(
                            "POST", "/publishers/check", json={"action": action, "ids": selected}
                        )
                    st.session_state["publisher-notice"] = (
                        f"Queued #{queued['run_id']} for {queued['selected']} publishers. Refresh to see the results."
                    )
                    st.rerun()
    if not choice.selection.rows or choice.selection.rows[0] >= len(rows):
        return
    row = rows[choice.selection.rows[0]]
    st.subheader("Review evidence")
    st.text(row["name"])
    st.text(row["next_step"])
    if row["feed_method"]:
        st.text(f"Feed method · {row['feed_method']}")
    if row["permission_required"]:
        st.warning("The recorded terms require separate permission.")
    if row["identity_note"]:
        st.text(row["identity_note"])
    if row["reason"] and row["reason"] != row["next_step"]:
        st.text(row["reason"])
    if row["busy"]:
        st.caption("A check is pending or in progress.")
    elif row["due_utc"]:
        st.caption(f"Next scheduled check · {local_time(row['due_utc'], zone)} · {zone}")
    info = row["review_details"]
    if row["review_outcome"]:
        st.caption(
            f"Website check · {local_time(row['reviewed_utc'], zone)} · {row['review_outcome'].replace('_', ' ')}"
        )
        st.text(info.get("title") or row["review_reason"])
        st.text(info.get("terms", "No terms check recorded"))
        if info.get("robots"):
            st.text(info["robots"])
    if route := row.get("route_check"):
        st.caption(
            f"Route review #{route['run_id']} · {local_time(route['checked_utc'], zone)} · "
            f"{route['outcome'].replace('_', ' ')}"
        )
        st.text(route["url"])
        if description := route["title"] or route["reason"]:
            st.text(description)
        if route["terms"]:
            st.text(route["terms"])
    for field, label in (
        ("source_evidence", "Identity evidence"),
        ("website", "Homepage"),
        ("feed", "Recorded feed"),
        ("careers_hint", "Careers link for review"),
    ):
        if website_host(row[field] or ""):
            st.link_button(label, row[field])
    if website_host(info.get("terms_url", "")):
        st.link_button("Read terms", info["terms_url"])
    if row["enabled"]:
        st.button(
            "Inspect source performance",
            on_click=st.session_state.update,
            args=({"advanced_tool": "Source performance", "performance-detail": row["id"]},),
        )
    else:
        st.caption(
            "Check the organisation, URL and public access terms separately. A homepage response alone cannot establish permission or a working feed."
        )
        st.button(
            "Review access and collection settings",
            on_click=st.session_state.update,
            args=(
                {
                    "advanced_tool": "Source onboarding",
                    "onboarding_view": "Publishers awaiting a route",
                    "registry-name": row["name"],
                },
            ),
        )
