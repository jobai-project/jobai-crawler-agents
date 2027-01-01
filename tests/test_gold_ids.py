"""이 PC 의 임시 서버로만 확인한다. 외부 접속 없음."""
import ast, http.server, os, tempfile, threading, unittest
import yaml
from evaluation import gold_ids as G, score as S
from evaluation.run_baseline import sample_ids

card = lambda a, b: "".join(f'<li class="c"><a href="/jobs/{i}"><h4>개발자 {i}</h4></a></li>' for i in range(a, b))
page = lambda body: (200, f'<meta charset="utf-8"><b id="n">총 25건</b><ul>{body}</ul>')
LINK = '<a id="next" href="/{}">다음</a>'
SITE = {"/list": page(card(1, 11) + '<li class="c" style="display:none"><a href="/jobs/99"><h4>숨김</h4></a></li>' + LINK.format("p2")),
        "/p2": page(card(10, 21) + LINK.format("p3")), "/p3": page(card(21, 26)),
        "/scroll": page(card(1, 4) + "<script>let n=0;onscroll=()=>{if(n++<1){let u=document.querySelector('ul');u.insertAdjacentHTML('beforeend','"
                        + card(4, 6) + "')}}</script><div style='height:3000px'></div>"),
        "/deny": (403, "x"), "/wall": (200, '<div class="g-recaptcha"></div>'), "/private": page(card(1, 3)),
        "/robots.txt": (200, "User-agent: *\nDisallow: /private")}


class GoldIds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = SITE.get(self.path, (404, ""))
                self.send_response(status); self.send_header("content-type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *a): pass
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close()

    def go(self, path, **k):
        return G.crawl(self.base + path, "li.c", r"/jobs/(\d+)", "h4", gap=0, **k)

    def test_pages_scroll_and_total(self):
        rows, shown, bad, pages = self.go("/list", nxt="#next", total="#n")
        self.assertEqual([i for i, _ in rows], [str(i) for i in range(1, 26)])      # 겹친 10번은 한 번만, 숨긴 99번은 제외
        self.assertEqual((shown, bad, pages, rows[0][1]), (25, 0, 3, "개발자 1"))
        self.assertEqual(len(self.go("/scroll", scroll=True)[0]), 5)

    def test_stops(self):
        for path in ("/deny", "/wall", "/private"):
            with self.subTest(path), self.assertRaises(G.Stop):
                self.go(path)

    def test_independent_from_agent(self):
        with open(G.__file__, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertFalse({n for n in names if n.split(".")[0] in ("agent", "collector", "evaluation")}, names)

    def test_scorer_refuses_unfinished_gold(self):
        rows = [(str(i), f"t{i}") for i in range(1, 16)]
        g = G.skeleton("acme", "u", rows, 15)
        self.assertEqual({p["job_ids"][0] for p in g["postings"] if "deadline" in p}, set(sample_ids(i for i, _ in rows)))   # 채점기와 같은 표본
        with tempfile.TemporaryDirectory() as t:
            f = os.path.join(t, "acme.yaml")

            def load():
                with open(f, "w", encoding="utf-8") as h:
                    yaml.safe_dump(g, h, allow_unicode=True)
                return S.load_gold(f)
            with self.assertRaisesRegex(ValueError, "id_check"):
                load()
            g["id_check"] = dict.fromkeys(g["id_check"], True)
            with self.assertRaisesRegex(ValueError, "TODO"):
                load()
            for p in g["postings"]:
                if "deadline" in p:
                    p.update(apply_urls=["u"], deadline=None, location=None, description_includes=None)
            self.assertEqual(len(load()["postings"]), 15)


if __name__ == "__main__":
    unittest.main()
