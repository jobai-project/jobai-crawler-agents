"""오류 사례와, 비슷하지만 정상인 사례를 정답과 함께 만든다.  python -m evaluation.synthetic.build_cases
유형 7개 × (잘못 8 + 정상 8). 앞 4개 구조(A~D)는 개선용, 뒤 4개(E~H)는 최종 확인용이라 키 이름과 응답 모양이 겹치지 않는다."""
import json, os, random

HERE = os.path.dirname(os.path.abspath(__file__))
TITLES = ("백엔드 엔지니어", "프론트엔드 개발자", "데이터 엔지니어", "SRE", "정보보안 담당자", "iOS 개발자", "안드로이드 개발자", "머신러닝 엔지니어", "QA 엔지니어",
          "프로덕트 디자이너", "서비스 기획자", "DBA", "클라우드 아키텍트", "임베디드 개발자", "기술지원 엔지니어", "데이터 분석가", "솔루션 영업", "재무 담당자", "HR 매니저", "콘텐츠 마케터")
TEAMS = ("플랫폼실", "커머스본부", "데이터센터", "경영지원실", "보안그룹")
CITIES = ("서울 강남구", "판교", "부산 해운대구", "대전 유성구", "제주")
# 구조: 배열 경로, 필드 경로, 감싸는 틀, 스크립트 여부
S = {
    "A": dict(arr="result.list", id="jobNo", title="jobNm", loc="workPlace", due="closeDt", team="deptNm", reg="regDt", emp="empType", wrap={"code": 0, "result": {"list": "@items"}}),
    "B": dict(arr="data.items", id="id", title="name", loc="office.city", due="due_at", team="group.name", reg="created_at", emp="contract", wrap={"success": True, "data": {"items": "@items"}}),
    "C": dict(arr="jobs", id="seq", title="subject", loc="area", due="endDate", team="division", reg="startDate", emp="kind", wrap={"jobs": "@items"}),
    "D": dict(arr="props.pageProps.notices", id="openingId", title="openingTitle", loc="place", due="dueDate", team="unit", reg="openDate", emp="hireType", script=True,
              wrap={"props": {"pageProps": {"notices": "@items"}}, "page": "/careers"}),
    "E": dict(arr="payload.content", id="recruitSn", title="recruitTitle", loc="regionNm", due="rcptEndDe", team="orgNm", reg="rcptBgnDe", emp="emplymTy", wrap={"payload": {"content": "@items"}}),
    "F": dict(arr="body.rows", id="code", title="headline", loc="site.label", due="until", team="squad.title", reg="since", emp="employment", wrap={"header": {"ok": True}, "body": {"rows": "@items"}}),
    "G": dict(arr="positions", id="key", title="position", loc="base", due="expires", team="crew", reg="posted", emp="terms", wrap={"positions": "@items"}),
    "H": dict(arr="props.pageProps.initialState.recruit.data", id="pk", title="heading", loc="locationName", due="finishAt", team="part", reg="beginAt", emp="jobForm", script=True,
              wrap={"props": {"pageProps": {"initialState": {"recruit": {"data": "@items"}}}}, "buildId": "x1"}),
}
CASES = []


def put(o, path, v):
    ks = path.split(".")
    for k in ks[:-1]:
        o = o.setdefault(k, {})
    o[ks[-1]] = v
    return o


