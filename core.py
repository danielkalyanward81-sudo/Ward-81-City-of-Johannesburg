import os, json, sqlite3, secrets, re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from flask import g

TZ = ZoneInfo("Africa/Johannesburg")
BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(BASE, "ward81.db"))
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(BASE, "uploads"))
os.makedirs(UPLOAD_DIR, exist_ok=True)
CHANNEL_URL = "https://whatsapp.com/channel/0029VbDeSKa6BIEZ0M4Uus2y"
QUIET = (21, 7)

def utcnow(): return datetime.now(timezone.utc)
def iso(dt=None): return (dt or utcnow()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def parse(s): return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
def local_to_iso(s):
    if not s: return None
    try: return iso(datetime.fromisoformat(s.strip()).replace(tzinfo=TZ))
    except ValueError: return None
def fmt(s): return parse(s).astimezone(TZ).strftime("%d %b %Y, %H:%M") if s else ""
def date_start(d): return iso(datetime.fromisoformat(d).replace(tzinfo=TZ))
def date_end(d): return iso(datetime.fromisoformat(d).replace(tzinfo=TZ) + timedelta(days=1) - timedelta(seconds=1))
def in_quiet(dt):
    h = dt.astimezone(TZ).hour
    return h >= QUIET[0] or h < QUIET[1]

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=30)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL"); g.db.execute("PRAGMA foreign_keys=ON")
    return g.db
def close_db(e=None):
    d = g.pop("db", None)
    if d: d.close()
def q(sql, a=()): return db().execute(sql, a).fetchall()
def one(sql, a=()): return db().execute(sql, a).fetchone()
def ex(sql, a=()):
    c = db().execute(sql, a); db().commit(); return c.lastrowid

SCHEMA = """
create table if not exists staff(id integer primary key, username text unique, pw text, name text, role text default 'staff');
create table if not exists incidents(id integer primary key, public_id text unique, service text, street text, suburb text,
 started_at text, created_at text, entity text, status text default 'open', published int default 0, published_at text,
 priority_hours int default 3, quiet_override int default 0, expected_by text, next_followup_at text, next_action_owner text default '',
 next_action_note text default '', followup_hours int default 24, verified_info text default '', lat real, lng real,
 loc_verified int default 0, loc_note text default '', stand text default '', grouped_into integer, split_from integer, resolved_at text, resolved_how text);
create table if not exists incident_streets(id integer primary key, incident_id integer, street text, status text default 'affected', verified_at text, verified_how text, unique(incident_id, street));
create table if not exists refs(id integer primary key, incident_id integer, street text, ref_no text, entity text, created_at text, orig_incident_id integer);
create table if not exists reports(id integer primary key, token text unique, idem text unique, incident_id integer, source text default 'app', service text,
 street text, suburb text, started_at text, description text, answers text, landmark text, photo text, contact text, optin int default 0, method text default 'whatsapp',
 status text default 'unconfirmed', unanswered int default 0, paused int default 0, next_checkin_at text, pending_kind text, created_at text, resolved_at text, lat real, lng real, logged_by text, checkin_mode text default 'regular', stand text default '');
create table if not exists report_replies(id integer primary key, report_id integer, kind text, text text, created_at text);
create table if not exists checkins(id integer primary key, report_id integer, kind text, sent_at text, channel text, simulated int, status text, body text);
create table if not exists groups(id integer primary key, name text, service text, area text, notes text);
create table if not exists escalations(id integer primary key, incident_id integer, group_id integer, kind text, message text, action text, status text default 'draft',
 posted_at text, captured_at text, refs_json text, created_at text, staff text);
create table if not exists activities(id integer primary key, public_id text unique, kind text, title text, asked_by text, influence text, closes_on text, event_at text,
 venue text, body text, outcome text default '', status text default 'draft', published int default 0, created_at text);
create table if not exists events(id integer primary key, incident_id integer, activity_id integer, kind text, ts_event text, ts_captured text, source text, text text,
 private_note text default '', estimate text default '', published int default 0, published_at text, actor text, escalation_id integer);
create table if not exists responses(id integer primary key, activity_id integer, text text, contact text, created_at text);
create table if not exists settings(key text primary key, value text);
create table if not exists stands(id integer primary key, skey text unique, stand text, street text, suburb text, lat real, lng real, created_at text);
create table if not exists test_contacts(id integer primary key, number text unique);
create table if not exists snapshots(id integer primary key, version integer, params text, narrative text, pdf blob, xlsx blob, created_at text, staff text);
"""

