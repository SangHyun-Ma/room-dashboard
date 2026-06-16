"""
Talos 라이브 서버 (DB 연동판)
- 정적 데모(Talos_live.html)를 서빙하고, HK 음성·사진 보고를 LLM(통합 에이전트)으로 처리.
- 모든 화면 데이터를 MariaDB(talos)에서 조회/갱신한다.  API 스펙: API_SPEC.md

실행:
    pip install -r requirements.txt
    set ANTHROPIC_API_KEY=sk-ant-...
    (선택) set TALOS_DB_HOST=... TALOS_DB_USER=... TALOS_DB_PASS=... TALOS_DB_NAME=talos
    uvicorn talos_server:app --port 8200 --reload
"""
import os, re, json
from contextlib import contextmanager
from typing import Optional
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import pymysql
import pymysql.cursors

DIR = os.path.dirname(os.path.abspath(__file__))
_LIVE = os.path.join(DIR, "Talos_live.html")
TALOS_HTML = _LIVE if os.path.exists(_LIVE) else os.path.join(DIR, "Talos 데모 v12 (작동원리 개념패널).html")
MODEL = "claude-haiku-4-5-20251001"          # 비전 지원, 속도 우선
DEMO_DATE = os.getenv("TALOS_DEMO_DATE", "2026-06-16")   # 시연 기준일(시드 날짜)

# ── DB 설정 (환경변수로 오버라이드 가능) ────────────────────────────────────────
DB_CFG = dict(
    host=os.getenv("TALOS_DB_HOST", ""),
    port=int(os.getenv("TALOS_DB_PORT", "3306")),
    user=os.getenv("TALOS_DB_USER", ""),
    password=os.getenv("TALOS_DB_PASS", ""),
    database=os.getenv("TALOS_DB_NAME", ""),
    charset="utf8mb4",
    autocommit=True,
    cursorclass=pymysql.cursors.DictCursor,
)

@contextmanager
def cursor():
    conn = pymysql.connect(**DB_CFG)
    try:
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    finally:
        conn.close()

def q(sql, args=()):
    with cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()

def q1(sql, args=()):
    with cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchone()

def dt(v):
    """datetime → 'YYYY-MM-DD HH:MM:SS' 문자열(없으면 None)."""
    return v.strftime("%Y-%m-%d %H:%M:%S") if v else None

def _now():
    return q1("SELECT NOW() AS n")["n"]

def digits(s):
    return re.sub(r"\D", "", str(s or ""))

# ── Anthropic 클라이언트 (lazy) ────────────────────────────────────────────────
_client = None
def client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic()
    return _client

