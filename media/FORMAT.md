# 원고 형식 (media)

run 폴더 하나가 녹음 하나다. 원고는 lecture와 같은 `doc/handout.md`(머리 정보, 표지 문단, 막, 절, 포스트, 표, 카드)에 인용 블록이 더해진 꼴이다. lecture/FORMAT.md의 1–7절, 9–10절은 아래에서 달리 말하지 않으면 그대로다. 이 문서는 다른 점과 더해진 파일만 쓴다.

## 1. run 폴더

```
runs/<이름>/
  source/        ingest가 만든다. transcript.txt(제목과 차례만), transcript.md, sections.txt, manifest.json
    reference/   손으로 넣는 참고 원천: 공식 녹취록, 회차 소개 페이지(있으면)
  doc/           원고: handout.md, speakers.yaml, asr.yaml, figures.yaml, calc.py, terms.yaml(선택), fig/(crop이 만든다)
  images/        모아 온 이미지 원본과 manifest.yaml
  work/          notes.md, outline.md, turns.md(turns가 만든다), causes.md(build가 만든다), 확인용 그림
  out/           handout.html, handout.pdf, pages/pNN.png, check.json
```

이미지, 녹취, 결과물은 run 폴더에만 둔다. 저장소에 넣지 않는다.

## 2. 녹취와 화자: `source/`, `doc/speakers.yaml`

**녹취 원천**은 ASR 앱이 내보낸 텍스트다. 한 차례(turn)는 `<화자 표시> <시각>` 줄(`참석자 2 00:48`, `Speaker 1 1:02:03`)로 시작하고, 다음 차례 줄 앞까지가 그 차례의 말이다. 첫 차례 앞의 줄은 첫 줄(제목)만 남기고 버린다. 앱이 그 자리에 올린 사람의 계정을 적기 때문이다. 길이(`36분 59초`)가 그 머리에 있으면 마지막 차례의 끝 시각으로 쓴다.

ingest는 차례마다 번호 `§N`을 매긴다. 차례가 lecture의 원문 절 자리에 선다. 막의 `src`와 머리 정보의 `omit`은 이 번호로 쓰고, 모든 차례가 어느 막이나 `omit`에 들어야 한다(빌드가 검사한다).

**`doc/speakers.yaml`**은 화자 표시를 사람에게 잇는다.

```
people:
  - id: anna                      # 인용 블록이 쓰는 이름(소문자, 숫자, -, _)
    name: Anna Goldie             # 원어 이름
    ko: 애나 골디                 # 문서가 쓰는 한글 이름
    role: guest                   # host(진행) | guest(출연) | other
    about: Ricursive Intelligence 공동창업자·CEO   # 표지 "말하는 사람" 줄의 한 줄 소개
    evidence:                     # 이 표시를 이 사람으로 본 근거(차례 번호와 시각, 공식 녹취록, URL)
      - "§32 11:58 '참석자 3' says 'Azalia and I'"
labels:
  "참석자 3": anna                # 모든 화자 표시를 사람에게 잇는다
fixes:                            # 화자 분리가 틀린 곳: 근거로 보일 수 있는 것만
  - turn: 3                       # 차례 번호
    from: "Thank you so much for joining us"   # 이 말부터(녹취의 낱말 그대로)
    to: "to kick off"             # 이 말 앞까지(빼면 차례 끝까지)
    speaker: sonya
    why: 공식 녹취록이 이 환영 인사를 Sonya Huang에게 돌린다
uncertain:                        # 누구의 말인지 보일 수 없는 차례: 인용하지 않는다
  - {turn: 92, why: 겹친 말 속의 짧은 yes}
```

`bash media/md.sh turns <run>`이 이름과 교정을 적용한 녹취를 `work/turns.md`로 쓴다. 고친 곳은 `→ 이름:` 줄로 보인다. 읽기와 인용은 이 파일로 한다.

