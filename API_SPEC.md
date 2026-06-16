# Talos HK 대시보드 — API 스펙 v1

> 호텔 하우스키핑 보고/관제 시스템. 핸드폰(현장앱: 하우스키핑/객실관리자 탭) + 관제 대시보드.
> 이 문서는 프론트/백엔드 LLM 생성 프롬프트에 그대로 첨부해 병렬 작업하는 용도.
> DB 스키마는 `DDL`(rooms / housekeepers / cleaning_tasks / issues / issue_photos) 참조.

---

## 0. 공통 규약 (Conventions)

### Base
- Base URL: `http://localhost:8200` (Replit 배포 시 해당 호스트)
- 모든 본문은 `JSON`. 시각은 ISO8601 또는 `YYYY-MM-DD HH:mm:ss` (KST 기준, 타임존 표기 생략).
- 데모 기준일: `2026-06-16`. 시연 고정 사용자: `hk-marcus` (Marcus).

### 공통 요청 헤더
```
Content-Type: application/json
Accept: application/json
```
- 인증 없음(해커톤). 하우스키퍼 식별은 `housekeeper_id` 파라미터로 전달(기본 `hk-marcus`).

### 공통 응답 헤더
```
Content-Type: application/json; charset=utf-8
Access-Control-Allow-Origin: *
Cache-Control: no-store
```

### HTTP 상태 코드 규칙
| 코드 | 의미 |
|---|---|
| 200 | 조회 성공 |
| 201 | 생성 성공 (이슈/보고 등) |
| 400 | 잘못된 요청(필수값 누락·잘못된 enum) |
| 404 | 리소스 없음(객실/이슈/작업 id 불일치) |
| 422 | 본문 검증 실패(타입 불일치) |
| 500 | 서버 오류(LLM 호출 실패 등) |

### 공통 에러 응답 본문
```json
{ "error": { "code": "NOT_FOUND", "message": "issue 999 not found" } }
```

### Enum 정의
| 필드 | 값 | 한글 라벨 |
|---|---|---|
| `room.status` | `dirty` / `cleaning` / `ready` / `hold` | 미청소 / 청소중 / 준비완료 / 판매보류 |
| `task.status` | `assigned` / `in_progress` / `done` / `hold` | 대기 / 진행중 / 완료 / 보류 |
| `issue.status` | `open` / `resolved` | 미조치 / 조치완료 |
| `urgency` | `urgent` / `normal` | 긴급 / 일반 |
| `kind` | `facility` / `supply` | 시설 / 비품 |

### 공통 동작 규칙
- 모든 조회는 `WHERE is_deleted = FALSE` 적용.
- 사용 가능한 층: `[3, 5, 7, 8, 9, 10]` (각 층 1~24호, 객실 id = `층+2자리`, 예 `820`,`1001`). 6F 확장 시 이 배열만 늘리면 됨.

---

## 📱 핸드폰 · 하우스키핑 탭

### 1. 배정된 청소 객실 목록 조회
하우스키퍼에게 오늘 배정된, 아직 끝나지 않은 청소 작업 목록.

- **Method / URL**: `GET /tasks`
- **Query Parameters**
  | 이름 | 타입 | 필수 | 기본 | 설명 |
  |---|---|---|---|---|
  | `housekeeper_id` | string | N | `hk-marcus` | 하우스키퍼 id |
  | `date` | string(YYYY-MM-DD) | N | 오늘 | 작업일 |
  | `status` | string | N | (전체) | `assigned`/`in_progress` 등 필터 |
- **Request Body**: 없음
- **Response 200**
```json
{
  "housekeeper": { "id": "hk-marcus", "name": "Marcus" },
  "date": "2026-06-16",
  "tasks": [
    { "task_id": 104, "room_id": "1001", "floor": 10, "type": "C3",
      "room_status": "cleaning", "task_status": "in_progress",
      "expected_mins": 45, "started_at": "2026-06-16 12:45:00", "ended_at": null,
      "has_open_issue": false },
    { "task_id": 106, "room_id": "1008", "floor": 10, "type": "C1",
      "room_status": "dirty", "task_status": "assigned",
      "expected_mins": 40, "started_at": null, "ended_at": null,
      "has_open_issue": false }
  ]
}
```
- **Errors**: 404(존재하지 않는 housekeeper_id)