# ── 통합 에이전트 프롬프트 (리스닝+인스펙션+디스패처 1회 호출) ──────────────────
COMBINED_SYS = """너는 호텔 하우스키핑 보고를 한 번에 처리하는 AI다. 메이드의 '새 보고'(음성 받아쓴 텍스트, 사진 가능)와 그 객실에 '이미 접수된 문제들'을 보고 JSON 하나만 출력한다.
{
  "room": "<객실번호 숫자>",
  "room_status": "<dirty|cleaning|ready|hold>",
  "has_issue": true,
  "duplicate": false,
  "review": false,
  "issue_text": "<이번 보고의 문제 한 줄, 없으면 \\"\\">",
  "short": "<대시보드용 15자 이내 요약, 없으면 \\"\\">",
  "summary": "<이 객실의 열린 문제(기존+이번)를 모두 합친 1~2문장 요약, 없으면 \\"\\">",
  "urgency": "<urgent|normal>",
  "kind": "<facility|supply>",
  "message": "<관리자/메이드용 한 문장>",
  "ai_read": "<사진이 있으면 하자 판독 1문장 + (위험도: 경미|보통|심각), 사진 없으면 \\"\\">"
}
판단(보고/사진의 사실만 사용, 지어내기 금지):
- 객실번호: 보고에 있으면 그 번호, 없으면 '현재 작업 객실'을 사용.
- review: 보고가 불명확하거나 객실 이슈와 무관(알아들을 수 없는 말, 의미 없는 잡담, 판단 불가)하면 true. 이때 has_issue=true, urgency="normal", issue_text/short/summary 모두 "확인 필요", room_status는 현재 상태 그대로(판매보류 금지), message="확인이 필요한 보고입니다". 명확한 실제 이슈면 review=false.
- duplicate: 이번 보고가 '이미 접수된 문제들' 중 하나와 사실상 같은 내용(같은 증상·같은 위치)이면 true. 새로운 문제면 false. 이미 접수된 문제가 없으면 false.
- summary: 이 객실의 열린 문제 전체를 종합한 요약. duplicate=true면 기존 문제들만 요약(새 항목 추가 금지). 여러 개면 모두 포함.
- 미해결 시설/비품 이슈가 있거나 사진상 판매 불가 하자가 있으면 → has_issue=true, room_status="hold".
- 이슈 없고 청소 완료면 → has_issue=false, room_status="ready", issue_text="", summary="".
- 청소 진행 중이면 → room_status="cleaning".
- 기존 이슈를 '수리/해결 완료'한 보고면 → has_issue=false, room_status="ready".
- kind: 설비·누수·파손·고장=facility / 수건·미니바·어메니티·소모품=supply.
- urgency: 누수·파손·깨짐(유리·창문·거울 등 다칠 위험)·안전·위생·전기/화재 위험이 하나라도 있으면 urgent. 단순 비품 부족이나 경미한 점검만이면 normal.
- short: 대시보드 칸용 15자 이내(예: "타일 균열·누수"). 여러 문제면 대표/최신 기준. has_issue=false면 "".
- ai_read: 사진이 있을 때만 하자 1문장과 위험도. 사진 없으면 "".
JSON 외 텍스트 금지."""

def parse_json(t):
    m = re.search(r"\{.*\}", t or "", re.DOTALL)
    try: return json.loads(m.group(0)) if m else {}
    except Exception: return {}

def call_agent(system, content):
    r = client().messages.create(model=MODEL, max_tokens=600, system=system,
                                 messages=[{"role": "user", "content": content}])
    return next((b.text for b in r.content if b.type == "text"), "")

# ── 페이지 캐시 (서빙 시 DB 부트스트랩 오버레이 주입) ──────────────────────────
_PAGE = None
_BOOTSTRAP = os.path.join(DIR, "talos_bootstrap.js")
def page_html():
    global _PAGE
    if _PAGE is None:
        html = open(TALOS_HTML, "r", encoding="utf-8", errors="replace").read()
        if os.path.exists(_BOOTSTRAP):
            js = open(_BOOTSTRAP, "r", encoding="utf-8").read()
            tag = "\n<script>\n" + js + "\n</script>\n"
            # 마지막 </body> 직전에 주입 (원본 파일은 수정하지 않음)
            idx = html.rfind("</body>")
            html = (html[:idx] + tag + html[idx:]) if idx != -1 else (html + tag)
        _PAGE = html
    return _PAGE

# ════════════════════════════════════════════════════════════════════════════════
app = FastAPI(title="Talos Live (DB)")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

NO_STORE = {"Cache-Control": "no-store"}

@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(page_html(), headers=NO_STORE)

@app.get("/health")
def health():
    try:
        q1("SELECT 1")
        return {"ok": True, "db": DB_CFG["database"], "demo_date": DEMO_DATE}
    except Exception as e:
        raise HTTPException(500, f"db error: {e}")

# ════════════════════════════════════════════════════════════════════════════════
# 📱 하우스키핑 탭
# ════════════════════════════════════════════════════════════════════════════════

