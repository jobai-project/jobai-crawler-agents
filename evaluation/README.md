# 기준선 측정

모든 명령은 저장소 루트에서 실행한다. `langgraph` 가 설치된 Python 을 쓴다(이 PC 의 `.venv` 에는 없다).

## 순서

```bash
# 0. 오프라인 테스트 (접속 없음, LLM 없음)
python -B -W ignore -m unittest discover -s tests -t .

# 1. 계획 확인 (접속 없음, LLM 없음)
python -m evaluation.run_baseline --manifest evaluation/data/improve.yaml

# 2. 기준선: 외부 접속 + 유료 LLM. 승인 후에만 실행
python -m evaluation.run_baseline --manifest evaluation/data/improve.yaml --mode record --run-id baseline --allow-network --allow-paid-llm

# 3. Java 엔진 비교 (접속 없음). "녹화에 없음"이 나오면 그 주소를 extra_requests 에 넣고 2-b 후 다시 실행
python -m evaluation.java_compare --run evaluation/data/runs/baseline --backend ../backend
# 2-b. 추가 녹화만 (외부 접속, LLM 없음)
python -m evaluation.run_baseline --manifest evaluation/data/improve.yaml --mode record --prefetch-only --allow-network

# 4. 채점 (접속 없음)
python -m evaluation.score --run evaluation/data/runs/baseline --gold evaluation/data/gold --java evaluation/data/runs/baseline/java.json
```

개선 후 비교는 `--mode replay` 로 한다. 저장되지 않은 요청이 나오면 그 실행은 실패가 아니라 `invalid`(판정 불가)로 남는다.

## 기록되는 것

`evaluation/data/runs/<run>/<회사>/rep<N>/`

| 파일 | 내용 |
|---|---|
| `run.json` | 노드별 시간, LLM 호출별 토큰·비용(map_spec, verify), 실패 유형, 경로 |
| `spec_first.yaml` | map_spec 또는 ats_template 이 처음 만든 원본 |
| `spec_attempt<N>.yaml` | 시도마다의 원본 |
| `spec_final.yaml` | verify 를 통과한 최종본 |
| `records.json` | 채점용 수집 결과(목록 전체 + 상세 표본 10건) |

- `sec` 은 요청 간격 대기를 빼고, 저장 응답을 쓴 경우 원래 걸린 시간을 더한 값이다. `wall_sec` 은 실제로 흐른 시간이다.
- 녹화는 robots 로 막힌 요청도 "접속 실패"로 저장해 재생 때 같은 결과를 낸다.

## 채점 기준

| 항목 | 기준 |
|---|---|
| 공고 집합 | ID 기준 누락 0, 초과 0 |
| job_id, title, apply_url | 표본 100% |
| deadline, location, description | 각각 90% 이상. 표본 10건이면 1건까지 허용, 10건 미만이면 1건도 허용되지 않음 |
| Java | 같은 녹화에서 공고 집합과 필드 값이 같음 |
| 회사 성공 | 반복 3회 모두 성공 (LLM 을 쓰지 않은 ATS 는 1회) |
| 거짓 통과율 | verify 를 통과했지만 정답과 다른 회사 / verify 를 통과한 회사. Java 차이는 넣지 않음 |

표본은 job_id 의 해시 순 앞 10건이다. 정답 작성자가 에이전트 결과를 보지 않아도 같은 공고가 뽑힌다.
표본 ID 는 `python -c "from evaluation.run_baseline import sample_ids; print(sample_ids(['1001','1002']))"` 로 구한다.

## 정답 만드는 순서

1. 채용 목록 화면을 열고 공고 하나를 검사해 항목 선택자, ID 모양, 다음 버튼을 찾는다.
2. `python evaluation/gold_ids.py --company <이름> --url <목록 주소> --item "<선택자>" --id-regex "<정규식>" --title "<선택자>" [--next "<선택자>" | --scroll] [--total "<선택자>"] --out <정답 폴더>/<이름>.yaml`
3. 출력된 총건수, 첫 공고, 끝 공고를 화면과 대조하고 `id_check` 를 `true` 로 바꾼다. 다르면 선택자를 고쳐 새로 만든다.
4. 인재풀·마감·중복은 `postings` 에서 지우고 `excluded` 에 이유와 함께 옮긴다. 표본이 바뀌므로 `sample_ids` 로 다시 확인한다.
5. `TODO` 가 있는 공고(최대 10건)의 상세 화면을 열어 `templates/gold.example.yaml` 형식대로 채운다. 값이 없으면 `null`.
6. 다른 사람이 표본을 다시 보고 `reviewer` 에 적는다.

`gold_ids.py` 는 에이전트와 코드를 공유하지 않고, 목록 API 가 아니라 화면에 그려진 공고를 센다. 에이전트 결과를 보고 정답을 고치지 않는다.
정답은 기준선 녹화와 같은 날 만든다. `TODO` 나 `false` 가 남은 파일은 채점기가 받지 않는다.

## 접속 규칙과 한계

- robots.txt 를 먼저 확인한다. 4xx 는 규칙 없음, 5xx·접속 실패는 금지로 본다.
- 같은 호스트 요청은 3초 이상 띄운다.
- **403·429·503·캡차가 한 번이라도 나오거나 robots.txt 를 확인할 수 없으면 그 회사 전체를 멈춘다.** `stopped.json` 이 남아 다시 실행해도 접속하지 않는다.
- 리다이렉트는 한 단계씩 도착지 robots.txt 를 확인한 뒤 따라간다.
- 규칙 때문에 멈춘 실행은 에이전트 실패가 아니라 판정 불가로 남긴다. 시작 주소가 차단된 경우(`blocked`)만 실패로 센다.
- 브라우저 탐색에서도 화면 이동의 robots.txt, 같은 사이트의 403·캡차를 확인한다. 다만 페이지가 스스로 부르는 하위 요청에는 3초 간격을 적용하지 못하고, 브라우저 안의 서버 리다이렉트는 이미 접속한 뒤에 확인된다.
- Java 의 리다이렉트 처리 차이는 드러나지 않아 `redirected` 로만 표시한다.
- 녹화에는 사이트 원문이 들어 있어 `evaluation/data/` 를 커밋하지 않는다.
