"""통과 전 점검(수정안 4~8번)의 규칙을 사례 파일과 다른 모양의 입력으로 확인한다. 접속과 실제 LLM 호출은 없다."""
import glob, json, os, re, sys, unittest
from datetime import date
from unittest import mock
import httpx
import langchain_anthropic

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import yaml  # noqa: E402
from agent import java_contract, nodes  # noqa: E402
from agent.probe import detect_pagination  # noqa: E402

BACKEND = os.path.join(os.path.dirname(ROOT), "backend", "src", "main")

OK = '{"ok": true, "wrong": []}'
bad = lambda f, v, why="다른 값": json.dumps({"ok": False, "wrong": [{"field": f, "value": v, "reason": why}]}, ensure_ascii=False)
JOBS = [{"no": f"R-{i}", "nm": f"직무 {i}", "until": "2099-12-31"} for i in range(6)]
SPEC = {"company": "t", "source_type": "json", "crawler": "declarative", "list": {"url": "https://t.test/list", "method": "GET", "response_path": "rows"},
        "pagination": {"type": "none"}, "required": ["job_id", "title"], "fields": {"job_id": "no", "title": "nm", "deadline": "until"}}


def shown(prompt):
    """프롬프트에 보인 {필드: 값들}."""
    body = prompt.split("[필드별 값]\n")[1].split("\n\n[출력 형식]")[0]
    return {b.split("\n")[0][3:]: [json.loads(x[2:]) for x in b.split("값:\n")[1].splitlines()] for b in body.split("\n\n")}


def verify(doc, replies=(OK,), spec=None, detail=None):
    """목록 응답(또는 요청→응답 함수)과 가짜 LLM 답으로 verify 를 돌린다. (결과, LLM 에 보낸 글)"""
    sent, q = [], list(replies)

    class LLM:
        def __init__(self, **kw): pass

        def invoke(self, msgs):
            sent.append(msgs[-1]["content"]); r = q.pop(0) if len(q) > 1 else q[0]
            if isinstance(r, Exception):
                raise r
            return mock.Mock(content=r, usage_metadata={})

    def site(r):
        if r.url.path.startswith("/d/"):
            st, body = detail(r.url.path[3:])
            return httpx.Response(st, headers={"content-type": "text/html; charset=utf-8"}, content=body.encode())
        return httpx.Response(200, json=doc(r) if callable(doc) else doc)
    with httpx.Client(transport=httpx.MockTransport(site)) as c, mock.patch.object(langchain_anthropic, "ChatAnthropic", LLM), \
            mock.patch.object(nodes, "_load_env", lambda: None):
        out = nodes.verify({"spec": json.loads(json.dumps(spec or SPEC)), "_client": c, "attempts": 1})
    return out, sent