**음성 화자 분리:** 이 파이프라인은 mp3에서 화자를 다시 가르지 않는다. 공개된 대담은 대개 공식 녹취록이나 회차 소개가 있고, 녹취 안의 자기 지칭과 이름 부르기로 사람을 정할 수 있다. ASR 앱의 오류는 주로 차례 경계(인사와 질문이 한 차례에 붙는 것)에 있어서 텍스트 근거로 고칠 수 있다. 음성 분리 도구는 모델 토큰과 계산 시간이 들고, 겹친 말에서는 여전히 틀린다. 공식 녹취록이 없고 화자 표시가 근거로 갈리지 않는 녹음이 나오면 그때 붙인다(도구가 키를 쓰면 보통 환경 변수로 받는다).

## 3. ASR 교정표: `doc/asr.yaml`

```
- {asr: "(?i)alpha ?chip|\\bAlphaj\\b", fix: AlphaChip, ref: "https://deepmind.google/blog/…"}
- {asr: "\\bCHiP\\b", fix: chip, ref: official transcript}
- {asr: "\\bGazoli and I\\b", fix: Azalia and I, ref: official transcript, check: false}
```

- `asr`는 녹취에 대한 정규식, `fix`는 교정형, `ref`는 교정형의 근거(URL, 공식 녹취록, 논문)다. 위에서부터 차례로 적용하므로 긴 꼴을 먼저 쓴다.
- 빌드는 페이지(본문, 캡션, 표, 인용의 한국어 줄)에 `asr` 꼴이 보이면 막는다. 문맥이 있어야만 오류인 꼴(일반 낱말과 겹치는 꼴)은 `check: false`로 검사에서 빼고 교정에만 쓴다.
- 인용 원문을 녹취와 대조할 때 이 교정을 먼저 적용한다. 그래서 인용 원문은 교정형으로 쓴다.
- 교정표가 필요 없는 녹취는 `[]`로 둔다.

## 4. 원고: `doc/handout.md`

lecture/FORMAT.md 1–7, 9, 10절과 같다. 다른 점은 다음이다.

- **머리 정보:** `super`, `headline`, `title`, `footer`를 쓴다. `deck`, `decks`, `pages`, `pg`, `en`은 쓰지 않는다(교안이 없다). `super`는 출처 프로그램과 회차, 주제를 적는다(예: `Training Data · Ep. 75 · AI로 칩을 설계하다`). `omit`은 차례 번호다.
- **막 머리:** `nav`, `src`, `summary`를 쓴다. 막 머리에는 녹취 시각과 차례 범위가 보인다.
- **절 머리:** 속성 없이 `## 1.2 제목`으로 쓴다.
- **인용 블록:**

  ```
  ::: quote 05:31 anna
  우리는 half-perimeter wirelength에는 관심이 없어요.
  en: we don't care about half-perimeter wirelength
  :::
  ```

  - 머리는 `::: quote <차례 시작 시각> <사람 id>`다. 같은 시각에 차례가 둘이면 `::: quote §14 anna`처럼 차례 번호를 쓴다. 시각은 `sections.txt`와 `turns.md`의 차례 시작 시각이다.
  - 한국어 줄 1–3개(한 줄에 한 호흡), 그다음 `en:` 한 줄(원문)이다. 따옴표는 쓰지 않는다(페이지가 붙인다).
  - 페이지에는 한국어 인용, 말한 사람의 한글 이름과 시각, 그 밑에 작은 원문 줄이 보인다.
  - 빌드가 검사하는 것: 그 시각에 차례가 있는가, 원문 낱말의 80% 이상이 그 차례에 같은 순서로 있는가(교정표 적용 뒤, 말버릇은 빼도 된다), 그 자리의 화자가 머리의 사람인가(`fixes` 적용 뒤), 화자가 불확실한 차례가 아닌가, 다른 인용과 겹치지 않는가, 원문이 70낱말 이하인가, 인용 수가 절 수 이하이고 한 절에 둘 이하인가.
- **본문 속 따옴표:** 포스트 안의 따옴표 인용은 25자까지다. 더 긴 말은 인용 블록으로 쓴다(빌드가 막는다).
- **그림 캡션:** `::: figure <name>`의 첫 줄은 그 이미지가 보여 주는 것만 쓴다. 출처, 라이선스, 쪽 번호는 쓰지 않는다. 빌드가 `· 출처: <credit> (<license>)`를 붙인다. 포인터 해설 줄은 lecture와 같다.

