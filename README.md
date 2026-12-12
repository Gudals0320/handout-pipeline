# handout-pipeline

강의나 강연의 원문(녹취 텍스트와 그림)에서 학습 핸드아웃(오프라인 HTML과 A4 PDF)을 만드는 파이프라인이다. 에이전트(LLM 작성자)가 문서의 절차를 따라 원고를 쓰고, 도구가 빌드하고 검사한다.

원문의 성격에 따라 파이프라인을 나눈다.

| 폴더 | 원천 | 상태 |
|---|---|---|
| `lecture/` | 교안(슬라이드)이 있는 정규 강의: 녹취 + 슬라이드 그림 | 사용 중 |
| `media/` | 교안이 없는 팟캐스트, 유튜브 영상, 대담: 여러 화자의 녹취 | 시험판 |

## lecture

- `WRITE.md`: 작성 절차(ingest → 노트 → 뼈대 → 그림 자르기 → 검산 → 원고 → 빌드 → 다시 읽기 → 렌더 → 쪽 보기 → 검사 → 보고)
- `STYLE.md`: 글의 기준(바닥부터 쌓는 설명, 진짜 동기, 원천 표기, 그림 선택)
- `FORMAT.md`: 원고 형식과 빌드가 막는 것
- `hd.py`, `hd.sh`: 도구(ingest, grid, build, render, check, metrics, publish)
- `handout.css`: 고정 양식

### 설치와 실행

작업 폴더에 `lecture/`를 `pipeline/`이라는 이름으로 복사한다. 문서와 도구는 `pipeline/` 경로를 기준으로 쓰여 있다.

```bash
cp -r lecture <workspace>/pipeline
cd <workspace>
bash pipeline/hd.sh help
bash pipeline/hd.sh ingest <원문.md> runs/r01
# WRITE.md의 절차대로 runs/r01/doc/에 원고를 쓴 뒤
bash pipeline/hd.sh render runs/r01
bash pipeline/hd.sh check runs/r01      # ALL GATES PASS
```