class Semantic(unittest.TestCase):
    def test_unreadable_answers_go_to_human(self):
        for r in (RuntimeError("500"), "문제가 있어 보입니다", '{"wrong": []}', '{"ok": null}', "[]"):
            with self.subTest(r=str(r)):
                out, sent = verify({"rows": JOBS}, [r])
                self.assertEqual((out["verified"], len(sent), nodes.route_after_verify({**out, "attempts": 1})), (False, 2, "to_human"))

    def test_second_answer_is_used(self):
        self.assertTrue(verify({"rows": JOBS}, [RuntimeError("503"), OK])[0]["verified"])
        out, _ = verify({"rows": JOBS}, ["음", bad("title", "직무 0", "틀림")])
        self.assertEqual((out["issues"], nodes.route_after_verify({**out, "attempts": 1})), (["의미점검: title 값 '직무 0' - 틀림"], "map_spec"))

    def test_blocks_only_on_values_that_were_shown(self):
        long = "담당 업무 " * 100
        rows = [{"no": f"R-{i}", "nm": f"직무 {i}", "until": "2099-12-31", "body": long, "etc": "기타"} for i in range(9)]
        spec = {**SPEC, "fields": {**SPEC["fields"], "description": "body", "memo": "etc"}}
        for f, v, blocked in (("title", "직무 0", True), ("title", " 직무  7 ", True), ("deadline", "2099-12-31", True), ("description", "담당 업무 담당", True),
                              ("title", "직무", False), ("title", "없는 제목", False), ("job_id", "직무 0", False), ("deadline", "", False), ("deadline", None, False),
                              ("job_id", "R-1", False), ("location", "서울", False), ("memo", "기타", False), (["title"], "직무 0", False)):
            with self.subTest(field=f, value=v):
                out, sent = verify({"rows": rows}, [bad(f, v)], spec)
                self.assertEqual((out["verified"], len(sent)), (not blocked, 1))
        self.assertNotIn("기타", sent[0])

    def test_empty_values_are_not_shown(self):
        rows = [{**j, "until": None if i else "2099-12-31"} for i, j in enumerate(JOBS)]
        self.assertEqual(shown(verify({"rows": rows})[1][0])["deadline"], ["2099-12-31"])
        self.assertNotIn("deadline", shown(verify({"rows": [{**j, "until": None} for j in JOBS]})[1][0]))

    def test_every_shown_record_has_its_detail(self):
        spec = {**SPEC, "apply_url": {"template": "https://t.test/d/{job_id}"}, "detail": {"enabled": True, "source_type": "html", "url_from": "apply_url", "body_selector": "body"}}
        asked = []
        _, sent = verify({"rows": JOBS}, spec=spec, detail=lambda i: asked.append(i) or (200, f"<body>본문 {i}</body>"))
        self.assertEqual((asked, shown(sent[0])["description"]), (["R-0", "R-2", "R-5"], ["본문 R-0", "본문 R-2", "본문 R-5"]))

    def test_answers_in_another_form_go_to_human(self):
        for r in ('{"ok": false}', '{"ok": false, "wrong": [], "reason": "회사명"}', '{"ok": false, "wrong": "title"}', '{"ok": false, "wrong": ["title: 직무 0"]}',
                  '{"ok": false, "wrong": [{"field": "title", "value": "직무 0"}]}'):
            with self.subTest(r=r):
                out, sent = verify({"rows": JOBS}, [r])
                self.assertEqual((out["verified"], out.get("semantic_unavailable"), len(sent)), (False, True, 2))


class Completeness(unittest.TestCase):
    def blocked(self, doc, **kw):
        out, sent = verify(doc, **kw)
        self.assertEqual(len(sent), 0 if not out["verified"] else 1)      # 막힐 명세에는 유료 호출을 하지 않는다
        return not out["verified"]

    def test_more_than_received(self):
        for extra in ({"total_items": 7}, {"meta": {"totalRecords": "60"}}, {"pageInfo": {"hasNextPage": True}}, {"has_more": True}):
            with self.subTest(extra=extra):
                self.assertTrue(self.blocked({"rows": JOBS, **extra}))

    def test_not_a_missing_page(self):
        for extra in ({"total": 6}, {"total": "6"}, {"total": 1}, {"total": None}, {"total": True}, {"totalViews": 900}, {"meta": {"total": 6}},
                      {"hasNext": False}, {"banner": {"total": 40}}, {"related": {"paging": {"hasNext": True}}}):
            with self.subTest(extra=extra):
                self.assertFalse(self.blocked({"rows": JOBS, **extra}))

    def test_compares_before_filter(self):
        rows = [{**j, "open": i < 2} for i, j in enumerate(JOBS)]
        spec = {**SPEC, "fields": {**SPEC["fields"], "open": "open"}, "filter": {"field": "open", "in": [True]}}
        self.assertFalse(self.blocked({"rows": rows, "total": 6}, spec=spec))
        self.assertTrue(self.blocked({"rows": rows, "total": 9}, spec=spec))

    def test_all_pages_together(self):
        page = lambda r: {"rows": JOBS[(int(r.url.params["p"]) - 1) * 4:][:4], "total": 6, "hasNext": r.url.params["p"] == "1"}
        self.assertFalse(self.blocked(page, spec={**SPEC, "pagination": {"type": "page_number", "param": "p", "start": 1}}))


