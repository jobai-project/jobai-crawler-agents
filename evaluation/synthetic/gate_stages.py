"""수정안 4~8번을 하나씩 더한 단계마다 개선용 56개를 재고 예상과 비교한다. 접속과 실제 LLM 호출은 없다.
  python -m evaluation.synthetic.gate_stages <수정 전> <4> <5> <6> <7> <8>        (커밋 6개, 순서대로)"""
import json, os, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
STAGES = ["수정 전", "4", "4~5", "4~6", "4~7", "4~8"]


def measure(ref, out):
    p = subprocess.run([sys.executable, "-B", "-m", "evaluation.synthetic.run_cases", "--ref", ref, "--out", out], cwd=ROOT,
                       capture_output=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf-8", "replace"))
    with open(out, encoding="utf-8") as f:
        return json.load(f)["rows"]


def main(refs):
    with open(os.path.join(HERE, "gate_expected.json"), encoding="utf-8") as f:
        want = json.load(f)
    with tempfile.TemporaryDirectory() as t, ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(lambda x: measure(x[1], os.path.join(t, f"{x[0]}.json")), enumerate(refs)))
    result, same = {}, True
    for stage, ref, rs in zip(STAGES, refs, rows):
        got = {"bad_passed": [r["id"] for r in rs if r["label"] == "bad" and r["passed"]],
               "ok_blocked": [r["id"] for r in rs if r["label"] == "ok" and not r["passed"]]}
        result[stage] = {"ref": ref, **got, "issues": {r["id"]: r["issues"] for r in rs if r["issues"]}}
        for k in got:
            if set(got[k]) != set(want[stage][k]):
                same = False
                print(f"예상과 다름 [{stage}] {k}: 예상에 없음 {sorted(set(got[k]) - set(want[stage][k]))}, 결과에 없음 {sorted(set(want[stage][k]) - set(got[k]))}")
    n = lambda rs, t, l: sum((t is None or r["type"] == t) and r["label"] == l for r in rs)
    f = lambda rs, t, l: sum((t is None or r["type"] == t) and r["label"] == l and r["passed"] == (l == "bad") for r in rs)
    for l, name in (("bad", "잘못된 명세 통과"), ("ok", "정상 명세 차단")):
        print(f"\n| {name} | " + " | ".join(STAGES) + " |\n|---|" + "---:|" * len(refs))
        for t in [*dict.fromkeys(r["type"] for r in rows[0]), None]:
            print(f"| {t or '전체'} | " + " | ".join(f"{f(rs, t, l)}/{n(rs, t, l)}" for rs in rows) + " |")
    print("\n모든 단계가 예상과 같음" if same else "\n예상과 다른 단계가 있음")
    with open(os.path.join(HERE, "gate_improve.json"), "w", encoding="utf-8", newline="\n") as out:
        json.dump(result, out, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 7:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
