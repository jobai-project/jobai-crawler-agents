"""기준 태그의 코드와 현재 코드가 같은 가짜 입력에서 같은 YAML·최종 상태를 내는지 증명한다.
  python -B -m unittest tests.test_equivalence -v
A 기준 태그 / B 현재 코드 / C 현재 코드+녹화 / D 현재 코드+재생(HTTP 전송 자체를 막음)"""
import io, json, os, subprocess, sys, tarfile, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = "895b5d0"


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
            for label, other in (("현재", self.B), ("녹화", self.C), ("재생", self.D)):
                with self.subTest(name=name, against=label):
                    self.assertEqual(a["yaml"], other[name]["yaml"])
                    self.assertEqual(a["state"], other[name]["state"])

    def test_llm_prompts_and_settings_identical(self):
        for name, a in self.A.items():
            for other in (self.B, self.C, self.D):
                with self.subTest(name=name):
                    self.assertEqual(a["llm"], other[name]["llm"])

    def test_http_requests_identical(self):
        for name, a in self.A.items():
            with self.subTest(name=name):
                self.assertEqual(a["sent"], self.B[name]["sent"])            # 순서·헤더·본문·타임아웃까지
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
        self.assertEqual((t["extra"]["totals"]["total"]["calls"], t["state"]["llm_cost"]["calls"]), (6, 3))
        self.assertAlmostEqual(t["extra"]["totals"]["verify"]["usd"], 3 * (400 * 1 + 50 * 5) / 1e6)
        # 처음 생성된 원본은 재시도로 고친 최종본과 달라야 한다
        r = self.D["semantic_retry_then_ok"]
        self.assertEqual(r["extra"]["first_spec"]["fields"]["location"], "end")
        self.assertIn("location: loc", r["yaml"])
        got = {n: d["extra"]["failure"] for n, d in self.D.items() if d["extra"]["failure"]}
        self.assertEqual(got, {
            "json_top_total_retry_to_human": "pagination_incomplete", "missing_title": "missing_required",
            "zero_records": "zero_records", "llm_parse_fail": "llm_parse_failed", "llm_error": "llm_call_failed",
            "spa_not_found": "spa_api_not_found", "html_ssr": "no_api_sample", "blocked_403": "blocked",
            "timeout": "unreachable_or_unsupported"})


if __name__ == "__main__":
    unittest.main()
