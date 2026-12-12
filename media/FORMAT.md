# 원고 형식 (media) 출처의 표에서 최상급을 읽으면 `notes.md`에 그 표의 모든 행을 `<출처> table: "행 값" | "행 값"`으로 남긴다.

run 폴더 하나가 녹음 하나다. 원고는 lecture와 같은 `doc/handout.md`(머리 정보, 표지 문단, 막, 절, 포스트, 표, 카드)에 인용 블록이 더해진 꼴이다. lecture/FORMAT.md의 1–7절, 9–10절은 아래에서 달리 말하지 않으면 그대로다. 이 문서는 다른 점과 더해진 파일만 쓴다.

## 1. run 폴더

```
runs/<이름>/
  source/        ingest가 만든다. transcript.txt(제목과 차례만), transcript.md, sections.txt, manifest.json,
                 words.tsv(자막일 때 낱말과 시각). 녹음 파일(선택)도 여기 둔다
    reference/   손으로 넣는 참고 원천: official-transcript.md(공식 녹취록, 있을 때만), 회차 소개 페이지, 손으로 받은 PDF
  doc/           원고: handout.md, speakers.yaml, asr.yaml, figures.yaml, calc.py, glossary.yaml,
                 terms.yaml·cues.yaml(선택), cuts.tsv(자막의 차례 경계, 선택), fig/(crop이 만든다)
  images/        모아 온 이미지 원본, manifest.yaml, considered.yaml(보고 고르지 않은 이미지)
  work/          notes.md, outline.md, turns.md(turns가 만든다), 확인용 그림
                 build가 만들고 작성자가 칸을 채우는 것: causes.md, hedges.md, asr-review.md, official-only.md
                 작성자가 쓰는 계획: notes.md(since: 포함), outline.md(절마다 물음과 chain:), mechanisms.md
                 두 검토(REVIEW.md, 검토자가 쓴다): review-questions.md, review-raw.md, factcheck.md(factcheck가 문장을 적는다)
                 review가 만드는 것: review-ask.md(물음 먼저), review-page.md(그다음 페이지), review.md(쓴 사람의 응답)
                 build가 만드는 보고: official-diff.md / voice가 만드는 보고: voice.md, cuts-voice.tsv
  out/           handout.html, handout.pdf, pages/pNN.png, check.json
```

이미지, 녹취, 결과물은 run 폴더에만 둔다. 저장소에 넣지 않는다.

## 2. 녹취와 화자: `source/`, `doc/speakers.yaml`

**녹취 원천**은 셋 가운데 하나다. 말은 영어든 한국어든 된다.

- **녹음이나 영상만 있을 때(기본 경로): `transcribe`.** 화자 분리를 켠 음성 인식(Soniox)으로 녹취를 만든다.

  ```
  bash media/md.sh transcribe runs/m01 <영상 URL 또는 녹음 파일> [--lang en,ko] [--terms "이름,용어,…"]
  ```

  - URL이면 yt-dlp로 녹음(mp3), 영상 정보(`*.info.json`: 제목, 채널, 설명), 자동 자막(`*.vtt`)을 `source/`에 받는다. 유튜브는 `--js-runtimes node`가 없으면 막히는 일이 있어 Node.js가 필요하다. ffmpeg도 필요하다.
  - 녹음을 Soniox Files API에 올리고, 화자 분리와 언어 힌트(`--lang`, 기본 en,ko), 맥락(제목, 채널, 영상 설명, `--terms`와 `doc/glossary.yaml`의 용어)을 붙여 비동기 전사를 만든다(`--model`, 기본 `stt-async-v6`). 끝나면 결과 전체를 `source/soniox.json`에 남기고, Soniox 쪽 파일과 전사는 지운다(`--keep-remote`로 남긴다).
  - 키는 환경 변수 `SONIOX_API_KEY`에서만 읽는다. 없으면 멈춘다. 키를 출력하거나 파일에 쓰지 않는다.
  - 토큰을 낱말로 잇고, 화자가 바뀌면 새 차례, 한 화자의 긴 말은 자막과 같은 규칙(70낱말 뒤 쉼, 170낱말에서 가장 긴 쉼)으로 나눈다. 화자 표시는 `Speaker N`이다. `source/transcript-soniox.txt`(ASR 앱과 같은 꼴)를 쓰고 바로 `ingest`한다.
  - 자기 점검 `work/transcribe-check.md`: 토큰과 차례의 낱말 수, 화자별 낱말 수, 5초 넘는 침묵, 2초가 안 되는 화자 전환(맞장구이거나 분리 실수), 신뢰도 0.5 미만 낱말. 사람이 녹음을 듣고 고친다.
  - `transcribe runs/m01 runs/m01/source/soniox.json [--turn-words N]`은 다시 전사하지 않고 저장한 결과로 차례를 다시 나눈다(원고를 쓰기 전에만).
  - 키나 녹음이 없으면 아래 자막 경로를 쓴다.

- **ASR 앱의 텍스트(있을 때):** 한 차례(turn)는 `<화자 표시> <시각>` 줄(`참석자 2 00:48`, `Speaker 1 1:02:03`)로 시작하고, 다음 차례 줄 앞까지가 그 차례의 말이다. 표시의 꼴은 앱마다 달라도 된다. 첫 차례 앞의 줄은 첫 줄(제목)만 남기고 버린다. 앱이 그 자리에 올린 사람의 계정을 적기 때문이다. 길이(`36분 59초`)가 그 머리에 있으면 마지막 차례의 끝 시각으로 쓴다.
- **자막(키나 녹음이 없을 때의 대안):** WebVTT(`.vtt`), SRT, 또는 시각 줄과 글 줄이 번갈아 오는 목록(영상 사이트의 녹취 창을 복사한 것). 자동 자막처럼 앞 줄을 되풀이하는 자막은 한 번만 읽는다. 낱말 시각(`<00:01:02.345><c>`)이 있으면 그것을 쓰고, 줄 단위로 읽은 낱말 수와 맞춰 본다(1% 넘게 다르면 경고). `>>`나 줄머리의 `- `는 화자가 바뀌는 표시다. 그 뒤의 `NAME:`은 화자 표시가 된다. 표시가 없는 차례는 `?`다.

  자막의 한 화자 구간은 ASR 앱의 문단처럼 차례로 나뉜다. 70낱말을 넘으면 다음 쉼(0.8초)이나 문장 끝에서, 170낱말이면 마지막 50낱말 가운데 가장 긴 쉼에서 자른다(`--turn-words`, `--turn-words-max`). 차례가 인용, `src`, 이름 검사의 단위라서 수천 낱말짜리 차례는 쓸 수 없다. ASR 앱의 녹취에 300낱말이 넘는 차례가 많으면 앱에서 문단을 더 잘게 내보낸다.

  ```
  bash media/md.sh ingest <자막.vtt> runs/m01 --title "<회차 제목>"
  bash media/md.sh ingest <자막.vtt> runs/m01 --title "<회차 제목>" --cuts runs/m01/doc/cuts.tsv --again   # 경계를 정한 뒤 다시
  ```

  **차례 경계(`cuts`):** 화자 표시가 없는 자막은 작성자가 화자가 바뀌는 자리를 정한다. 한 줄에 한 차례, `MM:SS<TAB>그 차례의 첫 낱말들<TAB>화자 표시`(`화자 표시<TAB>MM:SS<TAB>첫 낱말들`도 된다)로 적고 `--cuts`로 다시 들인다. 첫 낱말은 시각 앞뒤 8초 안에서 찾는다. 경계가 정해지면 표시 대신 경계가 차례를 가른다. `--again`은 원고(`doc/handout.md`)가 생기기 전에만 된다. 차례 번호가 바뀌기 때문이다. 경계는 원고를 쓰기 전에 정한다.

ingest는 차례마다 번호 `§N`을 매긴다. 차례가 lecture의 원문 절 자리에 선다. 절의 `src`와 머리 정보의 `omit`, `cut`은 이 번호로 쓰고, 모든 차례가 어느 절이나 프롤로그의 `src`, `omit`, `cut`에 들어야 한다(빌드가 검사한다).

**`doc/speakers.yaml`**은 화자 표시를 사람에게 잇는다.