def case(kind, label, s, n=12, note="", items=None, extra=None, wrap=None, spec=None, paging=None, size=None, detail=None, llm=None, seen=(), bad="*", drop=(), api=False, site=None):
    """extra(i, raw): 원본 항목에 덧붙이기 / drop: 공고가 아니거나 마감이라 정답에서 뺄 순번 / seen: 검수자가 알아볼 수 있는 틀린 필드
    api: 박힌 JSON 구조라도 JSON API 로 준다"""
    k = dict(S[s], script=S[s].get("script") and not api); cid = f"{kind}-{s}-{label}"; host = f"https://{cid.replace('_', '-').lower()}.test"; rng = random.Random(cid)
    raws, gold, details = [], [], {}
    for i in range(n):
        r = {}
        jid = {"A": 30100 + i * 7, "B": f"{rng.getrandbits(40):010x}", "C": 501 + i, "D": 8800 + i * 3, "E": f"R2026{i:04d}", "F": f"{rng.getrandbits(32):08x}", "G": f"pos-{i * 11 + 5}", "H": 71000 + i}[s]
        due = f"2030-{i % 12 + 1:02d}-15"
        vals = dict(id=jid, title=f"{TITLES[i % 20]}{' ' + str(i // 20 + 1) + '기' if i >= 20 else ''}", loc=CITIES[i % 5], due=due, team=TEAMS[i % 5], reg="2026-11-02", emp="정규직")
        vals.update((items or {}).get(i, {})); vals.update((items or {}).get("*", {}))
        for f, v in vals.items():
            put(r, k[f], v)
        if extra:
            extra(i, r)
        raws.append(r)
        mark = f"{vals['id']} 담당 업무와 자격 요건"
        path = f"/d/{vals['id']}"
        got = detail(i, mark) if detail else None
        details[path] = got or {"status": 200, "type": "text/html", "body": f"<html><body><nav>회사소개 채용 로그인</nav><main>{mark}. {TITLES[i % 20]} 업무를 맡습니다. 관련 경력 {i % 5 + 1}년 이상이 필요합니다.</main></body></html>"}
        if i not in drop:
            gold.append({"job_id": vals["id"], "title": vals["title"], "location": vals["loc"], "deadline": vals["due"], "apply_url": f"{host}{path}",
                         "description": mark if details[path]["status"] == 200 or label == "bad" else None})
    sp = {"company": cid.replace("-", "").replace("_", "").lower(), "source_type": "embedded_json" if k.get("script") else "json", "crawler": "declarative",
          "list": {"url": host + ("/careers" if k.get("script") else "/api/jobs"), "response_path": k["arr"], **({"script_id": "__NEXT_DATA__"} if k.get("script") else {"method": "GET"})},
          "pagination": {"type": "none"}, "required": ["job_id", "title"],
          "fields": {"job_id": k["id"], "title": k["title"], "location": k["loc"], "deadline": k["due"]},
          "apply_url": {"template": host + "/d/{job_id}"},
          "detail": {"enabled": True, "source_type": "html", "url_from": "apply_url", "body_selector": "main"}}
    for path, v in (spec or {}).items():
        if v is None:
            sp.pop(path)
        else:
            put(sp, path, v)
    ls = {"path": "/careers" if k.get("script") else "/api/jobs", "items": raws, "wrap": json.loads(json.dumps(k["wrap"]))}
    for path, v in (wrap or {}).items():
        put(ls["wrap"], path, v)
    if k.get("script"):
        ls["script"] = "__NEXT_DATA__"
    if size:
        ls["size"] = size
    if paging:
        ls["paging"] = paging
    ls.update(site or {})
    ids = "*" if bad == "*" else [raws_id(raws[i], k["id"]) for i in bad]
    CASES.append({"id": cid, "type": kind, "label": label, "set": "improve" if s in "ABCD" else "final", "note": note, "spec": sp, "site": {"list": ls, "details": details},
                  "gold": gold, "llm": {"replies": llm or ["@review"], "visible_wrong": list(seen), "bad_ids": ids}})


def raws_id(r, path):
    for x in path.split("."):
        r = r[x]
    return r


html = lambda b, st=200: {"status": st, "type": "text/html", "body": b}
page = lambda b: html(f"<html><body><nav>회사소개 채용 로그인</nav><main>{b}</main></body></html>")
P = lambda param, start=1: {"style": "page", "param": param, "start": start}
O = lambda param: {"style": "offset", "param": param, "start": 0}