class Details(unittest.TestCase):
    SPEC = {**SPEC, "apply_url": {"template": "https://t.test/d/{job_id}"},
            "detail": {"enabled": True, "source_type": "html", "url_from": "apply_url", "body_selector": "article"}}

    def passed(self, detail, rows=JOBS, **spec):
        return verify({"rows": rows}, spec={**self.SPEC, **spec}, detail=detail)[0]["verified"]

    def test_no_usable_detail(self):
        for name, d in {"410": lambda i: (410, "x"), "셀렉터 없음": lambda i: (200, f"<p>{i}</p>"), "빈 본문": lambda i: (200, "<article> </article>"),
                        "같은 본문": lambda i: (200, "<article>잠시 후 다시 시도해 주세요</article>"),
                        "줄바꿈만 다름": lambda i: (200, f"<article>점검{' ' * int(i[-1])} 중</article>")}.items():
            with self.subTest(name):
                self.assertFalse(self.passed(d))
        self.assertFalse(self.passed(lambda i: (200, "x"), apply_url={"template": "https://t.test/d/{nope}"}))   # 상세 주소를 못 만듦

    def test_partly_usable_detail(self):
        good = lambda i: (200, f"<article>{i} 업무</article>")
        self.assertTrue(self.passed(good))
        self.assertTrue(self.passed(lambda i: (404, "") if i == "R-0" else good(i)))
        self.assertTrue(self.passed(lambda i: (200, "<article></article>") if i == "R-1" else good(i)))
        self.assertTrue(self.passed(good, rows=JOBS[:1]))

    def test_spec_without_detail(self):
        self.assertTrue(verify({"rows": JOBS})[0]["verified"])


