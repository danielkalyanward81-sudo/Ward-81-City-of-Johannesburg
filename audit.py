import io
from core import *

def hrs(a, b): return round((parse(b) - parse(a)).total_seconds() / 3600, 1)

def audit_data(frm, to, service="", entity="", suburb="", street="", status="", published_only=False):
    s, e = date_start(frm), date_end(to)
    rows = []
    for i in q("select * from incidents where grouped_into is null order by created_at"):
        if published_only and not i["published"]: continue
        if service and i["service"] != service: continue
        if entity and i["entity"] != entity: continue
        if suburb and suburb.lower() not in i["suburb"].lower(): continue
        sts = q("select * from incident_streets where incident_id=? order by street", (i["id"],))
        if street and not any(street.lower() in x["street"].lower() for x in sts) and street.lower() not in i["street"].lower(): continue
        first = one("select min(created_at) m from reports where incident_id=?", (i["id"],))["m"] or i["created_at"]
        if first > e: continue
        res = i["resolved_at"]
        res_in_scope = res if (res and res <= e) else None
        open_start = first < s and not (res and res < s)
        new_p = s <= first <= e
        if not (open_start or new_p): continue
        st_end = "Resolved" if res_in_scope else "Outstanding"
        if status and status.lower() != st_end.lower(): continue
        escs = q("select * from escalations where incident_id=? and status='posted' and posted_at<=? order by posted_at", (i["id"], e))
        first_esc = escs[0]["posted_at"] if escs else None
        replies = q("select * from events where incident_id=? and kind='entity_reply' and ts_event<=? order by ts_event", (i["id"], e))
        after = [r for r in replies if first_esc and r["ts_event"] >= first_esc]
        first_reply = after[0]["ts_event"] if after else None
        statuses = {x["status"] for x in sts}
        recurring = (one("select count(*) c from incidents where id!=? and grouped_into is null and service=? and lower(street)=lower(?)", (i["id"], i["service"], i["street"]))["c"] > 0) or bool(i["split_from"])
        rows.append(dict(id=i["id"], service=SERVICES[i["service"]]["label"], entity=i["entity"], suburb=i["suburb"],
            streets="; ".join(f"{x['street']} ({STATUS_LABEL[x['status']].lower()})" for x in sts),
            started=i["started_at"], first=first, open_start=open_start, new=new_p, resolved_in=bool(res and s <= res <= e),
            reopened=one("select count(*) c from events where incident_id=? and kind='reopened' and ts_event between ? and ?", (i["id"], s, e))["c"],
            outstanding=not res_in_scope, st_end=st_end, duration=hrs(i["started_at"], res) if res_in_scope else None,
            reports=one("select count(*) c from reports where incident_id=? and created_at<=?", (i["id"], e))["c"],
            reports_period=one("select count(*) c from reports where incident_id=? and created_at between ? and ?", (i["id"], s, e))["c"],
            refs=one("select count(*) c from refs where incident_id=? and created_at<=?", (i["id"], e))["c"],
            partial=("restored" in statuses and len(statuses) > 1), escalations=sum(1 for x in escs if x["kind"] == "escalation"),
            followups=sum(1 for x in escs if x["kind"] == "followup"), first_esc=first_esc, first_reply=first_reply,
            reply_hours=hrs(first_esc, first_reply) if first_reply else None, commitments=sum(1 for r in replies if r["estimate"]),
            no_response=bool(first_esc and not after), esc_hours=max(0, hrs(first, first_esc)) if first_esc else None, age_days=round(max(0, hrs(first, e)) / 24, 1), published=bool(i["published"]), recurring=recurring, how=i["resolved_how"] or ""))
    S = dict(open_start=sum(r["open_start"] for r in rows), new=sum(r["new"] for r in rows), resolved=sum(r["resolved_in"] for r in rows),
             reopened=sum(r["reopened"] for r in rows), outstanding=sum(r["outstanding"] for r in rows), incidents=len(rows),
             reports_total=sum(r["reports"] for r in rows), reports_period=sum(r["reports_period"] for r in rows), refs=sum(r["refs"] for r in rows),
             recurring=sum(r["recurring"] for r in rows), partial=sum(r["partial"] for r in rows), escalations=sum(r["escalations"] for r in rows),
             followups=sum(r["followups"] for r in rows), no_response=sum(r["no_response"] for r in rows), commitments=sum(r["commitments"] for r in rows),
             replied=sum(1 for r in rows if r["first_reply"]))
    S["reconciles"] = (S["open_start"] + S["new"] - S["resolved"] == S["outstanding"]) and S["incidents"] == len(rows) == sum(1 for r in rows)
    ev = []
    for r in rows:
        for x in q("select * from events where incident_id=? and ts_event<=? order by ts_event", (r["id"], e)):
            ev.append(dict(case=r["id"], kind=EVENT_KINDS.get(x["kind"], x["kind"]), source=SOURCE_LABEL.get(x["source"], x["source"]), happened=x["ts_event"], captured=x["ts_captured"], text=x["text"], estimate=x["estimate"]))
    return dict(rows=rows, S=S, events=ev, frm=frm, to=to)

