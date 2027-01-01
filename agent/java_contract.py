"""운영 Java 엔진(백엔드 DeclarativeCrawler)이 이 명세를 읽고, 같은 공고를 모두 가져올 수 있는지 본다.
키 목록은 백엔드 develop(daff9d1) 의 crawler/spec/*.java 에서 옮겼다. 모르는 키가 하나라도 있으면 Java 는 명세 로딩에 실패한다.
백엔드 클래스가 바뀌면 여기도 고친다."""
from __future__ import annotations

MAX_PAGES = 50        # Pagination.maxPages 기본값
OFFSET_STEP = 100     # Pagination.size 기본값. offset 은 받은 건수가 아니라 이 값만큼 움직인다

SELECT = {"array", "match_field", "match_value", "match_prefix", "take"}
KEYS = {
    "": {"company", "company_name_ko", "entry_url", "source_type", "crawler", "list", "pagination", "filter", "detail",
         "required", "fields", "extra", "apply_url", "null_values", "metadata_extraction"},
    "list": {"url", "method", "response_path", "record_path", "params", "headers", "script_id", "select"},
    "list.select": SELECT,
    "pagination": {"type", "param", "start", "size", "max_pages"},
    "filter": {"field", "in", "exclude_contains"},
    "metadata_extraction": {"source_field", "match_by", "value_from", "mappings"},
    "detail.select": SELECT,          # detail 자체는 모르는 키를 무시한다
}


def problems(spec: dict, batches=()) -> list:
    """batches: Python 엔진이 쪽마다 실제로 받은 건수(마지막 빈 쪽 포함)."""
    out = []
    for path, known in KEYS.items():
        node = spec
        for k in filter(None, path.split(".")):
            node = (node or {}).get(k)
        out += [f"Java 가 모르는 키 {path + '.' if path else ''}{k}" for k in (node or {}) if k not in known]
    if spec.get("source_type") not in ("json", "embedded_json"):
        out.append(f"Java 가 지원하지 않는 source_type {spec.get('source_type')}")
    if (spec.get("list") or {}).get("method", "GET") != "GET":
        out.append(f"Java 는 목록을 GET 으로만 요청함 (명세는 {spec['list']['method']})")

    pg, pages = spec.get("pagination") or {}, [n for n in batches if n]
    if pg.get("type", "none") not in ("none", "page_number", "offset"):
        out.append(f"Java 가 모르는 페이지 방식 {pg['type']}")
    step = pg.get("size") or OFFSET_STEP
    if pg.get("type") == "offset" and any(n != step for n in pages[:-1]):
        out.append(f"offset 이동 폭 {step} 과 실제 쪽 크기 {pages[0]} 이 달라 Java 가 공고를 건너뛰거나 겹쳐 받음 → pagination.size 필요")
    if len(pages) >= (pg.get("max_pages") or MAX_PAGES):
        out.append(f"목록이 {len(pages)}쪽인데 Java 는 {pg.get('max_pages') or MAX_PAGES}쪽에서 멈춤 → pagination.max_pages 필요")
    return out
