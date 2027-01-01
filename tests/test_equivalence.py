"""기준 태그의 코드와 현재 코드가 같은 가짜 입력에서 같은 YAML·최종 상태를 내는지 증명한다.
수정안 4~8번으로 일부러 바꾼 시나리오는 CHANGED 에 적고 바뀐 결과를 확인한다. 거기 없는 시나리오가 달라지면 실패다.
  python -B -m unittest tests.test_equivalence -v
A 기준 태그 / B 현재 코드 / C 현재 코드+녹화 / D 현재 코드+재생(HTTP 전송 자체를 막음)"""
import io, json, os, subprocess, sys, tarfile, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = "895b5d0"
CHANGED = {   # 시나리오: (기준 태그의 상태, 지금 상태, 지금 이유에 들어갈 말)
    "semantic_retry_then_ok": ("done", "done", ""),   # 다시 시도할 때 LLM 에 주는 지적의 문구가 다르다
    "verify_llm_error": ("done", "needs_human", "의미점검 불가"),
    "browser_post": ("done", "needs_human", "GET 으로만"),
    "json_paged": ("done", "done", ""),          # total_pages_path 를 쓰지 않고 빈 쪽까지 읽는다
    "detail_500": ("done", "needs_human", "상세 3건을 모두 읽지 못함"),
    "json_nested_total_false_pass": ("done", "needs_human", "페이지네이션"),
    "json_top_total_retry_to_human": ("needs_human", "needs_human", "페이지네이션"),   # 결과는 같고, 유료 의미 점검 전에 막는다
}


def uniq(rows):
    seen = []
    [seen.append(r) for r in rows if r not in seen]
    return seen


