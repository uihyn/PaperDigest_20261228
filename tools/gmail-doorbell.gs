/**
 * 논문 메일 · 메일 창구 초인종 + 아침 알람 (선택)
 *
 * 보내는 Gmail 계정의 Google Apps Script 에 넣어 두면 5분마다 받은편지함을 보고, 새 메일이 오면
 * GitHub Actions(논문 메일 → 자동)를 바로 깨웁니다. 그러면 '키워드: …', '찾기: …' 메일의 답장이 몇 분 안에 옵니다.
 * 이것이 없어도 메일 창구는 하루 일곱 번 자동 실행 때 메일을 읽습니다 (답장이 몇 시간 늦을 뿐).
 *
 * 아침 알람: 매일 06:50 무렵(Apps Script 는 앞뒤 15분 안) 한 번 더 깨웁니다. GitHub 예약 실행이 몇 시간씩 늦는 날에도
 * 매일 메일이 07:00 무렵 갑니다 (06:35~07:00 에 깨우면 프로그램이 모아 두고 07:00 까지 기다렸다 보냄).
 *
 * 하는 일은 '깨우기'뿐입니다. 메일 내용은 읽지 않고 GitHub 에 보내지도 않습니다 (메일은 Actions 가 직접 읽음).
 *
 * 설정 (docs/사용법.md 의 '초인종 달기' 참고)
 *   1. 아래 REPO 를 내 저장소로 바꿉니다 (예: 'my-id/paper-digest').
 *   2. 왼쪽 톱니바퀴(프로젝트 설정) → 스크립트 속성 → 속성 GITHUB_TOKEN, 값에 토큰을 넣습니다.
 *   3. 위쪽에서 함수 setup 을 고르고 '실행'을 눌러 권한을 허용합니다 (그 뒤 5분마다 ring, 매일 아침 morning 이 저절로 돕니다).
 *   전에 단 초인종을 이 글로 바꿨으면 setup 을 한 번 더 실행해야 아침 알람이 생깁니다.
 */

const REPO = 'OWNER/paper-digest';        // ← 내 저장소 (GitHub 아이디/저장소 이름)
const WORKFLOW = 'paper-digest.yml';
const SEARCH = 'in:inbox newer_than:1d';  // 최근 하루 받은편지함. 다른 메일도 오는 계정이면 'in:inbox newer_than:1d from:내평소주소'
const TIMEZONE = 'Asia/Seoul';            // config.toml 의 timezone 과 같게
const MORNING_HOUR = 6;                   // 아침 알람: 보내는 시각(config.toml 의 send_time) 10분 전.
const MORNING_MINUTE = 50;                //   07:00 이면 6시 50분. 바꾼 뒤에는 setup 을 다시 실행

/** 한 번만 실행: 5분마다 ring, 매일 아침 morning 이 돌게 하고, 지금 한 번 확인합니다. */
function setup() {
  ScriptApp.getProjectTriggers()
    .filter(t => ['ring', 'morning'].indexOf(t.getHandlerFunction()) >= 0)
    .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('ring').timeBased().everyMinutes(5).create();
  ScriptApp.newTrigger('morning').timeBased().atHour(MORNING_HOUR).nearMinute(MORNING_MINUTE)
    .everyDays(1).inTimezone(TIMEZONE).create();
  ring();
}

/** 아침 알람: 매일 메일을 보낼 때가 되었다고 Actions 를 깨웁니다 (이미 보냈으면 프로그램이 아무것도 하지 않음). */
function morning() {
  wake_();
}

/** 새 메일(내가 보낸 것 빼고)이 있으면 Actions 를 한 번 깨웁니다. */
function ring() {
  const props = PropertiesService.getScriptProperties();
  const me = Session.getEffectiveUser().getEmail().toLowerCase();
  const seen = JSON.parse(props.getProperty('SEEN') || '[]');
  const now = Date.now();
  const ids = [];
  let fresh = 0;
  GmailApp.search(SEARCH, 0, 30).forEach(thread => {
    thread.getMessages().forEach(m => {
      if (m.getFrom().toLowerCase().indexOf(me) >= 0) return;          // 이 계정이 보낸 메일 (논문 메일, 답장)
      if (now - m.getDate().getTime() > 24 * 3600 * 1000) return;
      ids.push(m.getId());
      if (seen.indexOf(m.getId()) < 0) fresh += 1;
    });
  });
  if (fresh === 0) {
    props.setProperty('SEEN', JSON.stringify(ids.slice(-300)));
    return;
  }
  wake_();
  props.setProperty('SEEN', JSON.stringify(ids.slice(-300)));   // 깨우기에 실패하면(오류) 그대로 두어 5분 뒤 다시 깨움
}

/** GitHub Actions 의 '논문 메일' 을 '자동' 으로 한 번 실행합니다. 실패하면 오류 (Google 이 오류 메일을 보냄). */
function wake_() {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('스크립트 속성에 GITHUB_TOKEN 이 없습니다 (docs/사용법.md 의 "초인종 달기").');
  if (REPO.indexOf('OWNER/') === 0) throw new Error('맨 위 REPO 를 내 저장소로 바꿔 주세요.');
  const res = UrlFetchApp.fetch(
    'https://api.github.com/repos/' + REPO + '/actions/workflows/' + WORKFLOW + '/dispatches', {
      method: 'post',
      contentType: 'application/json',
      muteHttpExceptions: true,
      headers: {
        Authorization: 'Bearer ' + token,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
      },
      payload: JSON.stringify({ ref: 'main', inputs: { action: '자동' } }),
    });
  const code = res.getResponseCode();
  if (code === 200 || code === 204) return;
  throw new Error('GitHub 실행 요청 실패 (' + code + '): ' + res.getContentText().slice(0, 300) +
                  ' — 토큰의 저장소 선택과 Actions 권한(Read and write)을 확인하세요.');
}