class JavaContract(unittest.TestCase):
    @unittest.skipUnless(os.path.isdir(BACKEND), "백엔드 저장소 없음")
    def test_keys_match_backend_classes(self):
        for path, cls in {"": "CrawlSpec", "list": "ListSpec", "list.select": "SelectSpec", "pagination": "Pagination", "filter": "FilterSpec",
                          "metadata_extraction": "MetadataExtractionSpec"}.items():
            with open(os.path.join(BACKEND, "java/com/jobai/backend/domain/crawler/spec", cls + ".java"), encoding="utf-8") as f:
                names = re.findall(r"private [\w<>, ]+? (\w+)\s*(?:=[^;]*)?;", f.read())
            with self.subTest(cls):
                self.assertEqual({re.sub(r"([A-Z])", lambda m: "_" + m[1].lower(), n) for n in names}, java_contract.KEYS[path])

    @unittest.skipUnless(os.path.isdir(BACKEND), "백엔드 저장소 없음")
    def test_running_specs_are_accepted(self):
        files = [p for p in glob.glob(os.path.join(BACKEND, "resources", "specs", "*.yaml")) if not p.endswith("testco.yaml")]   # testco 는 문법이 깨진 시험 파일
        self.assertGreaterEqual(len(files), 18)
        for p in files:
            with open(p, encoding="utf-8") as f, self.subTest(os.path.basename(p)):
                self.assertEqual(java_contract.problems(yaml.safe_load(f)), [])

    def test_offset_step(self):
        s = lambda **kw: {**SPEC, "pagination": {"type": "offset", "param": "from", **kw}}
        self.assertEqual(java_contract.problems(s(), (100, 100, 30, 0)), [])      # 기본값 100 과 같으면 size 가 없어도 된다
        self.assertEqual(java_contract.problems(s(), (30, 0)), [])                 # 한 쪽뿐이면 건너뛸 것이 없다
        self.assertEqual(java_contract.problems(s(size=15), (15, 15, 2, 0)), [])
        self.assertTrue(java_contract.problems(s(), (15, 15, 2, 0)))
        self.assertTrue(java_contract.problems(s(size=20), (15, 15, 2, 0)))

    def test_page_limit(self):
        s = lambda **kw: {**SPEC, "pagination": {"type": "page_number", "param": "p", **kw}}
        self.assertEqual(java_contract.problems(s(), (9,) * 49 + (0,)), [])
        self.assertTrue(java_contract.problems(s(), (9,) * 50 + (0,)))
        self.assertEqual(java_contract.problems(s(max_pages=120), (9,) * 60 + (0,)), [])

    def test_probe_writes_specs_java_can_run(self):
        rows = [{"a": 1}] * 15
        for doc, params in (({"totalPages": 70, "rows": rows}, {"page": "1"}), ({"total": 1000, "data": {"rows": rows}}, {"offset": "0"}),
                            ({"total": 40, "rows": rows}, {"start": "0"}), ({"rows": rows}, {"pageNo": "1"})):
            pg = detect_pagination(doc, params)
            n = 15 if pg["type"] == "offset" else 9
            pages = doc.get("totalPages") or -(-doc.get("total", 40) // 15)
            with self.subTest(pg=pg):
                self.assertEqual(java_contract.problems({**SPEC, "pagination": pg}, (n,) * pages + (0,)), [])

    def test_repeating_last_page_stops(self):
        asked = []

        def page(r):
            asked.append(r.url.params["p"]); return {"rows": JOBS[:4] if r.url.params["p"] == "1" else JOBS[4:]}
        out, _ = verify(page, spec={**SPEC, "pagination": {"type": "page_number", "param": "p", "start": 1}})
        self.assertEqual((asked, out["verified"]), (["1", "2", "3"], False))
        self.assertIn("중복", out["issues"][0])


class Deadlines(unittest.TestCase):
    TODAY = date(2027, 3, 10)

    def past(self, *values):
        return bool(nodes._check_deadlines([{"title": "a", "deadline": v} for v in values], self.TODAY))

    def test_past(self):
        for v in ("2027-03-09", "2027.3.9 23:59:59", "2027/03/09", "20270309", "2027-03-09T23:59:59+09:00", 1804500000000 - 86400000 * 2):
            with self.subTest(v=v):
                self.assertTrue(self.past("2099-01-01", v))

    def test_not_past(self):
        for v in (None, "", "2027-03-10", "2027.03.10 00:00", "9999-12-31", "상시채용", "채용 시까지", "D-3", "03/09", "2027-13-45", 30, "R20270309", 99999999999999):
            with self.subTest(v=v):
                self.assertFalse(self.past(v))

    def test_filtered_out_is_fine(self):
        rows = [{**JOBS[0], "st": "N", "until": "2020-01-01"}, {**JOBS[1], "st": "Y"}]
        spec = {**SPEC, "fields": {**SPEC["fields"], "st": "st"}}
        self.assertFalse(verify({"rows": rows}, spec=spec)[0]["verified"])
        self.assertTrue(verify({"rows": rows}, spec={**spec, "filter": {"field": "st", "in": ["Y"]}})[0]["verified"])


class ReviewPrompt(unittest.TestCase):
    def test_shows_first_middle_last_and_every_title(self):
        _, sent = verify({"rows": [{**j, "nm": j["nm"] + " " + "긴" * 5000} for j in JOBS]})
        got = shown(sent[0])
        self.assertEqual((got["job_id"], got["deadline"]), (["R-0", "R-2", "R-5"], ["2099-12-31"]))
        self.assertEqual([t[:5] for t in got["title"]], [j["nm"] + " " for j in JOBS])
        self.assertLess(len(sent[0]), 3000)

    def test_large_list_is_bounded(self):
        rows = [{"no": i, "nm": f"{i} " + "가" * 500, "until": None} for i in range(1, 3001)]
        titles = shown(verify({"rows": rows})[1][0])["title"]
        self.assertEqual((len(titles), titles[0].split()[0], titles[-1].split()[0]), (200, "1", "3000"))


if __name__ == "__main__":
    unittest.main()