```
people:
  - id: kim                       # 인용 블록이 쓰는 이름(소문자, 숫자, -, _)
    name: Jane Kim                # 원어 이름
    ko: 제인 김                   # 문서가 쓰는 한글 이름
    ko_basis: "<한글로 쓴 페이지 URL> | 표기 규칙: 외래어 표기법"   # 한글 표기의 근거(없으면 경고)
    role: guest                   # host(진행) | guest(출연) | other
    about: 어느 연구소의 공동창업자   # 표지 "말하는 사람" 줄의 한 줄 소개
    evidence:                     # 이 표시를 이 사람으로 본 근거(차례 번호와 시각, 공식 녹취록, URL)
      - "§32 11:58 '참석자 3' says 'Lee and I'"
    anchor: "41,88"               # (선택) 이 사람이 확실히 말한 긴 차례들: 'voice'의 기준 목소리(앞 60초씩)
    voice: "00:44-00:47"          # (선택) 귀로 고른 이 사람만의 깨끗한 구간: 'voice'의 기준 목소리
labels:
  "참석자 3": kim                 # 모든 화자 표시를 사람에게 잇는다
assign:                           # 차례 단위 배정: labels보다 앞선다. 차례 범위마다 사람과 근거
  - {turns: "1,4,6-9", speaker: host1, why: 첫 차례의 환영 인사와 질문들}
  - {turns: "120-131,140", speaker: lee, why: "Speaker 2에 섞인 둘째 출연자: §120 자기 연구를 1인칭으로 말한다"}
# 화자 분리가 한 사람을 두 표시로 나누면 두 표시를 같은 사람에게 잇는다: "Speaker 1": kim, "Speaker 2": kim
# 한 표시에 두 사람이 섞이면 그 표시는 많이 말한 사람에게 잇고, 다른 사람의 차례는 assign으로(차례 전체),
# 한 차례 안에서 바뀌면 fixes로(from/to) 옮긴다.
# 'voice'의 "목소리가 바뀌는 자리"로 후보를 찾고(짧은 차례는 글만으로 틀리기 쉽다), 확인하지 못한 차례는 uncertain에 둔다.
# work/turns.md는 uncertain 차례의 이름에 '?'와 까닭을 붙인다.
fixes:                            # 화자 분리가 틀린 곳: 근거로 보일 수 있는 것만
  - turn: 3                       # 차례 번호
    from: "Thanks for having me"  # 이 말부터(녹취의 낱말 그대로)
    to: "so let's start"          # 이 말 앞까지(빼면 차례 끝까지)
    speaker: kim
    why: 진행자의 소개 뒤에 출연자가 답한다(목소리 확인: work/voice.md)
uncertain:                        # 누구의 말인지 보일 수 없는 차례: 인용하지 않는다
  - {turn: 92, why: 겹친 말 속의 짧은 yes}
```

**화자를 다시 나누는 순서(여러 사람 대담).** 인식기의 표시는 사람과 하나씩 맞지 않을 수 있다(두 사람을 한 표시로 합치거나, 한 사람을 두 표시에 나눈다). 다음 셋을 차례로 쓴다.

1. `labels`: 표시마다 그 표시에서 가장 많이 말한 사람.
2. `assign`: 그 밖의 사람의 차례(범위 문법 `"12-30,41"`). `labels`보다 앞선다. 한 차례를 두 항목이 다른 사람에게 주면 빌드가 막는다(두 사람이 나눠 말한 차례는 `fixes`로 가른다). 항목마다 `why`에 근거(자기소개와 같은 표시, 이름을 부른 다음 차례, 1인칭으로 말한 자기 연구, 목소리 보고의 줄)를 쓴다. 근거가 같은 차례는 한 항목에 묶는다. 인식기가 한 표시에 두 사람을 섞었으면 범위 안의 그 표시만 옮길 수 있다: `{label: "Speaker 5", turns: "17-180", speaker: ji, why: …}`(범위 안에서 그 표시가 붙은 차례만). `turns`를 빼면 그 표시의 모든 차례다. `speaker: voice`는 그 차례들을 `work/voice-out.json`(`voice`가 쓴다)의 가장 가까운 기준 목소리에 준다. 사람마다 `voice:`나 `anchor:` 기준이 있어야 하고(없으면 막는다), 가장 가까운 두 사람의 차이가 `margin`(기본 0.05)보다 작은 차례는 `labels`대로 남는다. 표시나 목소리로 준 항목은 차례 번호를 적은 항목에 진다(예외 차례는 번호로 따로 적는다).
3. `fixes`: 한 차례 안에서 사람이 바뀌는 곳(`from`/`to`).

표시가 `?`인 차례는 `assign`이나 `uncertain`에 모두 들어야 한다(빌드가 막는다). 바뀌는 자리가 많으면 `cuts`로 다시 들이는 편이 낫다. 자기소개의 소속과 이름은 받아쓰기가 틀리기 쉽다. 소속 페이지로 확인하고 `evidence`에 URL을 둔다.

**목소리 확인(선택): `bash media/md.sh voice <run> [--audio <파일>]`.** 글만으로 정한 경계는 틀릴 수 있다(진행자의 맞장구처럼 들리는 출연자의 말). 녹음 파일이 있으면 화자 임베딩으로 확인한다. 미리 학습된 화자 인코더(resemblyzer, CPU, 키 없음)를 처음 한 번 따로 만든 가상 환경에 설치한다(`MEDIA_VOICE_VENV`로 자리를 바꾼다). ffmpeg가 녹음을 16 kHz로 푼다. 사람마다 기준 목소리를 정해 `work/voice.md`에 세 가지를 쓴다. 기준은 `speakers.yaml`의 `anchor:`(그 사람이 확실히 말한 긴 차례)나 `voice:` 구간(귀로 고른 깨끗한 말, 여러 개면 목록)이 있으면 그것으로, 없으면 그 사람에게 준 차례들의 평균으로 만든다. 평균은 순환이다: 인식기가 두 사람을 한 표시로 합쳤으면 평균이 두 목소리의 섞임이 되어 판별력이 사라진다. 여러 사람 대담에서는 사람마다 `voice:`를 준다. 구간은 길수록 낫다(2–3초짜리 자기소개 하나로는 부족하다: 10초 넘게 혼자 말한 구간 몇 개를 고른다). 가장 가까운 두 사람의 차이가 차례 절반에서 0.03 미만이면 보고가 "목소리로는 가르기 어렵다"고 적는다. 그때는 이 보고로 화자를 정하지 말고 글의 근거(이름 부름, 자기소개, 답의 내용)와 녹음 듣기로 정한다.

- 목소리가 준 사람보다 다른 사람에 가까운 차례
- 차례가 바뀌는 자리의 앞뒤 2.5초 목소리가 표시와 어긋나는 곳
- 0.5초마다 본 목소리가 2초 넘게 바뀌는 자리. 같은 줄이 `work/cuts-voice.tsv`에 `cuts` 꼴로 있다

처음에는 글로 확실한 차례 몇 개(진행자의 첫 인사, 출연자의 자기소개)만 `assign`에 주고 돌려도 된다. 목소리가 바뀌는 자리를 녹음과 글로 확인해 `cuts`에 옮긴다. 겹친 말, 웃음, 짧은 맞장구, 비슷한 두 목소리에서는 틀린다. 빌드는 이 보고를 `assign`의 `speaker: voice` 항목에만 읽는다. 판단은 작성자가 하고 근거를 `why`에 적는다.

`bash media/md.sh turns <run>`이 이름과 교정을 적용한 녹취를 `work/turns.md`로 쓴다. 고친 곳은 `→ 이름:` 줄로 보인다. 읽기와 인용은 이 파일로 한다.

사람의 `aka`(목록)에 공식 녹취록이 쓰는 다른 이름 꼴을 적을 수 있다.

**공식 녹취록(있을 때만): `source/reference/official-transcript.md`.** 없어도 된다. 없으면 빌드가 경고하고, 인용과 화자는 ASR(자막)로만 대조한다. 출판사가 낸 화자 표시 녹취록이 있으면 이 이름으로 둔다. 머리에 `# url:`과 `# retrieved:` 줄을 적고, 본문은 문단마다 `**Name:** 말` 꼴이다(이름은 `speakers.yaml`의 `name`이나 `aka`). `[laughs]` 같은 비언어 표시는 그대로 둔다. 첫 화자 문단부터 다음 `## ` 제목 앞까지 읽는다. 있으면 빌드가 다음을 한다.

- ASR 낱말과 공식 녹취록 낱말을 맞춰 놓는다(차례마다 대응하는 공식 구간).
- 차례(고친 뒤)의 화자가 공식 녹취록의 화자와 다르면 막는다. 공식 녹취록이 화자를 밝힌 `uncertain` 차례도 막는다(`fixes`로 풀어 준다).
- 인용 원문이 공식 녹취록의 그 자리와도 80% 이상 맞는지 본다.
- `work/official-only.md`: 공식 녹취록에만 있는 말(ASR이 놓친 여섯 낱말 이상)을 차례와 함께 적고, 줄마다 `use:` 칸을 둔다. 작성자가 `use: 2.1`(쓴 절)이나 `use: skip: <까닭>`으로 채운다. 본문이 쓰는 차례의 칸이 비면 빌드가 막는다. 채운 칸은 다음 빌드에도 남는다.
- `work/official-diff.md`: 본문이 쓰는 차례에서 두 녹취가 이름이나 대문자 낱말로 갈리는 곳. 정하지 않은 곳이 있으면 경고하고, `asr.yaml`의 결정 항목(3절)으로 정한다.


