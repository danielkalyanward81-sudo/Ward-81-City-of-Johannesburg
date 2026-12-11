import statistics
from datetime import date, timedelta
from audit import audit_data
def med(v):
    v = [x for x in v if x is not None]; return round(statistics.median(v), 1) if v else None
def agg(rs, name):
    return dict(name=name, incidents=len(rs), resolved=sum(1 for r in rs if r["st_end"] == "Resolved"), outstanding=sum(r["outstanding"] for r in rs), reports=sum(r["reports"] for r in rs),
        escalated=sum(1 for r in rs if r["first_esc"]), med_to_esc=med(r["esc_hours"] for r in rs), replied=sum(1 for r in rs if r["first_reply"]), no_reply=sum(r["no_response"] for r in rs),
        med_reply=med(r["reply_hours"] for r in rs), med_resolve=med(r["duration"] for r in rs), oldest=max([r["age_days"] for r in rs if r["outstanding"]] or [0]), repeats=sum(1 for r in rs if r["recurring"]))
def group(rows, key): return [agg([r for r in rows if r[key] == k], k) for k in sorted({r[key] for r in rows})]
def perf(frm, to, published_only=False, **flt):
    a = audit_data(frm, to, published_only=published_only, **flt); rows = a["rows"]
    return dict(frm=frm, to=to, S=a["S"], overall=agg(rows, "All"), by_entity=group(rows, "entity"), by_service=group(rows, "service"), rows=rows)
def monthly(n=6, published_only=False):
    out = []; d = date.today().replace(day=1)
    for _ in range(n):
        nxt = (d + timedelta(days=32)).replace(day=1); end = nxt - timedelta(days=1)
        S = audit_data(d.isoformat(), end.isoformat(), published_only=published_only)["S"]
        out.append(dict(month=d.strftime("%b %Y"), new=S["new"], resolved=S["resolved"], outstanding=S["outstanding"]))
        d = (d - timedelta(days=1)).replace(day=1)
    return out[::-1]
