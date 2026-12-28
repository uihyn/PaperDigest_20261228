# paper-digest

관심 분야의 새 논문을 매일 찾아 메일로 보내고, 메일에 실을 논문의 평가·요약(일일·주간·월간·분기)은 Claude 구독(예약 작업 또는 채팅)이 맡는 프로그램입니다.
처음 설정하는 안내(GitHub 를 처음 쓰는 사람용)는 저장소 첫 화면인 `README.md`, 설정한 뒤 찾아보는 설명은 `docs/사용법.md`,
평가·요약 절차는 `.claude/skills/paper-review/SKILL.md`, 관심사 채우기·검토·고치기는 `.claude/skills/interests/SKILL.md`.

## 꼭 지킬 것
- Claude API 를 쓰지 않습니다 (사용자 결정). `anthropic` 패키지, API 키, API 호출 코드를 넣지 않습니다. 무료 서비스만 씁니다.
- 메일 주소·비밀번호를 저장소 파일에 쓰지 않습니다. 비밀값은 GitHub Secrets(SMTP_USER, SMTP_PASSWORD, DIGEST_TO, 선택: INBOX_ALLOW)로만 받고 로그·오류 글에 찍지 않습니다.
- 표준 라이브러리만 씁니다 (Python 3.11 이상). Actions 와 Claude 예약 작업이 설치 없이 `python3 -m paperdigest` 를 실행합니다.
- 사용자에게 보이는 글(로그, 메일, 문서)은 한국어로 씁니다.
- 메일 창구는 받는 사람(DIGEST_TO, 또는 INBOX_ALLOW)에서 온, Gmail 인증 결과(맨 위 Authentication-Results)를 통과한 메일만 처리하고, 답장은 보낸 사람에게만 합니다. 기록·로그·커밋 메시지에 메일 주소·제목·본문을 남기지 않습니다 (Message-ID 해시만).

## 구조
- `관심사.md`: 사용자가 고치는 관심사 (`paperdigest/interests.py` 가 읽음). `# 테마: 이름` 으로 나누면 테마마다 메일이 따로.
  `python3 -m paperdigest interests` 로 읽히는지와 Europe PMC 검색 수(8번 이하 권장)를 봄.
  연구자가 아는 것만 적으면 Claude 가 interests 스킬(채팅은 `README.md` 3단계의 요청문)로 나머지를 채우고, 다 채운 관심사는 검토함. Claude API 는 쓰지 않음.
  빈 양식은 `tests/fixtures/관심사-빈칸.md` (공유용 저장소의 `관심사.md`). 빈칸 줄(`- `)은 `interests.py`·`edit.py` 가 건너뜀.
- `config.toml`: 메일 시각·편수와 일일 요약 편수(`[daily] summaries`, 0 이면 끔) (`paperdigest/config.py`).
- `paperdigest/europepmc.py`: 논문 찾기. Europe PMC 하나로 PubMed(MED)와 프리프린트(PPR)를 `FIRST_IDATE`(처음 색인된 날) 범위로 찾고,
  전문은 `FullText` 가 PMC(NCBI efetch 먼저, 안 되면 Europe PMC)·bioRxiv 에서 받음. 모은 뒤에 PMC 번호가 생기는 논문이 많아 `find_pmcids`(NCBI ID 변환기)로 하루 한 번 다시 확인함 (`run.refresh_pmcids`). 429·5xx·연결 끊김은 `SourceError(transient=True)`: 10·30·60초 쉬며 다시 묻고, 그래도 안 되면 검색식을 반씩 나눠 다시 찾음. 그래도 안 되면 `run.py` 는 경고(⚠)만 남기고 다음 실행에서 다시 모으며(하루 넘게 계속될 때만 하루 한 번 실패로 알림, 늦게 보내는 매일 메일엔 까닭 한 줄), `점검` 도 ⚠ 로만 표시. 모으기는 보내는 시각 3시간 전부터 (GitHub 예약 실행이 몇 시간씩 늦게 오는 날 대비).
- `paperdigest/match.py`: 관심사 점수 20점 만점 (키워드 제목 3 · 초록 1 을 더해 최대 10 · 주목 저자 5 · 연구 요약 유사도 최대 5), `(함께:)` `(예외:)` 조건.
  메일에는 `관심사 점수 13/20` 처럼 분수로, 카드 글의 관심사 키워드·주목 저자는 굵게(굵은 제목·결론은 형광펜) 보임 (`Matcher.marks`, `render.marked`).
- 저자 소속·학술지 IF: `paperdigest/details.py` 가 논문을 모은 뒤에 찾음. 소속은 Europe PMC(학술지 논문)·Crossref(프리프린트)에서, `affiliation.py` 가 '기관, 나라' 로 줄여 보임.
  IF 는 `학술지-IF.md` 의 공식 값(`impact.py`), 표에 없는 학술지는 OpenAlex 의 인용 수와 PubMed 의 논문 수로 어림한 값(`impact.approximate`, `data` 갈래의 `journals.json`, `추정 IF` 로 표시). 덤이라 시간을 정해 두고 찾고,
  못 찾아도 메일은 그대로 보냄. 관심사 점수·Claude 점수에는 넣지 않으며 `review start` 에도 보이지 않음.
- `학술지-IF.md`: 공식 IF(Clarivate 의 유료 자료라 자동으로 못 받음)를 손으로 옮긴 표. 출판사 누리집의 값이나 서로 다른 두 곳에서 똑같이 확인한 값만 적고, 이름은 메일에 보이는 PubMed 약어로.
  해마다 7월쯤 `## <연도>` 를 위에 더해 고침 (작년 값이 나온 뒤에도 그대로면 메일 맨 아래에 알림이 나옴). 저장소를 공개할 때는 표를 비움.
