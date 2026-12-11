import os, re, json, secrets, io
from functools import wraps
from datetime import timedelta, date
from flask import Flask, request, session, redirect, render_template, jsonify, abort, send_file, Response, flash, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash
from core import *
import audit as A, perf as P, csv

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("BASE_URL", "").startswith("https")
def _secret():
    if os.environ.get("SECRET_KEY"): return os.environ["SECRET_KEY"]
    p = DB_PATH + ".secret"
    if not os.path.exists(p): open(p, "w").write(secrets.token_hex(32))
    return open(p).read().strip()
app.secret_key = _secret()
app.teardown_appcontext(close_db)
app.jinja_env.filters["fmt"] = fmt
app.jinja_env.globals.update(SERVICES=SERVICES, LAYERS=LAYERS, STATUS_LABEL=STATUS_LABEL, EVENT_KINDS=EVENT_KINDS, SOURCE_LABEL=SOURCE_LABEL,
    CHANNEL_URL=CHANNEL_URL, title=title, csrf=lambda: session.setdefault("csrf", secrets.token_hex(16)), PILOT=os.environ.get("PILOT_BANNER", "1") == "1")

def init_db():
    db().executescript(SCHEMA); db().commit()
    for t in ("incidents", "reports"):
        try: db().execute(f"alter table {t} add column stand text default ''"); db().commit()
        except Exception: pass
    if not one("select 1 from staff"):
        pw = os.environ.get("STAFF_PASSWORD") or secrets.token_urlsafe(9)
        ex("insert into staff(username,pw,name,role) values(?,?,?,?)", (os.environ.get("STAFF_USER", "councillor"), generate_password_hash(pw), "Ward Councillor", "admin"))
        if not os.environ.get("STAFF_PASSWORD"): print("INITIAL STAFF PASSWORD:", pw, flush=True)
    if not one("select 1 from groups"):
        for n, sv, ar in [("City Power WhatsApp group (placeholder - replace with real group name)", "electricity", ""), ("Johannesburg Water WhatsApp group (placeholder)", "water", ""),
                          ("JRA roads and stormwater WhatsApp group (placeholder)", "pothole", ""), ("Pikitup WhatsApp group (placeholder)", "refuse", "")]:
            ex("insert into groups(name,service,area,notes) values(?,?,?,?)", (n, sv, ar, "Pilot placeholder. Rename to your existing group."))
    if not one("select 1 from activities"):
        ex("insert into activities(public_id,kind,title,asked_by,influence,body,status,published,created_at) values(?,?,?,?,?,?,?,?,?)",
           ("ask", "ask", "Ask the councillor", "Ward 81 councillor's office", "Your question can be raised at the next ward meeting or taken up with the City.", "Send a question. Individual questions stay private; the ward team publishes answers and outcomes here.", "open", 1, iso()))
@app.context_processor
def inject():
    try: return dict(SUBURBS=suburbs(), WARD_WA=ward_wa(), SCORECARD=get_setting("scorecard_public", "0") == "1")
    except Exception: return dict(SUBURBS=[], WARD_WA="", SCORECARD=False)
with app.app_context(): init_db()

# ---------- gate / auth ----------
OPEN = ("/static/", "/gate", "/manifest.json", "/sw.js", "/internal/", "/healthz")
@app.before_request
def gate():
    code = os.environ.get("PILOT_CODE", "")
    k = request.args.get("k")
    if code and k and secrets.compare_digest(k, code): session["pilot"] = 1
    if code and not session.get("pilot") and not request.path.startswith(OPEN): return redirect("/gate")
    if request.method == "POST" and request.path.startswith("/staff") and request.path != "/staff/login":
        if not secrets.compare_digest(request.form.get("_csrf", ""), session.get("csrf", "x")): abort(400)

def staff_required(f):
    @wraps(f)
    def w(*a, **k):
        if not session.get("staff"): return redirect("/staff/login")
        return f(*a, **k)
    return w
def me(): return session.get("name") or "staff"

@app.route("/gate", methods=["GET", "POST"])
def gate_page():
    if request.method == "POST" and secrets.compare_digest(request.form.get("code", ""), os.environ.get("PILOT_CODE", "x")):
        session["pilot"] = 1; return redirect("/")
    return render_template("gate.html")
@app.route("/healthz")
def healthz(): return "ok"
@app.route("/internal/tick")
def internal_tick():
    if not os.environ.get("CRON_KEY") or request.args.get("key") != os.environ["CRON_KEY"]: abort(403)
    return jsonify(sent=tick())

# ---------- PWA ----------
@app.route("/manifest.json")
def manifest():
    return jsonify(name="Ward 81 Civic Platform", short_name="Ward 81", start_url="/", display="standalone", background_color="#ffffff", theme_color="#1f4e5f",
        icons=[{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"}, {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"}])
@app.route("/sw.js")
def sw(): return Response(open(os.path.join(BASE, "static", "sw.js")).read(), mimetype="application/javascript")

