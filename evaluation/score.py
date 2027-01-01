"""정답과 비교해 채점한다. verify 통과 여부는 성공 판정에 쓰지 않는다.
  python -m evaluation.score --run evaluation/data/runs/<run> --gold evaluation/data/gold [--java evaluation/data/runs/<run>/java.json]

판정은 셋 중 하나: 성공(true) / 실패(false) / 판정 불가(null: 정답·녹화·Java 결과 부족).
판정 불가는 분모에서 빼지 않고 따로 센다.
"""
from __future__ import annotations
import argparse, html, json, math, os, re, statistics, sys
import yaml

from evaluation.run_baseline import sample_ids

CORE = ("job_id", "title", "apply_url")          # 표본에서 100%
SOFT = ("deadline", "location", "description")   # 각각 90% 이상
SOFT_MIN = 0.90


def text(v):
    v = " ".join(map(str, v)) if isinstance(v, list) else str(v or "")
    v = html.unescape(html.unescape(v))
    return re.sub(r"\s+", "", re.sub(r"<[^>]+>", " ", v)).casefold().replace("\ufeff", "").replace("\u200b", "")


def url_key(v):
    return str(v or "").split("#")[0].rstrip("/")


def date_key(v):
    """운영 저장 규칙(PrivateJobPostingService.parseDeadline)과 같게 앞 10자만 날짜로 본다. 9999 는 상시."""
    if isinstance(v, list):
        v = v[0] if v else None
    s = str(v if v is not None else "").strip()
    if not s or s.startswith("9999"):
        return None
    m = re.match(r"(\d{4})[-.](\d{2})[-.](\d{2})", s)
    return "-".join(m.groups()) if m else f"해석불가:{s}"


def field_ok(field, rec, g):
    """True/False, 비교할 값이 수집되지 않았으면 None."""
    if field == "job_id":
        return str(rec.get("job_id")) in g["_ids"]
    if field == "title":
        return text(rec.get("title")) == text(g["title"])
    if field == "apply_url":
        return url_key(rec.get("apply_url")) in {url_key(u) for u in g["apply_urls"]}
    if field == "deadline":
        return date_key(rec.get("deadline")) == date_key(g["deadline"])
    if field == "location":
        v = rec.get("location")
        got = {text(x) for x in (v if isinstance(v, list) else [v]) if x not in (None, "")}
        want = [{text(x) for x in group} for group in (g["location"] or [])]
        return all(got & w for w in want) and all(any(x in w for w in want) for x in got)
    if not rec.get("description"):
        return g["description_includes"] is None if rec.get("_sampled") else None
    if g["description_includes"] is None:
        return False
    body = text(rec["description"])
    return (all(text(p) in body for p in g["description_includes"])
            and not any(text(p) in body for p in g.get("description_excludes") or []))


def load_gold(path):
    with open(path, encoding="utf-8") as f:
        g = yaml.safe_load(f)
    if not all(v is True for v in (g.get("id_check") or {}).values()):
        raise ValueError(f"{path}: id_check 를 화면과 대조해 모두 true 로 바꿔야 합니다")
    if "TODO" in str(g["postings"]):
        raise ValueError(f"{path}: TODO 가 남아 있습니다")
    owner = {}
    for p in g["postings"]:
        p["_ids"] = {str(i) for i in p["job_ids"]}
        for i in p["_ids"]:
            if i in owner:
                raise ValueError(f"{path}: job_id 중복 {i}")
            owner[i] = p
    want = set(sample_ids(str(p["job_ids"][0]) for p in g["postings"]))
    for p in g["postings"]:
        p["_sample"] = str(p["job_ids"][0]) in want
        if p["_sample"]:
            lack = [k for k in ("title", "apply_urls", "deadline", "location", "description_includes") if k not in p]
            if lack:
                raise ValueError(f"{path}: 표본 {p['job_ids'][0]} 에 {lack} 가 없습니다 (값이 없으면 null 로 적기)")
    g["_owner"] = owner
    return g


def score_run(run, records, gold, java):
    """실행 1회 채점."""
    out = {"rep": run.get("rep"), "status": run["status"], "failure_type": run["failure_type"], "verify_passed": run["status"] == "done",
           "correct": None, "success": None, "missing": None, "extra": None, "fields": {}, "java": None, "why": []}
    if run.get("invalid"):
        out["why"].append(run["invalid"]); out["verify_passed"] = None
        return out
    if not out["verify_passed"]:
        out["success"] = False
        out["why"].append(f"자동 완료 아님: {run['failure_type'] or run['status']}")
        return out
    if gold is None:
        out["why"].append("정답 없음")
        return out
    if records is None:
        out.update(correct=False, success=False)
        out["why"].append(f"채점용 수집 실패: {run.get('records_error')}")
        return out
    hit, extra = {}, []
    for r in records:
        p = gold["_owner"].get(str(r.get("job_id")))
        if p is None or id(p) in hit:            # 정답에 없거나 같은 공고가 두 번
            extra.append(str(r.get("job_id")))
        else:
            hit[id(p)] = r
    missing = [str(p["job_ids"][0]) for p in gold["postings"] if id(p) not in hit]
    out["missing"], out["extra"] = missing, extra
    unknown = False
    for f in CORE + SOFT:
        marks = []
        for p in gold["postings"]:
            if p["_sample"]:
                marks.append(field_ok(f, hit[id(p)], p) if id(p) in hit else False)
        known = [m for m in marks if m is not None]
        unknown |= len(known) != len(marks)
        out["fields"][f] = {"ok": sum(known), "n": len(known), "not_collected": len(marks) - len(known),
                            "acc": sum(known) / len(known) if known else None}
    bad = [f for f in CORE if out["fields"][f]["acc"] not in (None, 1.0)]
    bad += [f for f in SOFT if out["fields"][f]["acc"] is not None and out["fields"][f]["acc"] < SOFT_MIN]
    if missing or extra:
        out["why"].append(f"누락 {len(missing)}, 초과 {len(extra)}")
    if bad:
        out["why"].append("필드 기준 미달: " + ", ".join(bad))
    out["correct"] = False if (missing or extra or bad) else (None if unknown else True)
    if out["correct"] is None:
        out["why"].append("표본 상세가 녹화되지 않음")
    out["java"] = (java or {}).get("equal")
    if out["java"] is None:
        out["why"].append("Java 비교 없음: " + str((java or {}).get("why", "미실행")))
    elif not out["java"]:
        out["why"].append("Java 결과 다름: " + str(java.get("why")))
    flags = (out["correct"], out["java"])
    out["success"] = False if False in flags else (None if None in flags else True)
    return out