YNU = ["Yes", "No", "Unsure"]
SERVICES = {
 "electricity": dict(label="Electricity outage", entity="City Power", urgent=True, layer="electricity",
   hazard="Fallen, sparking or exposed cables are dangerous. Keep away and call emergency services.",
   qs=[("neighbours", "Are your neighbours also without power?", YNU), ("scope", "Is it the whole street or only your home?", ["Whole street", "Only my home", "Unsure"])]),
 "streetlight": dict(label="Streetlight fault", entity="City Power", urgent=False, layer="electricity", hazard="",
   qs=[("pole", "Is the light out, flickering or on all day?", ["Out", "Flickering", "On all day", "Unsure"]), ("pole_no", "Pole number, if you can see it", None)]),
 "water": dict(label="No water or low pressure", entity="Johannesburg Water", urgent=True, layer="water", hazard="",
   qs=[("neighbours", "Are your neighbours also without water?", YNU), ("kind", "No water or low pressure?", ["No water", "Low pressure", "Unsure"])]),
 "leak": dict(label="Leak or burst pipe", entity="Johannesburg Water", urgent=True, layer="water", hazard="",
   qs=[("flow", "How much water is escaping?", ["Trickle", "Steady flow", "Gushing", "Unsure"]), ("where", "Where is it? (road, pavement, property boundary)", None)]),
 "sewage": dict(label="Sewage overflow", entity="Johannesburg Water", urgent=True, layer="water",
   hazard="Sewage is a health risk. Keep children and pets away from the area.",
   qs=[("where", "Where is it overflowing? (manhole, drain, property)", None), ("reaching", "Is it reaching homes or a stream?", YNU)]),
 "stormwater": dict(label="Blocked drain or flooding", entity="Johannesburg Roads Agency", urgent=True, layer="stormwater",
   hazard="Do not walk or drive through flooded water. If people or property are in danger, call emergency services.",
   qs=[("pooling", "Where is the water pooling?", None), ("repeat", "Has this happened before at this spot?", YNU)]),
 "pothole": dict(label="Pothole or road damage", entity="Johannesburg Roads Agency", urgent=False, layer="roads",
   hazard="Large holes or sinkholes in the road are a danger. Warn others and report to the City.",
   qs=[("where", "Which intersection or lane is affected?", None), ("size", "Roughly how big is it?", ["Small", "Medium", "Large", "Unsure"])]),
 "refuse": dict(label="Missed refuse collection", entity="Pikitup", urgent=False, layer="refuse", hazard="",
   qs=[("due", "When was collection due?", None), ("others", "Did neighbours also get missed?", YNU)]),
}
LAYERS = {"electricity": "Electricity and streetlights", "water": "Water and sewerage", "stormwater": "Stormwater and flooding", "roads": "Roads and potholes", "refuse": "Refuse collection"}
RELATED = {("leak", "water"), ("water", "leak"), ("sewage", "stormwater"), ("stormwater", "sewage"), ("electricity", "streetlight"), ("streetlight", "electricity")}
STATUS_LABEL = {"affected": "Still affected", "awaiting": "Awaiting confirmation", "restored": "Confirmed restored"}
EVENT_KINDS = {"resident_reported": "Residents reported", "escalated": "Escalated", "followup": "Ward team followed up", "entity_reply": "Entity response",
 "restoration": "Restoration", "verified": "Verified", "reopened": "Reopened", "observation": "Ward team observation", "next_action": "Next action", "note": "Update", "raised": "Raised with the City", "response": "Response", "outcome": "Outcome"}
SOURCE_LABEL = {"resident": "Residents", "ward_team": "Ward 81 team", "entity": "Responsible entity"}

DEFAULT_SUBURBS = ["Lyndhurst", "Linksfield", "Corlett Gardens", "Lombardy East", "Lombardy West", "Rembrandt Park", "Highlands North", "Kew"]
def get_setting(k, default=""):
    r = one("select value from settings where key=?", (k,)); return r["value"] if r else default
def set_setting(k, v): ex("insert into settings(key,value) values(?,?) on conflict(key) do update set value=excluded.value", (k, v))
def suburbs(): return [s.strip() for s in get_setting("suburbs", "\n".join(DEFAULT_SUBURBS)).splitlines() if s.strip()]
def ward_wa(): return norm_phone(get_setting("ward_whatsapp", os.environ.get("WARD_WHATSAPP", "0624997891")))

def suggest_group(inc):
    best = None
    for g in q("select * from groups order by id"):
        if g["service"] not in SERVICES or SERVICES[g["service"]]["entity"] != inc["entity"] and g["service"] != inc["service"]: continue
        if g["service"] == inc["service"]: return g
        best = best or g
    return best or one("select * from groups order by id limit 1")