## 3. ASR 교정표: `doc/asr.yaml`

```
- {asr: "(?i)deep ?seek", fix: DeepSeek, ref: "https://…/about"}
- {asr: "\\bmixture of experts\\b", fix: mixture-of-experts, ref: "arXiv 2101.03961 (the paper's spelling)"}
- {asr: "\\bcourt\\b(?= runs)", fix: code, ref: "context: '… court runs on GPUs' is about software", check: false}
```

- `asr`는 녹취에 대한 정규식, `fix`는 교정형, `ref`는 교정형의 근거(URL, 공식 녹취록, 논문)다. 위에서부터 차례로 적용하므로 긴 꼴을 먼저 쓴다.
- 빌드는 페이지(본문, 캡션, 표, 인용의 한국어 줄)에 `asr` 꼴이 보이면 막는다. 문맥이 있어야만 오류인 꼴(일반 낱말과 겹치는 꼴)은 `check: false`로 검사에서 빼고 교정에만 쓴다.
- 인용 원문을 녹취와 대조할 때 이 교정을 먼저 적용한다. 그래서 인용 원문은 교정형으로 쓴다.
- 교정표가 필요 없는 녹취는 `[]`로 둔다.
- 한글 표기 하나를 다른 한글 표기로 바꾸는 교정(외국 이름의 표기)은 `ko_ref:`에 그렇게 쓰는 한국어 페이지나 `표기 규칙: <rule>`을 단다(없으면 경고).
- **문맥으로만 정한 교정:** 근거가 문맥뿐인 교정(`ref: "context: <까닭>"`, 또는 공식 녹취록을 근거로 대지 않은 `check: false`)은 녹취를 바꿔 쓰는 일이다. 빌드가 본문이 쓰는 차례에서 그 교정이 바꾼 자리를 모두 `work/asr-review.md`에 차례, 시각, 앞뒤 말과 함께 적고, 줄마다 `heard:` 칸을 둔다. 칸은 이 순서로 채운다.
  1. **다른 받아쓰기:** 그 차례 시각 부근의 다른 인식기(`transcribe` 녹취에는 자막, 자막 녹취에는 `soniox.json`)에 교정형이 있으면 빌드가 `auto: second recognizer …`로 채운다.
  2. **다시 인식:** `bash media/md.sh recheck <run> MM:SS`가 그 몇 초를 맥락 용어 없이 다시 인식해 `work/recheck/`에 남긴다. 결과에 교정형이 있으면 빌드가 `auto: recheck …`로 채운다. 맥락 용어가 끌어들인 낱말인지 가리는 데 쓴다. 같은 인식기라 증거로는 약하다.
  3. **듣기:** 녹음을 들을 수 있으면 들린 말을 적는다(`heard: code`, `heard: unclear, kept as ASR`). 공식 녹취록이 있으면 그 자리를 읽는다.
  4. **확인할 수 없음:** `heard: unverifiable: <까닭>`. 그 교정형이 든 인용에는 "받아쓰기로만 확인한 말: …" 줄이 보인다.

  `recheck`의 `--lang`은 쓰지 않으면 그 run의 전사 언어다(whisper가 영어로 옮겨 버리지 않게). `--engine whisper`(faster-whisper, 로컬, 키 없음, `--whisper-model` 기본 small)는 다른 인식기라 Soniox 재인식보다 강한 증거다. 결과는 `work/recheck/HHMMSS-w.json`에 남고, `numbers.md`의 `confirmed:` 칸도 같은 때의 재인식 결과로 채워진다. 세 인식기가 모두 같게 틀리는 말은 이 방법으로 잡지 못한다.

  교정형이 인용 원문에 들어가는 자리의 칸이 비면 빌드가 막고, 나머지는 경고한다. 자동 자막은 이런 교정이 수십 개가 될 수 있다.
- **결정 항목:** 공식 녹취록과 ASR이 다른 곳은 어느 쪽을 따를지 적는다.

  ```
  - {decide: "people from finance", official: "people from fintech", use: official, why: 공식 녹취록은 녹음을 다듬은 것이고 앞뒤가 핀테크 이야기다}
  - {decide: "the model weights", official: "the modal weights", use: asr, why: 대화 전체가 모델 가중치를 말한다}
  ```

  `use: official`이면 그 ASR 말을 공식 말로 고치는 교정이 되고, `use: asr`이면 ASR 말을 그대로 둔다. 공식 녹취록도 받아쓰기라 틀릴 수 있다. 소리와 문맥으로 정하고 `why`에 근거를 쓴다. 결정은 본문과 맞아야 한다. `use: official`로 고른 결정의 차례를 쓰는 절에 ASR 쪽에만 있던 말(위 예의 "finance")이 본문에 남으면 빌드가 경고한다.

## 4. 원고: `doc/handout.md`

lecture/FORMAT.md 1–7, 9, 10절과 같다. 다른 점은 다음이다.

- **머리 정보:** `super`, `headline`, `title`, `footer`를 쓴다. `deck`, `decks`, `pages`, `pg`, `en`은 쓰지 않는다(교안이 없다). `super`는 출처 프로그램과 회차, 주제를 적는다(예: `<프로그램> · Ep. 12 · <주제>`). `omit`은 차례 번호다.
- **머리 정보 `cut`:** 내용이 있지만 뺀 차례를 까닭과 함께 적는다. `omit`과 같이 차례 범위 검사를 통과시키고, 까닭이 원고에 남는다.

  ```
  cut:
    - {turns: "88-89", why: 채용 공고를 읽는다. 기술 설명과 주장에 보탤 것이 없다}
  ```

- **막 머리:** `nav`, `summary`를 쓴다. 그림이 하나도 없는 막(프롤로그 빼고)은 `nofig="<까닭>"`이 있어야 한다(빌드가 막는다). 그림 계획을 막마다 세웠다는 기록이다. 막의 `src`는 쓰지 않는다. 빌드가 막에 든 절의 `src`를 합쳐 만들고, 막 머리와 표지 목차에 녹취 시각과 차례 범위가 보인다. 프롤로그(`00`)는 자기 `src`를 쓴다.
- **절 머리:** `## 1.2 제목 {src="17-20,34"}`. 모든 절에 `src`가 있어야 한다. 절 머리 위에 녹취 시각이 보인다(떨어진 범위는 범위마다). 막 머리는 쓴 차례의 분 수와 범위를 보인다. 본문이 이름으로 부른 사람은 그 `src` 안에서 말해야 한다.
- **한 절은 한 주제:** 절의 `src`가 진행자의 질문 둘 이상에 답하면(질문 꼴 차례 둘 이상) 빌드가 막는다. 앞 대답을 잇는 짧은 추가 질문(`follow_up_words` 12낱말 미만이거나, 앞 차례의 낱말을 셋 넘게 잇는 질문)은 새 질문으로 세지 않는다. 절을 나누거나, 한 주제인 까닭을 `join="<까닭>"`에 적는다. 까닭은 두 질문이 함께 다루는 개념을 명사로 밝힌다("둘 다 X의 비용을 다룬다"). 묶은 차례가 10분 넘게 떨어져 있으면 `join`이 있어도 경고한다. 막 리드와 `summary`가 그 막의 절을 하나도 가리키지 않으면 경고한다. 진행자의 개회 소개처럼 여러 절이 기대는 차례는 프롤로그나 첫 절의 `src`에 한 번만 넣고, 다른 절은 본문에서 "앞의 소개처럼"으로 가리킨다(범위 표시가 녹취 처음부터로 늘어나지 않게).
- **인용 블록:**

  ```
  ::: quote 05:31 kim
  우리는 벤치마크 점수에는 관심이 없어요.
  en: we don't care about the benchmark score
  :::
  ```

  - 머리는 `::: quote <차례 시작 시각> <사람 id>`다. 같은 시각에 차례가 둘이면 `::: quote §14 kim`처럼 차례 번호를 쓴다. 시각은 `sections.txt`와 `turns.md`의 차례 시작 시각이다.
  - 한국어 줄 1–3개(한 줄에 한 호흡), 그다음 `en:` 한 줄(원문. 말이 영어가 아니면 `orig:`로 써도 된다), `why:` 한 줄(필수, 페이지에 안 보임: 왜 이 말을 그 사람의 말로 들려줘야 하는지 한 문장), 필요하면 `relay:` 한 줄이다. 따옴표는 쓰지 않는다(페이지가 붙인다).
  - `why:`(선택, 페이지에 안 보임)는 더 이상 요구하지 않는다(alpha.6). 인용을 고른 까닭은 독자 검토(REVIEW.md)가 "바꿔 말하면 무엇이 사라지는가"로 본다. 같은 꼴의 `why:`를 채우던 틀은 아무것도 걸러 내지 못했다.
  - `relay: <누구의 말>`: 말하는 사람이 다른 사람의 말을 전하는 대목이다. 페이지에 "제인 김이 옮긴 고객사의 말"로 보인다. 원문 바로 앞에 전하는 말의 표지(`cues.yaml`의 `relay_other`: "they said", "he told us", "they were like", "~라고 했대요")가 있는데 `relay:`가 없으면 빌드가 막는다.
  - **한국어 대담:** 말이 한국어면 원문 줄(`orig:`)만 쓴다. 페이지가 따옴표로 보이는 것은 말 그대로(말버릇 "지금, 이제, 뭐, 좀, 그, 막, 약간"만 뺀 것)여야 하므로, 다듬은 한국어 줄을 따로 쓰면 빌드가 막는다(alpha.6). 다듬은 뜻은 본문에 쓴다. 두세 문장이면 `orig:` 줄을 문장마다 하나씩 쓴다(이어서 차례와 맞춘다). 원문 줄이 없는 인용은 막는다. 그 줄이 인용으로 보이고, 같은 말의 원문 줄은 다시 보이지 않는다. 다듬은 한국어 줄을 따로 쓰면 원문 줄이 그 밑에 작게 보인다.
  - 페이지에는 한국어 인용, 말한 사람의 한글 이름과 시각, 그 밑에 작은 원문 줄이 보인다.
  - 빌드가 검사하는 것: 그 시각에 차례가 있는가, 그 차례가 그 절의 `src`에 있는가, 원문 낱말의 80% 이상이 그 차례에 같은 순서로 있는가(교정표 적용 뒤, 말버릇은 빼도 된다), 공식 녹취록의 그 자리와도 80% 이상 맞는가, 그 자리의 화자가 머리의 사람인가(`fixes` 적용 뒤), 화자가 불확실한 차례가 아닌가, 전하는 말인데 `relay:`가 빠지지 않았는가, 다른 인용과 겹치지 않는가, 원문이 70낱말 이하인가, 인용 수가 절마다 평균 0.7개 이하이고 한 절에 둘 이하인가. 인용 속 숫자는 경고한다(단계·차례 이름 "2상", "9번 염색체", "3차"는 숫자로 보지 않는다: `page.not_quantity`).
  - **한국어 원문은 말 그대로:** 한국어 `orig:`는 페이지에 그대로 보이므로, 낱말 하나하나가 그 차례의 말(교정표 적용 뒤)이어야 한다. 말버릇("그", "이제", "뭐", 되풀이한 말)만 말없이 뺄 수 있고, 다른 말을 빼면 "…"로 표시한다. 다른 낱말로 바꾸면 막는다(잘못 들린 말이면 `asr.yaml`에 근거와 함께 교정한다). 한 `orig:` 줄에 여러 문장을 쓸 수 있다(70낱말 안).
  - `relay:`의 이름(누구의 말)은 그 차례나 바로 앞 차례에 나오는 말로 쓴다. 말하는 사람이 분위기를 묘사한 말은 그 사람 자신의 이야기이지 전하는 말이 아니다(한국어 차례에서 막는다).