---

### 2. 청소 시작
객실 상태 → `cleaning`, 작업 → `in_progress`, `started_at` 기록.

- **Method / URL**: `POST /tasks/{task_id}/start`
- **Path Parameters**: `task_id` (number)
- **Request Body**
```json
{ "started_at": "2026-06-16 13:10:00" }
```
> `started_at` 생략 시 서버 현재시각 사용.
- **Response 200**
```json
{
  "task_id": 106,
  "room_id": "1008",
  "task_status": "in_progress",
  "room_status": "cleaning",
  "started_at": "2026-06-16 13:10:00"
}
```
- **DB 효과**: `cleaning_tasks` (status=in_progress, started_at) + `rooms` (status=cleaning) 동시 업데이트.
- **Errors**: 404(task 없음), 400(이미 done 상태)

---

### 3. 이슈 전송 (음성/사진 보고)  ★기존 `/report` 확장
메이드의 음성 받아쓴 텍스트 + 선택 사진을 LLM으로 처리해 구조화하고, DB에 이슈로 저장.

- **Method / URL**: `POST /report`
- **Request Body**
  | 필드 | 타입 | 필수 | 설명 |
  |---|---|---|---|
  | `text` | string | N | 음성 받아쓴 텍스트 |
  | `image_base64` | string | N | 사진 base64(접두어 없이). 압축본 권장 |
  | `image_media_type` | string | N | 기본 `image/jpeg` |
  | `task_id` | number | N | 현재 청소 작업 id (있으면 이슈를 이 작업에 연결) |
  | `housekeeper_id` | string | N | 기본 `hk-marcus` |
  | `room_hint` | string | N | 음성에 객실번호 없을 때 폴백(현재 작업 객실) |
```json
{ "text": "1003호 욕실 타일 깨졌고 물 새요", "image_base64": null,
  "task_id": 105, "housekeeper_id": "hk-marcus", "room_hint": "1003" }
```
- **Response 201**  (LLM 판독 결과 + DB 저장 결과 병합)
```json
{
  "room": "1003",
  "room_status": "hold",
  "has_issue": true,
  "duplicate": false,
  "review": false,
  "issue_text": "욕실 타일 균열·누수 위험",
  "short": "욕실 타일 균열·누수",
  "summary": "욕실 타일이 균열되고 누수 위험이 있어 판매 불가 상태입니다.",
  "urgency": "urgent",
  "kind": "facility",
  "message": "긴급 시설 이슈로 판매보류 처리되었습니다.",
  "ai_read": "",
  "persisted": { "issue_id": 12, "task_id": 105, "photo_id": null }
}
```
- **백엔드 처리 흐름 (필수 구현)**
  1. LLM(`COMBINED_SYS`) 호출로 JSON 판독.
  2. `task_id` 없으면 `room_hint`+`housekeeper_id`+오늘 날짜로 진행중 작업 조회.
  3. `review=true` → 객실 상태 변경 없음. 이슈는 "확인 필요"로 생성(또는 검토 플래그).
  4. `duplicate=true` → 같은 객실의 열린 이슈 `raws` 배열에 이번 원문 append + `summary` 갱신(새 이슈 생성 X). 기존 `issue_id` 반환.
  5. 그 외 `has_issue=true` → `issues` INSERT(task_id 연결), 사진 있으면 `issue_photos` INSERT, `rooms.status='hold'`.
  6. `has_issue=false` → 이슈 미생성.
- **Errors**: 500(LLM 호출 실패), 400(text·image 모두 없음)

---