# ---------- resident pages ----------
@app.route("/")
def home():
    latest = q("select * from incidents where published=1 and grouped_into is null order by coalesce(published_at,created_at) desc limit 3")
    return render_template("home.html", latest=latest)

def inc_public(i):
    last = one("select * from events where incident_id=? and published=1 order by ts_event desc limit 1", (i["id"],))
    return dict(i=i, last=last, pinned=bool(i["loc_verified"] and i["lat"] is not None))

@app.route("/updates")
def updates():
    qs, sv, stt = request.args.get("q", "").strip(), request.args.get("service", ""), request.args.get("status", "")
    rows = [inc_public(i) for i in q("select * from incidents where published=1 and grouped_into is null order by coalesce(published_at,created_at) desc")]
    def ok(r):
        i = r["i"]
        if qs and qs.lower() not in (i["street"] + " " + i["suburb"]).lower() and not one("select 1 from incident_streets where incident_id=? and lower(street) like ?", (i["id"], "%" + qs.lower() + "%")): return False
        if sv and i["service"] != sv: return False
        if stt == "open" and i["status"] == "resolved": return False
        if stt == "resolved" and i["status"] != "resolved": return False
        return True
    return render_template("updates.html", rows=[r for r in rows if ok(r)], qs=qs, sv=sv, stt=stt)

@app.route("/map")
def map_page(): return render_template("map.html", has_boundary=os.path.exists(os.path.join(BASE, "static", "ward81_boundary.geojson")))
@app.route("/api/pins")
def pins():
    out = []
    for i in q("select * from incidents where published=1 and grouped_into is null and loc_verified=1 and lat is not null"):
        last = one("select * from events where incident_id=? and published=1 order by ts_event desc limit 1", (i["id"],))
        out.append(dict(id=i["public_id"], title=title(i), layer=SERVICES[i["service"]]["layer"], service=SERVICES[i["service"]]["label"], status=i["status"], lat=i["lat"], lng=i["lng"],
                        update=(last["text"] if last else "No approved update yet"), when=fmt(last["ts_event"]) if last else "", source=SOURCE_LABEL.get(last["source"], "") if last else "", url="/i/" + i["public_id"]))
    return jsonify(out)

@app.route("/report")
def report_page(): return render_template("report.html", join=None)
@app.route("/mine")
def mine(): return render_template("mine.html")
@app.route("/api/inward")
def api_inward():
    try: return jsonify(inside=in_ward(float(request.args["lat"]), float(request.args["lng"])))
    except (ValueError, KeyError): return jsonify(inside=None)
@app.route("/scorecard")
def scorecard():
    if get_setting("scorecard_public", "0") != "1": abort(404)
    to = date.today().isoformat(); frm = (date.today() - timedelta(days=90)).isoformat()
    return render_template("scorecard.html", p=P.perf(frm, to, True), months=P.monthly(6, True))
@app.route("/api/match")
def api_match(): return jsonify(matches(request.args.get("service", ""), request.args.get("street", ""), request.args.get("suburb", "")))

def _submit(incident_id=None, base=None):
    d = dict(request.form.items())
    if base: d.update(base)
    try: token, inc_id, dup = create_report(d, request.files.get("photo"), incident_id=incident_id)
    except ValueError as e: return jsonify(ok=False, error=str(e)), 400
    inc = one("select * from incidents where id=?", (inc_id,))
    return jsonify(ok=True, token=token, track="/track/" + token, duplicate=dup, hazard=SERVICES[inc["service"]]["hazard"], entity=inc["entity"], published=bool(inc["published"]), public_id=inc["public_id"])
@app.route("/api/reports", methods=["POST"])
def api_reports(): return _submit()
@app.route("/api/incidents/<pid>/join", methods=["POST"])
def api_join(pid):
    i = resolve_chain(one("select * from incidents where public_id=? and published=1", (pid,)))
    if not i: abort(404)
    return _submit(i["id"], dict(service=i["service"], street=request.form.get("street") or i["street"], suburb=i["suburb"], description=request.form.get("description") or "I'm affected too."))

@app.route("/track/<token>")
def track(token):
    r = one("select * from reports where token=?", (token,))
    if not r: abort(404)
    i = one("select * from incidents where id=?", (r["incident_id"],))
    esc = one("select e.posted_at, g.name from escalations e left join groups g on g.id=e.group_id where e.incident_id=? and e.status='posted' order by e.posted_at limit 1", (i["id"],))
    events = q("select * from events where incident_id=? and published=1 order by ts_event", (i["id"],)) if i["published"] else []
    replies = q("select * from report_replies where report_id=? order by created_at desc limit 5", (r["id"],))
    return render_template("track.html", r=r, i=i, esc=esc, events=events, replies=replies, pid=resolve_chain(i)["public_id"])