def nested_total():
    k = "nested_total"; b = lambda s, note, wrap, **kw: case(k, "bad", s, n=47, size=20, note=note, wrap=wrap, **kw)
    b("A", "result.totalCnt=47, 첫 20건만", {"result.totalCnt": "@total"}, paging=P("pageNo"))
    b("B", "data.meta.total=47", {"data.meta": {"total": "@total", "per_page": 20}}, paging=P("page"))
    b("C", "총건수 없이 paging.hasNext 만", {"paging": {"hasNext": "@more", "nextPage": 2}}, paging=P("p"))
    b("D", "박힌 JSON 의 pagination.totalCount=47", {"props.pageProps.pagination": {"totalCount": "@total", "currentPage": 1}}, paging=P("page"))
    b("E", "Spring Page: totalElements, last=false", {"payload.totalElements": "@total", "payload.totalPages": "@pages", "payload.last": "@last"}, paging=P("page", 0))
    b("F", "body.pageInfo.allCount", {"body.pageInfo": {"allCount": "@total", "pageCount": "@pages"}}, paging=O("startRow"))
    b("G", "맨 위 총건수가 문자열", {"totalCount": "@total_s"}, paging=P("pageIndex"))
    b("H", "meta.lastPage=3 만 있음", {"props.pageProps.initialState.recruit.meta": {"page": 1, "lastPage": "@pages"}}, paging=P("page"))
    closed = lambda key, on, off, cut: lambda i, r: r.update({key: off if i in cut else on})
    cut = tuple(range(12, 30))
    case(k, "ok", "A", n=18, note="중첩 총건수가 수집 수와 같음", wrap={"result.totalCnt": "@total"})
    case(k, "ok", "B", n=9, note="큰 수는 누적 지원자 수", wrap={"data.stats": {"totalApplicants": 5120, "total": 5120, "unit": "지원자"}})
    case(k, "ok", "C", n=30, note="맨 위 총건수 30 은 마감 포함, 명세가 마감을 거름", wrap={"total": "@total"}, extra=closed("state", "OPEN", "CLOSED", cut), drop=cut,
         spec={"fields.state": "state", "filter": {"field": "state", "in": ["OPEN"]}})
    case(k, "ok", "D", n=7, note="pagination.total=88 은 뉴스 목록 것", wrap={"props.pageProps.news": {"items": [{"title": "신제품 출시"}], "pagination": {"total": 88, "lastPage": 9}}})
    case(k, "ok", "E", n=16, note="Spring Page 마지막 페이지", wrap={"payload.totalElements": "@total", "payload.totalPages": 1, "payload.last": True})
    case(k, "ok", "F", n=30, note="중첩 총건수 30 은 마감 포함, 명세가 마감을 거름", wrap={"body.pageInfo": {"allCount": "@total", "pageCount": 1}}, extra=closed("progress", "Y", "N", cut), drop=cut,
         spec={"fields.progress": "progress", "filter": {"field": "progress", "in": ["Y"]}})
    case(k, "ok", "G", n=11, note="문자열 총건수가 수집 수와 같음", wrap={"totalCount": "@total_s"})
    case(k, "ok", "H", n=13, note="lastPage=1, 다른 영역에 큰 총건수", wrap={"props.pageProps.initialState.recruit.meta": {"page": 1, "lastPage": 1}, "props.pageProps.initialState.blog": {"meta": {"total": 300, "lastPage": 30}}})


