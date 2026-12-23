"""Start each successive version on a copy of the data the one before it wrote,
with no network, and compare as vps-deployd does. One container at a time."""
import json, subprocess, sys, time, uuid
import os
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
HERE = ROOT + "/deployd/internal/snapshot"
PIN = {}
for line in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "images.txt")):
    line = line.strip()
    PIN[line.split("@")[0]] = line
PY = PIN["library/python:3.13-alpine"]
EVERY = os.environ.get("EVERY", "2s")
TAG = "vendor-trial-" + uuid.uuid4().hex[:8]
def d(*a, ok=True, inp=None):
    r = subprocess.run(["docker", *a], capture_output=True, text=True, input=inp)
    if ok and r.returncode: sys.exit(f"docker {' '.join(a)[:200]}: {r.stderr[-400:]}")
    return r.stdout
def py(code, *vols, args=()):
    m = [x for v in vols for x in ("-v", v)]
    return d("run", "--rm", "-i", "--cpus", "1", "--network", "none", "-v", HERE + ":/t:ro", *m, PY, "python3", "-", *args, inp=code)
KEY = lambda n: [int(x) for x in n.lstrip("v").split(".")]
def ntfy(vol, image, net):
    return ["-e", "NTFY_BASE_URL=http://localhost", "-e", "NTFY_CACHE_FILE=/data/cache.db", "-e", "NTFY_AUTH_FILE=/data/user.db",
            "-e", "NTFY_ATTACHMENT_CACHE_DIR=/data/att", "-e", "NTFY_WEB_PUSH_FILE=/data/webpush.db", "--health-cmd", "wget -q --tries=1 http://localhost:80/v1/health -O - | grep -Eo '\"healthy\"\\s*:\\s*true' || exit 1",
            "--health-interval", EVERY, "-v", vol + ":/data", image, "serve"]
def kuma(vol, image, net):
    return ["-e", "UPTIME_KUMA_DB_TYPE=sqlite", "-v", vol + ":/app/data", image]
def start(app, vol, image, net):
    name = f"{TAG}-run"
    d("run", "-d", "--name", name, "--cpus", "1", "--memory", "1g", *(["--network", "none"] if not net else []), *app(vol, image, net))
    t = time.time()
    while time.time() - t < 420:
        s = json.loads(d("inspect", name))[0]["State"]
        if s["Health"]["Status"] == "healthy" and s["Running"]: return name, round(time.time() - t)
        if not s["Running"]: break
        time.sleep(1)
    log = d("logs", "--tail", "5", name); stop(name); return None, log[-300:]