SUMMARY = [("open_start", "Open at start"), ("new", "New incidents"), ("resolved", "Verified resolutions"), ("reopened", "Reopened"), ("outstanding", "Outstanding at end"),
           ("incidents", "Incidents in register"), ("reports_total", "Resident reports (to period end)"), ("reports_period", "Resident reports (in period)"), ("refs", "Municipal references"),
           ("recurring", "Recurring issues"), ("partial", "Partial restoration"), ("escalations", "Escalations posted"), ("followups", "Follow-ups posted"),
           ("replied", "Cases with a recorded reply"), ("commitments", "Commitments recorded"), ("no_response", "Escalated, no recorded reply by cut-off")]

def make_xlsx(a, narrative="", requests=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook(); ws = wb.active; ws.title = "Summary"; S = a["S"]
    ws.append(["Ward 81 service delivery audit"]); ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"Period: {a['frm']} to {a['to']} (Africa/Johannesburg). Redacted: no household details, phone numbers or private notes."]); ws.append([])
    for k, l in SUMMARY: ws.append([l, S[k]])
    ws.append(["Reconciliation (open at start + new - resolved = outstanding)", "OK" if S["reconciles"] else "MISMATCH"]); ws.append([])
    ws.append(["Narrative"]); ws.append([narrative])
    for ent, t in (requests or {}).items():
        if t: ws.append([f"Action requested from {ent}", t])
    ws.column_dimensions["A"].width = 60; ws.column_dimensions["B"].width = 40
    r = wb.create_sheet("Case register")
    r.append(["Case", "Service", "Entity", "Suburb", "Streets", "Event started", "First reported", "Status at end", "Duration (hours)", "Resident reports", "Municipal refs", "Escalations", "Follow-ups", "First escalation posted", "First recorded reply", "Hours to first reply", "Commitments", "No reply by cut-off", "Recurring", "Partial restoration", "Open at start", "New", "Reopened in period", "Verified how"])
    for x in a["rows"]:
        r.append([x["id"], x["service"], x["entity"], x["suburb"], x["streets"], fmt(x["started"]), fmt(x["first"]), x["st_end"], x["duration"] if x["duration"] is not None else "ongoing", x["reports"], x["refs"], x["escalations"], x["followups"],
                  fmt(x["first_esc"]), fmt(x["first_reply"]), x["reply_hours"] if x["reply_hours"] is not None else "", x["commitments"], "Yes" if x["no_response"] else "", "Yes" if x["recurring"] else "", "Yes" if x["partial"] else "", "Yes" if x["open_start"] else "", "Yes" if x["new"] else "", x["reopened"], x["how"]])
    h = wb.create_sheet("Event history"); h.append(["Case", "Type", "Source", "Happened (SAST)", "Captured (SAST)", "Description", "Entity estimate"])
    for x in a["events"]: h.append([x["case"], x["kind"], x["source"], fmt(x["happened"]), fmt(x["captured"]), x["text"], x["estimate"]])
    f = wb.create_sheet("References"); f.append(["Case", "Street", "Reference", "Entity"])
    for x in a["rows"]:
        for y in q("select * from refs where incident_id=? order by street,id", (x["id"],)): f.append([x["id"], y["street"], y["ref_no"], y["entity"]])
    for w in (r, h, f):
        for c in w[1]: c.font = Font(bold=True)
    b = io.BytesIO(); wb.save(b); return b.getvalue()