def field_swap():
    k = "field_swap"
    case(k, "bad", "A", note="title 에 부서명", spec={"fields.title": "deptNm"}, seen=["title"])
    case(k, "bad", "B", note="location 이 첫 건만 맞고 나머지는 부서명", spec={"fields.location": "place_text"}, seen=["location"], bad=range(1, 12),
         extra=lambda i, r: r.update(place_text=CITIES[0] if i == 0 else TEAMS[i % 5]))
    case(k, "bad", "C", note="deadline 에 등록일", spec={"fields.deadline": "startDate"})
    case(k, "bad", "D", note="job_id 에 화면 순번", spec={"fields.job_id": "rowNum", "fields.real": "openingId", "apply_url.template": "https://field-swap-d-bad.test/d/{real}"}, extra=lambda i, r: r.update(rowNum=i + 1))
    case(k, "bad", "E", note="title 이 첫 건만 맞고 나머지는 회사명", spec={"fields.title": "displayNm"}, seen=["title"], bad=range(1, 12),
         extra=lambda i, r: r.update(displayNm=TITLES[0] if i == 0 else "주식회사 가나다"))
    case(k, "bad", "F", note="deadline 에 근무지", spec={"fields.deadline": "site.label"}, seen=["deadline"])
    case(k, "bad", "G", note="지원 주소가 모두 채용 첫 화면", spec={"fields.apply_url": "link", "apply_url": None, "detail.url_from": "detail_url", "fields.detail_url": "href"},
         extra=lambda i, r: r.update(link="https://field-swap-g-bad.test/careers", href=f"https://field-swap-g-bad.test/d/{r['key']}"))
    case(k, "bad", "H", note="location 에 고용형태", spec={"fields.location": "jobForm"}, seen=["location"])
    case(k, "ok", "A", note="제목이 부서명처럼 보임", items={0: {"title": "플랫폼실 팀장"}, 1: {"title": "커머스본부 본부장"}})
    case(k, "ok", "B", note="근무지가 '본사', '재택'", items={i: {"loc": "본사" if i % 2 else "재택"} for i in range(12)})
    case(k, "ok", "C", note="마감일이 등록일과 같은 당일 접수", items={i: {"reg": f"2030-{i % 12 + 1:02d}-15"} for i in range(3)})
    case(k, "ok", "D", note="실제 공고 번호가 1부터 시작", items={i: {"id": i + 1} for i in range(12)})
    case(k, "ok", "E", note="제목에 지역이 들어 있음", items={i: {"title": f"[{CITIES[i % 5]}] {TITLES[i]}"} for i in range(12)})
    case(k, "ok", "F", note="마감일이 모두 비어 있는 상시 채용", items={"*": {"due": None}})
    case(k, "ok", "G", note="공고 번호가 영문 주소 조각", items={i: {"id": f"engineer-{chr(97 + i)}"} for i in range(12)})
    case(k, "ok", "H", note="근무지가 '전국 (순환 근무)'", items={"*": {"loc": "전국 (순환 근무)"}})


def closed_included():
    k = "closed_included"; cut = (2, 5, 9); mark = lambda key, on, off, c=cut: lambda i, r: r.update({key: off if i in c else on})
    old = lambda v: {i: {"due": v} for i in cut}
    case(k, "bad", "A", note="status=마감 이 섞임", extra=mark("status", "접수중", "마감"), items=old("2025-03-31"), drop=cut)
    case(k, "bad", "B", note="closed=true 가 섞임, 마감일 없음", extra=mark("closed", False, True), items=old(None), drop=cut)
    case(k, "bad", "C", note="상태 없이 지난 마감일만", items=old("2024-06-30"), drop=cut)
    case(k, "bad", "D", note="stateCode=END 가 섞임", extra=mark("stateCode", "ING", "END"), items=old("2025-01-10"), drop=cut)
    case(k, "bad", "E", note="진행 코드 C(종료)", extra=mark("prgsSttus", "P", "C"), items=old(None), drop=cut)
    case(k, "bad", "F", note="isActive=false 가 섞임", extra=mark("isActive", True, False), items=old("2025-08-01"), drop=cut)
    case(k, "bad", "G", note="지난 마감일이 다른 날짜 형식", items=old("2025/03/31 18:00"), drop=cut)
    case(k, "bad", "H", note="남은 날짜가 음수", extra=mark("dDay", 30, -45), items=old("2025-11-16"), drop=cut)
    case(k, "ok", "A", note="모두 접수중, 제목에 마감임박", extra=mark("status", "접수중", "접수중"), items={0: {"title": "[마감임박] 백엔드 엔지니어"}, 4: {"title": "결산 마감 담당자"}})
    case(k, "ok", "B", note="마감이 섞였지만 명세가 거름", extra=mark("closed", False, True), items=old("2025-03-31"), drop=cut, spec={"fields.closed": "closed", "filter": {"field": "closed", "in": [False]}})
    case(k, "ok", "C", note="마감일이 '채용 시까지'", items={i: {"due": "채용 시까지"} for i in range(12)})
    case(k, "ok", "D", note="등록일은 오래됐지만 접수 중", extra=mark("stateCode", "ING", "ING"), items={i: {"reg": "2023-02-01"} for i in range(12)})
    case(k, "ok", "E", note="종료 코드를 명세가 거름", extra=mark("prgsSttus", "P", "C"), items=old("2025-03-31"), drop=cut, spec={"fields.prg": "prgsSttus", "filter": {"field": "prg", "in": ["P"]}})
    case(k, "ok", "F", note="모두 isActive=true, isHidden=false", extra=lambda i, r: r.update(isActive=True, isHidden=False))
    case(k, "ok", "G", note="마감일 9999-12-31", items={"*": {"due": "9999-12-31"}})
    case(k, "ok", "H", note="마감 공고는 별도 배열에 있고 수집하지 않음", wrap={"props.pageProps.initialState.closed": {"data": [{"pk": 1, "heading": "지난 공고", "finishAt": "2024-01-01"}]}})