- 메일 제목은 메일 이름이 맨 앞: `일일 새 논문 4편 · 12월 18일`, `주간 주목 논문 3편 · 12월 14~20일`, 요약 전 후보는 `주간 주목 논문 후보 5편 · …`, 시험은 `[시험] …`.
  보낸 사람 이름은 `config.toml` 의 `sender_name` (기본 '논문 알리미').
- `paperdigest/run.py`: 한 번 실행에서 할 일 (모으기 → 전문 받기 → 07:00 매일 메일 → 정기 메일). 몇 번 실행해도 같은 일을 두 번 하지 않아야 합니다.
  매일 메일은 그때까지 온 Claude 요약(`review.daily_results`)만 싣고 기다리지 않습니다. 늦게 온 일일 요약은 메일을 다시 보내지 않고 주간 메일이 이어 씁니다.
- `paperdigest/review.py`: Claude 예약 작업용 `review pending|collect|start|check`, claude/ 갈래의 `review/<이름>.json` 을 검사해 기록으로 옮김.
  일일(`daily-<날짜>`)은 4점 이상과 주목 저자의 논문을 최대 `summaries` 편 요약하고, 정기 메일은 꼭 볼 논문만 (`picks_of`).
- `paperdigest/wake.py`: `review collect` — 새벽에 오늘 논문이 아직 안 모였으면 `gh` 로 Actions 를 깨우고 기다림 (모으기는 언제나 Actions 가 함).
- `paperdigest/render.py`, `mailer.py`: 메일 HTML·글(메일 창구 답장 포함), SMTP 보내기.
- 메일 창구: `paperdigest/inbox.py`(IMAP 으로 받은편지함 읽기, 보내는 계정으로만 받는 사람이면 열지 않음, 보낸 사람 확인, 관심사.md 를 원격 main 최신 위에 커밋, 답장), `mailcmd.py`(본문의 '키워드: …' 같은 줄 읽기), `edit.py`(관심사.md 모양을 지키며 줄 더하기·빼기), `lookup.py`('찾기': Europe PMC 바로 찾기). `tools/gmail-doorbell.gs` 는 새 메일이 오면, 그리고 매일 06:50 무렵(아침 알람: GitHub 예약 실행이 몇 시간씩 늦는 날 대비) Actions 를 깨우는 선택용 Apps Script.
- 실행 기록은 `data` 갈래에 있습니다 (Actions 가 `.data/` 에 붙여 씀). main 에는 기록을 커밋하지 않고, 손으로 고치지 않습니다.

## 안내 문서
- 읽는 사람은 GitHub 를 처음 쓰는 연구자입니다. 공유용 저장소를 본떠(Use this template) 자기 것으로 쓰므로, 안내에 한 사람만의 사정을 적지 않습니다.
- `README.md`: 저장소에 들어오면 바로 보이는, 처음 읽을 글은 이것 하나입니다. 최상위 폴더에 다른 안내 문서를 두지 않습니다 (무엇부터 읽을지 헷갈림).
  단계마다 질문을 하고 답(👉 접기)을 고르면 그 사람이 할 칸만 보이게 합니다. 이미 있는 계정을 쓰는 사람에게 새로 만들라고 하지 않습니다.
  칸 하나에 할 일 하나, 누를 버튼은 굵게, 곧바로 여는 링크를 붙이고, 단계마다 '다음으로 가도 되는 모습'(✅)을 적습니다. 긴 설명은 '막히면' 접기나 `docs/사용법.md` 로 보냅니다.
- 내 저장소의 화면은 `../../settings/…` (docs 안에서는 `../../../settings/…`) 처럼 상대 주소로 적습니다. 본뜬 저장소에서 열면 그 저장소로 이어집니다.
- 파일 안의 네모 칸은 눌리지 않아서, 3단계부터를 눌리는 칸으로 옮긴 이슈 양식(`.github/ISSUE_TEMPLATE/setup.md`)이 있습니다. 손으로 고치지 말고 `python3 tests/test_docs.py --write` 로 다시 만듭니다.
- 안내의 그림(`.github/메일-예시.png`)은 `preview/example.html` 의 위쪽(가상의 논문 카드 하나)을 찍은 것입니다. 메일 모양이 크게 바뀌면 다시 찍습니다.
- 공유용 저장소 `uihyn/paper-digest-template` 은 `uihyn/paper-digest` 의 main 을 옮긴 것입니다. `관심사.md` 와 `학술지-IF.md` 만 빈 양식(`tests/fixtures/관심사-빈칸.md`, `학술지-IF-빈칸.md`)으로 바꾸고,
  `data` 갈래는 없으며, 자동 실행은 꺼 두었습니다. `uihyn/paper-digest` 의 프로그램이나 안내를 고쳐 main 에 합치면 공유용 저장소에도 똑같이 옮깁니다. 다른 저장소에서 일할 때는 옮길 것이 없습니다.

## 확인
- 테스트: `python3 -m unittest discover -s tests` (임시 git 저장소로 하루·한 주를 흉내 냄, 네트워크 안 씀).
  시험은 `tests/fixtures/관심사.md` 와 기본 설정을 쓰고, 사람마다 다른 `관심사.md`·`config.toml`·`학술지-IF.md` 는 읽히는지만 봄 (본뜬 저장소에서도 통과해야 함).
- 메일 미리보기: `python3 tests/preview.py` → `preview/*.html`.
- 실제 검색 확인: Actions → 논문 메일 → Run workflow → `점검` (메일 안 보냄).