### 4. 청소 완료
`ended_at` 기록, 작업/객실 상태 마감.

- **Method / URL**: `POST /tasks/{task_id}/complete`
- **Path Parameters**: `task_id`
- **Request Body**
```json
{ "ended_at": "2026-06-16 13:40:00" }
```
- **Response 200**
```json
{
  "task_id": 106,
  "room_id": "1008",
  "task_status": "done",
  "room_status": "ready",
  "ended_at": "2026-06-16 13:40:00"
}
```
- **DB 효과 / 상태 결정 로직**
  - 해당 객실에 열린 이슈(`issues.status='open'`)가 있으면 → `task.status='hold'`, `room.status='hold'`.
  - 없으면 → `task.status='done'`, `room.status='ready'`.
- **Errors**: 404, 400(시작 전 작업 완료 시도)

---

## 📱 핸드폰 · 객실관리자 탭  /  🖥️ 관제 탭 (이슈 API 공용)

### 5. 이슈 목록 조회  (= 관제 이슈 리스트 = 긴급 피드 겸용)
- **Method / URL**: `GET /issues`
- **Query Parameters**
  | 이름 | 타입 | 필수 | 기본 | 설명 |
  |---|---|---|---|---|
  | `status` | string | N | `open` | `open`/`resolved`/`all` |
  | `urgency` | string | N | (전체) | `urgent`만 주면 긴급 피드 용도 |
  | `room` | string | N | — | 특정 객실 필터 |
  | `limit` | number | N | 50 | |
- **Response 200**
```json
{
  "issues": [
    { "id": 1, "room": "1003", "floor": 10, "short": "욕실 타일 균열·누수",
      "kind": "facility", "urgency": "urgent", "status": "open",
      "reporter": "Marcus", "created_at": "2026-06-16 12:34:00", "photo_count": 1 },
    { "id": 2, "room": "820", "floor": 8, "short": "에어컨 누수",
      "kind": "facility", "urgency": "urgent", "status": "open",
      "reporter": "Kevin", "created_at": "2026-06-16 11:48:00", "photo_count": 0 }
  ]
}
```
> 긴급 피드: `GET /issues?urgency=urgent&status=open` → `created_at DESC` 정렬해서 사용.

---

### 6. 이슈 상세 조회  (관리자 탭 / 관제 공용, 사진 포함)
- **Method / URL**: `GET /issues/{issue_id}`
- **Path Parameters**: `issue_id`
- **Response 200**
```json
{
  "id": 1,
  "room": "1003",
  "floor": 10,
  "summary": "욕실 타일이 균열되고 누수 위험이 있어 판매 불가 상태입니다.",
  "short": "욕실 타일 균열·누수",
  "status": "open",
  "urgency": "urgent",
  "kind": "facility",
  "reporter": "Marcus",
  "task_id": 105,
  "created_at": "2026-06-16 12:34:00",
  "resolved_at": null,
  "raws": [
    { "text": "욕실 타일 깨졌고 물 새는 것 같아요", "ai_read": "", "time": "12:30" }
  ],
  "photos": [
    { "id": 1, "media_type": "image/png",
      "data_base64": "iVBORw0KGgo...",
      "ai_read": "욕실 벽 타일에 균열과 물기 흔적이 보입니다. (위험도: 심각)" }
  ]
}
```
- **Errors**: 404

---

### 7. 조치 완료 처리 (이슈 resolve)
- **Method / URL**: `POST /issues/{issue_id}/resolve`
- **Path Parameters**: `issue_id`
- **Request Body**
```json
{ "resolved_at": "2026-06-16 13:50:00", "memo": "시설팀 타일 교체 완료" }
```
> `resolved_at`/`memo` 생략 가능.
- **Response 200**
```json
{
  "id": 1,
  "status": "resolved",
  "resolved_at": "2026-06-16 13:50:00",
  "room": "1003",
  "room_status": "ready"
}
```
- **DB 효과 / 객실 상태 재계산**
  - 이슈 `status='resolved'`, `resolved_at` 기록.
  - 해당 객실에 남은 열린 이슈가 없으면 → `room.status` 를 `hold`에서 `ready`로 복귀(청소 완료 상태였다면). 남아있으면 `hold` 유지.
