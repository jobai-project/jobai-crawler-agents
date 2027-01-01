"""운영 Java 엔진을 녹화로 돌리는 비교가 같음/다름/판정 불가를 가려내는지 확인한다.
백엔드 소스, JDK, Gradle 캐시가 없으면 건너뛴다."""
import json, os, shutil, tempfile, unittest
from unittest import mock
import httpx, yaml
from evaluation import java_compare as JC
from evaluation.http_replay import Store
from evaluation.run_baseline import collect_records

BACKEND = os.environ.get("BACKEND_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "backend"))
CACHE = os.path.expanduser("~/.gradle/caches/modules-2/files-2.1")
Real = httpx.Client
jobs = lambda a, b: [{"id": i, "t": f"개발자 {i}", "loc": ["서울", "판교"], "end": "2027-01-31"} for i in range(a, b)]


def site(r):
    q = r.url.params
    if r.url.path == "/robots.txt":
        return httpx.Response(404)
    if r.url.path.startswith("/d/"):
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content="<body><p>주요 업무</p><p>서버 &amp; DB</p></body>".encode())
    if r.url.path == "/offset":
        o = int(q.get("from", 0)); return httpx.Response(200, json={"list": jobs(o + 1, min(o + 11, 26))})
    p = int(q.get_list("page")[-1]) if "page" in q else 1
    return httpx.Response(200, json={"totalPages": 2, "list": jobs(p * 5 - 4, p * 5 + 1) if p <= 2 else []})


def spec(url, pg, **k):
    return {"company": "acme", "source_type": "json", "crawler": "declarative",
            "list": {"url": url, "response_path": "list", "method": "GET", **k}, "pagination": pg, "required": ["job_id", "title"],
            "fields": {"job_id": "id", "title": "t", "location": "loc", "deadline": "end"},
            "apply_url": {"template": "https://x.test/d/{job_id}"},
            "detail": {"enabled": True, "source_type": "html", "url_from": "apply_url", "body_selector": "body"}}


@unittest.skipUnless(os.path.isdir(os.path.join(BACKEND, JC.PKG)) and shutil.which("javac") and os.path.isdir(CACHE), "백엔드/JDK/캐시 없음")
class JavaCompare(unittest.TestCase):
    def test_three_outcomes(self):
        S = {"none": spec("https://x.test/api?q=dev", {"type": "none"}),
             "paged": spec("https://x.test/api", {"type": "page_number", "param": "page", "start": 1}),
             "encoded_url": spec("https://x.test/api?q=%EA%B0%9C%EB%B0%9C", {"type": "none"}),      # Java 는 % 를 다시 인코딩
             "paged_total": spec("https://x.test/api", {"type": "page_number", "param": "page", "start": 1, "total_pages_path": "totalPages"}),
             "dup_page_param": spec("https://x.test/api?page=1", {"type": "page_number", "param": "page", "start": 1}),
             "offset": spec("https://x.test/offset", {"type": "offset", "param": "from", "start": 0}),
             "post_body": spec("https://x.test/api", {"type": "none"}, body={"a": 1}, method="POST")}
        with tempfile.TemporaryDirectory() as tmp:
            js, py = [], {}
            with mock.patch.object(httpx, "Client", lambda **k: Real(transport=httpx.MockTransport(site), **k)):
                for n, s in S.items():
                    st = Store(os.path.join(tmp, n), "record", interval=0)
                    py[n] = collect_records(s, st)
                    if n == "offset":                      # Java 가 추가로 보내는 요청도 녹화해 두 결과를 실제로 비교
                        st.scoped("collect").request("GET", "https://x.test/offset", params={"from": 100})
                    st.close()
                    p = os.path.join(tmp, n + ".yaml")
                    yaml.safe_dump(s, open(p, "w", encoding="utf-8"), allow_unicode=True)
                    js.append({"id": n, "spec": p, "recording": os.path.join(tmp, n)})
            raw = JC.run_java(js, BACKEND, CACHE)
            got = {n: JC.compare(py[n], v) for n, v in raw.items()}
        self.assertEqual({n: g["equal"] for n, g in got.items()},
                         {"none": True, "paged": True, "encoded_url": None, "paged_total": False, "dup_page_param": None,
                          "offset": False, "post_body": False}, got)
        self.assertEqual(got["dup_page_param"]["missing_urls"], ["https://x.test/api?page=1&page=1"])
        self.assertIn("total_pages_path", got["paged_total"]["why"])     # 운영 Pagination 클래스에 없는 필드라 명세를 못 읽음
        self.assertIn("Python 25, Java 10", got["offset"]["why"])


if __name__ == "__main__":
    unittest.main()