- **본문 속 따옴표:** 포스트 안의 따옴표 인용은 25자까지다. 더 긴 말은 인용 블록으로 쓴다(빌드가 막는다).
- **그림 캡션:** `::: figure <name>`의 첫 줄은 그 이미지가 보여 주는 것만 쓴다. 출처, 라이선스, 쪽 번호는 쓰지 않는다. 빌드가 `· 출처: <credit> (<license>)`를 붙인다. 포인터 해설 줄은 lecture와 같다. 캡션이 매니페스트의 `shows`나 `what`에 없는 이름이나 숫자를 말하면 경고한다.
- **인과 문장과 `work/causes.md`:** 빌드가 본문의 인과 문장("때문", "그래서", "므로" 등)과 비유를 `work/causes.md`에 `- [자리] 문장` 줄로 모으고, 줄마다 `source:` 칸을 둔다. 작성자가 `source: §12`, URL, `paper`/`논문`/`arXiv`/`blog`로 시작하는 출처, 또는 `일반 지식: <교과서에 나오는 까닭>`으로 채운다. 빈 칸이 있으면 빌드가 막는다. 채운 칸은 다음 빌드에도 남는다. `§N`을 댄 줄은 그 차례가 실제로 까닭을 말하는지 본다. 차례에 까닭의 말("because", "so", "that's why", "때문", "그래서")이 없거나, 문장의 원어·숫자·용어와 겹치는 말이 없으면 경고한다. 차례를 대는 것만으로 지어낸 인과가 지나가지 않게 한다.
- **유보 칸을 한꺼번에 닫기:** 한 표지가 그 사람의 말버릇이면 `work/hedges.md` 맨 위에 `all (<표지>): <까닭>` 한 줄을 쓴다. 그 표지의 빈 칸이 모두 그 까닭으로 닫힌다. 한국어 말의 문장 끝 "~것 같습니다"는 유보 칸(`hedges.md`)에는 세지 않지만, 견해 표지로는 센다(`claims.md`: 그 문장을 옮긴 줄이 사람도 어투도 없으면 적는다). 유보는 "아마", 숫자에 붙은 "쯤/정도", "~수도 있다", 전하는 말("~다고 하고요", "~라고들 하는")과 기억("제 기억으로")을 센다.
- **인용 수:** 절마다 평균 0.7개(`quote_per_section`)가 상한이다. 채울 목표가 아니다. 아래로 채울 몫(인용 비율, 이름 비율)은 없다.
- **메커니즘 계획: `work/mechanisms.md`.** 작성자가 뼈대를 짤 때 쓴다(WRITE.md 3절). 본문이 옮기는 주장마다 한 항목이다. 교과서 개념 수준으로 쓴다(절차, 시약, 합성 경로는 쓰지 않는다). 모든 항목이 `none`이면 빌드가 막고, 절반 넘게가 `none`이면 경고한다. 계획을 쓸 수 없으면(도구 거절) `outline.md`의 그 절에 `floor: 개념, 개념`을 쓴다. 빌드는 그 목록을 계획으로 치고 항목마다 페이지에 풀이가 있는지 본다.

  ```
  - [2.1] claim: 새 음극 소재가 충전 시간을 줄였다
    mechanism: 입자가 작으면 리튬 이온이 고체 속을 확산할 거리가 짧아진다(확산 시간은 거리의 제곱에 비례)
    source: 일반 지식 | <논문, URL>
    where: 확산 시간은 거리의 제곱에 비례하므로
  - [4.3] none: 자금과 팀 이야기라 메커니즘이 없다
  ```

  빌드가 경고한다: 본문 네 줄 이상인 절에 항목이 없음, `mechanism:`이나 `source:`가 빔, `where:`의 구절이 그 절의 본문·note·캡션에 없음, 출처가 일반 지식인데 장치나 고유한 이름을 말함(그 장치의 논문이 필요하다).
- **용어표: `doc/glossary.yaml`.** 원천 용어마다 문서가 쓰는 꼴과 피할 꼴(정규식)을 적는다. 피할 꼴이 본문에 나오면 빌드가 막는다. `use`가 한국어면 원어는 괄호 안에서만 쓴다(빌드가 막는다). 원어가 더 긴 용어의 일부(`neural network` 안의 `network`)이고 그 용어가 용어표에 따로 있으면 그 자리는 지나간다. `avoid`는 정규식이고 부분 일치다('프로테오믹'은 '프로테오믹스' 안에서도 걸린다. `프로테오믹(?!스)`처럼 쓴다). 고유한 이름(프로그램, 임무, 기관)은 `proper: true`를 달면 처음 나온 자리에 원어 괄호가 있는지, 약어는 `expand: <풀어 쓴 말>`이 처음 자리 가까이에 있는지 본다. 라틴 문자로 쓰는 이름은 `ko_reading`(예: `{term: Spirit, use: Spirit, ko_reading: 스피릿}`)으로 읽는 법을 주면 빌드가 뒤의 조사(과/와, 은/는)를 맞춰 본다. `ko_reading`이 없으면 약어는 글자 이름의 표준 읽기(PCR → 피시알)로 조사를 맞춘다. 말한 사람이 다르게 읽으면(피씨알) `ko_reading`을 준다. `proper: true`여도 한국어로 굳은 꼴이 있으면 `use`는 한국어로 쓰고 원어는 처음 한 번 괄호에 둔다. 한국어로 굳은 말(로버, 착륙선)을 피하고 라틴 문자를 `use`로 고르면 경고한다. 금지어 목록이 막으면 `doc/cues.yaml`의 `allow`로 풀고, 그래도 원어를 쓰려면 `why:`를 단다.

  ```
  - {term: inference, use: 추론, avoid: ["인퍼런스"]}
  - {term: fine-tuning, use: fine-tuning, avoid: ["파인 ?튜닝", "미세 ?조정"]}
  - {term: GPU, use: GPU, avoid: [], define: false}
  ```

  용어표의 용어는 처음 풀이하는 줄("X는 ~이다", "X(원어)") 앞에서 쓰면 경고한다. 독자가 아는 말이라 풀이가 필요 없으면 `define: false`를 단다. `define: true`인 용어는 `define_ref:`에 기준 정의(교과서, 기관의 정의)를 따옴표로 그 출처와 함께 적는다. 빌드가 페이지의 정의 줄과 대조한다.
