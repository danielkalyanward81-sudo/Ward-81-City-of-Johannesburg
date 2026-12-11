import os, sys, tempfile
d = tempfile.mkdtemp(); os.environ.update(DATABASE_PATH=d+"/s.db", UPLOAD_DIR=d+"/u", TESTING="1", STAFF_PASSWORD="x")
import app as W
c = W.app.test_client(); bad = []
for p in ["/","/updates","/map","/report","/mine","/say","/say/ask","/outcomes","/how","/manifest.json","/sw.js","/staff/login","/healthz","/gate"]:
    r = c.get(p); print(r.status_code, p); r.status_code != 200 and bad.append(p)
c.post("/staff/login", data=dict(username="councillor", password="x"))
c.post("/api/reports", data=dict(service="water", street="A St", suburb="Kew", description="d"))
for p in ["/staff","/staff/log","/staff/groups","/staff/activities","/staff/audit","/staff/incident/1","/staff/activity/1"]:
    r = c.get(p); print(r.status_code, p); r.status_code != 200 and bad.append(p)
print("BAD:", bad); sys.exit(1 if bad else 0)