def make_pdf(a, narrative="", requests=None):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, PageBreak
    from xml.sax.saxutils import escape as E
    st = getSampleStyleSheet(); b = io.BytesIO(); S = a["S"]
    doc = SimpleDocTemplate(b, pagesize=landscape(A4), leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28)
    el = [Paragraph("Ward 81 service delivery audit", st["Title"]), Paragraph(f"Period: {a['frm']} to {a['to']} (Africa/Johannesburg time). Resident-reported and ward-team-recorded information. Private household details, phone numbers and private notes are redacted.", st["Normal"]), Spacer(1, 8)]
    if narrative: el += [Paragraph("Narrative", st["Heading2"]), Paragraph(E(narrative).replace("\n", "<br/>"), st["Normal"])]
    summ = [[l, S[k]] for k, l in SUMMARY] + [["Reconciles with register", "Yes" if S["reconciles"] else "NO"]]
    t = Table(summ, colWidths=[320, 160]); t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), .4, colors.grey), ("BACKGROUND", (0, 0), (0, -1), colors.whitesmoke), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
    el += [Paragraph("Summary", st["Heading2"]), t]
    rq = [(k, v) for k, v in (requests or {}).items() if v]
    if rq:
        el.append(Paragraph("Action requested", st["Heading2"]))
        for k, v in rq: el.append(Paragraph(f"<b>{E(k)}:</b> {E(v)}", st["Normal"]))
    cell = st["BodyText"]; cell.fontSize = 7; cell.leading = 8.5
    data = [["Case", "Service / entity", "Streets", "First reported", "Status at end", "Hours", "Esc.", "F-ups", "First reply", "Flags"]]
    for x in a["rows"]:
        flags = ", ".join([n for n, v in (("recurring", x["recurring"]), ("partial", x["partial"]), ("no reply", x["no_response"]), ("reopened", x["reopened"])) if v])
        data.append([x["id"], Paragraph(E(f"{x['service']} / {x['entity']}"), cell), Paragraph(E(x["streets"]), cell), fmt(x["first"]), x["st_end"], x["duration"] if x["duration"] is not None else "ongoing", x["escalations"], x["followups"], fmt(x["first_reply"]) or "none recorded", Paragraph(E(flags), cell)])
    t2 = Table(data, repeatRows=1, colWidths=[30, 110, 190, 80, 60, 40, 28, 34, 80, 90])
    t2.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), .3, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey), ("FONTSIZE", (0, 0), (-1, -1), 7), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    el += [PageBreak(), Paragraph("Case register", st["Heading2"]), t2, PageBreak(), Paragraph("Redacted event history", st["Heading2"])]
    d2 = [["Case", "Type", "Source", "Happened", "Captured", "Description"]] + [[x["case"], x["kind"], x["source"], fmt(x["happened"]), fmt(x["captured"]), Paragraph(E(x["text"] + (f" (estimate: {x['estimate']})" if x["estimate"] else "")), cell)] for x in a["events"]]
    t3 = Table(d2, repeatRows=1, colWidths=[30, 90, 80, 85, 85, 380]); t3.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), .3, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey), ("FONTSIZE", (0, 0), (-1, -1), 7), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    el.append(t3); doc.build(el); return b.getvalue()