- **유보와 `work/hedges.md`:** 빌드가 본문이 쓰는 차례에서 출연자가 단 유보(`cues.yaml`의 `hedge`: "I guess", "probably", "아마", "~것 같")를 모아 줄마다 `use:` 칸을 둔다. 작성자가 `kept 3.2: ~로 추산한다`(살린 자리), `not used: <그 말을 본문에 쓰지 않음>`, `filler: <말버릇>`으로 채운다. 빈 칸이 있으면 빌드가 막는다. 원문이 "or"로 둘 중 하나를 말했는데 한국어가 둘 다 참인 것처럼 이으면 경고한다.

## 5. 수치: `doc/calc.py`

`doc/calc.py`는 선택이다(alpha.6). 대담이 계산을 해 보인 숫자(곱, 비율, 단위 바꿈)가 있을 때만 쓴다. 없으면 파일을 두지 않는다(빌드는 note만 적는다). 쓰면 lecture/FORMAT.md 11절의 검산 규칙과 같고, `assert` 수의 하한은 없다(숫자를 세려고 의미 없는 `assert`를 채우던 틀을 없앴다). `assert`가 있는 블록(빈 줄로 나뉜 줄 묶음)마다 `# source: <§N, 논문, URL, 또는 arithmetic>` 줄이 있어야 한다(빌드가 막는다). 말한 사람의 이름이 붙은 포스트의 숫자가 그 절의 차례에 없으면 경고한다. 바깥 자료의 숫자는 그 사람의 말과 다른 포스트에 두고 `note`에 출처를 쓴다.

**한 인식기만 들은 숫자: `work/numbers.md`.** 공식 녹취록이 없으면, 본문과 인용에 쓴 숫자 가운데 그 절의 차례에서 온 것(말한 숫자, 단위, 연도)을 빌드가 모으고 줄마다 `confirmed:` 칸을 둔다. 자동 받아쓰기는 숫자를 잘 틀린다("15"를 "50"으로, "7"을 "70"으로). 다른 받아쓰기(`transcribe`로 만든 녹취에는 함께 받은 자막, 자막으로 들인 녹취에는 `soniox.json`)가 그 차례에서 같은 수를 들었으면 빌드가 `auto:`로 채운다. 나머지는 작성자가 `paper: <출처>`, `audio MM:SS: <들린 말>`로 채운다. 빈 칸은 빌드가 막는다. 같은 녹취를 고쳐 쓴 텍스트(자막을 옮긴 txt)는 둘째 인식기가 아니다. 말로 읽은 영어 숫자("seven", "twenty twenty", "one one thousandth", "two billion")도 숫자로 읽어 맞추고, 큰 수는 한국어 단위의 꼴(2,000,000,000 → 20억의 20)로도 맞춘다.

**계산과 말이 어긋날 때:** `calc.py`가 녹취의 숫자로 낸 결과가 말한 사람의 정성적 표현("more than a tenth", "about half")과 어긋나면, 계산보다 그 숫자의 받아쓰기를 먼저 의심한다. 그런 표현은 `assert`로 함께 적는다(예: `assert share > 0.1  # source: §9 'more than a tenth'`).

## 6. 그림 좌표: `doc/figures.yaml`

lecture/FORMAT.md 8절과 같다(`name`, `image`, `box`, `mask`, `anno`, `alt`, `width`). 수치 도표는 `kind: chart`를 단다. 그러면 포인터 해설마다 도표에서 읽은 숫자가 있어야 하고(없으면 경고), `width`가 60% 아래면 축 글자가 작아진다고 경고한다(`cues.yaml`의 `chart_width`). `image`는 `images/manifest.yaml`에 있는 파일 이름이다. 좌표는 `work/grid/`의 5% 격자 그림에서 읽는다. crop은 자른 그림의 폭을 1600 px로 줄여 `doc/fig/`에 둔다. 상자가 없는 사진은 `anno: []`로 쓴다. 논문의 그림은 `shows_step:`에 절의 사슬 가운데 어느 단계를 보이는지 쓴다. `anno` 항목의 `contains:`는 상자 안에 있어야 할 이름이다(PDF 그림이면 글자 상자로 확인한다). 매니페스트의 `axis_lang:`은 그림 라벨의 언어(ko, en, none)다.

media에서 더하는 칸:

```
- name: crater-map
  image: crater-map.jpg
  box: [5, 3, 66, 86]
  keep: [[52, 80, 64, 85]]          # 자르기가 남겨야 할 자리(축척 막대, 범례): box 안에 있어야 한다
  anno:
    - {n: 1, color: r, box: [16, 12, 27, 33], tag: [15, 11], inside: "부채꼴 퇴적층의 끝"}   # 상자 안에 실제로 보이는 것
```

PDF 쪽에서 받은 그림은 `fetch`가 그 쪽의 글자 상자를 `images/<이름>.words.json`에 남기고, 빌드가 번호 상자의 가장자리가 글자를 가르면 경고한다. SVG는 `fetch`가 2400 px 폭(`--width`)으로 렌더해 PNG로 둔다. 해상도가 모자란다고 버리기 전에 같은 그림의 SVG나 원본 크기본을 찾는다. `inside:`가 없는 상자, `shows`가 축척 막대나 범례를 말하는데 `keep:`이 없는 그림, `keep:`이 `box` 밖으로 나간 그림을 경고한다. 매니페스트 `matches_claim`이 "보이지 않는다"고 하면 그 성질을 보이는 다른 후보를 찾아 `considered.yaml`에 `section:`과 함께 적는다(없으면 경고).

## 7. 이미지 매니페스트: `images/manifest.yaml`

```
- file: device-photo.png         # images/ 안의 파일
  what: the prototype device in the lab   # 무엇이 찍혔나(원천의 설명)
  shows: vacuum chamber, two coils, a ruler   # 이미지에 실제로 보이는 것(캡션이 말할 수 있는 이름과 숫자)
  matches_claim: "2.1: 대화가 말하는 시험 장치의 실물이다. 측정 결과는 보이지 않는다"   # 뒷받침하는 절 번호와 맞는 범위
  page: https://commons.wikimedia.org/wiki/File:…            # 찾은 페이지
  url: https://upload.wikimedia.org/…/device.png             # 받은 파일(PDF면 URL과 쪽, dpi)
  owner: <만든 사람이나 기관>                                 # 저작권자나 만든 사람
  license: CC BY 4.0             # 라이선스나 이용 조건
  redistribute: "yes"            # yes | no | unknown: 핸드아웃을 남과 나눌 때 함께 가도 되나
  retrieved: "2026-12-12"        # 받은 날
  why: 대화가 말하는 장치를 실물로 보인다     # 글로 대신할 수 없는 무엇을 보이나(한 문장)
  credit: <저자>, <학술지> 2023 (Wikimedia Commons)          # 캡션에 붙는 출처(라이선스는 빌드가 붙인다)
  no_pointers: ''                # 포인터 해설 없이 쓰는 그림이면 본문이 그 그림을 어디에 쓰는지
  paper_result: ''               # 논문 그림이면 그 논문의 핵심 결과 한 줄(그 그림을 쓴 절은 이 결과로 설명한다)
  raster_px: 511                 # fetch가 채운다: PDF 쪽에 든 원래 그림의 폭(300 dpi 렌더가 키운 것)
  sha256: …                      # images가 채운다
  size: 2048x1536                # images가 채운다
```

이미지는 `fetch`로 받는다.

```
bash media/md.sh fetch <run> <URL> [--name <파일 이름>] [--from-page <찾은 페이지 URL>] [--page <PDF 쪽 번호>]
```

URL의 파일을 `images/`에 받고(PDF는 그 쪽을 300 dpi PNG로, webp와 gif는 PNG로 바꾼다) 매니페스트에 빈 칸이 있는 항목을 덧붙인다(`url`, `page`, `retrieved`, `sha256`, `size`는 채워져 있다). 작성자가 나머지 칸을 채운다. 키가 필요한 원천은 쓰지 않는다.

학술지 출판사는 자동 내려받기를 막는 일이 많다(HTTP 403). 그러면 fetch가 멈추고 다른 길을 알려 준다. 먼저 같은 그림이 있는 공개본(arXiv, 저자나 기관의 페이지, PubMed Central)을 찾는다. 없으면 브라우저로 받아 저장소 밖(run의 `source/reference/`)에 두고 `fetch <run> <받은 파일> --url <받은 주소> [--page N]`으로 들인다. 매니페스트의 `url`에는 받은 주소가 적힌다.