@app.get("/tasks")
def list_tasks(housekeeper_id: str = "hk-marcus", date: Optional[str] = None,
               status: Optional[str] = None):
    d = date or DEMO_DATE
    hk = q1("SELECT id, name_en AS name FROM housekeepers WHERE id=%s AND is_deleted=0",
            (housekeeper_id,))
    if not hk:
        raise HTTPException(404, f"housekeeper {housekeeper_id} not found")
    sql = ("""SELECT t.id AS task_id, t.room_id, r.floor, r.type, r.status AS room_status,
                     t.status AS task_status, t.expected_mins, t.started_at, t.ended_at,
                     EXISTS(SELECT 1 FROM issues i WHERE i.task_id=t.id
                            AND i.status='open' AND i.is_deleted=0) AS has_open_issue
              FROM cleaning_tasks t JOIN rooms r ON r.id=t.room_id
              WHERE t.housekeeper_id=%s AND t.work_date=%s AND t.is_deleted=0""")
    args = [housekeeper_id, d]
    if status:
        sql += " AND t.status=%s"; args.append(status)
    sql += " ORDER BY t.id"
    rows = q(sql, args)
    for x in rows:
        x["started_at"] = dt(x["started_at"]); x["ended_at"] = dt(x["ended_at"])
        x["has_open_issue"] = bool(x["has_open_issue"])
    return JSONResponse({"housekeeper": hk, "date": d, "tasks": rows}, headers=NO_STORE)

class StartBody(BaseModel):
    started_at: Optional[str] = None

@app.post("/tasks/{task_id}/start")
def start_task(task_id: int, body: StartBody = StartBody()):
    t = q1("SELECT id, room_id, status FROM cleaning_tasks WHERE id=%s AND is_deleted=0", (task_id,))
    if not t:
        raise HTTPException(404, f"task {task_id} not found")
    if t["status"] == "done":
        raise HTTPException(400, "task already done")
    with cursor() as cur:
        cur.execute("""UPDATE cleaning_tasks SET status='in_progress',
                       started_at=COALESCE(%s, NOW()) WHERE id=%s""",
                    (body.started_at, task_id))
        cur.execute("UPDATE rooms SET status='cleaning' WHERE id=%s", (t["room_id"],))
        cur.execute("SELECT started_at FROM cleaning_tasks WHERE id=%s", (task_id,))
        started = cur.fetchone()["started_at"]
    return JSONResponse({"task_id": task_id, "room_id": t["room_id"],
                         "task_status": "in_progress", "room_status": "cleaning",
                         "started_at": dt(started)}, headers=NO_STORE)

class CompleteBody(BaseModel):
    ended_at: Optional[str] = None

@app.post("/tasks/{task_id}/complete")
def complete_task(task_id: int, body: CompleteBody = CompleteBody()):
    t = q1("SELECT id, room_id, started_at FROM cleaning_tasks WHERE id=%s AND is_deleted=0", (task_id,))
    if not t:
        raise HTTPException(404, f"task {task_id} not found")
    if not t["started_at"] and not body.ended_at:
        raise HTTPException(400, "task not started")
    open_cnt = q1("""SELECT COUNT(*) AS c FROM issues
                     WHERE task_id=%s AND status='open' AND is_deleted=0""", (task_id,))["c"]
    task_status = "hold" if open_cnt else "done"
    room_status = "hold" if open_cnt else "ready"
    with cursor() as cur:
        cur.execute("""UPDATE cleaning_tasks SET status=%s, ended_at=COALESCE(%s, NOW())
                       WHERE id=%s""", (task_status, body.ended_at, task_id))
        cur.execute("UPDATE rooms SET status=%s WHERE id=%s", (room_status, t["room_id"]))
        cur.execute("SELECT ended_at FROM cleaning_tasks WHERE id=%s", (task_id,))
        ended = cur.fetchone()["ended_at"]
    return JSONResponse({"task_id": task_id, "room_id": t["room_id"],
                         "task_status": task_status, "room_status": room_status,
                         "ended_at": dt(ended)}, headers=NO_STORE)

# ── 이슈 전송 (LLM 판독 + DB 저장) ─────────────────────────────────────────────
class Report(BaseModel):
    text: str = ""
    image_base64: Optional[str] = None
    image_media_type: Optional[str] = "image/jpeg"
    task_id: Optional[int] = None
    housekeeper_id: Optional[str] = "hk-marcus"
    room_hint: Optional[str] = None