필요한 것: [uv](https://docs.astral.sh/uv/)(hd.sh가 PyYAML, Pillow, Playwright, PyMuPDF를 불러 쓴다), Playwright Chromium, bash.

원문 md는 녹취 절(`### §N [시각]`)과 그 사이의 그림 링크(`![설명](images/…)`)로 이루어진다. 시각이 없거나 그림이 없는 원문도 받는다(FORMAT.md, STYLE.md 3.8).

## media

교안이 없는 녹음(팟캐스트, 유튜브 영상, 대담) 하나에서 같은 꼴의 핸드아웃을 만든다. lecture의 도구(`hd.py`)를 불러 쓰고, 다른 점만 더한다.

- `WRITE.md`: 작성 절차(ingest → 회차 확인과 화자 → 녹취 읽기 → 뼈대 → 이미지 모으기 → 검산 → 원고 → 다시 읽기 → 렌더 → 쪽 보기 → 보고)
- `STYLE.md`: lecture/STYLE.md와 다른 점(주제 구간으로 짠 막, 설명문과 인용, 화자 표시, 밖에서 모아 오는 이미지)
- `FORMAT.md`: run 폴더, `speakers.yaml`, `asr.yaml`, 인용 블록, 이미지 매니페스트, 빌드가 막는 것
- `md.py`, `md.sh`: 도구(transcribe, transcribe-check, ingest, turns, voice, recheck, fetch, refs, review, factcheck, images, crop, sheet, build, render, check, metrics)
- `cues.yaml`: 쓰기 검사가 쓰는 말의 신호(영어와 한국어의 유보, 전하는 말, 중계 표현)와 문턱값. run의 `doc/cues.yaml`이 더하거나 바꾼다
- `voice.py`: 선택 기능. 녹음의 목소리로 화자 경계를 확인한다(resemblyzer, 키 없음)
- `media.css`: 인용 블록과 출연자 목록 양식

빌드가 더하는 검사: 화자 표시와 근거, 공식 녹취록과의 대조(차례별 화자, ASR이 놓친 말, 갈리는 이름), ASR 교정표와 페이지에 남은 ASR 표기, 인용(녹취와 공식 녹취록의 그 자리에 같은 순서로 있는가, 화자, 전하는 말, 수), 차례 범위(절 `src`, `omit`, `cut`), 쓰기(대화 중계, 기록 없는 태도, 출처 없는 까닭, 유보, 말한 사람 표시의 밀도, 진행자가 되짚은 말, 용어표, 되풀이, 한 절 한 주제), 문맥으로만 고친 ASR, 한 인식기만 들은 숫자, 인용의 종류, 막마다의 그림 계획, 이미지 매니페스트(보이는 것과 주장의 대응, 출처, 소유자, 라이선스, 재배포 표시, 받은 날, sha256, 해상도, 고르지 않은 이미지). 공식 녹취록이 없으면 그 대조는 건너뛴다.

### 설치와 실행

작업 폴더에 `media/`를 lecture 파이프라인(`lecture/` 또는 `pipeline/`) 옆에 둔다.

```bash
cp -r lecture media <workspace>/
cd <workspace>
bash media/md.sh ingest <녹취.txt> runs/m01
# WRITE.md의 절차대로 doc/speakers.yaml, doc/asr.yaml, images/manifest.yaml, doc/handout.md를 쓴 뒤
bash media/md.sh render runs/m01
bash media/md.sh check runs/m01      # ALL GATES PASS
bash media/test.sh                   # 게이트 불변식 시험(실행 폴더 없이)
```

녹음이나 영상만 있으면 `transcribe`가 음성 인식(Soniox, 화자 분리)으로 녹취를 만든다. 키는 환경 변수 `SONIOX_API_KEY`로 주고, yt-dlp(`uvx`), ffmpeg, Node.js가 필요하다.

```bash
SONIOX_API_KEY=… bash media/md.sh transcribe runs/m01 "<영상 URL 또는 녹음 파일>" --lang en
```

이미 있는 녹취는 둘 중 하나로 들인다. ASR 앱이 내보낸 텍스트(한 차례가 `<화자 표시> <시각>` 줄로 시작한다. `Speaker 1 00:48`, `참석자 2 03:10`)나 자막(WebVTT, SRT, 시각 목록. 화자 표시가 없는 자동 자막도 된다)이다. 말은 영어나 한국어다. 공식 녹취록은 있으면 쓰고 없어도 된다. 화자 표시가 없는 자막은 작성자가 차례 경계와 화자를 정하고(`speakers.yaml`의 `assign`, `ingest --cuts`), 녹음이 있으면 `voice`로 확인한다. 선택 기능 `voice`에는 ffmpeg가 필요하다. 모아 온 이미지와 녹취, 녹음, 결과물은 작업 폴더에만 둔다.

## 판 번호

- 릴리스는 저장소 전체에 하나의 판 번호(semver)를 매긴다. 각 파이프라인 폴더의 `VERSION`은 그 폴더를 마지막으로 바꾼 릴리스의 판이다(예: media만 바뀐 릴리스에서는 lecture의 판이 그대로다).
- 이 파이프라인으로 만든 문서는 만든 판을 지닌다(예: 문서 머리의 `파이프라인 ver.0.2.0`). 파이프라인이 바뀌면 판을 올리고, 이미 만든 문서는 제 판을 그대로 둔다.
- 고침(문서 규칙이나 검사의 수정)은 patch, 새 파이프라인이나 새 기능은 minor를 올린다. 시험판은 `-alpha.N`을 붙인다.
- 바뀐 내용은 `CHANGELOG.md`에 적는다.

## 담지 않는 것

강의 원문, 슬라이드, 만든 핸드아웃은 이 저장소에 넣지 않는다. 각자의 작업 폴더(`runs/`)에 둔다.