def combine(values, expected):
    """반복 결과 합치기: 하나라도 실패면 실패, 모두 성공이고 횟수가 차야 성공."""
    if False in values:
        return False
    return True if len(values) >= expected and all(v is True for v in values) else None


def wilson(k, n, z=1.96):
    if not n:
        return None
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0, mid - half), 3), round(min(1, mid + half), 3)]


def ratio(k, n, unknown=0):
    return {"k": k, "n": n, "rate": round(k / n, 3) if n else None, "ci95": wilson(k, n), "undecided": unknown}


def summarize(companies, runs):
    n = len(companies)
    passed = [c for c in companies if c["verify_passed"]]
    wrong = [c for c in passed if c["false_pass"]]
    done = [r for r in runs if r["valid"]]
    acc = {}
    for f in CORE + SOFT:
        vals = [c["field_acc"][f] for c in companies if c["field_acc"].get(f) is not None]
        acc[f] = {"mean": round(statistics.mean(vals), 3) if vals else None, "companies": len(vals)}
    secs = [r["sec"] for r in done]
    rate = lambda s: ratio(sum(r["status"] == s for r in done), len(done))
    return {
        "full_auto_success": ratio(sum(c["success"] is True for c in companies), n, sum(c["success"] is None for c in companies)),
        "false_pass": ratio(len(wrong), len(passed), sum(c["false_pass"] is None for c in passed)),
        "field_accuracy": acc,
        "needs_human": rate("needs_human"), "needs_input": rate("needs_input"),
        "failure_types": {t: sum(r["failure_type"] == t for r in done) for t in sorted({r["failure_type"] for r in done if r["failure_type"]})},
        "seconds": {"median": statistics.median(secs) if secs else None, "max": max(secs, default=None), "runs": len(secs)},
        "llm_calls": {k: sum(r["llm"][k]["calls"] for r in runs) for k in ("map_spec", "verify", "total")},
        "krw": {"total": round(sum(r["llm"]["total"]["krw"] for r in runs), 2),
                "median_per_run": statistics.median([r["llm"]["total"]["krw"] for r in done]) if done else None},
        "invalid_runs": len(runs) - len(done)}


def score(run_dir, gold_dir, java_path=None):
    load = lambda p: json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None
    meta, java = load(os.path.join(run_dir, "meta.json")), (load(java_path) if java_path else None) or {}
    companies, runs = [], []
    for c in meta["manifest"]["companies"]:          # 결과가 없는 회사도 분모에 남는다
        name, base = c["company"], os.path.join(run_dir, c["company"])
        gp = os.path.join(gold_dir, name + ".yaml")
        gold = load_gold(gp) if os.path.exists(gp) else None
        reps, expected = [], meta["reps"]
        for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            r = load(os.path.join(base, d, "run.json"))
            if r is None:
                continue
            r["rep"] = d
            if r["ats"] and r["llm"]["total"]["calls"] == 0:
                expected = 1
            reps.append(score_run(r, load(os.path.join(base, d, "records.json")), gold, java.get(f"{name}/{d}")))
            runs.append({**{k: r[k] for k in ("company", "status", "failure_type", "sec", "llm")}, "valid": not r["invalid"]})
        vp = [r for r in reps if r["verify_passed"]]
        acc = {f: [r["fields"][f]["acc"] for r in vp if r["fields"].get(f, {}).get("acc") is not None] for f in CORE + SOFT}
        companies.append({"company": name, "type": c["type"], "success": combine([r["success"] for r in reps], expected),
                          "verify_passed": bool(vp),
                          "false_pass": True if any(r["correct"] is False for r in vp) else (None if any(r["correct"] is None for r in vp) else False),
                          "field_acc": {f: statistics.mean(v) if v else None for f, v in acc.items()}, "reps": reps})
    return {"summary": summarize(companies, runs), "companies": companies}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True); ap.add_argument("--gold", required=True); ap.add_argument("--java")
    a = ap.parse_args()
    res = score(a.run, a.gold, a.java)
    with open(os.path.join(a.run, "score.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print(json.dumps(res["summary"], ensure_ascii=False, indent=2))
    for c in res["companies"]:
        mark = {True: "성공", False: "실패", None: "판정 불가"}[c["success"]]
        why = sorted({w for r in c["reps"] for w in r["why"]})
        print(f"- {c['company']} ({c['type']}): {mark}" + (" / 거짓 통과" if c["false_pass"] else "") + (f" - {'; '.join(why)}" if why else ""))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