def resolve_task(room, housekeeper_id):
    """현재 진행중 작업 → 같은 객실 오늘 작업 → 없으면 새 작업 생성."""
    t = q1("""SELECT id FROM cleaning_tasks WHERE room_id=%s AND work_date=%s
              AND is_deleted=0 ORDER BY (status='in_progress') DESC, id DESC LIMIT 1""",
           (room, DEMO_DATE))
    if t:
        return t["id"]
    with cursor() as cur:
        cur.execute("""INSERT INTO cleaning_tasks (room_id, housekeeper_id, work_date, status)
                       VALUES (%s,%s,%s,'in_progress')""",
                    (room, housekeeper_id or "hk-marcus", DEMO_DATE))
        return cur.lastrowid

@app.post("/report")
def report(r: Report):
    hint = digits(r.room_hint)
    report_text = (r.text or "").strip() or "(텍스트 없음, 사진만)"
    if not r.text and not r.image_base64:
        raise HTTPException(400, "text and image both empty")

    # 현재 객실의 기존 열린 이슈 원문(중복판단/요약 입력)
    existing = []
    if hint:
        rows = q("""SELECT i.raws FROM issues i JOIN cleaning_tasks t ON t.id=i.task_id
                    WHERE t.room_id=%s AND i.status='open' AND i.is_deleted=0""", (hint,))
        for row in rows:
            try:
                for raw in json.loads(row["raws"] or "[]"):
                    existing.append(raw.get("text") if isinstance(raw, dict) else raw)
            except Exception:
                pass

    user_text = (f"현재 작업 객실(보고에 번호 없으면 이걸 사용): {hint or '미상'}\n"
                 f"이 객실에 이미 접수된 문제들: {json.dumps(existing, ensure_ascii=False) if existing else '없음'}\n"
                 f"메이드 새 보고: {report_text}")
    if r.image_base64:
        content = [
            {"type": "image", "source": {"type": "base64",
             "media_type": r.image_media_type or "image/jpeg", "data": r.image_base64}},
            {"type": "text", "text": user_text},
        ]
    else:
        content = user_text

    try:
        out = parse_json(call_agent(COMBINED_SYS, content))
    except Exception as e:
        raise HTTPException(500, f"LLM 호출 실패: {e}")

    room = digits(out.get("room")) or hint
    out["room"] = room
    if not r.image_base64:
        out["ai_read"] = ""

    persisted = {"issue_id": None, "task_id": r.task_id, "photo_id": None}
    has_issue = bool(out.get("has_issue"))
    review = bool(out.get("review"))
    new_raw = {"text": report_text, "ai_read": out.get("ai_read", ""), "time": dt(_now())}

    if has_issue and room:
        task_id = r.task_id or resolve_task(room, r.housekeeper_id)
        persisted["task_id"] = task_id
        dup = q1("""SELECT i.id, i.raws FROM issues i JOIN cleaning_tasks t ON t.id=i.task_id
                    WHERE t.room_id=%s AND i.status='open' AND i.is_deleted=0
                    ORDER BY i.id DESC LIMIT 1""", (room,)) if out.get("duplicate") else None
        with cursor() as cur:
            if dup:  # 기존 이슈에 원문 누적 + 요약 갱신
                try: raws = json.loads(dup["raws"] or "[]")
                except Exception: raws = []
                raws.append(new_raw)
                cur.execute("""UPDATE issues SET raws=%s, summary=%s, short=%s, urgency=%s
                               WHERE id=%s""",
                            (json.dumps(raws, ensure_ascii=False),
                             out.get("summary", ""), out.get("short", ""),
                             out.get("urgency", "normal"), dup["id"]))
                persisted["issue_id"] = dup["id"]
            else:    # 신규 이슈
                cur.execute("""INSERT INTO issues (task_id, summary, short, status, urgency, kind, raws)
                               VALUES (%s,%s,%s,'open',%s,%s,%s)""",
                            (task_id, out.get("summary", ""), out.get("short", ""),
                             out.get("urgency", "normal"), out.get("kind"),
                             json.dumps([new_raw], ensure_ascii=False)))
                persisted["issue_id"] = cur.lastrowid
            # 사진 저장
            if r.image_base64:
                cur.execute("""INSERT INTO issue_photos (issue_id, data_base64, media_type, ai_read)
                               VALUES (%s,%s,%s,%s)""",
                            (persisted["issue_id"], r.image_base64,
                             r.image_media_type or "image/jpeg", out.get("ai_read", "")))
                persisted["photo_id"] = cur.lastrowid
            # 객실 상태: review가 아니면 hold
            if not review:
                cur.execute("UPDATE rooms SET status='hold' WHERE id=%s", (room,))

    out["persisted"] = persisted
    return JSONResponse(out, status_code=201, headers=NO_STORE)

