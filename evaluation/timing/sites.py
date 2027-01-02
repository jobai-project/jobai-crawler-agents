"""시간 측정용 가짜 채용 사이트 6곳. 127.0.0.1 에서만 연다. 일부러 늦추지 않는다(실제보다 빠르다)."""
import json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

ROLES = ["백엔드 개발자", "프론트엔드 개발자", "데이터 엔지니어", "SRE", "정보보안 담당자", "iOS 개발자", "안드로이드 개발자", "머신러닝 엔지니어",
         "QA 엔지니어", "프로덕트 디자이너", "서비스 기획자", "재무회계 담당자", "인사 담당자", "브랜드 마케터", "고객지원 매니저"]
PLACES = ["서울 강남구", "경기 성남시 분당구", "부산 해운대구", "대전 유성구", "제주 제주시"]


def jobs(n, first, step):
    return [{"id": first + i * step, "title": f"{ROLES[i % len(ROLES)]} ({['신입', '경력', '시니어'][i // len(ROLES) % 3]})", "place": PLACES[i % 5],
             "end": f"2027-{3 + i % 9:02d}-{10 + i % 18:02d}", "reg": f"2026-12-{1 + i % 28:02d}"} for i in range(n)]


def body_text(j):
    return f"{j['title']} 포지션을 찾습니다. 주요 업무: {j['title']} 관련 서비스의 설계와 운영. 자격 요건: 관련 경험 {j['id'] % 5 + 1}년 이상. 근무지: {j['place']}."


def detail_html(j):
    return (f"<html><head><title>{j['title']}</title></head><body><nav>홈 회사소개 채용</nav><main><h1>{j['title']}</h1><p>{body_text(j)}</p>"
            f"<h2>전형 절차</h2><p>서류 전형, 1차 면접, 2차 면접, 최종 합격</p><p>접수 마감 {j['end']}</p></main></body></html>")


PAGE = "<!doctype html><html><head><title>채용</title></head><body><div id=\"root\"></div>{}</body></html>"
JS = """fetch('%s').then(r => r.json()).then(d => { const a = %s; document.getElementById('root').innerHTML = a.map(x => '<p>' + x.%s + '</p>').join(''); });"""