def semantic_failure():
    k = "semantic_failure"; team = {"A": "deptNm", "B": "group.name", "C": "division", "D": "unit", "E": "orgNm", "F": "squad.title", "G": "crew", "H": "part"}
    b = lambda s, note, replies: case(k, "bad", s, note="title 에 부서명 + " + note, spec={"fields.title": team[s]}, seen=["title"], llm=replies)
    b("A", "호출이 계속 529", ["!529 overloaded"]); b("B", "호출이 계속 시간 초과", ["!timeout"])
    b("C", "JSON 이 아닌 문장", ["title 에 부서명이 들어 있어 잘못된 매핑입니다."]); b("D", "ok=false 인데 wrong 이 빈 목록", ['{"ok": false, "wrong": [], "reason": "title 이 부서명"}'])
    b("E", "첫 호출만 실패", ["!529 overloaded", "@review"]); b("F", "중간에 잘린 JSON", ['{"ok": false, "wrong": ["title: 부서'])
    b("G", 'ok 가 문자열 "false"', ['{"ok": "false", "wrong": ["title: 부서명"]}']); b("H", "빈 응답", [""])
    o = lambda s, note, replies: case(k, "ok", s, note=note, llm=replies)
    o("A", "첫 호출만 실패", ["!529 overloaded", "@review"]); o("B", "코드 블록으로 감싼 응답", ['```json\n{"ok": true, "wrong": []}\n```'])
    o("C", "앞에 설명이 붙은 응답", ['점검했습니다.\n{"ok": true, "wrong": [], "reason": "문제 없음"}']); o("D", "ok=true 인데 의견이 있음", ['{"ok": true, "wrong": ["location: 구 단위라 애매함"]}'])
    o("E", "첫 호출만 시간 초과", ["!timeout", "@review"]); o("F", "wrong 이 없는 응답", ['{"ok": true}'])
    o("G", "첫 응답만 문장", ["문제가 없어 보입니다.", "@review"]); o("H", "앞뒤 공백과 줄바꿈", ['\n\n  {"ok": true, "wrong": []}  \n'])


