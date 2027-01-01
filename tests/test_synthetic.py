"""사례 파일이 생성기와 같고, 최종 확인용이 잠겨 있는지 확인한다. 판정은 돌리지 않는다."""
import collections, contextlib, io, json, os, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from evaluation.synthetic import build_cases as B  # noqa: E402
from evaluation.synthetic import run_cases  # noqa: E402
from evaluation.synthetic.run_cases import reply  # noqa: E402
import langchain_anthropic  # noqa: E402
from agent import nodes  # noqa: E402
from evaluation.synthetic import llm_check  # noqa: E402


class Synthetic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        B.CASES.clear()
        for f in (B.nested_total, B.field_swap, B.closed_included, B.semantic_failure, B.detail_failure, B.not_a_job, B.java_unreadable):
            f()

    def test_files_match_builder(self):
        for s in ("improve", "final"):
            with open(os.path.join(B.HERE, s + ".json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f), json.loads(json.dumps([c for c in B.CASES if c["set"] == s], ensure_ascii=False)))

    def test_balanced(self):
        n = collections.Counter((c["set"], c["type"], c["label"]) for c in B.CASES)
        self.assertEqual((len(n), set(n.values())), (28, {4}))
        self.assertEqual(len({c["id"] for c in B.CASES}), 112)

    def test_final_is_locked(self):
        p = subprocess.run([sys.executable, "-B", "-m", "evaluation.synthetic.run_cases", "--set", "final"], cwd=ROOT, capture_output=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(p.stdout, b"")

    def test_reviewer_only_sees_the_prompt(self):
        c = next(c for c in B.CASES if c["id"] == "not_a_job-A-bad"); bad = "\n".join(run_cases.wrong_values(c)["title"])
        self.assertTrue(json.loads(reply(c, 0, '"백엔드 엔지니어"'))["ok"])
        got = json.loads(reply(c, 0, json.dumps(bad, ensure_ascii=False)))
        self.assertEqual((got["ok"], [(w["field"], w["value"]) for w in got["wrong"]]), (False, [("title", bad)]))


class PaidCheck(unittest.TestCase):
    def run_check(self, args, usage=None):
        calls = []

        class LLM:
            def __init__(self, **kw): pass

            def invoke(self, msgs):
                calls.append(1)
                return mock.Mock(content='{"ok": true}', usage_metadata=usage)
        with mock.patch.object(langchain_anthropic, "ChatAnthropic", LLM), mock.patch.object(nodes, "_load_env", lambda: None), \
                mock.patch.object(nodes, "_verify_semantic", nodes._verify_semantic), contextlib.redirect_stdout(io.StringIO()) as out:
            code = llm_check.main(args)
        return code, len(calls), out.getvalue()

    def test_plan_makes_no_call(self):
        self.assertEqual(self.run_check([])[:2], (0, 0))

    def test_stops_before_cap(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "o.json"); u = {"input_tokens": 1000, "output_tokens": 512}
            code, n, _ = self.run_check(["--allow-paid-llm", "--max-usd", "0.20", "--out", p], u)
            with open(p, encoding="utf-8") as f:
                got = json.load(f)
            self.assertEqual((code, len(got["rows"])), (3, n))
            self.assertGreater(n, 5)
            self.assertLess(got["spent_usd"], 0.20)
            self.assertAlmostEqual(got["spent_usd"], n * (1000 + 512 * 5) / 1e6, places=5)
            self.assertEqual(self.run_check(["--allow-paid-llm", "--reps", "1", "--max-usd", "9", "--out", p], u)[:2], (0, 32))


if __name__ == "__main__":
    unittest.main()