@app.route("/track/<token>/reply", methods=["POST"])
def track_reply(token):
    r = one("select * from reports where token=?", (token,))
    if not r: abort(404)
    k = request.form.get("kind")
    if k in ("still", "resolved", "feedback"): reply(r, k, (request.form.get("text") or "")[:1000]); flash({"still": "Thanks. We have recorded that you are still affected and will check in again.", "resolved": "Thanks. We have recorded that this is resolved at your address.", "feedback": "Thanks. Your message has gone to the ward team."}[k])
    return redirect("/track/" + token)

@app.route("/i/<pid>")
def incident_public(pid):
    i = one("select * from incidents where public_id=?", (pid,))
    if not i: abort(404)
    i2 = resolve_chain(i)
    if i2["id"] != i["id"]: return redirect("/i/" + i2["public_id"])
    if not i["published"]: abort(404)
    sts = q("select * from incident_streets where incident_id=? order by street", (i["id"],))
    ev = q("select * from events where incident_id=? and published=1 order by ts_event", (i["id"],))
    return render_template("incident.html", i=i, sts=sts, ev=ev, pinned=bool(i["loc_verified"] and i["lat"] is not None), nreports=one("select count(*) c from reports where incident_id=?", (i["id"],))["c"])

@app.route("/say")
def say():
    return render_template("say.html", acts=q("select * from activities where published=1 order by case status when 'open' then 0 else 1 end, created_at desc"))
@app.route("/say/<pid>", methods=["GET", "POST"])
def activity(pid):
    a = one("select * from activities where public_id=? and published=1", (pid,))
    if not a: abort(404)
    if request.method == "POST" and a["status"] == "open" and (request.form.get("text") or "").strip():
        ex("insert into responses(activity_id,text,contact,created_at) values(?,?,?,?)", (a["id"], request.form["text"].strip()[:2000], norm_phone(request.form.get("contact")), iso()))
        flash("Thank you. Your input has been received. Individual responses stay private."); return redirect(f"/say/{pid}")
    return render_template("activity.html", a=a, ev=q("select * from events where activity_id=? and published=1 order by ts_event", (a["id"],)))
@app.route("/outcomes")
def outcomes():
    inc = [inc_public(i) for i in q("select * from incidents where published=1 and grouped_into is null order by coalesce(resolved_at,published_at) desc")]
    return render_template("outcomes.html", inc=inc, acts=q("select * from activities where published=1 and outcome!='' order by created_at desc"))
@app.route("/how")
def how(): return render_template("how.html")

# ---------- staff auth ----------
@app.route("/staff/login", methods=["GET", "POST"])
def staff_login():
    if request.method == "POST":
        u = one("select * from staff where username=?", (request.form.get("username", "").strip(),))
        if u and check_password_hash(u["pw"], request.form.get("password", "")):
            session.clear(); session["staff"] = u["id"]; session["name"] = u["name"]; session["csrf"] = secrets.token_hex(16); session["pilot"] = 1
            return redirect("/staff")
        flash("Wrong username or password.")
    return render_template("staff_login.html")
@app.route("/staff/logout")
def staff_logout(): session.clear(); return redirect("/")

# ---------- staff dashboard ----------
@app.route("/staff")
@staff_required
def dash():
    now = iso(); rows = []
    for i in q("select * from incidents where grouped_into is null and status!='resolved'"):
        esc = one("select e.posted_at, g.name from escalations e left join groups g on g.id=e.group_id where e.incident_id=? and e.status='posted' order by e.posted_at desc limit 1", (i["id"],))
        rep = one("select ts_event,text from events where incident_id=? and kind='entity_reply' order by ts_event desc limit 1", (i["id"],))
        state = "Needs escalation" if not esc else ("Waiting for entity reply" if (not rep or rep["ts_event"] < esc["posted_at"]) else "Entity replied")
        rows.append(dict(i=i, n=one("select count(*) c, min(created_at) f from reports where incident_id=?", (i["id"],)),
            sts=q("select * from incident_streets where incident_id=?", (i["id"],)),
            fb=one("select kind,text,created_at from report_replies where report_id in (select id from reports where incident_id=?) order by created_at desc limit 1", (i["id"],)),
            esc=esc, rep=rep, state=state, draft=one("select id from escalations where incident_id=? and status='draft' limit 1", (i["id"],)),
            chk=one("select min(next_checkin_at) m from reports where incident_id=? and status!='resolved' and optin=1 and paused=0", (i["id"],))["m"],
            overdue=bool(i["next_followup_at"] and i["next_followup_at"] < now)))
    rows.sort(key=lambda r: (not r["overdue"], r["state"] != "Needs escalation", r["i"]["next_followup_at"] or "9"))
    stats = dict(open=len(rows), overdue=sum(r["overdue"] for r in rows), needs=sum(r["state"] == "Needs escalation" for r in rows), waiting=sum(r["state"] == "Waiting for entity reply" for r in rows))
    return render_template("dash.html", rows=rows, stats=stats, resolved=q("select * from incidents where grouped_into is null and status='resolved' order by resolved_at desc limit 10"))

