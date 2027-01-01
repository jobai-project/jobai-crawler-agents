"""고정한 명세를 에이전트의 판정 로직에 넣어 통과·차단을 센다. 접속과 실제 LLM 호출은 없다.
  python -m evaluation.synthetic.run_cases --ref 895b5d0     (개선용만)
probe → 고정 명세 → discover_detail → verify, 통과 못 하면 원본처럼 3번까지. 다시 만든 명세도 같은 명세로 본다.
classify 와 명세 작성(LLM)은 재지 않는다. --ref worktree 면 지금 작업 폴더의 코드를 쓴다."""
import argparse, collections, io, json, os, socket, subprocess, sys, tarfile, tempfile
import httpx

REAL_CLIENT = httpx.Client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
CUR = {}


def reply(case, calls, prompt):
    """가짜 검수자. '@review' 는 틀렸다고 표시된 레코드가 프롬프트에 보일 때만 지적한다(이상적인 검수자)."""
    q = case["llm"]["replies"]; r = q[min(calls, len(q) - 1)]
    if r.startswith("!"):
        raise RuntimeError(r[1:])
    if r != "@review":
        return r
    wrong = [{"field": f, "value": v, "reason": "값이 맞지 않음"} for f, vs in wrong_values(case).items() for v in vs if json.dumps(v, ensure_ascii=False).strip('"') in prompt]
    return json.dumps({"ok": not wrong, "wrong": wrong}, ensure_ascii=False)


def wrong_values(case):
    """{필드: 틀린 값들}. 잘못된 값이 어디에도 드러나지 않는 사례는 빈 사전."""
    m, out = case["llm"], {}
    if m["visible_wrong"]:
        from collector.engine import collect
        from evaluation.synthetic.site import respond

        def h(r):
            st, ct, b = respond(case["site"], r.method, str(r.url), r.content.decode() or None)
            return httpx.Response(st, headers={"content-type": ct + "; charset=utf-8"}, content=b.encode())
        spec = {**case["spec"], "detail": case["spec"].get("detail") or {"enabled": True, "source_type": "html", "url_from": "apply_url", "body_selector": "body"}}
        with REAL_CLIENT(transport=httpx.MockTransport(h)) as cl:
            rows = [r for r in collect(spec, client=cl) if m["bad_ids"] == "*" or r["job_id"] in m["bad_ids"]]
        for f in m["visible_wrong"]:
            out[f] = list(dict.fromkeys(str(r[f])[:80] if f == "description" else str(r[f]) for r in rows if r.get(f)))
    return out


def load(code):
    """code 폴더의 에이전트를 불러오고 HTTP·브라우저·LLM 을 가짜로 바꾼다."""
    os.environ.update(LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false", ANTHROPIC_API_KEY="test")
    sys.path.insert(0, code)
    import langchain_anthropic
    from evaluation.synthetic.site import respond, sample
    import agent.browser_probe as bp
    from agent import nodes
    from agent.probe import probe_site
    if not os.path.abspath(nodes.__file__).startswith(os.path.abspath(code)):
        raise SystemExit("다른 폴더의 에이전트 코드가 불려 왔습니다: " + nodes.__file__)
    real = httpx.Client

    def handler(r):
        c = CUR["case"]
        if CUR["post"] and r.method == "GET" and r.url.path == "/careers":
            st, ct, b = 200, "text/html", "<html><body><div id=root></div></body></html>"
        else:
            st, ct, b = respond(c["site"], r.method, str(r.url), r.content.decode() or None)
        return httpx.Response(st, headers={"content-type": ct + "; charset=utf-8"}, content=b.encode())

    class Client(real):
        def __init__(self, **kw):
            super().__init__(**{**kw, "transport": httpx.MockTransport(handler)})

    class LLM:
        def __init__(self, **kw): pass

        def invoke(self, msgs):
            CUR["calls"] += 1
            r = type("R", (), {})(); r.usage_metadata = {}
            r.content = reply(CUR["case"], CUR["calls"] - 1, msgs[-1]["content"])
            return r

    def no(*a, **k): raise RuntimeError("네트워크 접근")
    socket.socket.connect = socket.create_connection = socket.getaddrinfo = no
    httpx.Client, langchain_anthropic.ChatAnthropic, nodes._load_env = Client, LLM, lambda: None

    def discover(url):
        c = CUR["case"]; ls = c["spec"]["list"]
        return {"url": ls["url"], "method": "POST", "post_data": json.dumps(ls["body"]), "sample": sample(c)} if CUR["post"] else None
    bp.discover_api = discover
    return nodes, probe_site


def judge(nodes, probe_site, case):
    ls = case["spec"]["list"]; post = ls.get("method") == "POST"
    CUR.update(case=case, calls=0, post=post)
    entry = ls["url"].rsplit("/api/", 1)[0] + "/careers" if post else ls["url"]
    probe = probe_site(case["spec"]["company"], entry)
    if probe.get("ats") or ("row_selector" not in ls and not probe.get("api_sample")):
        raise RuntimeError(f"{case['id']}: 가짜 사이트를 의도와 다르게 읽음 {probe.get('ats')} {probe.get('error')}")
    st = {"company": case["spec"]["company"], "entry_url": entry, "probe": probe, "ats": None, "attempts": 0, "max_attempts": 3}
    seen = []
    while True:
        st.update(spec=json.loads(json.dumps(case["spec"])), attempts=st["attempts"] + 1)
        st.update(nodes.discover_detail(st)); st.update(nodes.verify(st))
        seen += st["issues"]
        nxt = nodes.route_after_verify(st)
        if nxt != "map_spec":
            return {"id": case["id"], "type": case["type"], "label": case["label"], "note": case["note"], "passed": nxt == "finalize",
                    "records": st["record_count"], "attempts": st["attempts"], "llm_calls": CUR["calls"], "issues": list(dict.fromkeys(seen))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default="895b5d0"); ap.add_argument("--set", choices=("improve", "final"), default="improve")
    ap.add_argument("--improvement-finished", action="store_true", help="개선을 끝내고 최종 확인용을 한 번 잴 때만"); ap.add_argument("--out")
    a = ap.parse_args()
    if a.set == "final" and not a.improvement_finished:
        raise SystemExit("최종 확인용은 개선이 끝날 때까지 재지 않습니다.")
    with open(os.path.join(HERE, a.set + ".json"), encoding="utf-8") as f:
        cases = json.load(f)
    with tempfile.TemporaryDirectory() as tmp:
        code = ROOT
        if a.ref != "worktree":
            tar = subprocess.run(["git", "archive", a.ref, "agent", "collector"], cwd=ROOT, capture_output=True, check=True).stdout
            tarfile.open(fileobj=io.BytesIO(tar)).extractall(tmp); code = tmp
        nodes, probe_site = load(code)
        rows = [judge(nodes, probe_site, c) for c in cases]
    n = collections.Counter((r["type"], r["label"], r["passed"]) for r in rows)
    print("| 유형 | 잘못된 명세 통과 | 정상 명세 차단 |\n|---|---:|---:|")
    for t in [*dict.fromkeys(r["type"] for r in rows), None]:
        s = lambda l, p: sum(v for (x, y, z), v in n.items() if (t is None or x == t) and y == l and (p is None or z == p))
        print(f"| {t or '전체'} | {s('bad', True)}/{s('bad', None)} | {s('ok', False)}/{s('ok', None)} |")
    if a.out:
        with open(a.out, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"ref": a.ref, "set": a.set, "rows": rows}, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
