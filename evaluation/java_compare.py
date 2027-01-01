"""같은 녹화 응답을 운영 Java 엔진에 넣어 Python 결과와 비교한다. 접속 없음, 백엔드 저장소는 읽기만 한다.
  python -m evaluation.java_compare --run evaluation/data/runs/<run> --backend ../backend

equal: true 같음 / false 다름 / null 판정 불가(Java 만 보낸 요청이 녹화에 없음).
null 이면 missing_urls 를 manifest 의 extra_requests 에 넣고 --prefetch-only 로 녹화한 뒤 다시 비교한다.
"""
from __future__ import annotations
import argparse, glob, json, os, re, shutil, subprocess, sys, tempfile, zipfile

from evaluation.score import date_key, text, url_key

JARS = ("spring-web", "spring-core", "spring-beans", "spring-context", "spring-jcl", "jackson-databind", "jackson-core",
        "jackson-annotations", "jackson-dataformat-yaml", "snakeyaml", "jsoup", "lombok", "micrometer-observation",
        "micrometer-commons")
PKG = "src/main/java/com/jobai/backend/domain/crawler"


def _version(p):
    v = os.path.basename(os.path.dirname(os.path.dirname(p)))
    return [int(x) if x.isdigit() else -1 for x in v.replace("-", ".").split(".")]


def classpath(cache, backend, tmp):
    """Gradle 캐시에서 찾고, 없으면 백엔드 빌드 산출물(boot jar) 안의 라이브러리를 임시 폴더로 꺼낸다. 내려받지 않는다."""
    out = []
    boot = [p for p in glob.glob(os.path.join(backend, "build", "libs", "*.jar")) if not p.endswith("-plain.jar")]
    for name in JARS:
        found = [p for p in glob.glob(os.path.join(cache, "*", name, "*", "*", f"{name}-*.jar")) if not p.endswith(("-sources.jar", "-javadoc.jar"))]
        if found:
            out.append(max(found, key=_version))
            continue
        for jar in boot:
            with zipfile.ZipFile(jar) as z:
                inner = [n for n in z.namelist() if re.fullmatch(rf"BOOT-INF/lib/{re.escape(name)}-\d[^/]*\.jar", n)]
                if inner:
                    out.append(z.extract(inner[0], tmp))
                    break
        else:
            raise SystemExit(f"{name} jar 를 로컬에서 찾지 못했습니다. 백엔드를 한 번 빌드한 PC 에서 실행하세요.")
    return out


def run_java(jobs, backend, cache, java_home=None):
    # PATH 의 java 가 javac 와 다른 버전일 수 있어(이 PC 는 Java 8) javac 옆의 java 를 쓴다
    bindir = os.path.join(java_home, "bin") if java_home else os.path.dirname(shutil.which("javac") or "")
    exe = lambda n: os.path.join(bindir, n)
    with tempfile.TemporaryDirectory() as tmp:
        cp = classpath(cache, backend, tmp)
        src = [p for p in glob.glob(os.path.join(backend, PKG, "spec", "*.java")) if not p.endswith("SpecLoader.java")]
        src += [os.path.join(backend, PKG, "service", n + ".java") for n in ("DeclarativeCrawler", "JobRecord", "JsonPathResolver")]
        src.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "java", "JavaReplay.java"))
        with open(os.path.join(tmp, "jobs.json"), "w", encoding="utf-8") as f:
            json.dump(jobs, f)
        lombok = next(p for p in cp if "lombok" in p)
        subprocess.run([exe("javac"), "-nowarn", "-proc:full", "-encoding", "UTF-8", "-cp", os.pathsep.join(cp), "-processorpath", lombok, "-d", tmp, *src],
                       check=True)
        res = os.path.join(tmp, "out.json")
        subprocess.run([exe("java"), "-Dfile.encoding=UTF-8", "-cp", os.pathsep.join([tmp, *cp]), "JavaReplay", os.path.join(tmp, "jobs.json"), res],
                       check=True)
        with open(res, encoding="utf-8") as f:
            return json.load(f)


def first(v):
    """운영 저장 코드(PrivateJobPostingService.str)는 목록이면 첫 값만 쓴다."""
    return (v[0] if v else None) if isinstance(v, list) else v


def compare(py, jv):
    lst, det = jv["list"], jv["detail"]
    no = lambda why, urls=(): {"equal": None, "why": why, "missing_urls": sorted(set(urls))}
    if lst["misses"]:
        return no("Java 목록 요청이 녹화에 없음", lst["misses"])
    if lst.get("error") or det.get("error"):
        return {"equal": False, "why": "Java 오류: " + str(lst.get("error") or det.get("error"))}
    a = {str(r.get("job_id")): r for r in py}
    b = {str(r.get("job_id")): r for r in lst["records"]}
    if len(py) != len(lst["records"]) or set(a) != set(b):
        return {"equal": False, "why": f"공고 수 Python {len(py)}, Java {len(lst['records'])}, 한쪽에만 {len(set(a) ^ set(b))}"}
    norm = {"title": lambda v: text(first(v)), "apply_url": lambda v: url_key(first(v)), "deadline": date_key,
            "location": lambda v: text(first(v)), "employee_type": lambda v: text(first(v))}
    diff = {f for i in a for f, fn in norm.items() if fn(a[i].get(f)) != fn(b[i].get(f))}
    d = {str(r.get("job_id")): r for r in det["records"]}
    lost = []
    for i, r in a.items():
        if not r.get("_sampled"):
            continue
        err = str(d[i].get("detail_error") or "")
        if "REPLAY_MISS" in err:
            lost += [u for u in det["misses"] if u in err]
        elif text(r.get("description")) != text(d[i].get("description")):
            diff.add("description")
    if diff:
        return {"equal": False, "why": "값이 다른 필드: " + ", ".join(sorted(diff))}
    if lost:
        return no("Java 상세 요청이 녹화에 없음", lost)
    return {"equal": True, "why": None, "redirected": bool(lst["redirected"] or det["redirected"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True); ap.add_argument("--backend", default="../backend")
    ap.add_argument("--recordings", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "recordings"))
    ap.add_argument("--gradle-cache", default=os.path.expanduser("~/.gradle/caches/modules-2/files-2.1"))
    ap.add_argument("--java-home")
    a = ap.parse_args()
    jobs, py = [], {}
    for p in sorted(glob.glob(os.path.join(a.run, "*", "rep*", "records.json"))):
        d = os.path.dirname(p); company, rep = os.path.normpath(d).split(os.sep)[-2:]
        jobs.append({"id": f"{company}/{rep}", "spec": os.path.abspath(os.path.join(d, "spec_final.yaml")),
                     "recording": os.path.abspath(os.path.join(a.recordings, company))})
        with open(p, encoding="utf-8") as f:
            py[f"{company}/{rep}"] = json.load(f)
    res = {k: compare(py[k], v) for k, v in run_java(jobs, a.backend, a.gradle_cache, a.java_home).items()} if jobs else {}
    with open(os.path.join(a.run, "java.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    for k, v in res.items():
        print(k, {True: "같음", False: "다름", None: "판정 불가"}[v["equal"]], v["why"] or "", *v.get("missing_urls", []))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
