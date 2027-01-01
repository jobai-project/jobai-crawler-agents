"""사례 파일이 생성기와 같고, 최종 확인용이 잠겨 있는지 확인한다. 판정은 돌리지 않는다."""
import collections, json, os, subprocess, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from evaluation.synthetic import build_cases as B  # noqa: E402
from evaluation.synthetic.run_cases import reply  # noqa: E402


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
        c = {"llm": {"replies": ["@review"], "visible_wrong": ["title"], "bad_ids": [7]}}
        self.assertTrue(json.loads(reply(c, 0, '{"job_id": 70, "title": "a"}'))["ok"])
        self.assertFalse(json.loads(reply(c, 0, '{"job_id": 7, "title": "a"}'))["ok"])


if __name__ == "__main__":
    unittest.main()