def norm_phone(s):
    d = re.sub(r"\D", "", s or "")
    if len(d) == 10 and d.startswith("0"): d = "27" + d[1:]
    return d if len(d) == 11 and d.startswith("27") else ""
def clean(s): return " ".join((s or "").split())
def title(i): return f"{SERVICES[i['service']]['label']} - {i['street']}, {i['suburb']}"
def hours_for(service): return 3 if SERVICES[service]["urgent"] else 48

def stand_key(stand, street, suburb):
    n = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())
    return n(stand) + "|" + n(street) + "|" + n(suburb) if n(stand) else ""
def apply_stand(inc_id, stand, street, suburb):
    """Pin the incident to a known stand from the register (staff-placed, so verified)."""
    k = stand_key(stand, street, suburb)
    if not k: return
    ex("update incidents set stand=? where id=? and coalesce(stand,'')=''", (stand, inc_id))
    s = one("select * from stands where skey=?", (k,))
    if s: ex("update incidents set lat=?,lng=?,loc_verified=1,loc_note=? where id=? and (lat is null or loc_verified=0)", (s["lat"], s["lng"], f"Stand register: {stand} {street}", inc_id))
def save_stand(stand, street, suburb, lat, lng):
    k = stand_key(stand, street, suburb)
    if k: ex("insert into stands(skey,stand,street,suburb,lat,lng,created_at) values(?,?,?,?,?,?,?) on conflict(skey) do update set lat=excluded.lat,lng=excluded.lng", (k, stand, street, suburb, lat, lng, iso()))

def create_incident(service, street, suburb, started_at):
    now = iso(); ph = hours_for(service)
    nf = iso(utcnow() + timedelta(hours=ph if ph <= 3 else 24))
    return ex("insert into incidents(public_id,service,street,suburb,started_at,created_at,entity,priority_hours,next_followup_at,next_action_owner,next_action_note) values(?,?,?,?,?,?,?,?,?,?,?)",
              (secrets.token_urlsafe(5), service, street, suburb, started_at, now, SERVICES[service]["entity"], ph, nf, "Ward 81 team", "Review and escalate"))

def add_street(incident_id, street, status="affected"):
    if not one("select 1 from incident_streets where incident_id=? and lower(street)=lower(?)", (incident_id, street)):
        ex("insert into incident_streets(incident_id,street,status) values(?,?,?)", (incident_id, street, status))

def next_due(inc, base=None):
    base = base or utcnow()
    if SERVICES[inc["service"]]["urgent"] or not inc["expected_by"] or inc["expected_by"] <= iso(base):
        return iso(base + timedelta(hours=inc["priority_hours"] if SERVICES[inc["service"]]["urgent"] else 48))
    return inc["expected_by"]

def create_report(d, photo=None, source="app", logged_by=None, incident_id=None):
    idem = clean(d.get("idem")) or secrets.token_hex(10)
    e = one("select token,incident_id from reports where idem=?", (idem,))
    if e: return e["token"], e["incident_id"], True
    service = d.get("service")
    if service not in SERVICES: raise ValueError("Please choose a service.")
    street, suburb, desc = clean(d.get("street")), clean(d.get("suburb")), (d.get("description") or "").strip()
    if len(street) < 2 or not suburb or not desc: raise ValueError("Street, suburb and a short description are needed.")
    started = local_to_iso(d.get("started")) or iso()
    contact = norm_phone(d.get("contact"))
    optin = 1 if contact and str(d.get("optin", "")).lower() in ("1", "on", "true", "yes") else 0
    mode = "changes" if d.get("checkin_mode") == "changes" else "regular"
    answers = {k[2:]: v for k, v in d.items() if k.startswith("q_") and v}
    inc_id = incident_id or create_incident(service, street, suburb, started)
    add_street(inc_id, street)
    stand = clean(d.get("stand"))[:20]
    apply_stand(inc_id, stand, street, suburb)
    inc = one("select * from incidents where id=?", (inc_id,))
    fn = ""
    if photo and photo.filename:
        ext = photo.filename.rsplit(".", 1)[-1].lower()
        if ext in ("jpg", "jpeg", "png", "webp"):
            fn = secrets.token_hex(8) + "." + ext; photo.save(os.path.join(UPLOAD_DIR, fn))
    token = secrets.token_urlsafe(9)
    try:
        ex("insert into reports(token,idem,incident_id,source,service,street,suburb,started_at,description,answers,landmark,photo,contact,optin,next_checkin_at,created_at,lat,lng,logged_by,checkin_mode,stand) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (token, idem, inc_id, source, service, street, suburb, started, desc, json.dumps(answers), clean(d.get("landmark")), fn, contact, optin, next_due(inc) if mode == "regular" else None, iso(),
            float(d["lat"]) if d.get("lat") else None, float(d["lng"]) if d.get("lng") else None, logged_by, mode, stand))
    except sqlite3.IntegrityError:
        e = one("select token,incident_id from reports where idem=?", (idem,)); return e["token"], e["incident_id"], True
    return token, inc_id, False