**`images/considered.yaml`:** 본문이 이미 인용하는 자료(논문, 공식 블로그)에서 보고 쓰지 않은 이미지를 `page`, `what`, `why`(쓰지 않은 까닭)로 적는다. 막이나 절을 위해 본 후보는 `act:`나 `section:`을 단다. 말한 사람의 저작 검색은 `- searched: ["Scholar: <검색어> -> <찾은 논문>", …]` 항목 하나로 적는다(없으면 경고). 장식 사진을 고르지 않았다는 기록이다. 매니페스트가 있는데 이 파일이 없으면 경고하고, 칸이 빠진 항목은 막는다.

**재배포:** 핸드아웃은 공개하지 않는다. `redistribute`가 `yes`가 아닌 그림도 쓰고, 캡션 출처 뒤에 라이선스와 "재배포 불가"나 "재배포 미확인"이 보인다. 빌드는 막거나 경고하지 않는다.

`bash media/md.sh images <run>`이 파일마다 sha256과 크기를 적고, 모음 그림(`work/images-N.png`)과 격자 그림(`work/grid/`)을 만든다. 파일이 바뀌면 sha256이 어긋나 빌드가 막는다. 매니페스트에 없는 파일이 `images/`에 있으면 경고한다.

## 8. 빌드가 하는 검사