## 5. 수치: `doc/calc.py`

lecture/FORMAT.md 11절의 검산 규칙과 같다. 대담에 계산 예제가 거의 없으면 첫 다섯 줄 안에 `# no worked numbers: <까닭>`을 쓰고, 본문이 쓰는 숫자(세대 수, 블록 수, 비율, 연도 차이)를 `assert`로 맞춘다.

## 6. 그림 좌표: `doc/figures.yaml`

lecture/FORMAT.md 8절과 같다(`name`, `image`, `box`, `mask`, `anno`, `alt`, `width`). `image`는 `images/manifest.yaml`에 있는 파일 이름이다. 좌표는 `work/grid/`의 5% 격자 그림에서 읽는다. crop은 자른 그림의 폭을 1600 px로 줄여 `doc/fig/`에 둔다. 상자가 없는 사진은 `anno: []`로 쓴다.

## 7. 이미지 매니페스트: `images/manifest.yaml`

```
- file: tpu-v4-board.png         # images/ 안의 파일
  what: TPU v4 package and board # 무엇이 찍혔나(원천의 설명)
  page: https://commons.wikimedia.org/wiki/File:TPU_v4.png   # 찾은 페이지
  url: https://upload.wikimedia.org/…/TPU_v4.png             # 받은 파일(PDF면 URL과 쪽, dpi)
  owner: Norman P. Jouppi et al. (Google)                    # 저작권자나 만든 사람
  license: CC BY 4.0             # 라이선스나 이용 조건
  redistribute: "yes"            # yes | no | unknown: 핸드아웃을 남과 나눌 때 함께 가도 되나
  retrieved: "2026-12-12"        # 받은 날
  why: 대화가 말하는 칩을 실물로 보인다     # 글로 대신할 수 없는 무엇을 보이나(한 문장)
  credit: Jouppi et al., ISCA 2023 (Wikimedia Commons)       # 캡션에 붙는 출처
  sha256: …                      # images가 채운다
  size: 2048x1536                # images가 채운다
```

`bash media/md.sh images <run>`이 파일마다 sha256과 크기를 적고, 모음 그림(`work/images-N.png`)과 격자 그림(`work/grid/`)을 만든다. 파일이 바뀌면 sha256이 어긋나 빌드가 막는다. 매니페스트에 없는 파일이 `images/`에 있으면 경고한다.

## 8. 빌드가 하는 검사

- **lecture에서 그대로 쓰는 것:** 원고 꼴, 리드, 막 속성(`src`, `summary`), 차례 범위(모든 차례가 어느 막이나 `omit`에), 굵은 글씨, 줄과 라벨, 출처와 구조를 주어로 세운 문장, 원천 용어의 번역어(기본 목록과 `terms.yaml`), 번역투·AI 말투, 금지 장치, 수식, 그림 좌표, 다시 꺾이는 줄, 검산, 경고 전부(목차 예고 길잡이, 근접 중복, 정의 과다, 거의 빈 쪽 등).
- **빼는 것:** 교안 관련 검사(캡션 쪽 번호 대조, `deck`/`decks`, 막 `pages`, 절 `pg`/`en`), 슬라이드 글줄을 끊는 자르기 경고.
- **더하는 것:**
  - `[speakers]`: 모든 화자 표시가 사람에게 이어졌는가, 사람마다 이름·한글 이름·역할·소개·근거가 있는가, 출연자가 한 명 이상인가, `fixes`의 차례와 `from`/`to` 말이 녹취에 있는가
  - `[asr]`: 교정표의 꼴과 근거, 페이지에 남은 ASR 꼴
  - `[quotes]`: 4절의 인용 검사
  - `[text]`: 본문 속 긴 따옴표 인용
  - `[images]`: 매니페스트의 칸, 날짜 꼴, 파일과 sha256, 자른 범위의 해상도(700 px 미만 실패, 1000 px 미만 경고), 쓰지 않은 이미지(경고), 캡션에 직접 쓴 출처