class Equivalence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        w = cls.tmp.name
        base = os.path.join(w, "base")
        tar = subprocess.run(["git", "archive", TAG, "agent", "collector"], cwd=ROOT, capture_output=True, check=True).stdout
        tarfile.open(fileobj=io.BytesIO(tar)).extractall(base)

        def start(code, mode, suffix=""):
            return subprocess.Popen([sys.executable, "-B", os.path.join(ROOT, "tests", "scenario_runner.py"), code, w, mode],
                                    env={**os.environ, "OUT_SUFFIX": suffix, "PYTHONIOENCODING": "utf-8"},
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=w)

        def finish(*ps):
            for p in ps:
                out = p.communicate(timeout=120)[0]
                if p.returncode:
                    raise RuntimeError(out.decode("utf-8", "replace"))
        # plain 두 개는 출력 폴더가 겹치지 않게 작업 이름을 나눈다
        os.makedirs(os.path.join(w, "b"))
        a, c = start(base, "plain", "_base"), start(ROOT, "record")
        b = subprocess.Popen([sys.executable, "-B", os.path.join(ROOT, "tests", "scenario_runner.py"), ROOT, os.path.join(w, "b"), "plain"],
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=w)
        finish(a, b, c)
        finish(start(ROOT, "replay"))
        load = lambda *p: json.load(open(os.path.join(w, *p), encoding="utf-8"))
        cls.A, cls.B = load("plain_base.json"), load("b", "plain.json")
        cls.C, cls.D = load("record.json"), load("replay.json")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_yaml_and_final_state_identical(self):
        self.assertGreaterEqual(len(self.A), 21)
        for name, a in self.A.items():
            if name in CHANGED:
                a = self.B[name]
            for label, other in (("현재", self.B), ("녹화", self.C), ("재생", self.D)):
                with self.subTest(name=name, against=label):
                    self.assertEqual(a["yaml"], other[name]["yaml"])
                    self.assertEqual(a["state"], other[name]["state"])

    def test_intended_changes(self):
        for name, (before, after, why) in CHANGED.items():
            with self.subTest(name=name):
                self.assertEqual((self.A[name]["state"]["status"], self.B[name]["state"]["status"]), (before, after))
                self.assertIn(why, self.B[name]["state"].get("handoff_reason") or "")

    def test_paged_spec_is_readable_by_java(self):
        self.assertIn("total_pages_path", self.A["json_paged"]["yaml"])
        self.assertNotIn("total_pages_path", self.B["json_paged"]["yaml"])
        self.assertEqual(self.B["json_paged"]["state"]["record_count"], self.A["json_paged"]["state"]["record_count"])

    def test_llm_prompts_and_settings_identical(self):
        for name, a in self.A.items():
            if name in CHANGED:
                a = self.B[name]
            maps = lambda x: [c for c in x["llm"] if c[0] == "map"]
            with self.subTest(name=name):
                self.assertEqual(maps(a), maps(self.B[name]))            # 의미 점검 글은 수정안 8번으로 바뀌었다
                self.assertEqual(self.B[name]["llm"], self.C[name]["llm"])
                self.assertEqual(self.B[name]["llm"], self.D[name]["llm"])

    def test_http_requests_identical(self):
        for name, a in self.A.items():
            if name in CHANGED:          # 막으면 다시 시도하므로 요청 수가 기준과 다르다
                a = self.B[name]
            with self.subTest(name=name):
                rest = list(self.B[name]["sent"])                            # 순서·헤더·본문·타임아웃까지
                extra = [r for r in rest if r not in a["sent"]]              # 의미 점검에 보일 마지막 공고의 상세만 더 연다
                self.assertEqual(a["sent"], [r for r in rest if r not in extra])
                self.assertLessEqual(len(uniq(extra)), 1)
                a = self.B[name]
                if name == "blocked_403":   # 접속 규칙: 403 이 나오면 뒤따르던 추측 요청을 보내지 않는다
                    self.assertEqual([r[:5] for r in self.C[name]["sent"]], [a["sent"][0][:5]])
                    self.assertEqual(self.D[name]["sent"], [])
                    continue
                self.assertEqual(uniq([r[:5] for r in a["sent"]]), uniq([r[:5] for r in self.C[name]["sent"]]))  # 녹화는 반복 요청만 생략
                self.assertEqual(self.D[name]["sent"], [])                   # 재생은 접속 0
                self.assertEqual(a["browser"], self.C[name]["browser"])
                self.assertEqual(self.D[name]["browser"], [])

    def test_scenarios_cover_both_outcomes(self):
        st = [a["state"]["status"] for a in self.A.values()]
        self.assertEqual({"done", "needs_human", "needs_input"}, set(st))

    def test_run_log_contents(self):
        for name, d in self.D.items():
            x = d["extra"]
            with self.subTest(name=name):
                self.assertEqual(x["nodes"], d["state"]["_path"])
                self.assertEqual(x["totals"]["map_spec"]["calls"], sum(1 for c in d["llm"] if c[0] == "map"))
                self.assertEqual(x["totals"]["verify"]["calls"], sum(1 for c in d["llm"] if c[0] == "verify"))
                self.assertEqual(x["failure"] is None, d["state"]["status"] == "done")
                self.assertNotEqual(x["failure"], "other")
                self.assertTrue(x["times_ok"])
        t = self.D["json_top_total_retry_to_human"]
        self.assertEqual((t["extra"]["totals"]["total"]["calls"], t["state"]["llm_cost"]["calls"]), (3, 3))
        self.assertEqual(t["extra"]["totals"]["verify"]["calls"], 0)
        self.assertAlmostEqual(self.D["semantic_retry_then_ok"]["extra"]["totals"]["verify"]["usd"], 2 * (400 * 1 + 50 * 5) / 1e6)
        # 처음 생성된 원본은 재시도로 고친 최종본과 달라야 한다
        r = self.D["semantic_retry_then_ok"]
        self.assertEqual(r["extra"]["first_spec"]["fields"]["location"], "end")
        self.assertIn("location: loc", r["yaml"])
        got = {n: d["extra"]["failure"] for n, d in self.D.items() if d["extra"]["failure"]}
        self.assertEqual(got, {
            "json_top_total_retry_to_human": "pagination_incomplete", "missing_title": "missing_required",
            "zero_records": "zero_records", "llm_parse_fail": "llm_parse_failed", "llm_error": "llm_call_failed",
            "spa_not_found": "spa_api_not_found", "html_ssr": "no_api_sample", "blocked_403": "blocked",
            "timeout": "unreachable_or_unsupported", "verify_llm_error": "semantic_unavailable",
            "json_nested_total_false_pass": "pagination_incomplete", "detail_500": "detail_failed",
            "browser_post": "java_unreadable"})


if __name__ == "__main__":
    unittest.main()
