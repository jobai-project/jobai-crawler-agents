"""회차 1번을 새 프로세스에서 돌린다. 에이전트 코드는 고치지 않고 밖에서 감싸 시간만 적는다. run_timing 이 부른다.
인자: 에이전트 코드 폴더, 사이트 이름, 저장 폴더, 시작 시각(time.time), 남은 예산(달러), real|dry"""
import json, os, sys, time
code, key, out_dir, t0, budget, mode = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4]), float(sys.argv[5]), sys.argv[6]
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[0] = code; sys.path.append(ROOT)
sys.stdout.reconfigure(encoding="utf-8")
import socket
LOCAL, ALLOWED, blocked = ("127.0.0.1", "localhost"), ("127.0.0.1", "localhost", "api.anthropic.com"), []
_gai = socket.getaddrinfo


def gai(host, *a, **k):
    h = host.decode() if isinstance(host, bytes) else host
    if h and h not in ALLOWED:
        blocked.append(h); raise OSError(f"측정 중 허용하지 않은 접속: {h}")
    return _gai(host, *a, **k)


socket.getaddrinfo = gai
import httpx
import langchain_anthropic
from agent import browser_probe, nodes
from agent.graph import run
assert os.path.abspath(nodes.__file__).startswith(os.path.abspath(code)), nodes.__file__
from evaluation.synthetic.paid import CapReached, Meter
from evaluation.timing.sites import all_sites

site = next(s for s in all_sites() if s.key == key)
visits, external, llm, spans = [], [], [], {"browser": [], "collect": []}
_req = httpx.Client.request


def request(self, method, url, **kw):
    """에이전트의 HTTP 요청. 이 컴퓨터 밖으로 가는 요청(ATS 공개 API 확인)은 보내지 않고 404 로 답한다."""
    host = httpx.URL(url).host
    if host not in LOCAL:
        external.append(str(url)); return httpx.Response(404, request=httpx.Request(method, url), text="not found")
    visits.append([round(time.time() - t0, 4), method, str(url)])
    return _req(self, method, url, **kw)


httpx.Client.request = request


def clocked(name, fn):
    def f(*a, **k):
        s = time.time()
        if name == "browser":
            visits.append([round(s - t0, 4), "BROWSER", a[0]])      # 브라우저 방문은 요청 1번으로 센다 (http_replay 와 같음)
        try:
            return fn(*a, **k)
        finally:
            spans[name].append(round(time.time() - s, 4))
    return f


_collect = nodes.collect
browser_probe.discover_api = clocked("browser", browser_probe.discover_api)
nodes.collect = clocked("collect", _collect)


class Dry:
    """배선 확인용 가짜 LLM. 비용 없음."""
    def __init__(self, **k): pass

    def invoke(self, msgs):
        r = type("R", (), {})(); first = "필드 매핑을 정하는" in msgs[0]["content"]
        r.content = json.dumps(site.dry if first else {"ok": True, "wrong": []}, ensure_ascii=False)
        r.usage_metadata = {"input_tokens": sum(len(m["content"]) for m in msgs), "output_tokens": 350 if first else 60}     # 글자=토큰으로 넉넉히
        return r


meter = Meter(budget if mode == "real" else 99)
Metered = meter.wrap(langchain_anthropic.ChatAnthropic if mode == "real" else Dry)
_invoke = Metered.invoke


def invoke(self, msgs):
    s, before, err = time.time(), meter.spent, None
    row = {"role": "map_spec" if "필드 매핑을 정하는" in msgs[0]["content"] else "verify"}; llm.append(row)
    try:
        return _invoke(self, msgs)
    except BaseException as e:
        err = f"{type(e).__name__}: {e}"[:300]; raise
    finally:
        row.update(sec=round(time.time() - s, 4), usd=round(meter.spent - before, 6), error=err)


Metered.invoke = invoke
langchain_anthropic.ChatAnthropic = Metered
state, crash, capped = {}, None, False
t_run = time.time()
try:
    state = run({"company": key, "entry_url": site.entry, "save_dir": out_dir}, trace=True)
except CapReached as e:
    capped, crash = True, str(e)
except Exception as e:
    crash = f"{type(e).__name__}: {e}"[:300]
end = time.time()
n_visits, total = len(visits), end - t0


def with_interval(gap=3.0):
    """같은 사이트 요청의 시작 간격을 gap 초 이상으로 벌렸을 때 늘어나는 시간(계산값)."""
    add, last = 0.0, -1e9
    for t, _, _ in visits[:n_visits]:
        add += max(0.0, last + gap - (t + add)); last = t + add
    return add


parts = {"startup": t_run - t0, "browser": sum(spans["browser"]), "llm": sum(c["sec"] for c in llm), "collect": sum(spans["collect"])}
parts["other"] = total - sum(parts.values())
row = {"site": key, "kind": site.kind, "status": state.get("status"), "handoff_reason": state.get("handoff_reason"), "crash": crash, "capped": capped,
       "total": round(total, 3), "parts": {k: round(v, 3) for k, v in parts.items()}, "wait_added_3s": round(with_interval(), 3),
       "path": state.get("_path"), "attempts": state.get("attempts"), "record_count": state.get("record_count"), "issues": state.get("issues"),
       "llm": llm, "browser_runs": spans["browser"], "collect_runs": spans["collect"], "requests": n_visits, "visits": visits[:n_visits],
       "external_answered_404": list(external), "blocked": list(blocked), "spent_usd": round(meter.spent, 6), "spec_yaml": None, "spec_check": None}
if state.get("status") == "done":
    # 시간을 잰 뒤에, 저장된 명세가 정답 공고를 가져오는지 본다
    import yaml
    with open(state["saved_path"], encoding="utf-8") as f:
        row["spec_yaml"] = f.read()
    try:
        spec = yaml.safe_load(row["spec_yaml"]); recs = _collect(spec)
        got = [(str(r.get("job_id")), r.get("title"), r.get("location"), r.get("deadline")) for r in recs]
        want = [(str(j["id"]), j["title"], j["place"], j["end"]) for j in site.jobs]
        row["spec_check"] = {"list_equal": sorted(got, key=str) == sorted(want, key=str), "got": len(got), "want": len(want),
                             "no_body": sum("주요 업무" not in str(r.get("description") or "") for r in recs)}
    except Exception as e:
        row["spec_check"] = {"error": f"{type(e).__name__}: {e}"[:300]}
print("\n@@RESULT@@" + json.dumps(row, ensure_ascii=False))