def resolve_chain(inc):
    while inc and inc["grouped_into"]: inc = one("select * from incidents where id=?", (inc["grouped_into"],))
    return inc

def matches(service, street, suburb):
    rows = q("select * from incidents where published=1 and grouped_into is null and status!='resolved' and service=? and (lower(street)=lower(?) or lower(suburb)=lower(?)) order by created_at desc limit 5", (service, clean(street), clean(suburb)))
    return [dict(public_id=r["public_id"], title=title(r), started=fmt(r["started_at"]), status=r["status"]) for r in rows]

def suggest_links(inc):
    out = []
    for o in q("select * from incidents where id!=? and grouped_into is null and status!='resolved' and lower(suburb)=lower(?)", (inc["id"], inc["suburb"])):
        gap = abs((parse(o["started_at"]) - parse(inc["started_at"])).total_seconds()) / 3600
        if gap <= 12 and (o["service"] == inc["service"] or (o["service"], inc["service"]) in RELATED):
            why = "Same service" if o["service"] == inc["service"] else f"{SERVICES[o['service']]['label']} and {SERVICES[inc['service']]['label']}"
            out.append(dict(id=o["id"], title=title(o), why=f"{why}, same suburb, started within {gap:.0f}h of each other"))
    return out

def provider_send(to, body):
    if os.environ.get("WHATSAPP_TOKEN"):
        raise NotImplementedError("WhatsApp provider is not connected in this build")
    return dict(simulated=1, status="simulated-sent", channel="whatsapp-simulated")

def track_url(token):
    k = os.environ.get("PILOT_CODE", "")
    return os.environ.get("BASE_URL", "").rstrip("/") + "/track/" + token + (f"?k={k}" if k else "")

def send_checkin(r, kind, force_to=None, tag=""):
    s = SERVICES[r["service"]]["label"].lower()
    if kind == "restoration":
        body = f"Ward 81 team: the City reports supply restored on {r['street']}. Is it resolved at your address? Reply here: {track_url(r['token'])}"
    else:
        body = f"Ward 81 team: checking in on your {s} report at {r['street']}. Are you still affected? Reply here: {track_url(r['token'])}"
    res = provider_send(force_to or r["contact"], body)
    body = ("[SIMULATED] " if res["simulated"] else "") + tag + body
    ex("insert into checkins(report_id,kind,sent_at,channel,simulated,status,body) values(?,?,?,?,?,?,?)", (r["id"], kind, iso(), res["channel"], res["simulated"], res["status"], body))

def tick():
    now = iso(); sent = 0
    rows = q("select r.*, i.quiet_override, i.status istatus, i.grouped_into gi from reports r join incidents i on i.id=r.incident_id where r.optin=1 and r.status!='resolved' and r.paused=0 and r.next_checkin_at is not null and r.next_checkin_at<=?", (now,))
    for r in rows:
        if r["gi"] or r["istatus"] == "resolved": continue
        if in_quiet(utcnow()) and not r["quiet_override"]: continue
        inc = one("select * from incidents where id=?", (r["incident_id"],))
        nxt = next_due(inc)
        c = db().execute("update reports set next_checkin_at=?, pending_kind=null where id=? and next_checkin_at=?", (nxt, r["id"], r["next_checkin_at"])); db().commit()
        if c.rowcount != 1: continue
        kind = r["pending_kind"] or "routine"
        send_checkin(r, kind); sent += 1
        if kind == "routine":
            un = r["unanswered"] + 1
            if un >= 2: ex("update reports set unanswered=?, paused=1, next_checkin_at=null where id=?", (un, r["id"]))
            else: ex("update reports set unanswered=? where id=?", (un, r["id"]))
    return sent

def on_street_restored(incident_id, street):
    for r in q("select * from reports where incident_id=? and lower(street)=lower(?) and optin=1 and status!='resolved'", (incident_id, street)):
        ex("update reports set pending_kind='restoration', next_checkin_at=?, paused=0 where id=?", (iso(), r["id"]))

