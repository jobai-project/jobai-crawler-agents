"""실행기 전체를 가짜 사이트와 가짜 LLM 으로 돌린다: 녹화 → 재생 → 채점. 네트워크와 유료 호출 없음."""
import contextlib, io, json, os, tempfile, unittest
from unittest import mock
import httpx, yaml
import agent.graph                       # noqa: F401  (httpx.Client 를 바꾸기 전에 불러온다)
import langchain_anthropic
from agent import mapper, nodes
from evaluation import http_replay, run_baseline as R, score as S

Real = httpx.Client
JOBS = [{"id": i, "title": f"서버 {i}", "end": "2027-01-31", "loc": "서울"} for i in range(1, 13)]


def site(r):
    p = r.url.path
    if p == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /admin")
    if p == "/api/jobs":
        return httpx.Response(200, json={"list": JOBS})
    return httpx.Response(200, headers={"content-type": "text/html"}, content=f"<body>주요 업무 {p}</body>".encode()) if p.startswith("/jobs/") else httpx.Response(404)


class LLM:
    n = 0
    def __init__(self, **k): pass
    def invoke(self, m):
        LLM.n += 1
        v = m[0]["content"] == mapper.SYSTEM_VERIFY
        r = mock.Mock(usage_metadata={"input_tokens": 1000, "output_tokens": 100})
        r.content = '{"ok": true}' if v else json.dumps({"record_path": "list", "apply_url_template": "https://x.test/jobs/{job_id}",
            "fields": {"job_id": "id", "title": "title", "deadline": "end", "location": "loc"}})
        return r


class EndToEnd(unittest.TestCase):
    def test_record_replay_score(self):
        with tempfile.TemporaryDirectory() as t:
            w = lambda p, o: (os.makedirs(os.path.dirname(p), exist_ok=True), yaml.safe_dump(o, open(p, "w", encoding="utf-8"), allow_unicode=True))
            w(f"{t}/m.yaml", {"companies": [{"company": "acme", "type": "get_json", "entry_url": "https://x.test/api/jobs",
              "terms": {"url": "https://x.test/terms", "checked_on": "2027-01-01", "decision": "allowed"}}]})
            w(f"{t}/gold/acme.yaml", {"postings": [{"job_ids": [str(j["id"])], "title": j["title"], "apply_urls": [f"https://x.test/jobs/{j['id']}"],
              "deadline": j["end"], "location": [["서울"]], "description_includes": ["주요 업무"]} for j in JOBS]})
            sent = []
            def handler(r):
                sent.append(str(r.url)); return site(r)
            go = lambda mode, rid, *x: R.main(["--manifest", f"{t}/m.yaml", "--mode", mode, "--run-id", rid, "--runs", f"{t}/runs",
                                               "--recordings", f"{t}/rec", "--allow-network", "--allow-paid-llm", *x])
            with mock.patch.object(httpx, "Client", lambda **k: Real(transport=httpx.MockTransport(handler), **k)), \
                 mock.patch.object(langchain_anthropic, "ChatAnthropic", LLM), mock.patch.object(nodes, "_load_env", lambda: None), \
                 mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test"}), mock.patch.object(R, "browser_ready", lambda: True), \
                 mock.patch.object(http_replay.Store.__init__, "__defaults__", (3.0, lambda s: None)), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(go("record", "a"), 0)
                live = len(sent)
                self.assertEqual(len(sent), len(set(sent)) + 1)      # 목록만 probe/collect 로 두 번, 나머지는 한 번씩
                sent.clear()
                self.assertEqual(go("replay", "b"), 0)
                self.assertEqual(sent, [])
                self.assertEqual(go("replay", "c", "--max-krw", "1"), 3)   # 비용 상한에서 중단
            self.assertEqual(live, 1 + 2 + 10 + 1)                   # robots, 목록 2, 표본 상세 10, 의미 점검에 보일 가운데 상세 1
            load = lambda *p: json.load(open(os.path.join(t, "runs", *p), encoding="utf-8"))
            for rid in "ab":
                for rep in ("rep1", "rep2", "rep3"):
                    row = load(rid, "acme", rep, "run.json")
                    self.assertEqual((row["status"], row["llm"]["total"]["calls"], row["llm"]["total"]["krw"]), ("done", 2, 4.2))
                    self.assertTrue(os.path.exists(f"{t}/runs/{rid}/acme/{rep}/spec_first.yaml"))
            self.assertEqual(load("a", "acme", "rep1", "records.json"), load("b", "acme", "rep3", "records.json"))
            java = f"{t}/java.json"
            json.dump({f"acme/rep{i}": {"equal": True} for i in (1, 2, 3)}, open(java, "w"))
            s = S.score(f"{t}/runs/b", f"{t}/gold", java)
            self.assertIs(s["companies"][0]["success"], True, s["companies"][0])
            self.assertEqual(s["summary"]["false_pass"]["k"], 0)


if __name__ == "__main__":
    unittest.main()
