"""채점 규칙(계획 8·9번)을 손으로 만든 정답과 결과로 확인한다."""
import copy, json, os, tempfile, unittest
import yaml
from evaluation import score as S
from evaluation.run_baseline import sample_ids, main as runner

N = 12


def gold():
    return {"company": "acme", "postings": [
        {"job_ids": [str(i), f"slug-{i}"], "title": f"서버 개발자 {i}", "apply_urls": [f"https://x.test/{i}"], "deadline": "2027-01-31",
         "location": [["서울", "서울시"]], "description_includes": ["주요 업무", "자격 요건"], "description_excludes": ["개인정보처리방침"]}
        for i in range(1, N + 1)]}


def records():
    pick = sample_ids(range(1, N + 1))
    return [{"job_id": i, "title": f"서버  개발자 {i}", "apply_url": f"https://x.test/{i}/", "deadline": "2027.01.31 23:59:00", "location": ["서울"],
             "_sampled": str(i) in pick, **({"description": "<p>주요\n업무</p> 자격 요건"} if str(i) in pick else {})} for i in range(1, N + 1)]


def run(status="done", calls=2, sec=8.0, fail=None, ats=None, invalid=None):
    z = {"calls": calls, "krw": 5.0}
    return {"company": "acme", "status": status, "failure_type": fail, "invalid": invalid, "ats": ats, "sec": sec,
            "llm": {"map_spec": {"calls": calls // 2}, "verify": {"calls": calls - calls // 2}, "total": z}}


class Score(unittest.TestCase):
    def go(self, reps, g=True, java=True, expected=3):
        """reps: [(run, records)]"""
        with tempfile.TemporaryDirectory() as t:
            w = lambda p, o: (os.makedirs(os.path.dirname(p), exist_ok=True), open(p, "w", encoding="utf-8").write(json.dumps(o)))
            w(f"{t}/r/meta.json", {"reps": expected, "manifest": {"companies": [{"company": "acme", "type": "get_json"}]}})
            for i, (r, recs) in enumerate(reps, 1):
                w(f"{t}/r/acme/rep{i}/run.json", r)
                if recs is not None:
                    w(f"{t}/r/acme/rep{i}/records.json", recs)
            os.makedirs(f"{t}/g")
            if g:
                w(f"{t}/g/acme.yaml", gold() if g is True else g)
            w(f"{t}/j.json", {f"acme/rep{i}": {"equal": java, "why": "x"} for i in range(1, 4)})
            return S.score(f"{t}/r", f"{t}/g", f"{t}/j.json")

    def one(self, change=None, **k):
        rs = records()
        if change:
            change(rs)
        res = self.go([(run(), rs)] * 3, **k)
        return res["companies"][0], res["summary"]

    def test_success(self):
        c, s = self.one()
        self.assertIs(c["success"], True, c); self.assertIs(c["false_pass"], False)
        self.assertEqual((s["full_auto_success"]["k"], s["false_pass"]["k"], s["false_pass"]["n"]), (1, 0, 1))
        self.assertEqual({f: v["mean"] for f, v in s["field_accuracy"].items()}, dict.fromkeys(S.CORE + S.SOFT, 1.0))

    def test_verify_pass_is_not_success(self):
        pick = sample_ids(range(1, N + 1))
        at = lambda rs: next(r for r in rs if str(r["job_id"]) == pick[0])
        two = lambda **v: (lambda rs: [r.update(**v) for r in rs if str(r["job_id"]) in pick[:2]])   # 10건 중 2건 = 80%
        cases = {
            "누락": lambda rs: rs.pop(), "초과(마감 공고)": lambda rs: rs.append({**rs[0], "job_id": 999}),
            "중복": lambda rs: rs.append(dict(rs[0])),
            "같은 공고를 별칭으로 두 번": lambda rs: rs.append({**rs[0], "job_id": "slug-1"}),
            "건수만 같음": lambda rs: rs[0].update(job_id=999),
            "제목": lambda rs: at(rs).update(title="개발본부"), "마감일": two(deadline="2026-01-01"),
            "지역에 회사명": two(location=["카카오페이"]),
            "지역 빈 값": two(location=None),
            "본문 없음": two(description=None), "본문에 화면 꼬리말": two(description="주요 업무 자격 요건 개인정보처리방침")}
        for name, fn in cases.items():
            with self.subTest(name):
                c, s = self.one(fn)
                self.assertIs(c["success"], False); self.assertIs(c["false_pass"], True)
                self.assertEqual(s["false_pass"]["rate"], 1.0)

    def test_soft_fields_allow_one_miss_in_ten(self):
        pick = sample_ids(range(1, N + 1))
        fix = lambda **v: (lambda rs: [r.update(**v) for r in rs if str(r["job_id"]) == pick[0]])
        c, s = self.one(fix(deadline="2026-01-01", location=["부산"], description="다른 글"))
        self.assertIs(c["success"], True, c)
        self.assertEqual([s["field_accuracy"][f]["mean"] for f in S.SOFT], [0.9] * 3)
        self.assertIs(self.one(fix(title="다른 제목"))[0]["success"], False)      # 핵심 필드는 1건도 안 됨

    def test_null_gold_must_stay_empty(self):
        g = gold()
        for p in g["postings"]:
            p.update(deadline=None, location=None)
        fix = lambda d, l: (lambda rs: [r.update(deadline=d, location=l) for r in rs])
        self.assertIs(self.one(fix("9999-12-31 00:00:00", None), g=g)[0]["success"], True)
        self.assertIs(self.one(fix("2999-12-31", None), g=g)[0]["success"], False)
        self.assertIs(self.one(fix(None, ["서울"]), g=g)[0]["success"], False)

    def test_undecided_stays_in_denominator(self):
        for k in ({"g": False}, {"java": None}):
            c, s = self.one(**k)
            self.assertIsNone(c["success"])
            self.assertEqual((s["full_auto_success"]["n"], s["full_auto_success"]["undecided"]), (1, 1))
        c, _ = self.one(lambda rs: [r.update(_sampled=False, description=None) for r in rs])
        self.assertIsNone(c["success"])
        self.assertIsNone(self.go([(run(), records())])["companies"][0]["success"])                  # 반복 부족
        self.assertIs(self.go([(run(calls=0, ats="greeting"), records())])["companies"][0]["success"], True)   # ATS 1회

    def test_java_difference_fails_but_is_not_false_pass(self):
        c, _ = self.one(java=False)
        self.assertIs(c["success"], False); self.assertIs(c["false_pass"], False)

    def test_one_bad_rep_fails_company_and_metrics(self):
        res = self.go([(run(sec=4), records()), (run("needs_human", 6, 30, "pagination_incomplete"), None), (run(sec=6), records())])
        c, s = res["companies"][0], res["summary"]
        self.assertIs(c["success"], False); self.assertIs(c["false_pass"], False)
        self.assertEqual((s["seconds"]["median"], s["seconds"]["max"], s["llm_calls"]["total"]), (6, 30, 10))
        self.assertEqual((s["needs_human"]["k"], s["needs_input"]["k"], s["failure_types"]), (1, 0, {"pagination_incomplete": 1}))

    def test_replay_miss_is_undecided_not_failure(self):
        res = self.go([(run(invalid="replay_miss: x", status=None), None)] * 3)
        self.assertIsNone(res["companies"][0]["success"]); self.assertEqual(res["summary"]["invalid_runs"], 3)

    def test_gold_example_loads(self):
        g = S.load_gold(os.path.join(os.path.dirname(S.__file__), "templates", "gold.example.yaml"))
        self.assertTrue(g["postings"])

    def test_wilson(self):
        self.assertEqual(S.wilson(14, 20), [0.481, 0.855])


class Runner(unittest.TestCase):
    M = os.path.join(os.path.dirname(S.__file__), "templates", "manifest.example.yaml")

    def test_needs_explicit_approval(self):
        self.assertEqual(runner(["--manifest", self.M]), 0)
        for extra in (["--mode", "record"], ["--mode", "record", "--allow-network"], ["--mode", "replay"],
                      ["--mode", "record", "--allow-network", "--allow-paid-llm"]):        # 마지막은 약관 확인 전
            with self.subTest(extra), self.assertRaises(SystemExit):
                runner(["--manifest", self.M, *extra])


if __name__ == "__main__":
    unittest.main()