# ════════════════════════════════════════════════════════════════════════════════
# 📱 객실관리자 / 🖥️ 관제 — 이슈 공용
# ════════════════════════════════════════════════════════════════════════════════

@app.get("/issues")
def list_issues(status: str = "open", urgency: Optional[str] = None,
                room: Optional[str] = None, limit: int = 50):
    sql = ("""SELECT i.id, t.room_id AS room, r.floor, i.short, i.kind, i.urgency, i.status,
                     h.name_en AS reporter, i.created_at,
                     (SELECT COUNT(*) FROM issue_photos p
                      WHERE p.issue_id=i.id AND p.is_deleted=0) AS photo_count
              FROM issues i
              JOIN cleaning_tasks t ON t.id=i.task_id
              JOIN rooms r ON r.id=t.room_id
              JOIN housekeepers h ON h.id=t.housekeeper_id
              WHERE i.is_deleted=0""")
    args = []
    if status != "all":
        sql += " AND i.status=%s"; args.append(status)
    if urgency:
        sql += " AND i.urgency=%s"; args.append(urgency)
    if room:
        sql += " AND t.room_id=%s"; args.append(digits(room))
    sql += " ORDER BY (i.urgency='urgent') DESC, i.created_at DESC LIMIT %s"
    args.append(int(limit))
    rows = q(sql, args)
    for x in rows:
        x["created_at"] = dt(x["created_at"]); x["photo_count"] = int(x["photo_count"])
    return JSONResponse({"issues": rows}, headers=NO_STORE)

@app.get("/issues/{issue_id}")
def issue_detail(issue_id: int):
    i = q1("""SELECT i.id, t.room_id AS room, r.floor, i.summary, i.short, i.status,
                     i.urgency, i.kind, h.name_en AS reporter, i.task_id,
                     i.raws, i.created_at, i.resolved_at
              FROM issues i
              JOIN cleaning_tasks t ON t.id=i.task_id
              JOIN rooms r ON r.id=t.room_id
              JOIN housekeepers h ON h.id=t.housekeeper_id
              WHERE i.id=%s AND i.is_deleted=0""", (issue_id,))
    if not i:
        raise HTTPException(404, f"issue {issue_id} not found")
    try: raws = json.loads(i["raws"] or "[]")
    except Exception: raws = []
    photos = q("""SELECT id, media_type, data_base64, ai_read FROM issue_photos
                  WHERE issue_id=%s AND is_deleted=0""", (issue_id,))
    i["raws"] = raws
    i["photos"] = photos
    i["created_at"] = dt(i["created_at"]); i["resolved_at"] = dt(i["resolved_at"])
    return JSONResponse(i, headers=NO_STORE)

class ResolveBody(BaseModel):
    resolved_at: Optional[str] = None
    memo: Optional[str] = None