def stop(name): d("stop", "-t", "20", name); d("rm", name)
SEED_NTFY = """
import sqlite3,time
db=sqlite3.connect('/v/cache.db'); now=int(time.time())
cols=[r[1:3] for r in db.execute('pragma table_info(messages)')]
row=db.execute('select * from messages limit 1').fetchone(); names=[c[0] for c in cols]
for i in range(400):
    x=dict(zip(names,row)); x['mid']='t%06d%04d'%(now%1000000,i); x['time']=now-AGE-i*60; x['expires']=x['time']+43200; x.pop('id',None)
    if 'sequence_id' in x: x['sequence_id']=x['mid']
    db.execute('insert into messages (%s) values (%s)'%(','.join(x),','.join('?'*len(x))),list(x.values()))
if AGE: db.execute('update messages set time=time-?, expires=? where time>?',(AGE,now-600,now-AGE))
db.commit(); print(db.execute('select count(*) from messages').fetchone()[0])
"""
SEED_KUMA = """
import sqlite3,time,datetime
db=sqlite3.connect('/v/kuma.db')
have=lambda t:[r[1] for r in db.execute('pragma table_info(%s)'%t)]
def add(t,**x):
    c=have(t); x={k:v for k,v in x.items() if k in c}
    db.execute('insert or ignore into %s (%s) values (%s)'%(t,','.join('"%s"'%k for k in x),','.join('?'*len(x))),list(x.values()))
if not db.execute('select count(*) from user').fetchone()[0]: add('user',id=1,username='a',password='x',active=1)
if not db.execute('select count(*) from monitor').fetchone()[0]:
    for m in (1,2): add('monitor',id=m,name='m%d'%m,active=0,user_id=1,interval=60,url='https://example.org',type='http',weight=2000,accepted_statuscodes_json='["200-299"]')
now=datetime.datetime.now(datetime.timezone.utc)
for i in range(600):
    add('heartbeat',important=int(i%50==0),monitor_id=1+i%2,status=1,msg='200 - OK',time=(now-datetime.timedelta(minutes=5*i)).strftime('%Y-%m-%d %H:%M:%S.000'),ping=20,duration=60)
db.commit(); print(db.execute('select count(*) from heartbeat').fetchone()[0])
"""
which, versions, age = sys.argv[1], sys.argv[2].split(","), int(sys.argv[3]) if len(sys.argv) > 3 else 0
app, repo, seed = (ntfy, "binwiederhier/ntfy", SEED_NTFY) if which == "ntfy" else (kuma, "louislam/uptime-kuma", SEED_KUMA)
live = TAG + "-live"; d("volume", "create", live)
name, t = start(app, live, PIN[f"{repo}:{versions[0]}"], True)
if not name: sys.exit("first version: " + t)
if which == "ntfy":
    d("exec", "-e", "NTFY_PASSWORD=pw123456", name, "ntfy", "user", "add", "--role=admin", "phil"); d("exec", name, "ntfy", "access", "everyone", "alerts", "write-only")
    d("exec", "-e", "NTFY_PASSWORD=x", name, "ntfy", "publish", "-u", "phil:pw123456", "http://localhost/alerts", "hello")
time.sleep(3); stop(name)
COPY = """import shutil,os
shutil.copytree('/a','/b',dirs_exist_ok=True,symlinks=True)
for r,ds,fs in os.walk('/a'):
  for x in ds+fs:
    p=os.path.join(r,x);s=os.lstat(p);os.lchown(p.replace('/a','/b',1),s.st_uid,s.st_gid)
s=os.stat('/a');os.chown('/b',s.st_uid,s.st_gid)"""
def attempt(version, label):
    """Run one version on a fresh copy of the live data, without a network."""
    copy = TAG + "-copy"; d("volume", "create", copy)
    py(COPY, live + ":/a:ro", copy + ":/b")
    name, t = start(app, copy, PIN[f"{repo}:{version}"], False)
    if not name:
        print(f"{label}: NOT READY without the network: {t}", flush=True); d("volume", "rm", copy); return False
    stop(name)
    out = eval(py("import subprocess,sys,os;os.makedirs('/tmp/s',exist_ok=True);r=subprocess.run([sys.executable,'-I','/t/data.py','compare','/a','/b','/tmp/s'],capture_output=True,text=True);print(repr((r.returncode,r.stdout,r.stderr)))", live + ":/a:ro", copy + ":/b:ro"))
    if out[0]: sys.exit(f"{label}: COMPARE FAILED {out[2][-300:]}")
    ch = json.loads(out[1]).get("changes") or []
    lost = [c for c in ch if c.get("before") and (c.get("gone") or not c.get("after")) and not c["table"].startswith("@files")]
    print(f"{label}: ready in {t}s, {'WOULD HOLD: ' + json.dumps(lost) if lost else 'goes ahead'}; all changes: {json.dumps(ch)[:3000]}", flush=True)
    return True
for prev, v in zip(versions, versions[1:]):
    n = py(seed.replace("AGE", str(age)), live + ":/v").strip()
    print(f"-- {n} rows before {prev} -> {v}", flush=True)
    if which == "ntfy" and attempt(prev, f"control {prev} on its own data"): d("volume", "rm", TAG + "-copy")
    if not attempt(v, f"{prev} -> {v}"): continue
    d("volume", "rm", live); d("volume", "create", live)
    py(COPY, TAG + "-copy:/a:ro", live + ":/b"); d("volume", "rm", TAG + "-copy")
    d("image", "rm", PIN[f"{repo}:{prev}"], ok=False)
d("volume", "rm", live)