- **Errors**: 404, 400(이미 resolved)

---

## 🖥️ 관제 탭 (메인 현황)

### 8. 객실 현황 (KPI)  ★폴링/실시간 대상
상단 카운터(준비완료/청소중/미청소/판매보류/긴급).

- **Method / URL**: `GET /dashboard`
- **Query Parameters**: 없음
- **Response 200**
```json
{
  "as_of": "2026-06-16 13:05:00",
  "rooms": { "ready": 131, "cleaning": 3, "dirty": 8, "hold": 2 },
  "urgent_open": 3,
  "daily": { "completed": 30, "assigned": 41 }
}
```
- **집계**: `rooms` 상태별 `COUNT`, `urgent_open` = `issues WHERE status='open' AND urgency='urgent'` 카운트.

---

### 9. 층별 객실 매트릭스 조회
층 버튼 클릭 시 해당 층 24실.

- **Method / URL**: `GET /rooms`
- **Query Parameters**
  | 이름 | 타입 | 필수 | 기본 | 설명 |
  |---|---|---|---|---|
  | `floor` | number | N | (전체) | `3/5/7/8/9/10`. 생략 시 전체 |
- **Response 200**
```json
{
  "floor": 10,
  "rooms": [
    { "id": "1001", "floor": 10, "type": "C3", "status": "cleaning",
      "housekeeper": "Marcus", "urgent": false, "issue_short": null },
    { "id": "1003", "floor": 10, "type": "C3", "status": "hold",
      "housekeeper": "Marcus", "urgent": true, "issue_short": "욕실 타일 균열·누수" },
    { "id": "1008", "floor": 10, "type": "C1", "status": "dirty",
      "housekeeper": "Marcus", "urgent": false, "issue_short": null }
  ]
}
```
> 셀 표시용으로 현재 담당자/긴급 여부/이슈 요약을 join 해서 내려줌.

---

### 10. 객실 상세 조회  (매트릭스 셀 클릭)
- **Method / URL**: `GET /rooms/{room_id}`
- **Path Parameters**: `room_id`
- **Response 200**
```json
{
  "id": "1004",
  "floor": 10,
  "type": "C1",
  "status": "ready",
  "housekeeper": "Marcus",
  "expected_mins": 40,
  "timeline": [
    { "label": "청소 시작", "time": "2026-06-16 11:24:00" },
    { "label": "청소 완료", "time": "2026-06-16 12:06:00" }
  ],
  "issues": []
}
```
> ⚠️ 화면(screenshot 05)의 "체크아웃 / 다음 체크인" 시각은 현재 DDL에 없음. 필요 시 `cleaning_tasks`에 `checkout_at`, `next_checkin_at` 컬럼 추가 권장(스키마 변경). MVP에서는 청소 시작/완료만 표시.

---

### 11. 데일리 현황 (하우스키퍼 목록)
하단 스태프 카드.

- **Method / URL**: `GET /housekeepers`
- **Query Parameters**: `date`(N, 기본 오늘)
- **Response 200**
```json
{
  "date": "2026-06-16",
  "summary": { "completed": 30, "assigned": 41 },
  "staff": [
    { "id": "hk-marcus", "name": "Marcus", "zone": "10F",
      "completed": 3, "assigned": 6, "avg_mins": 24, "issue_count": 1,
      "sla": 100, "current_room": "1001", "current_status": "cleaning" },
    { "id": "hk-kevin", "name": "Kevin", "zone": "7~9F",
      "completed": 7, "assigned": 10, "avg_mins": 27, "issue_count": 2,
      "sla": 86, "current_room": "815", "current_status": "cleaning" }
  ]
}
```
- **집계 기준**
  - `completed` = 오늘 `task.status='done'` 수, `assigned` = 오늘 전체 작업 수.
  - `avg_mins` = 완료 작업의 `(ended_at-started_at)` 평균(분).
  - `issue_count` = 오늘 작업에서 생성된 이슈 수.
  - `current_room/status` = 진행중(in_progress) 작업의 객실.

