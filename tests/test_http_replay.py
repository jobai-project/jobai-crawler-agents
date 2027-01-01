"""재생은 접속하지 않고 실패해야 하고, 녹화는 robots.txt·간격·중단 규칙을 지켜야 한다."""
import os, tempfile, unittest
from unittest import mock
import httpx
from evaluation import http_replay as H
from agent.graph import run   # httpx.Client 를 바꾸기 전에 불러온다

Real = httpx.Client


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.dir, self.calls, self.slept = t.name, [], []
        self.fn = lambda r: httpx.Response(200, json={"n": 1})
        def handler(r):
            self.calls.append(str(r.url)); return self.fn(r)
        p = mock.patch.object(httpx, "Client", lambda **k: Real(transport=httpx.MockTransport(handler), **k))
        p.start(); self.addCleanup(p.stop)

    def store(self, mode="record", interval=0):
        s = H.Store(self.dir, mode, interval=interval, sleep=self.slept.append); self.addCleanup(s.close); return s


class Replay(Base):
    def test_miss_fails_without_network(self):
        self.store().scoped("probe").request("GET", "https://a.test/x")
        self.calls.clear()
        s = self.store("replay")
        self.assertEqual(s.scoped("probe").request("GET", "https://a.test/x").json(), {"n": 1})
        for role, method, url, kw in (("probe", "GET", "https://a.test/y", {}), ("collect", "GET", "https://a.test/x", {}),
                                      ("probe", "POST", "https://a.test/x", {"json": {"p": 1}}),
                                      ("probe", "GET", "https://a.test/x", {"params": {"page": 2}})):
            with self.assertRaises(H.ReplayMiss):
                s.scoped(role).request(method, url, **kw)
        self.assertEqual((self.calls, len(s.misses)), ([], 4))

    def test_miss_is_not_swallowed_by_agent(self):
        """probe 의 `except Exception` 을 지나 그래프 밖까지 나와야 한다."""
        self.fn = lambda r: httpx.Response(200, text="<div>spa</div>", headers={"content-type": "text/html"})
        self.store().scoped("probe").request("GET", "https://a.test/careers")
        self.calls.clear()
        s = self.store("replay")
        with self.assertRaises(H.ReplayMiss):
            run({"company": "a", "entry_url": "https://a.test/careers", "_client": s}, trace=True)
        self.assertEqual(self.calls, [])

    def test_missing_or_tampered_recording(self):
        with self.assertRaises(FileNotFoundError):
            H.Store(os.path.join(self.dir, "none"), "replay")
        s = self.store(); s.scoped("probe").request("GET", "https://a.test/x")
        f = os.path.join(self.dir, "bodies", os.listdir(os.path.join(self.dir, "bodies"))[0])
        open(f, "wb").write(b"{}")
        with self.assertRaises(RuntimeError):
            self.store("replay").scoped("probe").request("GET", "https://a.test/x")