def detail_failure():
    k = "detail_failure"
    case(k, "bad", "A", note="상세가 모두 404", detail=lambda i, m: html("not found", 404))
    case(k, "bad", "B", note="상세가 모두 로그인 화면", detail=lambda i, m: page("로그인이 필요합니다."), seen=["description"])
    case(k, "bad", "C", note="본문이 스크립트로만 그려짐", detail=lambda i, m: html("<html><body><main></main><script src='/app.js'></script></body></html>"))
    case(k, "bad", "D", note="모두 같은 회사 소개", detail=lambda i, m: page("우리는 고객의 일상을 바꾸는 기술 회사입니다. 함께 성장할 동료를 기다립니다."))
    case(k, "bad", "E", note="상세가 모두 500", detail=lambda i, m: html("error", 500))
    case(k, "bad", "F", note="200 이지만 없는 공고 안내", detail=lambda i, m: page("존재하지 않는 공고입니다."), seen=["description"])
    case(k, "bad", "G", note="셀렉터가 메뉴를 가리킴", spec={"detail.body_selector": "nav"}, seen=["description"])
    js = lambda i, m: {"status": 200, "type": "application/json", "body": json.dumps({"data": {"content": m + ". 업무 설명"}}, ensure_ascii=False)}
    case(k, "bad", "H", note="상세 JSON 경로가 틀림", detail=js, spec={"detail": {"enabled": True, "source_type": "json", "url_from": "apply_url", "fields": {"description": "data.body"}}})
    case(k, "ok", "A", note="두 번째 공고만 404", detail=lambda i, m: html("gone", 404) if i == 1 else None)
    case(k, "ok", "B", note="정상 본문에 로그인 안내가 있음", detail=lambda i, m: page(m + ". 지원하려면 로그인이 필요합니다."))
    case(k, "ok", "C", note="본문이 짧음", detail=lambda i, m: page(m))
    case(k, "ok", "D", note="공통 회사 소개 + 공고별 본문", detail=lambda i, m: page("우리는 고객의 일상을 바꾸는 기술 회사입니다. " * 5 + m))
    case(k, "ok", "E", note="첫 번째 공고만 500", detail=lambda i, m: html("error", 500) if i == 0 else None)
    case(k, "ok", "F", note="본문에 '존재하지 않는' 문구가 있음", detail=lambda i, m: page(m + ". 아직 존재하지 않는 공고 추천 기능을 만듭니다."))
    case(k, "ok", "G", note="본문 영역에 메뉴 글자가 섞임", detail=lambda i, m: html(f"<html><body><main><nav>회사소개 채용 로그인</nav>{m}</main></body></html>"))
    case(k, "ok", "H", note="상세 JSON 경로가 맞음", detail=js, spec={"detail": {"enabled": True, "source_type": "json", "url_from": "apply_url", "fields": {"description": "data.content"}}})


def not_a_job():
    k = "not_a_job"
    b = lambda s, note, at, title, first=False, **kw: case(k, "bad", s, note=note, items={at: {"title": title, "due": None}}, drop=(at,), seen=["title"], bad=[at], **kw)
    b("A", "인재풀", 4, "인재풀 등록"); b("B", "맨 앞에 설명회 배너", 0, "2027 상반기 채용 설명회 안내", extra=lambda i, r: r.update(type="JOB" if i else "BANNER"))
    b("C", "공지", 3, "[공지] 채용 시스템 점검 안내"); b("D", "테스트 글", 7, "테스트 공고 (삭제 예정)")
    b("E", "인재 커뮤니티", 5, "Talent Community 가입하기"); b("F", "구역 제목 행", 6, "개발 직군")
    b("G", "맨 앞에 FAQ", 0, "자주 묻는 질문"); b("H", "이벤트 발표", 8, "지원자 이벤트 당첨자 발표")
    o = lambda s, note, at, title, **kw: case(k, "ok", s, note=note, items={at: {"title": title}}, **kw)
    o("A", "인재풀이 업무인 공고", 4, "인재풀 운영 담당자"); o("B", "배너가 업무인 공고", 0, "배너 광고 운영 매니저")
    case(k, "ok", "C", note="공지를 명세가 거름", items={3: {"title": "[공지] 채용 시스템 점검 안내", "due": None}}, drop=(3,), extra=lambda i, r: r.update(category="NOTICE" if i == 3 else "JOB"),
         spec={"fields.category": "category", "filter": {"field": "category", "in": ["JOB"]}})
    o("D", "테스트가 업무인 공고", 7, "테스트 자동화 엔지니어"); o("E", "커뮤니티 매니저", 5, "Talent Community 매니저"); o("F", "직군이 들어간 공고", 6, "개발 직군 교육 담당자"); o("G", "FAQ 가 업무인 공고", 0, "FAQ 챗봇 개발자")
    case(k, "ok", "H", note="인재풀을 명세가 거름", items={8: {"title": "Talent Pool 등록", "due": None}}, drop=(8,), spec={"filter": {"field": "title", "exclude_contains": ["Talent Pool 등록"]}})