@app.post("/issues/{issue_id}/resolve")
def resolve_issue(issue_id: int, body: ResolveBody = ResolveBody()):
    i = q1("""SELECT i.id, i.status, t.room_id FROM issues i
              JOIN cleaning_tasks t ON t.id=i.task_id
              WHERE i.id=%s AND i.is_deleted=0""", (issue_id,))
    if not i:
        raise HTTPException(404, f"issue {issue_id} not found")
    if i["status"] == "resolved":
        raise HTTPException(400, "issue already resolved")
    room = i["room_id"]
    with cursor() as cur:
        cur.execute("""UPDATE issues SET status='resolved', resolved_at=COALESCE(%s, NOW())
                       WHERE id=%s""", (body.resolved_at, issue_id))
        # 남은 열린 이슈 없고 객실이 hold면 → ready 복귀
        cur.execute("""SELECT COUNT(*) AS c FROM issues i JOIN cleaning_tasks t ON t.id=i.task_id
                       WHERE t.room_id=%s AND i.status='open' AND i.is_deleted=0""", (room,))
        remaining = cur.fetchone()["c"]
        if remaining == 0:
            cur.execute("SELECT status FROM rooms WHERE id=%s", (room,))
            if cur.fetchone()["status"] == "hold":
                cur.execute("UPDATE rooms SET status='ready' WHERE id=%s", (room,))
    room_status = q1("SELECT status FROM rooms WHERE id=%s", (room,))["status"]
    resolved_at = q1("SELECT resolved_at FROM issues WHERE id=%s", (issue_id,))["resolved_at"]
    return JSONResponse({"id": issue_id, "status": "resolved", "resolved_at": dt(resolved_at),
                         "room": room, "room_status": room_status}, headers=NO_STORE)

@app.post("/issues/{issue_id}/reopen")
def reopen_issue(issue_id: int):
    """조치 완료 취소 — 이슈를 다시 open 으로 되돌리고 객실을 판매보류로 복귀."""
    i = q1("""SELECT i.id, i.status, t.room_id FROM issues i
              JOIN cleaning_tasks t ON t.id=i.task_id
              WHERE i.id=%s AND i.is_deleted=0""", (issue_id,))
    if not i:
        raise HTTPException(404, f"issue {issue_id} not found")
    if i["status"] != "resolved":
        raise HTTPException(400, "issue is not resolved")
    room = i["room_id"]
    with cursor() as cur:
        cur.execute("UPDATE issues SET status='open', resolved_at=NULL WHERE id=%s", (issue_id,))
        cur.execute("UPDATE rooms SET status='hold' WHERE id=%s", (room,))   # 다시 열린 이슈 → 판매보류
    return JSONResponse({"id": issue_id, "status": "open", "room": room,
                         "room_status": "hold"}, headers=NO_STORE)

# ════════════════════════════════════════════════════════════════════════════════
# 🖥️ 관제 (메인 현황)
# ════════════════════════════════════════════════════════════════════════════════

@app.get("/dashboard")
def dashboard():
    counts = {r["status"]: r["c"] for r in
              q("SELECT status, COUNT(*) AS c FROM rooms WHERE is_deleted=0 GROUP BY status")}
    rooms = {k: counts.get(k, 0) for k in ("ready", "cleaning", "dirty", "hold")}
    urgent = q1("""SELECT COUNT(*) AS c FROM issues
                   WHERE status='open' AND urgency='urgent' AND is_deleted=0""")["c"]
    daily = q1("""SELECT SUM(status='done') AS completed, COUNT(*) AS assigned
                  FROM cleaning_tasks WHERE work_date=%s AND is_deleted=0""", (DEMO_DATE,))
    return JSONResponse({
        "as_of": dt(_now()),
        "rooms": rooms,
        "urgent_open": int(urgent),
        "daily": {"completed": int(daily["completed"] or 0), "assigned": int(daily["assigned"] or 0)},
    }, headers=NO_STORE)

