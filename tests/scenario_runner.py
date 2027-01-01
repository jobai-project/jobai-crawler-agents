"""같은 가짜 입력으로 에이전트를 돌려 결과를 JSON 으로 낸다. 기준 태그 코드와 현재 코드 양쪽에서 실행된다.
사용: python scenario_runner.py <코드 경로> <작업 폴더> <plain|record|replay>
소켓을 막고 httpx 전송 계층과 ChatAnthropic, 브라우저 탐색만 가짜로 바꾼다. 에이전트 코드는 바꾸지 않는다."""
import json, os, shutil, socket, sys
sys.dont_write_bytecode = True
os.environ.update(LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false", ANTHROPIC_API_KEY="test")
code, work, mode = sys.argv[1:4]
sys.path.insert(0, code)


def _no(*a, **k):
    raise RuntimeError("테스트 중 네트워크 접근")


import asyncio, httpx, yaml                      # noqa: E402
import langchain_anthropic                       # noqa: E402
socket.socket.connect = socket.create_connection = socket.getaddrinfo = _no
import agent.browser_probe as BP                 # noqa: E402
import agent.graph as G                          # noqa: E402
from agent import mapper, nodes                  # noqa: E402
nodes._load_env = lambda: None

HTTP, SENT, LLM = {}, [], []
RealClient = httpx.Client


def handler(req):
    if mode == "replay":
        _no()
    if req.url.path == "/robots.txt":
        return httpx.Response(404)
    ua = req.headers.get("user-agent")
    SENT.append([req.method, str(req.url), ua, req.headers.get("accept"), req.content.decode() or None,
                 req.extensions["timeout"]["read"]])
    out = HTTP["fn"](req)
    if isinstance(out, Exception):
        raise out
    return out


class FakeClient(RealClient):
    def __init__(self, **kw):
        super().__init__(transport=httpx.MockTransport(handler), **kw)


httpx.Client = FakeClient


class FakeLLM:
    def __init__(self, **kw):
        self.kw = kw

    def invoke(self, msgs):
        verify = msgs[0]["content"] == mapper.SYSTEM_VERIFY
        LLM.append(["verify" if verify else "map", self.kw, msgs])
        q = HTTP["verify"] if verify else HTTP["map"]
        out = q.pop(0) if len(q) > 1 else q[0]
        if isinstance(out, Exception):
            raise out
        r = type("R", (), {})()
        r.content = out
        r.usage_metadata = {"input_tokens": 1000 if not verify else 400, "output_tokens": 200 if not verify else 50}
        return r


langchain_anthropic.ChatAnthropic = FakeLLM
J = lambda o, s=200: httpx.Response(s, json=o)
H = lambda t, s=200: httpx.Response(s, headers={"content-type": "text/html; charset=utf-8"}, content=t.encode())
OK = '{"ok": true, "wrong": []}'
jobs = lambda a, b: [{"id": i, "title": f"개발자 {i}", "end": "2027-01-31", "loc": "서울"} for i in range(a, b)]
MAP = lambda path="list", **f: json.dumps({"record_path": path, "apply_url_template": "https://x.test/jobs/{job_id}",
                                           "fields": {"job_id": "id", "title": "title", **f}, "reason": "근거"})
nd = lambda props: '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": props}}) + "</script></html>"
queries = lambda key, data: {"dehydratedState": {"queries": [{"queryKey": key, "state": {"data": data}}]}}


def api(payload, detail=lambda r: H(f"<body>본문 {r.url.path}</body>")):
    return lambda r: J(payload) if "/api/" in r.url.path else detail(r)


def paged(r):
    if "/api/" not in r.url.path:
        return H(f"<body>본문 {r.url.path}</body>")
    p = int(r.url.params.get("page", 1))
    return J({"totalPages": 3, "list": jobs(p * 10 - 9, p * 10 + 1) if p <= 3 else []})


def greeting(r):
    if "/o/" in r.url.path:
        return H(nd(queries(["career", "getOpeningById", 1], {"data": {"openingsInfo": {"detail": "상세"}}})))
    return H(nd(queries(["openings"], [{"openingId": 1, "title": "서버"}, {"openingId": 2, "title": "인재풀 등록"}]))) \
        if r.url.path == "/ko/apply" else H("<html></html>")


def gh(r):
    if "greenhouse" in r.url.host:
        return J({"jobs": [{"id": 1, "title": "SRE", "updated_at": "2026-01-01", "content": "d", "location": {"name": "Seoul"}}]})
    return H("<a href='https://boards.greenhouse.io/v1/boards/acme/jobs'>x</a>")


def lever(r):
    if "lever" in r.url.host:
        return J([{"id": "a", "text": "SRE", "createdAt": 1, "applyUrl": "https://l/a", "categories": {}, "descriptionPlain": "d"}])
    return H("no", 404)


detail = lambda r: H(f"<body>본문 {r.url.path}</body>") if r.url.path in ("/jobs/1", "/jobs/2") else H("no", 404)
nxt = lambda r: H(nd({"list": jobs(1, 4)})) if r.url.path == "/careers" else detail(r)
spa = lambda r: H("<div id=root></div>") if r.url.path == "/careers" else (J({"list": jobs(1, 4)}) if r.url.path == "/hidden" else detail(r))
U = "https://x.test/api/jobs"
C = "https://x.test/careers"
S = {
    "json_get": (U, api({"list": jobs(1, 4)}), [MAP()], [OK], None),
    "json_nested_total_false_pass": (U, api({"paging": {"total": 300}, "list": jobs(1, 31)}), [MAP()], [OK], None),
    "json_top_total_retry_to_human": (U, api({"totalCount": 300, "list": jobs(1, 31)}), [MAP()], [OK], None),
    "json_paged": (U + "?page=1&size=10", paged, [MAP()], [OK], None),
    "semantic_retry_then_ok": (U, api({"list": jobs(1, 4)}), [MAP(location="end"), MAP(location="loc")],
                               ['{"ok": false, "wrong": [{"field": "location", "value": "2027-01-31", "reason": "날짜"}]}', OK], None),
    "missing_title": (U, api({"list": jobs(1, 4)}), [MAP(title="nope")], [OK], None),
    "zero_records": (U, api({"list": jobs(1, 4)}), [MAP("wrong")], [OK], None),
    "llm_parse_fail": (U, api({"list": jobs(1, 4)}), ["not json"], [OK], None),
    "llm_error": (U, api({"list": jobs(1, 4)}), [RuntimeError("401")], [OK], None),
    "verify_llm_error": (U, api({"list": jobs(1, 4)}), [MAP()], [RuntimeError("529")], None),
    "detail_500": (U, api({"list": jobs(1, 4)}, lambda r: H("x", 500)), [MAP()], [OK], None),
    "greeting": ("https://acme.career.greetinghr.com/ko/main", greeting, ["-"], ["-"], None),
    "greenhouse": ("https://acme.test/jobs", gh, ["-"], ["-"], None),
    "lever_weak_404": ("https://acme2.test/jobs", lever, ["-"], ["-"], None),
    "next_data": (C, nxt, [MAP("props.pageProps.list")], [OK], None),
    "browser_post": (C, spa, [MAP()], [OK], {"url": "https://x.test/hidden", "method": "POST", "post_data": '{"page": 1}',
                                             "sample": {"list": jobs(1, 4)}}),
    "browser_get": (C, spa, [MAP()], [OK], {"url": "https://x.test/hidden", "method": "GET", "post_data": None,
                                            "sample": {"list": jobs(1, 4)}}),
    "spa_not_found": (C, lambda r: H("<div id=root></div>") if r.url.path == "/careers" else H("no", 404), ["-"], ["-"], None),
    "html_ssr": (C, lambda r: H("<a href='/list.do'>공고</a>"), ["-"], ["-"], None),
    "blocked_403": (C, lambda r: H("denied", 403), ["-"], ["-"], None),
    "timeout": (C, lambda r: httpx.ConnectTimeout("시간 초과"), ["-"], ["-"], None),
}

if __name__ == "__main__":
    result = {}
    for name, (url, fn, mp, vf, browser) in S.items():
        HTTP.update(fn=fn, map=list(mp), verify=list(vf))
        SENT.clear(); LLM.clear()
        found = []
        BP.discover_api = lambda u, b=browser: (_no() if mode == "replay" else found.append(u)) or b
        out = os.path.join(work, mode, name)
        shutil.rmtree(out, ignore_errors=True)
        init = {"company": "acme", "entry_url": url, "save_dir": out}
        extra = {}
        if mode == "plain":
            state = G.run(init, trace=True)
        else:
            from agent.runlog import RunLog, recording, failure_type
            from evaluation.http_replay import Store
            store = Store(os.path.join(work, "rec", name), mode, interval=0)
            log = RunLog(store.clock_adjust)
            with recording(log):
                state = G.run({**init, "_client": store}, trace=True)
            store.close()
            extra = {"failure": failure_type(state, log), "totals": log.totals(), "nodes": [r["node"] for r in log.nodes],
                     "times_ok": all(r["sec"] >= 0 or mode == "record" for r in log.nodes), "denied": store.denied,
                     "misses": store.misses, "first_spec": log.specs[0]["spec"] if log.specs else None}
        state.pop("_client", None); state.pop("save_dir", None)
        path = state.pop("saved_path", None)
        result[name] = {"yaml": open(path, encoding="utf-8").read() if path else None, "state": state,
                        "sent": list(SENT), "browser": found, "llm": json.loads(json.dumps(LLM)), "extra": extra}
    with open(os.path.join(work, mode + os.environ.get("OUT_SUFFIX", "") + ".json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