class Site:
    def __init__(self, key, kind, port, entry, n, first, step, detail, note, dry):
        self.key, self.kind, self.port, self.entry_path, self.note, self.dry = key, kind, port, entry, note, dry
        self.origin = f"http://127.0.0.1:{port}"; self.entry = self.origin + entry
        self.jobs = jobs(n, first, step); self.details = {f"{detail}/{j['id']}": j for j in self.jobs}; self.detail = detail

    def url(self, j):
        return f"{self.origin}{self.detail}/{j['id']}"

    def page(self, q, size):
        try:
            p = int(q.get("page", 1))
        except ValueError:
            p = 1
        return p, self.jobs[(p - 1) * size:p * size] if p > 0 else []

    def respond(self, path, q):
        """(상태, 종류, 본문)"""
        J, H = "application/json", "text/html"
        if path in self.details:
            return 200, H, detail_html(self.details[path])
        k = self.key
        if k == "fakejson1" and path == self.entry_path:
            return 200, J, {"code": "OK", "result": {"totalCount": len(self.jobs), "list": [
                {"recruitNo": j["id"], "recruitTitle": j["title"], "workPlace": j["place"], "closeDate": j["end"], "regDate": j["reg"],
                 "detailUrl": self.url(j), "contents": body_text(j)} for j in self.jobs]}}
        if k == "fakejson2":
            if path == self.entry_path:
                return 200, H, PAGE.format("<script>" + JS % ("/api/jobs?page=1&size=10", "d.content", "name") + "</script>")
            if path == "/api/jobs":
                p, part = self.page(q, 10)
                return 200, J, {"content": [{"id": j["id"], "name": j["title"], "location": j["place"], "dueDate": j["end"], "createdAt": j["reg"], "team": "본사"} for j in part],
                                "page": p, "totalElements": len(self.jobs), "totalPages": -(-len(self.jobs) // 10)}
        if k == "fakehidden1":
            if path == self.entry_path:
                return 200, H, PAGE.format('<script src="/static/app.js"></script>')
            if path == "/static/app.js":
                return 200, "text/javascript", JS % ("/svc/v2/recruit-notices", "d.list", "noticeName")
            if path == "/svc/v2/recruit-notices":
                return 200, J, {"success": True, "totalCount": len(self.jobs), "list": [
                    {"noticeId": j["id"], "noticeName": j["title"], "name": j["title"], "area": j["place"], "endDate": j["end"], "startDate": j["reg"], "viewUrl": self.url(j)} for j in self.jobs]}
        if k == "fakehidden2":
            if path == self.entry_path:
                return 200, H, PAGE.format('<script src="/static/main.js"></script>')
            if path == "/static/main.js":
                return 200, "text/javascript", JS % ("/api/v2/positions?page=1&size=10", "d.data.positions", "title")
            if path == "/api/v2/positions":
                p, part = self.page(q, 10)
                return 200, J, {"data": {"positions": [{"positionId": j["id"], "title": j["title"], "workLocation": j["place"], "closedAt": j["end"], "openedAt": j["reg"]} for j in part],
                                         "paging": {"page": p, "totalCount": len(self.jobs)}}}
        if k in ("fakenext1", "fakenext2") and path == self.entry_path:
            if k == "fakenext1":
                props = {"jobs": [{"id": j["id"], "title": j["title"], "location": j["place"], "deadline": j["end"], "updatedAt": j["reg"]} for j in self.jobs]}
            else:
                props = {"locale": "ko", "news": [{"newsId": 1, "headline": "신사옥 이전 안내"}], "initialState": {"recruit": {"count": len(self.jobs), "items": [
                    {"seq": j["id"], "subject": j["title"], "region": j["place"], "endYmd": j["end"], "regYmd": j["reg"], "link": self.url(j)} for j in self.jobs]}}}
            nd = json.dumps({"props": {"pageProps": props}, "page": self.entry_path, "buildId": "b1"}, ensure_ascii=False)
            rows = "".join(f"<li>{j['title']}</li>" for j in self.jobs)
            return 200, H, PAGE.format(f'<ul>{rows}</ul><script id="__NEXT_DATA__" type="application/json">{nd}</script>')
        return 404, H, "<html><body>not found</body></html>"


def m(path, job_id, title, loc, end, upd, url=None, tpl="", desc=None):
    f = {"job_id": job_id, "title": title, "location": loc, "deadline": end, "updated_at": upd}
    f.update({"apply_url": url} if url else {}, **({"description": desc} if desc else {}))
    return {"record_path": path, "fields": f, "apply_url_template": tpl, "reason": "배선 확인용"}


def all_sites():
    o = "http://127.0.0.1:%d"
    return [
        Site("fakejson1", "JSON API", 8711, "/api/recruit/list", 18, 41003, 7, "/recruit/view", "입력 URL 이 곧 JSON API. 본문까지 목록에 있음",
             m("result.list", "recruitNo", "recruitTitle", "workPlace", "closeDate", "regDate", "detailUrl", desc="contents")),
        Site("fakejson2", "JSON API", 8712, "/careers", 24, 1201, 3, "/jobs", "HTML 안에 API 경로가 적혀 있음. 10건씩 3쪽, 상세 주소는 번호로 만들어야 함",
             m("content", "id", "name", "location", "dueDate", "createdAt", tpl=o % 8712 + "/jobs/{job_id}")),
        Site("fakehidden1", "숨은 API", 8713, "/recruit", 15, 90210, 11, "/recruit/notice", "스크립트 파일이 부르는 GET API. 한 번에 전부, 상세 주소 있음",
             m("list", "noticeId", "noticeName", "area", "endDate", "startDate", "viewUrl")),
        Site("fakehidden2", "숨은 API", 8714, "/careers", 23, 5008, 5, "/positions", "스크립트 파일이 부르는 GET API. 10건씩 3쪽, 상세 주소는 번호로 만들어야 함",
             m("data.positions", "positionId", "title", "workLocation", "closedAt", "openedAt", tpl=o % 8714 + "/positions/{job_id}")),
        Site("fakenext1", "__NEXT_DATA__", 8715, "/careers", 16, 301, 2, "/careers", "공고가 pageProps 바로 아래. 상세 주소는 번호로 만들어야 함",
             m("props.pageProps.jobs", "id", "title", "location", "deadline", "updatedAt", tpl=o % 8715 + "/careers/{job_id}")),
        Site("fakenext2", "__NEXT_DATA__", 8716, "/recruit", 20, 7700, 9, "/recruit/detail", "공고가 깊은 곳에 있고 뉴스 배열이 함께 있음. 상세 주소 있음",
             m("props.pageProps.initialState.recruit.items", "seq", "subject", "region", "endYmd", "regYmd", "link")),
    ]


def serve(sites):
    """사이트마다 포트 하나. (서버들, 요청 기록 {key: [경로]})"""
    servers, log = [], {s.key: [] for s in sites}
    for s in sites:
        class H(BaseHTTPRequestHandler):
            site = s

            def do_GET(self):
                u = urlsplit(self.path); log[self.site.key].append(self.path)
                st, ct, b = self.site.respond(u.path, dict(parse_qsl(u.query)))
                b = (b if isinstance(b, str) else json.dumps(b, ensure_ascii=False)).encode()
                self.send_response(st); self.send_header("Content-Type", ct + "; charset=utf-8"); self.send_header("Content-Length", str(len(b))); self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a): pass
        sv = ThreadingHTTPServer(("127.0.0.1", s.port), H); threading.Thread(target=sv.serve_forever, daemon=True).start(); servers.append(sv)
    return servers, log