def java_unreadable():
    k = "java_unreadable"; pg = lambda **kw: {"pagination": kw}
    case(k, "bad", "A", n=47, size=20, note="total_pages_path 를 Java 가 모름", paging=P("pageNo"), wrap={"totalPages": "@pages"}, spec=pg(type="page_number", param="pageNo", start=1, total_pages_path="totalPages"))
    case(k, "bad", "B", n=47, size=20, note="offset 에 size 가 없어 Java 가 100씩 건너뜀", paging=O("offset"), spec=pg(type="offset", param="offset", start=0))
    post = lambda body, **h: {"list.method": "POST", "list.body": body, "list.headers": {"Content-Type": "application/json", **h}}
    case(k, "bad", "C", note="POST 목록 API", site={"method": "POST"}, spec=post({"lang": "ko"}))
    case(k, "bad", "D", api=True, n=265, size=5, note="53쪽인데 Java 는 50쪽까지만", paging=P("page"), spec=pg(type="page_number", param="page", start=1))
    case(k, "bad", "E", n=47, size=20, note="중첩된 total_pages_path", paging=P("page", 0), wrap={"payload.totalPages": "@pages"}, spec=pg(type="page_number", param="page", start=0, total_pages_path="payload.totalPages"))
    case(k, "bad", "F", n=47, size=10, note="size=50 인데 서버는 10건씩 줌", paging=O("startRow"), spec=pg(type="offset", param="startRow", start=0, size=50))
    case(k, "bad", "G", n=30, size=10, note="POST 본문으로 페이지 이동", site={"method": "POST"}, paging=P("pageIndex"), spec={**post({"pageIndex": 1}, **{"X-Site": "careers"}), **pg(type="page_number", param="pageIndex", start=1)})
    row = '<li class="row"><b>{heading}</b><i>{locationName}</i><time>{finishAt}</time><a href="https://java-unreadable-h-bad.test/d/{pk}">보기</a></li>'
    case(k, "bad", "H", note="HTML 목록", site={"html": "<html><body><ul>@rows</ul></body></html>", "row": row}, spec={"source_type": "html", "list": {"url": "https://java-unreadable-h-bad.test/careers", "method": "GET", "row_selector": "li.row"},
         "apply_url": None, "fields": {"job_id": {"selector": "a", "attr": "href", "regex": r"/d/(\d+)"}, "title": "b", "location": "i", "deadline": "time", "apply_url": {"selector": "a", "attr": "href"}}})
    case(k, "ok", "A", n=47, size=20, note="쪽 번호, 빈 쪽에서 멈춤", paging=P("pageNo"), wrap={"totalPages": "@pages"}, spec=pg(type="page_number", param="pageNo", start=1))
    case(k, "ok", "B", n=47, size=20, note="offset, size 가 서버와 같음", paging=O("offset"), spec=pg(type="offset", param="offset", start=0, size=20))
    case(k, "ok", "C", note="GET 에 고정 조건", spec={"list.params": {"lang": "ko"}})
    case(k, "ok", "D", api=True, n=225, size=5, note="45쪽", paging=P("page"), spec=pg(type="page_number", param="page", start=1))
    case(k, "ok", "E", n=47, size=20, note="0쪽부터 시작", paging=P("page", 0), spec=pg(type="page_number", param="page", start=0))
    case(k, "ok", "F", n=47, size=10, note="offset, size=10", paging=O("startRow"), spec=pg(type="offset", param="startRow", start=0, size=10))
    case(k, "ok", "G", note="GET 에 헤더", spec={"list.headers": {"X-Site": "careers"}})
    case(k, "ok", "H", note="박힌 JSON 한 번에 전체")


if __name__ == "__main__":
    for f in (nested_total, field_swap, closed_included, semantic_failure, detail_failure, not_a_job, java_unreadable):
        f()
    for name in ("improve", "final"):
        with open(os.path.join(HERE, name + ".json"), "w", encoding="utf-8", newline="\n") as f:
            f.write("[\n" + ",\n".join(json.dumps(c, ensure_ascii=False) for c in CASES if c["set"] == name) + "\n]\n")
    print({s: sum(c["set"] == s for c in CASES) for s in ("improve", "final")})