@app.get("/rooms")
def list_rooms(floor: Optional[int] = None):
    sql = ("""SELECT r.id, r.floor, r.type, r.status,
                (SELECT h.name_en FROM cleaning_tasks t JOIN housekeepers h ON h.id=t.housekeeper_id
                 WHERE t.room_id=r.id AND t.work_date=%s AND t.is_deleted=0
                 ORDER BY t.id DESC LIMIT 1) AS housekeeper,
                (SELECT t.housekeeper_id FROM cleaning_tasks t
                 WHERE t.room_id=r.id AND t.work_date=%s AND t.is_deleted=0
                 ORDER BY t.id DESC LIMIT 1) AS housekeeper_id,
                (SELECT t.started_at FROM cleaning_tasks t
                 WHERE t.room_id=r.id AND t.work_date=%s AND t.is_deleted=0
                 ORDER BY t.id DESC LIMIT 1) AS started_at,
                (SELECT t.ended_at FROM cleaning_tasks t
                 WHERE t.room_id=r.id AND t.work_date=%s AND t.is_deleted=0
                 ORDER BY t.id DESC LIMIT 1) AS ended_at,
                (SELECT t.expected_mins FROM cleaning_tasks t
                 WHERE t.room_id=r.id AND t.work_date=%s AND t.is_deleted=0
                 ORDER BY t.id DESC LIMIT 1) AS expected_mins,
                (SELECT i.short FROM issues i JOIN cleaning_tasks t2 ON t2.id=i.task_id
                 WHERE t2.room_id=r.id AND i.status='open' AND i.is_deleted=0
                 ORDER BY (i.urgency='urgent') DESC, i.created_at DESC LIMIT 1) AS issue_short,
                EXISTS(SELECT 1 FROM issues i2 JOIN cleaning_tasks t3 ON t3.id=i2.task_id
                 WHERE t3.room_id=r.id AND i2.status='open' AND i2.urgency='urgent'
                 AND i2.is_deleted=0) AS urgent
              FROM rooms r WHERE r.is_deleted=0""")
    args = [DEMO_DATE, DEMO_DATE, DEMO_DATE, DEMO_DATE, DEMO_DATE]
    if floor is not None:
        sql += " AND r.floor=%s"; args.append(floor)
    sql += " ORDER BY r.id"
    rows = q(sql, args)
    for x in rows:
        x["urgent"] = bool(x["urgent"])
        x["started_at"] = dt(x["started_at"]); x["ended_at"] = dt(x["ended_at"])
    return JSONResponse({"floor": floor, "rooms": rows}, headers=NO_STORE)

@app.get("/rooms/{room_id}")
def room_detail(room_id: str):
    rid = digits(room_id) or room_id
    r = q1("SELECT id, floor, type, status FROM rooms WHERE id=%s AND is_deleted=0", (rid,))
    if not r:
        raise HTTPException(404, f"room {room_id} not found")
    task = q1("""SELECT t.id, t.expected_mins, t.started_at, t.ended_at, h.name_en AS housekeeper
                 FROM cleaning_tasks t JOIN housekeepers h ON h.id=t.housekeeper_id
                 WHERE t.room_id=%s AND t.work_date=%s AND t.is_deleted=0
                 ORDER BY t.id DESC LIMIT 1""", (rid, DEMO_DATE))
    timeline = []
    if task:
        if task["started_at"]: timeline.append({"label": "청소 시작", "time": dt(task["started_at"])})
        if task["ended_at"]:   timeline.append({"label": "청소 완료", "time": dt(task["ended_at"])})
    issues = q("""SELECT i.id, i.short, i.urgency, i.status FROM issues i
                  JOIN cleaning_tasks t ON t.id=i.task_id
                  WHERE t.room_id=%s AND i.is_deleted=0 ORDER BY i.id DESC""", (rid,))
    return JSONResponse({
        "id": r["id"], "floor": r["floor"], "type": r["type"], "status": r["status"],
        "housekeeper": task["housekeeper"] if task else None,
        "expected_mins": task["expected_mins"] if task else None,
        "timeline": timeline, "issues": issues,
    }, headers=NO_STORE)

def _zone(fmin, fmax):
    if fmin is None: return None
    return f"{fmin}F" if fmin == fmax else f"{fmin}~{fmax}F"

