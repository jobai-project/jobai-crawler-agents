# 잘못된 명세 차단 실험

가짜 채용 사이트로, 에이전트의 판정 로직이 잘못된 명세를 막고 정상 명세를 통과시키는지 잰다. 접속과 실제 LLM 호출은 없다.

- **사례:** 오류 유형 7개마다 잘못된 명세 8개와 비슷하지만 정상인 명세 8개. 모두 112개.
- **나누기:** 사이트 구조 A~D 는 개선용(`improve.json`), E~H 는 최종 확인용(`final.json`). 키 이름과 응답 구조가 다르다.
- **정답:** 사례를 만들 때 `gold` 와 `label` 로 고정한다. `check_gold` 는 수집 결과가 정답과 맞는지만 보고 판정은 돌리지 않는다.
- **지표:** 잘못된 명세 통과율, 정상 명세 차단율.
- **최종 확인용은 개선이 끝난 뒤 한 번만 잰다.** 실행기가 기본으로 거부한다.

| 유형 | 잘못된 명세 |
|---|---|
| `nested_total` | 총건수가 중첩되거나 문자열이라 첫 쪽만 수집 |
| `field_swap` | 제목, 근무지, 마감일, 번호, 주소가 다른 값 |
| `closed_included` | 마감 공고가 섞임 |
| `semantic_failure` | 의미 점검 LLM 이 실패하거나 못 읽는 답을 줌 |
| `detail_failure` | 상세 본문을 못 얻음 |
| `not_a_job` | 인재풀, 공지, 배너가 섞임 |
| `java_unreadable` | Python 은 되지만 운영 Java 엔진은 못 읽거나 일부만 수집 |

일부 공고의 상세만 실패하면 정상으로 본다(`detail_failure` 정상 사례).

```bash
python -m evaluation.synthetic.build_cases
python -m evaluation.synthetic.check_gold --backend ../backend
python -m evaluation.synthetic.run_cases --ref 895b5d0
```