---

### 12. 하우스키퍼 상세 조회  (스태프 카드 클릭)
- **Method / URL**: `GET /housekeepers/{housekeeper_id}`
- **Path Parameters**: `housekeeper_id`
- **Query Parameters**: `date`(N, 기본 오늘)
- **Response 200**
```json
{
  "id": "hk-marcus",
  "name": "Marcus",
  "date": "2026-06-16",
  "completed": 3,
  "avg_mins": 24,
  "issue_count": 1,
  "sla": 100,
  "rooms": [
    { "room_id": "1002", "type": "C4", "mins": 20, "status": "done" },
    { "room_id": "1004", "type": "C1", "mins": 42, "status": "done" },
    { "room_id": "1006", "type": "C5", "mins": 28, "status": "done" },
    { "room_id": "1001", "type": "C3", "mins": null, "status": "in_progress" }
  ]
}
```
- **Errors**: 404

---

## 실시간 갱신 (관제 탭)

해커톤 권장 2단계:
- **1단계(필수) — 폴링**: 프론트가 `GET /dashboard` + `GET /rooms?floor=` + `GET /issues`를 **2~3초 주기**로 호출해 화면 갱신. 기존 프론트의 `window.__rc.set()` 패턴에 결과를 그대로 주입하면 됨. 구현 리스크 0.
- **2단계(여유 시) — SSE**: `GET /events` (`text/event-stream`). DB 변경 시 서버가 이벤트 push, 클라 자동 재연결.
```
GET /events
Accept: text/event-stream
→ event: dashboard\ndata: {"rooms":{...},"urgent_open":3}\n\n
```
- WebSocket은 양방향 불필요 + 연결관리 비용 때문에 비권장.

---

## 엔드포인트 요약표

| # | Method | URL | 화면 | 비고 |
|---|---|---|---|---|
| 1 | GET | `/tasks` | HK 탭 | 배정 객실 목록 |
| 2 | POST | `/tasks/{id}/start` | HK 탭 | 청소 시작 |
| 3 | POST | `/report` | HK 탭 | 이슈 전송(LLM+DB) |
| 4 | POST | `/tasks/{id}/complete` | HK 탭 | 청소 완료 |
| 5 | GET | `/issues` | 관리자/관제 | 이슈 목록+긴급피드 |
| 6 | GET | `/issues/{id}` | 관리자/관제 | 이슈 상세(사진) |
| 7 | POST | `/issues/{id}/resolve` | 관제 | 조치 완료 |
| 8 | GET | `/dashboard` | 관제 | KPI(폴링) |
| 9 | GET | `/rooms?floor=` | 관제 | 층별 매트릭스 |
| 10 | GET | `/rooms/{id}` | 관제 | 객실 상세 |
| 11 | GET | `/housekeepers` | 관제 | 데일리 현황 |
| 12 | GET | `/housekeepers/{id}` | 관제 | 스태프 상세 |
| — | GET | `/events` | 관제 | (선택) SSE 실시간 |

---

## 미결/확인 사항
1. **6F 추가 여부** — 현재 층 `[3,5,7,8,9,10]`. 추가 시 floor 배열 + 시드 확장.
2. **체크아웃/다음 체크인 시각** — 객실 상세 타임라인에 필요하면 `cleaning_tasks`에 컬럼 추가(스키마 변경).
3. **하우스키퍼 zone(담당 층) 표시** — 현재 `housekeepers` 테이블에 zone 컬럼 없음. 데일리 현황의 "10F","7~9F" 표기가 필요하면 컬럼 추가 또는 작업 객실에서 파생.