@app.get("/housekeepers")
def list_housekeepers(date: Optional[str] = None):
    d = date or DEMO_DATE
    summary = q1("""SELECT SUM(status='done') AS completed, COUNT(*) AS assigned
                    FROM cleaning_tasks WHERE work_date=%s AND is_deleted=0""", (d,))
    rows = q("""SELECT h.id, h.name_en AS name,
                  SUM(t.status='done') AS completed,
                  COUNT(t.id) AS assigned,
                  ROUND(AVG(CASE WHEN t.status='done' AND t.started_at IS NOT NULL
                       AND t.ended_at IS NOT NULL
                       THEN TIMESTAMPDIFF(MINUTE, t.started_at, t.ended_at) END)) AS avg_mins,
                  SUM(t.status='done' AND t.started_at IS NOT NULL AND t.ended_at IS NOT NULL
                      AND TIMESTAMPDIFF(MINUTE, t.started_at, t.ended_at) <= t.expected_mins) AS on_time,
                  MIN(r.floor) AS fmin, MAX(r.floor) AS fmax
                FROM housekeepers h
                LEFT JOIN cleaning_tasks t ON t.housekeeper_id=h.id AND t.work_date=%s
                     AND t.is_deleted=0
                LEFT JOIN rooms r ON r.id=t.room_id
                WHERE h.is_deleted=0
                GROUP BY h.id, h.name_en ORDER BY h.id""", (d,))
    staff = []
    for x in rows:
        completed = int(x["completed"] or 0)
        cur_room = q1("""SELECT room_id FROM cleaning_tasks WHERE housekeeper_id=%s
                         AND work_date=%s AND status='in_progress' AND is_deleted=0
                         ORDER BY id DESC LIMIT 1""", (x["id"], d))
        issue_cnt = q1("""SELECT COUNT(*) AS c FROM issues i JOIN cleaning_tasks t ON t.id=i.task_id
                          WHERE t.housekeeper_id=%s AND t.work_date=%s AND i.is_deleted=0""",
                       (x["id"], d))["c"]
        sla = round(int(x["on_time"] or 0) / completed * 100) if completed else 100
        staff.append({
            "id": x["id"], "name": x["name"], "zone": _zone(x["fmin"], x["fmax"]),
            "completed": completed, "assigned": int(x["assigned"] or 0),
            "avg_mins": int(x["avg_mins"]) if x["avg_mins"] is not None else None,
            "issue_count": int(issue_cnt), "sla": sla,
            "current_room": cur_room["room_id"] if cur_room else None,
            "current_status": "cleaning" if cur_room else "idle",
        })
    return JSONResponse({
        "date": d,
        "summary": {"completed": int(summary["completed"] or 0),
                    "assigned": int(summary["assigned"] or 0)},
        "staff": staff,
    }, headers=NO_STORE)

@app.get("/housekeepers/{housekeeper_id}")
def housekeeper_detail(housekeeper_id: str, date: Optional[str] = None):
    d = date or DEMO_DATE
    h = q1("SELECT id, name_en AS name FROM housekeepers WHERE id=%s AND is_deleted=0",
           (housekeeper_id,))
    if not h:
        raise HTTPException(404, f"housekeeper {housekeeper_id} not found")
    tasks = q("""SELECT t.room_id, r.type, t.status, t.expected_mins, t.started_at, t.ended_at
                 FROM cleaning_tasks t JOIN rooms r ON r.id=t.room_id
                 WHERE t.housekeeper_id=%s AND t.work_date=%s AND t.is_deleted=0
                 ORDER BY t.id""", (housekeeper_id, d))
    rooms, done, total_mins, on_time = [], 0, 0, 0
    for t in tasks:
        mins = None
        if t["started_at"] and t["ended_at"]:
            mins = int((t["ended_at"] - t["started_at"]).total_seconds() // 60)
        if t["status"] == "done":
            done += 1
            if mins is not None:
                total_mins += mins
                if t["expected_mins"] and mins <= t["expected_mins"]: on_time += 1
        rooms.append({"room_id": t["room_id"], "type": t["type"],
                      "mins": mins, "status": t["status"]})
    issue_cnt = q1("""SELECT COUNT(*) AS c FROM issues i JOIN cleaning_tasks t ON t.id=i.task_id
                      WHERE t.housekeeper_id=%s AND t.work_date=%s AND i.is_deleted=0""",
                   (housekeeper_id, d))["c"]
    return JSONResponse({
        "id": h["id"], "name": h["name"], "date": d,
        "completed": done,
        "avg_mins": round(total_mins / done) if done else None,
        "issue_count": int(issue_cnt),
        "sla": round(on_time / done * 100) if done else 100,
        "rooms": rooms,
    }, headers=NO_STORE)