class Policy(Base):
    def test_robots_rules(self):
        t = "User-agent: *\nDisallow: /private\nAllow: /private/jobs\nDisallow: /*.pdf$\n\nUser-agent: badbot\nDisallow: /\n"
        for path, ok in (("/", True), ("/private/x", False), ("/private/jobs/1", True), ("/a.pdf", False), ("/a.pdf?x=1", True)):
            self.assertEqual(H.robots_allows(t, path), ok, path)
        self.assertFalse(H.robots_allows("User-agent: *\nDisallow: /", "/x"))
        self.assertTrue(H.robots_allows("", "/x"))

    def site(self, pages, robots=None):
        """pages: 경로 또는 전체 주소 → 응답. robots: 호스트 → 응답(없으면 404)."""
        def fn(r):
            if r.url.path == "/robots.txt":
                return (robots or {}).get(r.url.host, httpx.Response(404))
            return pages.get(f"{r.url.host}{r.url.path}") or pages.get(r.url.path) or httpx.Response(200, json={})
        self.fn = fn

    def refused(self, s, url, role="probe"):
        n = len(self.calls)
        with self.assertRaises(H.PolicyDenied):
            s.scoped(role).request("GET", url)
        self.assertEqual(self.calls[n:], [])

    def test_robots_disallow_blocks_only_that_path(self):
        self.site({}, {"a.test": httpx.Response(200, text="User-agent: *\nDisallow: /x")})
        s = self.store()
        with self.assertRaises(H.PolicyDenied):
            s.scoped("probe").request("GET", "https://a.test/x")
        self.assertEqual(self.calls, ["https://a.test/robots.txt"])
        s.scoped("probe").request("GET", "https://a.test/y")
        self.assertIsNone(s.stopped)

    def test_unknown_robots_stops_site(self):
        for i, bad in enumerate((httpx.Response(500), httpx.Response(403), httpx.Response(401),
                                 httpx.Response(200, headers={"content-type": "text/html"}, text="<title>Just a moment...</title>"))):
            self.site({}, {"a.test": bad}); self.calls.clear()
            s = H.Store(os.path.join(self.dir, str(i)), "record", interval=0)
            with self.assertRaises(H.PolicyDenied):
                s.scoped("probe").request("GET", "https://a.test/x")
            self.assertEqual(self.calls, ["https://a.test/robots.txt"])
            self.refused(s, "https://b.test/x")

    def test_one_403_or_captcha_stops_whole_site_and_survives_rerun(self):
        html = {"content-type": "text/html; charset=utf-8"}
        bad = {"403": httpx.Response(403), "429": httpx.Response(429), "503": httpx.Response(503),
               "challenge": httpx.Response(200, headers={**html, "cf-mitigated": "challenge"}, text="x"),
               "widget": httpx.Response(200, headers=html, text='<div class="g-recaptcha" data-sitekey="k"></div>')}
        for name, resp in bad.items():
            with self.subTest(name):
                self.site({"/3": resp}); root = os.path.join(self.dir, name)
                s = H.Store(root, "record", interval=0)
                s.scoped("probe").request("GET", "https://a.test/1")
                s.scoped("probe").request("GET", "https://a.test/3")      # 첫 요청이 아니어도 한 번이면 멈춘다
                self.refused(s, "https://a.test/4"); self.refused(s, "https://other.test/4", "collect")
                again = H.Store(root, "record", interval=0)
                self.refused(again, "https://a.test/5")
                self.assertEqual(again.scoped("probe").request("GET", "https://a.test/1").status_code, 200)   # 저장분은 사용

    def test_captcha_script_alone_is_not_a_stop(self):
        self.site({"/1": httpx.Response(200, headers={"content-type": "text/html"},
                                        text='<script src="https://www.google.com/recaptcha/api.js"></script><p>채용</p>')})
        s = self.store(); s.scoped("probe").request("GET", "https://a.test/1")
        self.assertIsNone(s.stopped)

    def test_redirect_target_robots(self):
        go = httpx.Response(302, headers={"location": "https://b.test/jobs"})
        for name, robots, stopped in (("금지", httpx.Response(200, text="User-agent: *\nDisallow: /"), False), ("확인 불가", httpx.Response(500), True)):
            with self.subTest(name):
                self.site({"a.test/x": go}, {"b.test": robots}); self.calls.clear()
                s = H.Store(os.path.join(self.dir, name), "record", interval=0)
                with self.assertRaises(H.PolicyDenied):
                    s.scoped("probe").request("GET", "https://a.test/x")
                self.assertEqual(self.calls, ["https://a.test/robots.txt", "https://a.test/x", "https://b.test/robots.txt"])
                self.assertEqual(bool(s.stopped), stopped)
        self.site({"a.test/x": go, "b.test/jobs": httpx.Response(200, json={"n": 2})})
        for role in ("probe", "collect"):
            s = self.store(); r = s.scoped(role).request("GET", "https://a.test/x")
            self.assertEqual((r.json(), str(r.url)), ({"n": 2}, "https://b.test/jobs"))
            self.calls.clear()
            r = self.store("replay").scoped(role).request("GET", "https://a.test/x")
            self.assertEqual((r.json(), str(r.url), self.calls), ({"n": 2}, "https://b.test/jobs", []))

    def test_redirect_loop_and_interval(self):
        self.site({"/x": httpx.Response(302, headers={"location": "https://a.test/x"})})
        with self.assertRaises(httpx.TooManyRedirects):
            self.store().scoped("probe").request("GET", "https://a.test/x")
        self.site({"/y": httpx.Response(302, headers={"location": "https://a.test/z"})}); self.slept.clear()
        s = H.Store(os.path.join(self.dir, "i"), "record", interval=3, sleep=self.slept.append)
        s.scoped("probe").request("GET", "https://a.test/y")
        self.assertEqual(len(self.slept), 2)                       # robots → y → z
        self.assertTrue(all(2.5 < x <= 3 for x in self.slept))

    def test_secrets_not_stored(self):
        self.fn = lambda r: httpx.Response(200, json={}, headers={"set-cookie": "sid=SECRET1"})
        self.store().scoped("collect").request("GET", "https://a.test/x", headers={"Cookie": "SECRET2", "X-A": "1"})
        text = open(os.path.join(self.dir, "index.jsonl"), encoding="utf-8").read()
        self.assertNotIn("SECRET", text); self.assertIn("X-A", text)


class BrowserGuard(unittest.TestCase):
    """실제 Chromium 을 이 PC 의 임시 서버에만 붙여 확인한다."""

    def run_site(self, routes):
        import http.server, threading
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                status, ctype, body = routes.get(self.path, (404, "text/plain", ""))
                self.send_response(status); self.send_header("content-type", ctype)
                if status == 302:
                    self.send_header("location", body); body = ""
                self.end_headers(); self.wfile.write(body.encode())

            def log_message(self, *a): pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        return H.Store(t.name, "record", interval=0), f"http://127.0.0.1:{srv.server_port}", hits

    def test_guard(self):
        from agent.browser_probe import discover_api
        jobs = '{"list": [{"title": "a", "id": 1}], "total": 1}'
        page = "<script>fetch('/api/jobs').then(()=>setTimeout(()=>fetch('/api/more'),300))</script>"
        ok = {"/careers": (200, "text/html", page), "/api/jobs": (200, "application/json", jobs), "/api/more": (200, "application/json", "{}")}
        s, base, hits = self.run_site(ok)
        self.assertEqual(s.scoped("probe").discover_api(base + "/careers", discover_api)["url"], base + "/api/jobs")
        self.assertIsNone(s.stopped); self.assertIn("/api/more", hits)

        s, base, hits = self.run_site({**ok, "/api/jobs": (403, "application/json", "{}")})
        with self.assertRaises(RuntimeError):
            s.scoped("probe").discover_api(base + "/careers", discover_api)
        self.assertIn("403", s.stopped); self.assertNotIn("/api/more", hits)

        s, base, hits = self.run_site({**ok, "/robots.txt": (200, "text/plain", "User-agent: *\nDisallow: /login"),
                                       "/careers": (200, "text/html", "<script>location.href='/login'</script>"), "/login": (200, "text/html", "x")})
        s.scoped("probe").discover_api(base + "/careers", discover_api)
        self.assertNotIn("/login", hits)


if __name__ == "__main__":
    unittest.main()