def reply(report, kind, text=""):
    ex("insert into report_replies(report_id,kind,text,created_at) values(?,?,?,?)", (report["id"], kind, text, iso()))
    inc = one("select * from incidents where id=?", (report["incident_id"],))
    if kind == "still":
        ex("update reports set status='still_affected', unanswered=0, paused=0, next_checkin_at=? where id=?", (next_due(inc) if report["checkin_mode"] == "regular" else None, report["id"]))
    elif kind == "resolved":
        ex("update reports set status='resolved', resolved_at=?, next_checkin_at=null, pending_kind=null where id=?", (iso(), report["id"]))

def street_refs(incident_id):
    out = {}
    for r in q("select * from refs where incident_id=? order by id", (incident_id,)): out.setdefault(r["street"].lower(), []).append(r["ref_no"])
    return out

def build_escalation(inc, kind, action):
    sts = q("select * from incident_streets where incident_id=? order by street", (inc["id"],))
    refs = street_refs(inc["id"]); first = one("select min(created_at) m from reports where incident_id=?", (inc["id"],))["m"]
    n = one("select count(*) c from reports where incident_id=?", (inc["id"],))["c"]
    use = [s for s in sts if kind != "followup" or s["status"] != "restored"]
    if kind == "followup": use.sort(key=lambda s: (-len(refs.get(s["street"].lower(), [])), s["street"]))
    lines = []
    for s in use:
        rr = refs.get(s["street"].lower(), [])
        lines.append(f"- {s['street']}: {STATUS_LABEL[s['status']].lower()}. " + ("Refs: " + ", ".join(rr) if rr else "No reference yet."))
    head = f"Ward 81 {'follow-up' if kind == 'followup' else 'escalation'}: {SERVICES[inc['service']]['label']} ({inc['suburb']})\n"
    if kind == "followup":
        last = one("select posted_at from escalations where incident_id=? and status='posted' order by posted_at desc limit 1", (inc["id"],))
        head += (f"Following up on our message of {fmt(last['posted_at'])}. Still outstanding:\n" if last else "Still outstanding:\n")
    else:
        head += f"Started: {fmt(inc['started_at'])}. First reported to us: {fmt(first)}.\nStreets affected:\n"
    ver = (inc["verified_info"] or "").strip() or f"{n} resident report(s) received; not yet verified by the ward team."
    return head + ("\n".join(lines) or "- (no streets outstanding)") + f"\nVerified: {ver}\nAction requested: {action or 'Please attend and confirm a restoration time.'}\nPlease reply here with a reference and expected time."

def merge_incidents(src, dst):
    for t in ("reports", "escalations", "events"): ex(f"update {t} set incident_id=? where incident_id=?", (dst, src))
    ex("update refs set incident_id=?, orig_incident_id=coalesce(orig_incident_id,?) where incident_id=?", (dst, src, src))
    for s in q("select * from incident_streets where incident_id=?", (src,)):
        if not one("select 1 from incident_streets where incident_id=? and lower(street)=lower(?)", (dst, s["street"])): ex("update incident_streets set incident_id=? where id=?", (dst, s["id"]))
    ex("delete from incident_streets where incident_id=?", (src,))
    ex("update incidents set grouped_into=? where id=?", (dst, src))

def split_street(inc, street):
    new = ex("insert into incidents(public_id,service,street,suburb,started_at,created_at,entity,priority_hours,next_followup_at,next_action_owner,next_action_note,split_from,verified_info) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (secrets.token_urlsafe(5), inc["service"], street, inc["suburb"], inc["started_at"], iso(), inc["entity"], inc["priority_hours"], inc["next_followup_at"], "Ward 81 team", f"Split from earlier case (see incident #{inc['id']})", inc["id"], inc["verified_info"]))
    ex("update incident_streets set incident_id=? where incident_id=? and lower(street)=lower(?)", (new, inc["id"], street))
    ex("update refs set incident_id=?, orig_incident_id=? where incident_id=? and lower(street)=lower(?)", (new, inc["id"], inc["id"], street))
    ex("update reports set incident_id=? where incident_id=? and lower(street)=lower(?)", (new, inc["id"], street))
    return new

def add_event(kind, text, source="ward_team", incident_id=None, activity_id=None, ts_event=None, private_note="", estimate="", actor="", escalation_id=None, published=0):
    return ex("insert into events(incident_id,activity_id,kind,ts_event,ts_captured,source,text,private_note,estimate,published,published_at,actor,escalation_id) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (incident_id, activity_id, kind, ts_event or iso(), iso(), source, text, private_note, estimate, published, iso() if published else None, actor, escalation_id))
