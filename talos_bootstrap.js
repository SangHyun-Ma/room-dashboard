/* ============================================================
   Talos DB 부트스트랩 오버레이
   - API(/rooms, /issues, /issues/{id})에서 받아 window.__rc 상태를
     DB값으로 덮어쓴다(매트릭스/KPI/이슈리스트/긴급피드).
   - 3초 폴링으로 실시간 반영. fetch 실패 시 기존 baked 데모 유지(방어적).
   - 데일리 스태프 카드는 번들에 baked 되어 있어 이 오버레이 범위 밖.
   ============================================================ */
(function () {
  if (window.__talosDB) return;
  window.__talosDB = true;

  function digits(s) { return String(s == null ? "" : s).replace(/\D/g, ""); }
  function hhmm(iso) { var m = String(iso || "").match(/(\d{2}):(\d{2})/); return m ? (m[1] + ":" + m[2]) : ""; }
  function kindObj(k) { return k === "supply" ? { ko: "소모품", en: "Supplies" } : { ko: "시설", en: "Facility" }; }

  var _nameToBaked = { _built: false };
  function nameToBaked(name) {
    if (!_nameToBaked._built) {
      (window.STAFF || []).forEach(function (p) {
        if (p.name) { _nameToBaked[p.name.en] = p.id; _nameToBaked[p.name.ko] = p.id; }
      });
      _nameToBaked._built = true;
    }
    return _nameToBaked[name] || null;
  }
  function parseTs(s) { return s ? Date.parse(String(s).replace(" ", "T")) : undefined; }

  function mapRooms(list) {
    // /rooms 가 객실별 최신 task의 담당자·청소 시작/완료 시각을 함께 내려줌 → 전부 DB 기반으로 매핑.
    // (담당자: DB name_en → baked STAFF id, 컴포넌트가 STAFF.find(assignee) 로 이름을 찾음)
    return (list || []).map(function (r) {
      var id = String(r.id);
      var o = { id: id, status: r.status, type: r.type, floor: r.floor,
                inProgress: r.status === "cleaning",
                n: parseInt(id.slice(-2), 10) || 1,
                expected_mins: r.expected_mins };
      if (r.housekeeper) o.assignee = nameToBaked(r.housekeeper) || r.housekeeper;
      var sm = parseTs(r.started_at); if (sm) o.startMs = sm;   // 청소 시작시각(타이머·타임라인)
      var dm = parseTs(r.ended_at);   if (dm) o.doneMs = dm;    // 청소 완료시각
      return o;
    });
  }

  function mapTasks(list) {
    // DB 작업(/tasks) → 폰 배정 큐. 판매보류(hold: 미해결 이슈로 청소 불가)는 청소 큐에서 제외.
    var stMap = { in_progress: "progress", done: "done", assigned: "todo" };
    return (list || []).filter(function (t) { return t.task_status !== "hold"; }).map(function (t) {
      return { id: String(t.room_id), type: t.type, checkin: null, priority: null,
               state: stMap[t.task_status] || "todo", expected_mins: t.expected_mins };
    });
  }

  function mapIssue(d) {  // /issues/{id} 상세 → __rc 이슈 객체
    var summary = d.summary || d.short || "";
    return {
      id: "db-" + d.id, dbId: d.id, room: digits(d.room),
      text: { ko: summary, en: summary }, summary: summary, short: d.short || "",
      raws: (d.raws || []).map(function (x) { return { time: x.time || "", text: x.text || "" }; }),
      photos: (d.photos || []).map(function (p) {
        return { url: p.data_base64 ? ("data:" + (p.media_type || "image/jpeg") + ";base64," + p.data_base64) : "",
                 read: p.ai_read || "" };
      }),
      urgency: d.urgency, status: d.status,
      reporter: { ko: d.reporter || "", en: d.reporter || "" },
      time: hhmm(d.created_at), kind: kindObj(d.kind)
    };
  }

  function load() {
    Promise.all([
      fetch("/rooms").then(function (r) { return r.json(); }),
      fetch("/issues?status=all").then(function (r) { return r.json(); }),
      fetch("/tasks?housekeeper_id=hk-marcus").then(function (r) { return r.json(); })
    ]).then(function (res) {
      var rooms = mapRooms(res[0].rooms);
      var assigned = mapTasks((res[2] && res[2].tasks) || []);
      var list = (res[1] && res[1].issues) || [];
      return Promise.all(list.map(function (it) {
        return fetch("/issues/" + it.id).then(function (r) { return r.json(); }).then(mapIssue)
          .catch(function () {
            return mapIssue({ id: it.id, room: it.room, short: it.short, summary: it.short,
                              urgency: it.urgency, status: it.status, reporter: it.reporter,
                              created_at: it.created_at, raws: [], photos: [] });
          });
      })).then(function (issues) {
        var feed = issues.filter(function (x) { return x.urgency === "urgent" && x.status !== "resolved"; })
                         .map(function (x) { return { time: x.time, room: x.room, status: "확인" }; });
        try {
          window.__rc.set({
            rooms: rooms,
            issues: issues,
            rmInbox: issues.map(function (x) { return Object.assign({}, x); }),
            feed: feed,
            assigned: assigned
          });
        } catch (e) { console.error("[TalosDB] set", e); }
      });
    }).catch(function (e) { console.error("[TalosDB] load", e); /* baked 데모 유지 */ });
  }

  // ── 프론트 버튼 → 백엔드 영속화 훅 (조치 완료 / 취소) ─────────────────────────
  // 프론트 로컬 변경만으론 다음 폴링에 DB값으로 덮여 되돌아가므로, DB에 직접 반영 후 즉시 재조회한다.
  function issueDbId(issue) {
    if (!issue) return null;
    if (issue.dbId != null) return issue.dbId;
    var s = String(issue.id || "");
    return s.indexOf("db-") === 0 ? s.slice(3) : null;   // "db-12" → "12"
  }
  function post(url) {
    return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function () { load(); loadStaff(); })           // 객실/이슈/큐 + 담당자 통계(Daily) 모두 재동기화
      .catch(function (e) { console.error("[TalosDB] persist", url, e); });
  }
  // 청소 시작/완료는 task 단위 API라, 객실번호 → 오늘 Marcus의 task_id 를 즉석 조회해 호출
  function withTask(room, cb) {
    fetch("/tasks?housekeeper_id=hk-marcus").then(function (r) { return r.json(); }).then(function (d) {
      var t = (d.tasks || []).find(function (x) { return String(x.room_id) === String(room); });
      cb(t ? t.task_id : null);
    }).catch(function (e) { console.error("[TalosDB] tasks", e); cb(null); });
  }
  window.__persist = {
    resolve: function (issue) { var id = issueDbId(issue); if (id != null) post("/issues/" + id + "/resolve"); },
    reopen:  function (issue) { var id = issueDbId(issue); if (id != null) post("/issues/" + id + "/reopen"); },
    startClean:    function (room) { withTask(room, function (tid) { if (tid != null) post("/tasks/" + tid + "/start"); }); },
    completeClean: function (room) { withTask(room, function (tid) { if (tid != null) post("/tasks/" + tid + "/complete"); }); }
  };

  // ── 데일리/담당자 통계: 전역 staffStats 를 DB(/housekeepers) 값으로 오버라이드 ──
  // Daily 카드·데일리합계·StaffPanel 이 모두 window.staffStats(s,id) 를 읽으므로,
  // 이 전역만 갈아끼우면 baked 계산 대신 DB 실값이 나온다.
  // baked STAFF id(hk-kim…) ↔ DB id(hk-marcus…) 는 이름(name_en)으로 매핑.
  var _dbStaff = {};      // dbId -> {done,assigned,avg,sla,issues,current,working,timeline}
  var _bakedToDb = {};    // 'hk-kim' -> 'hk-marcus'
  function installStaffStats() {
    window.staffStats = function (s, bakedId) {
      return _dbStaff[_bakedToDb[bakedId] || bakedId] ||
             { done: 0, assigned: 0, avg: 0, sla: 100, issues: 0, working: false, current: null, timeline: [] };
    };
  }
  function loadStaff() {
    fetch("/housekeepers").then(function (r) { return r.json(); }).then(function (d) {
      var staff = d.staff || [];
      (window.STAFF || []).forEach(function (p) {
        var nm = p.name && (p.name.en || p.name.ko);
        var hit = staff.find(function (s) { return s.name === nm; });
        if (hit) {
          _bakedToDb[p.id] = hit.id;
          if (hit.zone) p.zone = { ko: hit.zone, en: hit.zone };   // 구역(담당 층)도 DB(실제 작업 층)값으로
        }
      });
      staff.forEach(function (s) {
        _dbStaff[s.id] = { done: s.completed, assigned: s.assigned, avg: s.avg_mins || 0,
                           sla: s.sla, issues: s.issue_count, current: s.current_room,
                           working: s.current_status === "cleaning" || !!s.current_room, timeline: [] };
      });
      installStaffStats();
      try { window.__rc.set({ _dbStaffTick: Date.now() }); } catch (e) {}   // Daily 재렌더 유도
      staff.forEach(function (s) {   // 담당자별 상세 타임라인 (StaffPanel)
        fetch("/housekeepers/" + s.id).then(function (r) { return r.json(); }).then(function (dd) {
          var st = _dbStaff[s.id]; if (!st) return;
          st.timeline = (dd.rooms || []).map(function (rm) {
            return { room: rm.room_id, type: rm.type, mins: rm.mins || 0, active: rm.status === "in_progress" };
          });
          if (dd.avg_mins != null) st.avg = dd.avg_mins;
          if (dd.sla != null) st.sla = dd.sla;
          if (dd.issue_count != null) st.issues = dd.issue_count;
        }).catch(function () {});
      });
    }).catch(function (e) { console.error("[TalosDB] housekeepers", e); });
  }

  // ── 폴링 없음: 마운트될 때 DB 스냅샷을 '1회'만 채운다 ─────────────────────────
  // 폰·대시보드가 같은 React 상태라 화면 간 동기화는 네트워크 없이 이미 된다.
  // 주기 폴링은 그 사이의 모든 프론트 변경(타이머·조치·청소상태)을 덮어써 문제였으므로 제거.
  // 앱이 documentElement.replaceWith 로 재마운트되므로(set 함수가 새로 생성됨),
  // set 교체를 감지해 '각 인스턴스에 1회씩'만 하이드레이션하고, 부팅 안정화 후 감시를 끈다.
  var lastSet = null;
  var iv = setInterval(function () {
    if (window.__rc && window.__rc.set && window.__rc.get && window.__rc.set !== lastSet) {
      lastSet = window.__rc.set;
      load();
      installStaffStats();   // 이미 받아둔 _dbStaff 로 즉시 재오버라이드(리마운트 대비)
      loadStaff();           // 최신 담당자 통계 다시 받기
      console.log("[TalosDB] 하이드레이션(1회, 폴링 없음)");
    }
  }, 150);
  setTimeout(function () { clearInterval(iv); }, 4000);   // 더블 마운트 흡수 후 감시 종료
})();