@app.route("/staff/incident/<int:iid>/quick", methods=["POST"])
@staff_required
def s_quick(iid):
    i = one("select * from incidents where id=?", (iid,)); kind = "followup" if request.form.get("kind") == "followup" else "escalation"
    if not one("select 1 from escalations where incident_id=? and status='draft' and kind=?", (iid, kind)):
        g = suggest_group(i)
        ex("insert into escalations(incident_id,group_id,kind,message,action,created_at,staff) values(?,?,?,?,?,?,?)", (iid, g["id"] if g else None, kind, build_escalation(i, kind, ""), "", iso(), me()))
    flash("Draft ready below with the suggested group. Check it, copy it into WhatsApp, then tap Mark as posted."); return redirect(f"/staff/incident/{iid}#drafts")

@app.route("/staff/performance")
@staff_required
def s_perf():
    to = request.args.get("to") or date.today().isoformat(); frm = request.args.get("frm") or (date.today() - timedelta(days=90)).isoformat()
    return render_template("performance.html", p=P.perf(frm, to, entity=request.args.get("entity", "")), months=P.monthly(6), frm=frm, to=to, ents=sorted({v["entity"] for v in SERVICES.values()}), sel=request.args.get("entity", ""))
@app.route("/staff/export.csv")
@staff_required
def s_export():
    to = request.args.get("to") or date.today().isoformat(); frm = request.args.get("frm") or (date.today() - timedelta(days=90)).isoformat()
    rows = P.perf(frm, to)["rows"]; b = io.StringIO(); w = csv.writer(b)
    w.writerow(["case", "service", "entity", "suburb", "streets", "first_reported", "status_at_end", "age_days_if_open", "hours_to_resolve", "resident_reports", "municipal_refs", "escalations", "followups", "hours_to_escalation", "hours_escalation_to_first_reply", "no_reply_by_cutoff", "recurring", "partial_restoration"])
    for x in rows: w.writerow([x["id"], x["service"], x["entity"], x["suburb"], x["streets"], fmt(x["first"]), x["st_end"], x["age_days"] if x["outstanding"] else "", x["duration"] if x["duration"] is not None else "", x["reports"], x["refs"], x["escalations"], x["followups"], x["esc_hours"] if x["esc_hours"] is not None else "", x["reply_hours"] if x["reply_hours"] is not None else "", "yes" if x["no_response"] else "", "yes" if x["recurring"] else "", "yes" if x["partial"] else ""])
    return Response("\ufeff" + b.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=ward81-cases-{frm}-to-{to}.csv"})

@app.route("/staff/settings", methods=["GET", "POST"])
@staff_required
def s_settings():
    if request.method == "POST":
        set_setting("suburbs", request.form.get("suburbs", "")); set_setting("scorecard_public", "1" if request.form.get("scorecard_public") else "0")
        n = norm_phone(request.form.get("ward_whatsapp"))
        if n: set_setting("ward_whatsapp", n)
        flash("Settings saved."); return redirect("/staff/settings")
    return render_template("settings.html", sub="\n".join(suburbs()), wa=ward_wa(), pub=get_setting("scorecard_public", "0") == "1")

@app.route("/staff/log", methods=["GET", "POST"])
@staff_required
def staff_log():
    if request.method == "POST":
        d = dict(request.form.items()); d["optin"] = d.get("optin", "")
        try: token, iid, dup = create_report(d, request.files.get("photo"), source=d.get("source", "staff"), logged_by=me())
        except ValueError as e: flash(str(e)); return render_template("log.html")
        flash("Report logged."); return redirect(f"/staff/incident/{iid}")
    return render_template("log.html")

@app.route("/staff/incident/<int:iid>")
@staff_required
def s_incident(iid):
    i = one("select * from incidents where id=?", (iid,))
    if not i: abort(404)
    if i["grouped_into"]: return redirect(f"/staff/incident/{i['grouped_into']}")
    return render_template("s_incident.html", i=i, reports=q("select * from reports where incident_id=? order by created_at", (iid,)), sts=q("select * from incident_streets where incident_id=? order by street", (iid,)),
        refs=q("select * from refs where incident_id=? order by street,id", (iid,)), events=q("select * from events where incident_id=? order by ts_event", (iid,)),
        sugg=suggest_group(i), escs=q("select e.*, g.name gname from escalations e left join groups g on g.id=e.group_id where e.incident_id=? order by e.created_at desc", (iid,)), groups=q("select * from groups order by name"),
        links=suggest_links(i), replies=q("select rr.*, r.street from report_replies rr join reports r on r.id=rr.report_id where r.incident_id=? order by rr.created_at desc limit 8", (iid,)),
        checkins=q("select c.*, r.street from checkins c join reports r on r.id=c.report_id where r.incident_id=? order by c.sent_at desc limit 8", (iid,)), others=q("select id,service,street,suburb from incidents where id!=? and grouped_into is null", (iid,)),
        wa=wa_update(i), splitfrom=i["split_from"])

def wa_update(i):
    last = one("select * from events where incident_id=? and published=1 order by ts_event desc limit 1", (i["id"],))
    st = {"open": "Open", "restored": "Entity reports restored", "resolved": "Resolved and verified"}.get(i["status"], i["status"])
    return f"Ward 81 update: {title(i)}\nStatus: {st}\n" + (f"Latest: {last['text']} ({fmt(last['ts_event'])}, {SOURCE_LABEL.get(last['source'], '')})\n" if last else "") + f"Full timeline: {os.environ.get('BASE_URL','').rstrip('/')}/i/{i['public_id']}"

_RING = None
def in_ward(lat, lng):
    global _RING
    p = os.path.join(BASE, "static", "ward81_boundary.geojson")
    if _RING is None:
        _RING = json.load(open(p))["features"][0]["geometry"]["coordinates"][0] if os.path.exists(p) else []
    if not _RING: return True
    inside = False; j = len(_RING) - 1
    for i in range(len(_RING)):
        xi, yi, xj, yj = _RING[i][0], _RING[i][1], _RING[j][0], _RING[j][1]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi: inside = not inside
        j = i
    return inside

def back(iid): return redirect(f"/staff/incident/{iid}")
@app.route("/staff/incident/<int:iid>/update", methods=["POST"])
@staff_required
def s_update(iid):
    f = request.form
    ex("update incidents set entity=?, priority_hours=?, quiet_override=?, followup_hours=?, next_action_owner=?, next_action_note=?, verified_info=?, next_followup_at=coalesce(?,next_followup_at), expected_by=coalesce(?,expected_by) where id=?",
       (f.get("entity") or "", 2 if f.get("priority_hours") == "2" else 3, 1 if f.get("quiet_override") else 0, int(f.get("followup_hours") or 24), f.get("owner", ""), f.get("note", ""), f.get("verified_info", ""),
        local_to_iso(f.get("next_followup")), local_to_iso(f.get("expected_by")), iid)); flash("Saved."); return back(iid)
@app.route("/staff/incident/<int:iid>/location", methods=["POST"])
@staff_required
def s_location(iid):
    f = request.form
    if not f.get("remove"):
        try:
            if not in_ward(float(f["lat"]), float(f["lng"])): flash("Warning: this point is outside the traced Ward 81 boundary. Check it before making it public.")
        except (ValueError, KeyError): pass
    if f.get("remove"): ex("update incidents set lat=null,lng=null,loc_verified=0,loc_note='' where id=?", (iid,)); flash("Public location removed. The incident stays in the list as 'Location not mapped yet'.")
    else:
        try: lat, lng = float(f["lat"]), float(f["lng"])
        except (ValueError, KeyError): flash("Enter a valid latitude and longitude."); return back(iid)
        stand = clean(f.get("stand", ""))[:20]
        ex("update incidents set lat=?,lng=?,loc_verified=?,loc_note=?,stand=? where id=?", (lat, lng, 1 if f.get("verified") else 0, f.get("note", ""), stand, iid))
        inc = one("select * from incidents where id=?", (iid,))
        if stand and f.get("verified"): save_stand(stand, inc["street"], inc["suburb"], lat, lng)
        flash("Location saved." + ("" if f.get("verified") else " It is not public until marked verified.") + (f" {stand} {inc['street']} is now in the stand register, so future reports there pin automatically." if stand and f.get("verified") else ""))
    return back(iid)
@app.route("/staff/incident/<int:iid>/street", methods=["POST"])
@staff_required
def s_street(iid):
    f = request.form
    if f.get("new"): add_street(iid, clean(f["new"]), "awaiting")
    if f.get("sid") and f.get("status") in STATUS_LABEL:
        s = one("select * from incident_streets where id=? and incident_id=?", (f["sid"], iid))
        if s:
            ex("update incident_streets set status=?, verified_at=?, verified_how=? where id=?", (f["status"], iso() if f["status"] == "restored" else None, f.get("how", "") if f["status"] == "restored" else None, s["id"]))
            if f["status"] == "restored" and s["status"] != "restored": on_street_restored(iid, s["street"])
            sts = [x["status"] for x in q("select status from incident_streets where incident_id=?", (iid,))]
            ex("update incidents set status=? where id=? and status!='resolved'", ("restored" if sts and all(x == "restored" for x in sts) else "open", iid))
    return back(iid)
@app.route("/staff/incident/<int:iid>/ref", methods=["POST"])
@staff_required
def s_ref(iid):
    f = request.form; i = one("select * from incidents where id=?", (iid,))
    if f.get("delete"): ex("delete from refs where id=? and incident_id=?", (f["delete"], iid))
    elif clean(f.get("ref_no")) and clean(f.get("street")):
        add_street(iid, clean(f["street"])); ex("insert into refs(incident_id,street,ref_no,entity,created_at) values(?,?,?,?,?)", (iid, clean(f["street"]), clean(f["ref_no"]), i["entity"], iso()))
    return back(iid)

def leak_check(iid, text):
    for r in q("select ref_no from refs where incident_id=?", (iid,)):
        if r["ref_no"] and r["ref_no"].lower() in text.lower(): return "This text contains a municipal reference number. Remove it before publishing."
    if re.search(r"(\+?27|0)[\s-]?\d{2}[\s-]?\d{3}[\s-]?\d{4}", text): return "This text looks like it contains a phone number. Remove it before publishing."
    return None

@app.route("/staff/incident/<int:iid>/event", methods=["POST"])
@staff_required
def s_event(iid):
    f = request.form
    if not (f.get("text") or "").strip(): flash("Write the public text first."); return back(iid)
    add_event(f.get("kind", "note"), f["text"].strip(), f.get("source", "ward_team"), incident_id=iid, ts_event=local_to_iso(f.get("when")), private_note=f.get("private_note", ""), estimate=f.get("estimate", ""), actor=me())
    flash("Saved as a draft. Preview it, then publish."); return back(iid)
@app.route("/staff/incident/<int:iid>/reply", methods=["POST"])
@staff_required
def s_entity_reply(iid):
    f = request.form
    add_event("entity_reply", f.get("text", "").strip() or "Entity replied.", "entity", incident_id=iid, ts_event=local_to_iso(f.get("when")), estimate=f.get("estimate", ""), private_note=f.get("private_note", ""), actor=me())
    if f.get("next_followup"): ex("update incidents set next_followup_at=? where id=?", (local_to_iso(f["next_followup"]), iid))
    flash("Entity reply recorded as a draft public entry. Preview and publish when ready."); return back(iid)
@app.route("/staff/event/<int:eid>/<act>", methods=["GET", "POST"])
@staff_required
def s_event_act(eid, act):
    e = one("select * from events where id=?", (eid,))
    if not e: abort(404)
    ret = f"/staff/incident/{e['incident_id']}" if e["incident_id"] else f"/staff/activity/{e['activity_id']}"
    if act == "preview": return render_template("preview.html", e=e, ret=ret)
    if act == "publish":
        bad = leak_check(e["incident_id"], e["text"] + " " + e["estimate"]) if e["incident_id"] else None
        if bad: flash(bad); return redirect(ret)
        ex("update events set published=1, published_at=? where id=?", (iso(), eid)); flash("Published.")
    if act == "delete" and not e["published"]: ex("delete from events where id=?", (eid,))
    if act == "unpublish": ex("update events set published=0 where id=?", (eid,))
    return redirect(ret)

@app.route("/staff/incident/<int:iid>/publish", methods=["POST"])
@staff_required
def s_publish(iid):
    i = one("select * from incidents where id=?", (iid,))
    if request.form.get("off"): ex("update incidents set published=0 where id=?", (iid,)); flash("Incident hidden from the public."); return back(iid)
    if not i["published"]:
        r = one("select count(*) c, min(created_at) f from reports where incident_id=?", (iid,))
        ex("update incidents set published=1, published_at=? where id=?", (iso(), iid))
        add_event("resident_reported", f"Residents first reported this on {fmt(r['f'])}. {r['c']} report(s) received so far.", "resident", incident_id=iid, ts_event=r["f"], actor=me(), published=1)
    flash("Incident is now public (without any household details)."); return back(iid)

@app.route("/staff/incident/<int:iid>/esc", methods=["POST"])
@staff_required
def s_esc_new(iid):
    f = request.form; i = one("select * from incidents where id=?", (iid,)); kind = "followup" if f.get("kind") == "followup" else "escalation"
    msg = build_escalation(i, kind, f.get("action", ""))
    ex("insert into escalations(incident_id,group_id,kind,message,action,created_at,staff) values(?,?,?,?,?,?,?)", (iid, f.get("group_id") or (suggest_group(i) or {"id": None})["id"], kind, msg, f.get("action", ""), iso(), me()))
    flash("Draft prepared. Edit it, copy it into the WhatsApp group, then mark it as posted."); return back(iid)
@app.route("/staff/esc/<int:eid>/save", methods=["POST"])
@staff_required
def s_esc_save(eid):
    e = one("select * from escalations where id=? and status='draft'", (eid,))
    if e: ex("update escalations set message=?, group_id=? where id=?", (request.form.get("message", e["message"]), request.form.get("group_id") or e["group_id"], eid)); flash("Draft saved.")
    return back(e["incident_id"] if e else 0)
@app.route("/staff/esc/<int:eid>/post", methods=["POST"])
@staff_required
def s_esc_post(eid):
    e = one("select * from escalations where id=? and status='draft'", (eid,))
    if not e: abort(404)
    f = request.form; posted = local_to_iso(f.get("posted_at")) or iso(); i = one("select * from incidents where id=?", (e["incident_id"],))
    g = one("select * from groups where id=?", (f.get("group_id") or e["group_id"] or 0,))
    if not g: flash("Choose the WhatsApp group it was posted to."); return back(i["id"])
    ex("update escalations set status='posted', posted_at=?, captured_at=?, message=?, group_id=?, refs_json=? where id=?", (posted, iso(), f.get("message") or e["message"], g["id"], json.dumps(street_refs(i["id"])), eid))
    nxt = iso(parse(posted) + timedelta(hours=i["followup_hours"]))
    ex("update incidents set next_followup_at=?, next_action_owner=?, next_action_note=? where id=?", (nxt, i["entity"], f"Awaiting a reply from {i['entity']}", i["id"]))
    unanswered = not one("select 1 from events where incident_id=? and kind='entity_reply' and ts_event>=?", (i["id"], posted))
    if e["kind"] == "followup": txt = f"Ward team followed up with {i['entity']} on {fmt(posted)} about streets still affected. " + ("No reply has been recorded yet." if unanswered else "")
    else: txt = f"Escalated to {i['entity']} on {fmt(posted)} (WhatsApp). Action requested: {e['action'] or 'attend and confirm a restoration time'}."
    add_event("followup" if e["kind"] == "followup" else "escalated", txt.strip(), "ward_team", incident_id=i["id"], ts_event=posted, actor=me(), escalation_id=eid)
    flash("Marked as posted. A draft public entry was created; preview and publish it when ready."); return back(i["id"])

@app.route("/staff/incident/<int:iid>/resolve", methods=["POST"])
@staff_required
def s_resolve(iid):
    how = clean(request.form.get("how"))
    if not how: flash("Record how this was verified (resident confirmation, site visit, entity confirmation)."); return back(iid)
    ex("update incidents set status='resolved', resolved_at=?, resolved_how=?, next_followup_at=null where id=?", (local_to_iso(request.form.get("when")) or iso(), how, iid))
    add_event("verified", f"Resolved. Verified by: {how}.", "ward_team", incident_id=iid, actor=me()); flash("Marked resolved. Check-ins have stopped."); return back(iid)
@app.route("/staff/incident/<int:iid>/reopen", methods=["POST"])
@staff_required
def s_reopen(iid):
    i = one("select * from incidents where id=?", (iid,))
    ex("update incidents set status='open', resolved_at=null, resolved_how=null, next_followup_at=? where id=?", (iso(utcnow() + timedelta(hours=i["priority_hours"])), iid))
    for r in q("select * from reports where incident_id=? and status!='resolved'", (iid,)): ex("update reports set next_checkin_at=?, paused=0, unanswered=0 where id=?", (next_due(i) if r["checkin_mode"] == "regular" else None, r["id"]))
    add_event("reopened", "Case reopened: the issue is still affecting residents.", "ward_team", incident_id=iid, actor=me()); flash("Reopened."); return back(iid)
@app.route("/staff/incident/<int:iid>/merge", methods=["POST"])
@staff_required
def s_merge(iid):
    o = one("select * from incidents where id=?", (request.form.get("other") or 0,))
    if o and o["id"] != iid: merge_incidents(o["id"], iid); add_event("note", f"Incident #{o['id']} grouped into this case; its history, references and links are preserved.", "ward_team", incident_id=iid, actor=me(), private_note="merge"); flash("Grouped. The old link still works.")
    return back(iid)
@app.route("/staff/incident/<int:iid>/split", methods=["POST"])
@staff_required
def s_split(iid):
    i = one("select * from incidents where id=?", (iid,)); st = clean(request.form.get("street"))
    if i and st and one("select count(*) c from incident_streets where incident_id=?", (iid,))["c"] > 1:
        n = split_street(i, st); flash(f"{st} split into its own case."); return back(n)
    flash("Choose a street, and keep at least one street on the original case."); return back(iid)
@app.route("/staff/incident/<int:iid>/testcheckin", methods=["POST"])
@staff_required
def s_test(iid):
    num = norm_phone(request.form.get("number")); r = one("select * from reports where incident_id=? order by id limit 1", (iid,))
    if not num or not one("select 1 from test_contacts where number=?", (num,)): flash("That number is not on the test recipient list (Staff > Test recipients).")
    elif r: send_checkin(r, request.form.get("kind", "routine"), force_to=num, tag="[TEST] "); flash("Test check-in sent to the test recipient (simulated unless a provider is connected).")
    return back(iid)
@app.route("/staff/photo/<fn>")
@staff_required
def s_photo(fn): return send_from_directory(UPLOAD_DIR, fn)

@app.route("/staff/groups", methods=["GET", "POST"])
@staff_required
def s_groups():
    f = request.form
    if request.method == "POST":
        if f.get("add_test"): n = norm_phone(f["add_test"]); n and ex("insert or ignore into test_contacts(number) values(?)", (n,))
        elif f.get("del_test"): ex("delete from test_contacts where number=?", (f["del_test"],))
        elif f.get("gid"): ex("update groups set name=?, service=?, area=?, notes=? where id=?", (f["name"], f["service"], f.get("area", ""), f.get("notes", ""), f["gid"]))
        elif f.get("name"): ex("insert into groups(name,service,area,notes) values(?,?,?,?)", (f["name"], f["service"], f.get("area", ""), f.get("notes", "")))
        return redirect("/staff/groups")
    return render_template("groups.html", groups=q("select * from groups order by name"), tests=q("select * from test_contacts"))

@app.route("/staff/activities", methods=["GET", "POST"])
@staff_required
def s_activities():
    f = request.form
    if request.method == "POST" and f.get("title"):
        i = ex("insert into activities(public_id,kind,title,asked_by,influence,closes_on,event_at,venue,body,status,created_at) values(?,?,?,?,?,?,?,?,?,?,?)",
               (secrets.token_urlsafe(4), f["kind"], f["title"], f.get("asked_by", "Ward 81 councillor's office"), f.get("influence", ""), f.get("closes_on", ""), f.get("event_at", ""), f.get("venue", ""), f.get("body", ""), "draft", iso()))
        return redirect(f"/staff/activity/{i}")
    return render_template("activities_staff.html", acts=q("select a.*, (select count(*) from responses r where r.activity_id=a.id) n from activities a order by created_at desc"))
@app.route("/staff/activity/<int:aid>", methods=["GET", "POST"])
@staff_required
def s_activity(aid):
    a = one("select * from activities where id=?", (aid,)); f = request.form
    if not a: abort(404)
    if request.method == "POST":
        if f.get("do") == "save": ex("update activities set title=?, asked_by=?, influence=?, closes_on=?, event_at=?, venue=?, body=?, outcome=? where id=?", (f["title"], f["asked_by"], f["influence"], f["closes_on"], f["event_at"], f["venue"], f["body"], f["outcome"], aid))
        elif f.get("do") == "publish": ex("update activities set published=1, status='open' where id=?", (aid,))
        elif f.get("do") == "close": ex("update activities set status='closed' where id=?", (aid,))
        elif f.get("do") == "event" and f.get("text"): add_event(f.get("kind", "note"), f["text"], f.get("source", "ward_team"), activity_id=aid, ts_event=local_to_iso(f.get("when")), actor=me())
        return redirect(f"/staff/activity/{aid}")
    return render_template("activity_staff.html", a=a, ev=q("select * from events where activity_id=? order by ts_event", (aid,)), resp=q("select * from responses where activity_id=? order by created_at desc", (aid,)))

@app.route("/staff/audit", methods=["GET", "POST"])
@staff_required
def s_audit():
    f = request.form if request.method == "POST" else request.args
    from datetime import date
    frm = f.get("frm") or date.today().replace(day=1).isoformat(); to = f.get("to") or date.today().isoformat()
    flt = dict(service=f.get("service", ""), entity=f.get("entity", ""), suburb=f.get("suburb", ""), street=f.get("street", ""), status=f.get("status", ""))
    ents = sorted({v["entity"] for v in SERVICES.values()}); narrative = f.get("narrative", ""); reqs = {e: f.get("req_" + e, "") for e in ents}
    a = A.audit_data(frm, to, **flt); act = f.get("action", "preview")
    if request.method == "POST" and act in ("pdf", "xlsx"):
        data = A.make_pdf(a, narrative, reqs) if act == "pdf" else A.make_xlsx(a, narrative, reqs)
        return send_file(io.BytesIO(data), as_attachment=True, download_name=f"ward81-audit-{frm}-to-{to}.{act}")
    if request.method == "POST" and act == "finalise":
        v = (one("select max(version) m from snapshots")["m"] or 0) + 1
        ex("insert into snapshots(version,params,narrative,pdf,xlsx,created_at,staff) values(?,?,?,?,?,?,?)", (v, json.dumps(dict(frm=frm, to=to, **flt, reqs=reqs)), narrative, A.make_pdf(a, narrative, reqs), A.make_xlsx(a, narrative, reqs), iso(), me()))
        flash(f"Saved as version {v}. This exact PDF and workbook can be retrieved later."); return redirect("/staff/audit")
    return render_template("audit.html", a=a, frm=frm, to=to, flt=flt, narrative=narrative, reqs=reqs, ents=ents, snaps=q("select id,version,params,created_at,staff from snapshots order by version desc"))
@app.route("/staff/audit/snap/<int:sid>/<kind>")
@staff_required
def s_snap(sid, kind):
    s = one("select * from snapshots where id=?", (sid,))
    if not s or kind not in ("pdf", "xlsx"): abort(404)
    return send_file(io.BytesIO(s[kind]), as_attachment=True, download_name=f"ward81-audit-v{s['version']}.{kind}")

def start_scheduler():
    import threading, time
    def loop():
        while True:
            time.sleep(60)
            try:
                with app.app_context(): tick()
            except Exception as e: print("tick error", e, flush=True)
    threading.Thread(target=loop, daemon=True).start()
if os.environ.get("RUN_SCHEDULER", "1") == "1" and not os.environ.get("TESTING"): start_scheduler()