- **lecture에서 그대로 쓰는 것:** 원고 꼴, 리드, 막 속성(`src`, `summary`), 차례 범위(모든 차례가 어느 막이나 `omit`에), 굵은 글씨, 줄과 라벨, 출처와 구조를 주어로 세운 문장, 원천 용어의 번역어(`terms.yaml`의 `calque:`만. lecture의 기본 목록은 한 과목의 용어라 쓰지 않는다), 번역투·AI 말투, 금지 장치, 수식, 그림 좌표, 다시 꺾이는 줄, 검산, 경고 전부(목차 예고 길잡이, 근접 중복, 정의 과다, 거의 빈 쪽 등).
- **빼는 것:** 교안 관련 검사(캡션 쪽 번호 대조, `deck`/`decks`, 막 `pages`, 절 `pg`/`en`), 슬라이드 글줄을 끊는 자르기 경고.
- **더하는 것:**
  - `[speakers]`: 모든 화자 표시가 사람에게 이어졌는가, 사람마다 이름·한글 이름·역할·소개·근거가 있는가, 출연자가 한 명 이상인가, `fixes`의 차례와 `from`/`to` 말이 녹취에 있는가
  - `[asr]`: 교정표의 꼴과 근거, 페이지에 남은 ASR 꼴
  - `[quotes]`: 4절의 인용 검사
  - `[text]`: 본문 속 긴 따옴표 인용
  - `[images]`: 매니페스트의 칸(`shows`, `matches_claim` 포함), 날짜 꼴, 파일과 sha256, 자른 범위의 해상도(700 px 미만 실패, 1000 px 미만 경고), 쓰지 않은 이미지(경고), 캡션에 직접 쓴 출처, `shows`에 없는 캡션 낱말(경고), 숫자를 읽지 않은 도표 포인터(경고)
  - `[speakers]`(공식 녹취록이 있을 때): 차례별 화자 대조, 공식 녹취록이 밝힌 `uncertain` 차례
  - `[official]`: `work/official-only.md`의 빈 `use:` 칸, 정하지 않은 `official-diff`(경고)
  - `[text]`(쓰기 검사): 대화 중계("~가 묻자 ~가 답했다", "X의 답은"), 진행자 줄 바로 뒤의 출연자 답 줄(경고), 기록 없는 태도(웃으며, 농담), 절의 `src`에서 말하지 않은 사람의 이름, 차례 범위(`src`, `omit`, `cut`), `causes.md`의 빈 `source:`, `glossary.yaml`의 피할 꼴과 괄호 밖 원어, `hedges.md`의 빈 `use:`, 인용 원문에 든 문맥 교정의 빈 `heard:`, 진행자가 출연자의 말을 되짚은 차례("you said …")를 진행자의 말로 쓴 줄, 리드를 되풀이하는 첫 포스트, 질문 둘 이상을 답하는 절(`join` 없이), `calc.py`의 출처 없는 `assert`
  - 짝 검사(alpha.4, 모두 경고): 한 쪽을 줄이는 검사마다 그 손쉬운 해법이 만드는 실패를 함께 본다.
    - 말한 사람 표시를 줄이면 → `work/claims.md`: 본문 줄과 그 줄이 옮긴 원문 문장(같은 절 차례, 라틴 문자 낱말·숫자·용어표 용어를 드문 것일수록 무겁게 맞춘 짝)을 모아, 원문의 생각·예측 표지(`speech.*.claim`, `predict`)가 그 낱말 앞 한 마디 안에 있는데 한국어 문장(여러 줄에 걸친 문장은 이어서)에 사람도 어투(`page.stance`)도 없으면, 조건(`condition`)이 사라졌으면, 세기 쌍(`strength`)이 어긋났으면 적는다. `check:` 칸에 까닭을 쓰면 지나간다.
    - 주제 섞임 경고를 피하려고 쪼개면 → 녹음 길이 대비 막·절 수(빌드)와 쪽 수(렌더), 포스트 하나이거나 본문 다섯 줄 미만의 절(합칠 후보).
    - 유보와 리드 칸을 채우려 하면 → 유보에 대한 문장(`page.meta_hedge`), 자리를 가리키는 줄과 리드(`page.pointer`).
    - `join=`으로 묶으면 → 그 절의 차례가 10분(`join_gap_minutes`) 넘게 떨어졌을 때.
    - `nofig`로 넘기면 → 그림 없는 막이 쓴 녹취 시간의 절반(`nofig_share`)을 넘을 때, `considered.yaml`에 그 막(`act:`)의 후보가 없을 때.
    - 그 밖: `asr.yaml`이 공식 쪽을 고른 결정(`use: official`)인데 그 절 본문에 버린 말이 남음, 공식 녹취록에 없는 인용 원문 낱말, 풀이보다 먼저 쓴 용어표 용어(풀이가 필요 없는 용어는 `define: false`), 저자 넷 이상을 다 적은 논문.
  - 경고: 한 포스트에서 같은 사람을 두 번, 같은 말 다섯 번, 막 리드가 가리키지 않는 절, 프롤로그와 본문·리드와 인용·다른 막 사이의 되풀이, "~라고 본다/말한다" 줄 과다, 원문의 "or"를 둘 다 참으로 옮긴 인용, 세게 옮긴 말(`cues.yaml`의 `strength`), 그 절 차례에 없는 숫자, 포인터 해설 없는 그림(`no_pointers` 없이), `matches_claim`에 절 번호 없음, 좁은 도표, 말의 30% 넘게 한 출연자의 인용 없음, 페이지가 홀로 한 줄에 떼어 놓을 조각(약어 마침표, 계승 기호)
  - 렌더: 아래 30% 넘게 빈 쪽(`blank_page`, 마지막 쪽 빼고)을 경고하고, 40%가 넘으면(`blank_page_fail`) 렌더 검사가 실패한다. 다음 쪽이 막 머리로 시작하면(막은 새 쪽에서 시작할 수 있다) 경고에 그친다. 그림이나 막 머리가 다음 쪽으로 밀린 자리다. 그림을 다음 포스트 뒤로 옮기거나, 폭을 줄이거나, 앞 글을 줄인다.
  - 메커니즘과 바닥: `mechanisms.md`(위 4절), `notes.md`·`outline.md`가 없음(막음), `outline.md`에 절 번호와 §N이 없는 절, 막마다 그림 계획이 없음.
  - 글을 비트는 게이트의 짝(새로): 한 포스트에서 셋 넘는 줄이 "~라고 본다/말한다"로 끝남(`claim_verb_post`, 문서 전체 비율 대신), 앞 문단을 되풀이하는 표(`table_repeat`), 인용과 겹치는 "그래서" 줄, 앞 포스트를 되풀이하는 인용(`quote_repeat`), 이웃 절의 같은 리드 물음, 표지·리드에 든 작성 지침 낱말(`page.guideline`), 한국어로 굳은 말을 피하고 라틴 문자를 고른 용어표 항목, 본문 라틴 문자 몫(`latin_share`, 출처 URL과 도메인은 세지 않는다).
  - 바깥 사실: 녹음이 1년(`since_days`) 넘게 지났는데 `notes.md`에 `since:`가 없음, 계획·예측 줄(`page.plan`)이 있는 절에 그 뒤 사정 note가 없음, 논쟁(`page.controversy`, `speech.*.controversy`)이 있는 절에 출처 둘 있는 note가 없음, 일반 지식으로 댄 장치 고유의 메커니즘, `calc.py`의 예시용 숫자, 근거 없는 `speakers.yaml` 경력(`about`), 한글 이름 표기의 근거(`ko_basis`), 쓰인 그림의 `paper_result`를 쓰지 않은 절.
  - 그림(새로): 가색 영상(`page.false_colour`)인데 색의 뜻을 말하지 않는 캡션(막음), 도표 가장자리에 걸린 글자나 표시, PDF 쪽에 든 원래 그림이 1000 px보다 작음(`raster_px`), 녹취 2분(`figure_minutes`) 넘는 절에 그림도 `section:` 후보도 없음, 한 절에 그림 셋 이상이고 같은 막 다른 절에 없음, `searched:` 없음.
  - 인용(새로): 원문 중간을 건너뛰면 '…'(경고), 건너뛴 말에 유보나 조건이 있으면 막음. 라틴 이름과 숫자 뒤 조사(`glossary.yaml`의 `ko_reading`, 약어는 글자 이름, 숫자는 끝자리로 읽는다).
  - 숫자(새로): 말로 읽은 숫자("a couple", "a dozen", "half"), 이름과 지수 속 숫자(A-380, H2O, 3D, cm³)는 세지 않음, `calc.py`가 산술로 낸 숫자는 확인하지 않음, 둘째 인식기는 그 숫자를 말한 때의 ±6초만 봄, `unverified:`는 경고.
  - 프롤로그의 비교 카드는 media에서 고를 수 있다(lecture에서는 막는다).
  - note의 사실(새로): note의 숫자·연도가 그 출처(URL, 사이트, "저자 외")에 대해 `notes.md`에 따옴표로 남긴 원문 조각에 없음, 출처 없이 숫자를 댄 note, 원문 조각을 남기지 않은 출처. note가 바로잡는 줄(`page.correction`)을 본문이 말한 사람 없이 사실로 씀(기록 충돌). 말한 사람이 전한 기록(결정, 서명, 발견, 날짜: `speech.*.record`)을 본문이 확인 없이 씀(`claims.md`, `check: verified <URL>`로 닫는다). `work/refs.md`에 없는 DOI, mismatch인 DOI.
  - note와 출처(새로): note가 사이트 이름만 대도(`(example.org)`) `notes.md`의 그 사이트 URL 줄과 맞춘다. 낱말로 댄 사이트("위키백과"), 기관의 발표("○○연구원 보도자료"), 학술지·매체 이름("Geology")도 출처로 치고, 그 이름이 든 `notes.md` 줄의 조각과 맞춘다. note의 숫자가 그 절 차례에서 말한 숫자이거나, 풀어 쓴 단위("1,000년에"가 원문의 /ky, "6,000만"이 원문의 60 million)이면 조각에 없어도 된다. 말한 사람의 말실수를 바로잡는 note(`page.correction`, "대담에서는 N이라 했지만")는 그 절 차례에서 말한 숫자도 쓸 수 있다. 원문 조각의 따옴표는 낱말 속 아포스트로피(Newton's)와 구별한다. `notes.md`의 그 출처 줄에 적힌 서지 연도(`(저자 외, 학술지 권, 1965)`)도 근거로 친다. 숫자는 맞아도 note가 조각보다 센 말("첫", "시작", "모든", "유일", "가장", "입증")을 쓰면 경고한다(`note_strength`).
  - `[review]`(alpha.7, `check`에서 막음, 빌드는 경고 한 줄로 모음): `work/outline.md`에 절마다 물음과 메커니즘 사슬(`chain: A → B → C`). 독자 검토: 페이지를 보기 전에 쓴 물음(`review-questions.md`, 절마다 `review_questions` 2개 이상, `review-page.md`가 그 지문을 적는다), 검토자의 판정(`review-raw.md`: `reviewer:`, 물음마다 mechanism / restatement / missing / wrong, 마지막 판정이 mechanism이고 따옴표의 말이 그 절 페이지에 있고 물음을 되풀이하지 않음, 막마다 A–G와 인용마다 한 줄), 쓴 사람의 `response:`(`review.md`), `## 제목` 블록의 `claim:`, `recount:`, `period:`. REVIEW.md 1절.
  - `[factcheck]`(alpha.7, `check`에서 막음): 페이지의 문장마다(리드의 답, 본문, note, 프롤로그) `work/factcheck.md`의 판정. `checker:`, 판정 없음·wrong·unsupported·출처 없는 ok·§N 없는 speaker·`exceptions:` 없는 rule은 막는다. REVIEW.md 2절.
  - `[claims]`(alpha.7, `check`에서 막음): `work/claims.md`의 빈 `check:`. 본문을 고치면 그 줄이 사라지고, 그대로 둘 줄은 까닭을 쓴다.
  - 사실과 바닥(alpha.7): 말한 사람이 바로 고친 말("아니", "정정하면", "sorry", "I mean")을 본문이 고치기 전 꼴로 씀(막음). 표에서 읽은 최상급이 `notes.md`의 `table:` 행과 어긋남(막음), `table:` 없이 출처의 최상급을 씀(경고). note의 연도가 여러 날짜를 담은 원문 조각에서 옴(경고: 조각 하나에 사건 하나). 원인을 말한 차례가 있는 절의 `mechanisms.md` `none`(막음, outline의 `floor:` 목록이 있으면 그것을 계획으로 친다), `floor:` 항목이 페이지에 풀이되지 않음(막음), `where:`가 `mechanism:`의 낱말을 하나도 담지 않음(경고). `define: true` 용어의 `define_ref:` 없음(막음)과 페이지 정의가 그것과 멂(경고). 검색 행위만 출처로 댄 note("(… 검색)", 막음). 쓴 녹음의 `cut_share`(20%)를 넘는 `cut`인데 프롤로그 note가 뺀 범위(MM:SS)를 말하지 않음(막음).
  - 짜임과 말(alpha.7, 경고): 한 결론이 `conclusion_repeat`(3)곳 넘게(헤드라인, 막 요약, 리드, 본문, note), 절이 견해의 꼬리("~라는 것이 그의 생각이다")로 끝남, 같은 사람을 두 꼴로 부름이나 "이 교수"처럼 지시어로 읽히는 꼴, 표지 문단이 출연자 이름과 소속을 되풀이, `weak_sources`에 든 출처의 note. 그림: 논문 그림의 `shows_step:` 없음, 라벨 언어(`axis_lang`)가 한·영이 아님, 번호 배지 자리에 글자나 선(`badge_ink`), `anno`의 `contains:`가 PDF 글자 상자 안에 없음, 본문이 "이 그래프"로 말한 사람의 것처럼 가리키는데 그림의 `matches_claim`이 대체 그림이라고 함. 700 px보다 작은 그림은 `no_larger:`가 있으면 막지 않고 작게 싣도록 경고한다.
  - 짜임(alpha.6, 경고): 한 막이 녹취 순서를 따라가며(짝지은 원문 문장 `order_min_pairs` 10개 이상 중 `order_share` 85% 넘게 차례순) 줄의 `order_attrib` 15% 넘게 말한 사람을 세우면 "대화를 다시 들려준다". `outline.md`의 그 막 사슬이 이미 녹취 순서대로이면(사슬 고리를 차례에 맞춰 본다) 사슬을 따른 것이므로, 말한 사람을 세운 줄이 `order_attrib_chain` 30%를 넘을 때만 경고한다(사슬 고리의 `order_chain_share` 75% 이상이 차례순이면 "녹취 순서대로"로 본다). 막 리드의 단정 셋 이상, 막의 물음과 낱말을 나누지 않는 절, 그림 없는 절이 막 녹음의 `bare_section_share` 50% 넘게 차지함, 같은 note 문장 셋 이상(상투구), 원인을 말한 차례가 있는 절의 `mechanisms.md` `none`. 절 리드 줄도 `claims.md` 짝에 넣는다(리드의 단정문). 막·절 수의 상한은 쓴 녹취(`cut`, `omit` 뺀 차례)의 길이로 잰다.
  - 바깥 사실(alpha.6, 경고): 한국어 문장 속 million/billion, 본문의 연구자 이름(X 교수/박사)이 녹취에 없음이나 두 인식기(자막)가 다르게 들음, 라이선스만으로 버린 그림 후보(`redistribute: no`도 안에서는 쓴다), 화자가 쓰는 한국어 낱말을 `avoid`가 막음(`why:` 없이), `define: false`인 약어(`why:` 없이), `notes.md`의 `since:` 항목에 출처나 찾아본 곳(`searched:`)이 없음. note의 출처는 줄마다 맞춘다(한 note에 줄마다 다른 출처). 사이트는 모든 도메인(`.kr` 등), 저자는 한글 "김OO 외", 학술지·기관은 "Nature 2021"꼴도 출처로 친다. 라틴 약어 마침표("Sci. Rep.")에서는 문장을 나누지 않는다.
  - 짝과 리드(alpha.6, 경고): 막 리드와 프롤로그도 `claims.md` 짝에 넣는다. "그는/그의/그에 따르면"은 바로 앞 이름과 짝짓고 원문 차례의 화자가 다르면 적는다. 원문이 읽거나 본 것을 전하는데(`speech.*.relay_source`: "홈페이지에서", "기사에서", "봤는데") 본문이 그 사람을 주어로 "비유한다/말한다"면 적는다. 조건에 가정 표지("만약에", "~다 치면")를 센다.
  - 답과 숫자(alpha.6, 경고): 한 절에서 같은 낱말 뒤 소수 값이 둘 이상(예: 같은 사건의 두 척도 값)인데 무엇을 재는지 밝히지 않음. 문턱("규모 3.0 이상"), 값마다 앞에 척도 이름이 붙은 것("기상청 규모 7.6, 모멘트 규모 7.5"), 연도가 다른 줄의 값(다른 사건)은 세지 않는다. "얼마나/몇" 리드에 숫자 없는 페이지. note가 인용한 공공 기관 사이트(`.gov`, `.go.kr` 꼴)가 `considered.yaml`에 없음. 절 범위에서 진행자 질문 뒤의 긴 답(`answer_words` 60낱말 이상)을 짝짓는 본문 줄이 없음(조용히 빠진 핵심 답).
  - 진행자의 말(새로): 짝지은 원문 문장이 진행자의 차례이고 그것이 전하는 말, 짐작, 견해인데 본문이 진행자를 밝히지 않고 사실로 쓰면 `claims.md`가 잡는다.
  - 막 리드(새로): 막 리드와 `summary`가 그 막 절의 절반 넘게를 전혀 건드리지 않으면 경고한다. 절 제목을 늘어놓으라는 뜻이 아니다(목차를 알리는 길잡이는 따로 경고한다). 막이 답하는 것을 절들이 쓰는 말로 쓴다.
  - 번호 상자(새로): 밝은 바탕의 그림(PDF 쪽이 아닌 래스터)에서도 상자 가장자리가 글자나 짧은 표시를 가르면 어느 변 어디인지 경고한다. 크기가 모자라는 그림은 매니페스트에 `no_larger: <찾아본 곳>`을 쓰면 해상도 경고를 닫는다.
  - 오탐 줄임(새로): "…였다면 요즘은"처럼 대조로 쓴 "다면"은 조건으로 보지 않는다. 비유 문장(`page.analogy`)은 `causes.md`에서 원인 접속어를 요구하지 않고, 한국어 낱말은 받침을 뺀 앞 두 음절로도 맞춘다(낚시 / 낚싯찌). note와 본문에서 쉼표로 이은 짧은 항목(이름 나열)은 줄을 나누지 않는다(`comma_piece_em`).
  - 틀이 된 장치(새로): 인용 수 상한 0.7/절(막음), 프롤로그 카드와 리드의 되풀이, 구체 장면 없는 프롤로그 첫 포스트, 문서 자신을 말하는 줄(`page.meta_doc`: "이 문서는", "회색 설명"), `proper: true` 이름의 원어.
  - 더한 막는 검사: 인용 `why:`의 종류, 그림 없는 막의 `nofig`, 한 인식기만 들은 숫자(`numbers.md`). 더한 경고: "왜"를 묻는 리드인데 그 절에 출처 있는 인과 문장도, 메커니즘을 푸는 줄도, 까닭을 말하는 인용도 없음.

## 9. 말의 신호: `media/cues.yaml`과 `doc/cues.yaml`

쓰기 검사가 쓰는 낱말 목록과 문턱값은 코드에 박지 않고 `media/cues.yaml`에 둔다. 목록은 특정 회차의 말이 아니라 언어의 일반 표지다. 각 키에 무엇을 잡으려는지 주석이 있다.

- `speech.en`, `speech.ko`: 녹취(말)의 신호. 차례 글자의 3분의 1 이상이 한글이면 `ko`를 쓴다. `hedge`(유보), `claim`(생각), `predict`(예측, 가능성), `condition`(조건), `relay_other`(다른 사람의 말을 전함), `relay_listener`(진행자가 출연자의 말을 되짚음), `either`("or").
- `page`: 한국어 페이지의 신호. `narration`, `answer`, `narration_noun`(중계), `host_lead`, `attitude`(태도), `claim_verb`, `attrib_verb`(말한 사람 표시), `stance`(견해의 어투), `speaker_ref`("두 사람은"), `condition`, `meta_hedge`(유보에 대한 문장), `pointer`(자리를 가리키는 줄), `relayed`(옮긴 말임을 밝힘), `either`, `soft`(누그러뜨리는 말).
- `strength`: 원문의 말과 그 세기를 바꾼 한국어 쌍. `{said, strong, advice}`는 한국어에 센 꼴이 있으면, `{said, missing, advice}`는 한국어에 그 꼴(예: "수 있")이 없으면 경고한다. 인용은 `en:` 줄과, 본문은 `claims.md`의 짝 원문과 맞춘다. 기본 쌍은 회차와 상관없는 것만 둔다: 누그러뜨린 강도("pretty", "a bit" → "정말", "매우"), "much of" → "대부분", "one of the main" → "가장", "can reduce" → 단정.
- `allow`: 번역투·꾸밈 목록(lecture의 금지어)이 비유로 막는 말이 그 주제에서는 글자 그대로의 용어일 때(우주 탐사의 "착륙") run이 `{word, why}`로 더한다. `doc/glossary.yaml`이 한국어 `use`로 정한 꼴도 허용된다. 이 검사는 표지, 출연자 소개, 캡션을 포함한 페이지 전체를 본다.
- `speech.*.cause`: 까닭을 말하는 표지. `causes.md`의 `§N` 검사가 쓴다. 인용 원문에 이 표지가 있으면 "왜" 리드도 풀린다(인과 문장을 덧붙이지 않아도 된다).
- `speech.*.hearsay`: 남의 말을 전하거나 기억에 기댄 말("~다고 하고요", "~라고들 하는", "사람들이 얘기하는", "제 기억으로"). 유보(`hedge`)로도 센다. 본문이 그것을 사실이나 말한 사람 자신의 어림으로 쓰면 `claims.md`가 잡는다. `speech.*.assent`: 진행자의 요약 뒤 짧은 수긍("네, 그런 것 같습니다"). 그 요약을 출연자의 주장으로 쓴 줄을 잡는다. `page.generalisation`: 헤드라인과 리드의 일반화("가장 많이", "대부분"). `page.diagram`: 설명하는 그림(도식, 구조, 도표)을 찾은 기록의 낱말.
- `speech.*.record`: 말한 사람이 전한 기록(결정했다, 서명했다, 찾았다). `page.correction`: note가 바로잡는 표지. `page.meta_doc`: 문서 자신을 말하는 줄. `page.view_verb`: 견해의 동사(이름 비율에서 빼는 줄).
- `speech.*.controversy`, `page.controversy`: 논쟁을 말하는 표지. `page.plan`: 계획·예측(오래된 녹음의 `since` 검사). `page.false_colour`: 매니페스트의 가색 표시. `page.cleft`: 귀속 틀. `page.guideline`: 작성 지침 낱말. `page.mechanism`: 메커니즘을 푸는 줄("~면 ~진다", "므로")로, "왜" 리드를 푼다.
- `weak_sources`: note가 대면 경고할 2차 출처(모음 사이트, AI가 쓴 뉴스)의 정규식. 기본은 비어 있고, run이 만난 것을 더한다.
- `limits`: 문턱값(`lead_repeat`, `statement_repeat`, `claim_verb_post`, `table_repeat`, `quote_repeat`, `latin_share`, `since_days`, `figure_minutes`, `follow_up_words`, `quote_per_section`, `ko_pair_score`, `assent_words`, `since_stale_days`, `comma_piece_em`, `comma_join_em`, `review_questions`, `answer_words`, `order_min_pairs`, `order_attrib_chain`, `ko_marked_pair_score`, `cut_share`, `conclusion_repeat`, `badge_ink`, `order_chain_share`, `order_share`, `order_attrib`, `bare_section_share`, `chart_width`, `blank_page`, `blank_page_fail`, `act_minutes`, `section_minutes`, `page_minutes`, `short_section_lines`, `nofig_share`, `join_gap_minutes`). 각 값의 목적이 주석에 있다.

run의 `doc/cues.yaml`은 같은 꼴로 쓰고, 목록은 기본 목록에 더해지고 `limits`는 바꿔 끼운다. 그 녹음에서만 쓰는 말버릇이나 번역 쌍은 run에 둔다. 여러 run에서 같은 신호가 필요하면 `media/cues.yaml`로 올리고 주석에 목적을 쓴다.

```
# doc/cues.yaml
speech:
  en:
    hedge: ["\\bballpark\\b"]
strength:
  - {said: "\\bupset\\b", strong: "격분|분노", advice: "'upset' is milder than 격분; write 언짢아했다"}
limits:
  section_minutes: 3
```
