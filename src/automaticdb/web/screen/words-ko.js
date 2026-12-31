"use strict";

// 화면의 한국어. 같은 이름의 영어가 words-en.js에 있다. `...`로 감싼 말은 명령이다.

// 받침에 맞는 조사를 붙인다. 한글로 끝나지 않으면 읽는 소리를 알 수 없어 둘 다 적는다.
const JOSA = {
  로: ["으로", "로", "(으)로"],
  는: ["은", "는", "은(는)"],
  가: ["이", "가", "이(가)"],
  를: ["을", "를", "을(를)"],
  와: ["과", "와", "와(과)"],
};

function josa(word, kind) {
  const [closed, open, either] = JOSA[kind];
  const place = word.charCodeAt(word.length - 1) - 0xac00;
  if (!(place >= 0 && place < 11172)) return either;
  const last = place % 28;
  return last && !(kind === "로" && last === 8) ? closed : open;
}

const KO = {
  word: {
    add: "추가",
    cancel: "취소",
    change: "변경",
    column: "컬럼",
    details: "자세히",
    dbName: "DB 이름",
    description: "설명",
    edit: "수정",
    hide: "숨기기",
    key: "키",
    level: "민감도",
    name: "이름",
    notSaved: "저장 안 함",
    number: "번호 처리",
    pick: "선택하세요",
    reason: "사유",
    save: "저장",
    saved: "저장했습니다.",
    status: "상태",
    table: "표",
    type: "타입",
    unanswered: "아직 선택하지 않음",
    unit: "단위",
  },
  // 고르기에 보일 표와 컬럼.
  named: (label, name) => `${label} (${name})`,
  // 표 속의 칸을 화면 낭독기에 알리는 이름.
  aria: (title, what) => `${title} ${what}`,
  yes: "예",
  no: "아니요",
  empty: "빈 값",
  // 여럿을 앞에서부터 몇 개만 적는다.
  andMore: (names, more) => `${names} 외 ${count(more)}개`,

  logout: "로그아웃",
  tabs: {
    tables: "표",
    imports: "파일 가져오기",
    feeds: "프로그램 연동",
    passkeys: "패스키",
    tokens: "토큰",
    extensions: "확장",
    settings: "설정",
  },

  trouble: {
    offline: "서버에 연결할 수 없습니다.",
    offlineFix: "AutomaticDB가 실행 중인지 확인하세요.",
    passkey: "패스키 확인이 취소되었거나 시간이 지났습니다. 다시 시도하세요.",
    passkeyKnown:
      "이미 등록된 패스키입니다. iCloud 키체인처럼 여러 기기에서 함께 쓰는 패스키는 하나로 셉니다. 보안 키나 다른 계정의 기기로 등록하세요.",
    screen: "화면을 표시하지 못했습니다. 새로고침하세요.",
    notOpened: "화면을 열지 못했습니다",
    retry: "다시 시도",
  },
  confirmPasskey: "패스키로 본인 확인을 해 주세요.",

  login: {
    title: "로그인",
    about: "비밀번호 대신 패스키로 로그인합니다. Touch ID, 휴대전화, 보안 키를 사용할 수 있습니다.",
    go: "패스키로 로그인",
    recover: "패스키를 모두 잃어버렸나요?",
  },
  register: {
    first: "관리자 등록",
    recover: "계정 복구",
    firstAbout: "서버 PC의 터미널에서 `automaticdb setup-code`를 실행하고, 표시된 코드를 입력하세요.",
    recoverAbout:
      "서버 PC의 터미널에서 `automaticdb setup-code --recover`를 실행하고, 표시된 코드를 입력하세요. " +
      "복구하면 기존 패스키와 토큰은 모두 사용할 수 없게 됩니다.",
    code: "설정 코드",
    label: "패스키 이름",
    labelValue: "내 기기",
    go: "패스키 등록",
  },

  // 처음 설정 창
  setup: {
    title: "처음 설정",
    steps: { language: "언어", admin: "관리자", safety: "보안", ai: "AI 추천", connect: "프로그램 연결", extensions: "확장" },
    back: "이전",
    next: "다음",
    later: "나중에",
    languageTitle: "사용할 언어를 선택하세요",
    languageAbout: "나중에 '설정'에서 바꿀 수 있습니다.",
    taken: "이미 등록된 관리자가 있습니다. 로그인하세요.",
    adminDone: (name) => `${name} 님을 관리자로 등록했습니다.`,
    safetyTitle: "변경에 필요한 패스키 수를 정하세요",
    safetyAbout:
      "토큰 발급이나 표 삭제처럼 중요한 변경은 패스키로 한 번 더 확인합니다. " +
      "이런 변경을 하려면 패스키를 몇 개 등록해 두어야 하는지 정합니다. 나중에 '설정'에서 바꿀 수 있습니다.",
    registered: "등록된 패스키",
    aiTitle: "AI가 컬럼 이름을 추천하게 할까요?",
    connectTitle: "데이터를 보낼 프로그램을 연결하세요",
    connectAbout:
      "데이터를 수집하는 프로그램은 토큰으로 접속합니다. 여기서 발급하는 토큰으로는 데이터를 저장할 수만 있습니다. " +
      "아직 연결할 프로그램이 없으면 '나중에'를 누르세요.",
    program: "프로그램 이름",
    connected: "토큰을 발급했습니다",
    connectedAbout: "토큰을 프로그램의 설정에 입력하세요. 프로그램이 데이터를 처음 보내면 '프로그램 연동'에 표시됩니다.",
    extensionsTitle: "함께 쓸 프로그램을 설치할까요?",
    extensionsAbout: "설치하지 않아도 됩니다. 나중에 '확장'에서 설치하고 삭제할 수 있습니다.",
    doneTitle: "설정을 마쳤습니다",
    doneAbout: "언어, 필요한 패스키 수, AI 추천은 '설정'에서, 패스키와 토큰은 '패스키'와 '토큰'에서 바꿀 수 있습니다.",
    howMany: (n) => `${count(n)}개`,
    issued: (n) => `토큰 ${count(n)}개 발급`,
    notConnected: "아직 연결하지 않음",
    start: "시작하기",
  },

  passkeys: {
    title: "패스키",
    onlyOne:
      "사용할 수 있는 패스키가 하나뿐입니다. 잃어버릴 때를 대비해 하나 더 등록해 두세요. " +
      "하나뿐인 패스키를 잃어버리면 서버 PC에서 `automaticdb setup-code --recover`로 복구해야 합니다.",
    tooFew: (usable, needed) =>
      `토큰 발급, 표 숨기기와 삭제, 설정 변경에는 패스키가 ${needed}개 이상 필요합니다. ` +
      `지금 사용할 수 있는 패스키는 ${usable}개입니다. 패스키를 추가하거나, 서버 PC에서 다음 명령으로 필요한 개수를 낮추세요: \`automaticdb change-devices ${usable}\``,
    kind: "종류",
    created: "등록일",
    lastUsed: "마지막 사용",
    current: (label) => `${label} (현재 사용 중)`,
    synced: "여러 기기에서 동기화",
    single: "이 기기에서만 사용",
    usable: "사용 가능",
    usableUntil: (time) => `${time}까지 사용 가능`,
    unusable: "사용할 수 없음",
    remove: "삭제",
    removed: "패스키를 삭제했습니다.",
    addTitle: "패스키 추가",
    addAbout: "지금 쓰는 패스키로 본인 확인을 한 다음, 새 패스키를 등록합니다.",
    addLabel: "새 패스키 이름",
    addExample: "예: 보안 키",
    newTitle: "새 패스키 등록",
    newAbout: (label) => `본인 확인을 마쳤습니다. 5분 안에 새 패스키(${label})를 등록하세요.`,
    newGo: "새 패스키 등록하기",
    added: "패스키를 등록했습니다.",
  },

  tokens: {
    title: "토큰",
    about:
      "프로그램이나 AI 에이전트가 접속할 때 사용하는 키입니다. 쓰기 전용 토큰으로는 데이터를 저장할 수만 있고, 조회하거나 표를 변경할 수는 없습니다. " +
      "읽기 전용 토큰으로는 내보내기를 허용한 컬럼만 볼 수 있습니다. 컬럼별로 내보내기를 허용하는 기능은 준비 중이어서, 지금은 볼 수 있는 표가 없습니다.",
    read: "읽기 전용",
    load: "쓰기 전용",
    active: "사용 중",
    stopped: "중지됨",
    expired: "만료됨",
    idle: "오래 사용하지 않아 중지됨",
    issued: "토큰을 지금 복사해 두세요. 다시 볼 수 없습니다.",
    copy: "복사",
    copied: "복사했습니다.",
    notCopied: "복사하지 못했습니다. 선택된 토큰을 직접 복사하세요.",
    use: "용도",
    expires: "만료일",
    lastUsed: "마지막 사용",
    everyTable: "모든 표",
    stop: "중지",
    stopAll: "모두 중지",
    stoppedCount: (n) => `토큰 ${count(n)}개를 중지했습니다.`,
    none: "발급한 토큰이 없습니다.",
    newTitle: "토큰 발급",
    example: "예: 공시 수집기",
    period: "유효 기간",
    days: (n) => `${n}일`,
    readable: "조회할 수 있는 표",
    everyTableToCome: "모든 표(나중에 추가되는 표 포함)",
    targets: "프로그램이 보낼 표 이름(여러 개는 쉼표로 구분)",
    targetsExample: "예: filings, companies",
    targetsAbout:
      "아직 없는 표의 이름도 입력할 수 있습니다. 처음 들어온 데이터는 '프로그램 연동'에서 저장할 표를 확인한 뒤부터 저장됩니다. " +
      "백업과 접근 기록 기능이 아직 없으니, 공시처럼 공개된 데이터를 보내는 프로그램에만 발급하세요.",
    needTargets: "표 이름을 하나 이상 입력하세요.",
    wrongTargets: (names) =>
      `표 이름으로 사용할 수 없습니다: ${names}. 영문 소문자로 시작하고, 영문 소문자, 숫자, 밑줄(_)만 63자까지 사용하세요.`,
    needTables: "표를 하나 이상 선택하거나 '모든 표'를 선택하세요.",
    issue: "발급",
  },

  settings: {
    title: "설정",
    language: "언어",
    languageAbout: "이 브라우저에서 사용할 언어",
    changeTitle: "변경에 필요한 패스키 수",
    changeAbout:
      "토큰 발급이나 표 삭제처럼 중요한 변경은 패스키로 한 번 더 확인합니다. 이런 변경을 하려면 패스키를 몇 개 등록해 두어야 하는지 정합니다. " +
      "확인할 때는 그중 하나만 사용합니다. 패스키를 추가하거나 삭제할 때, 가려진 번호를 볼 때는 개수를 따지지 않습니다.",
    changeAdvice: "보안을 엄격하게 관리하려면 2개 이상을 권장합니다.",
    changeCount: "필요한 패스키 수",
    changeOption: (n) => `${n}개${n === 1 ? "(기본값)" : ""}`,
    changeLater: (option) => `${option} - 패스키를 더 등록해야 합니다`,
    changeOne:
      "패스키 하나로 토큰 발급, 표 숨기기와 삭제, 설정 변경을 모두 할 수 있습니다. " +
      "하나뿐인 패스키를 잃어버리면 서버 PC에서 `automaticdb setup-code --recover`로 복구할 때까지 로그인할 수 없고, 토큰도 중지할 수 없습니다.",
    changeMany: (n) =>
      `사용할 수 있는 패스키가 ${n}개 이상인 사람만 토큰 발급, 표 숨기기와 삭제, 설정 변경을 할 수 있습니다. ` +
      "하나를 잃어버려도 다른 패스키로 로그인해 토큰을 중지하고, 잃어버린 패스키를 삭제할 수 있습니다.",
    syncedTitle: "동기화되는 패스키",
    syncedAllowed: "사용할 수 있습니다.",
    syncedSince: (time) => `${time}부터 새로 등록할 수 없습니다.`,
    syncedAbout: (needed) =>
      "iCloud 키체인이나 Google 계정에 저장되어 여러 기기에서 함께 쓰는 패스키입니다. 편리하지만, 그 계정을 도용당하면 패스키도 함께 넘어갑니다. " +
      `차단하면 이미 등록한 것도 14일 뒤부터 사용할 수 없습니다. 차단하려면 보안 키처럼 동기화되지 않는 패스키가 ${needed}개 이상 있어야 합니다.`,
    syncedBlock: "차단",
    syncedAllow: "허용",
  },

  // 함께 쓰는 프로그램. `rest`는 아직 설치할 수 없는 것이라 화면에만 있다.
  extensions: {
    title: "확장",
    about: "AutomaticDB와 함께 쓰는 프로그램을 설치합니다. 모두 이 PC에서 실행합니다.",
    apart: "확장은 전용 계정으로 실행하므로 AutomaticDB의 데이터를 읽지 못합니다.",
    shared:
      "이 서버는 일반 사용자 계정으로 실행 중이라 확장도 같은 계정으로 실행합니다. " +
      "설치한 프로그램은 이 계정으로 볼 수 있는 파일을 모두 읽을 수 있습니다.",
    programs: {
      etl:
        "PDF나 한글 같은 문서에서 글과 표를 꺼내고, 엑셀 파일을 정리하고, 문서 내용을 검색하는 프로그램입니다. " +
        "아직 AutomaticDB로 바로 보내지는 못합니다. 결과를 CSV 파일로 저장해 '파일 가져오기'에서 넣으세요.",
    },
    rest: {
      name: "AutomaticREST",
      about: "공개 API에서 데이터를 받아 AutomaticDB로 보내는 프로그램입니다.",
      why: "아직 정식으로 배포되지 않아 여기서 설치할 수 없습니다. 배포되면 이 화면에서 설치할 수 있게 됩니다.",
    },
    locked: "설치할 수 없음",
    unavailable: {
      no_account: "확장을 실행할 계정이 없습니다. 서버 PC에서 `automaticdb setup-accounts`를 실행하고 다시 시작하세요.",
      not_running: "확장을 관리하는 프로세스가 응답하지 않습니다. 계속되면 AutomaticDB를 실행한 터미널의 기록을 확인하세요.",
    },
    states: {
      none: "설치 안 함",
      looking: "확인 중",
      changing: "작업 중",
      starting: "시작하는 중",
      running: "실행 중",
      stopped: "중지됨",
      failed: "실행하지 못함",
      broken: "다시 설치 필요",
    },
    steps: {
      looking: "최신 버전을 받아 출처를 확인하고 있습니다.",
      fetching: "함께 필요한 파일을 받고 있습니다.",
      placing: "설치하고 있습니다. 다른 화면으로 이동해도 계속합니다.",
      trying: "실행되는지 확인하고 있습니다.",
      removing: "삭제하고 있습니다.",
    },
    version: (version, date) => `버전 ${version} (${date} 배포)`,
    install: "설치",
    installAbout: (repository) =>
      `'설치'를 누르면 PyPI에서 최신 버전을 받고, GitHub의 ${repository} 저장소에서 배포한 파일인지 확인합니다. ` +
      "확인되면 패스키로 승인한 뒤 설치합니다.",
    found: (version, date, repository) =>
      `${version} 버전(${date} 배포)을 설치할 수 있습니다. GitHub의 ${repository} 저장소에서 배포한 파일임을 확인했습니다.`,
    trial: "정식으로 나오기 전에 시험하는 버전(베타)입니다.",
    skipped: {
      too_new: (version) =>
        `가장 새로운 ${version} 버전은 지금 사용하는 AutomaticDB와 맞지 않습니다. AutomaticDB를 업데이트한 뒤 다시 확인하세요.`,
      too_old: (version) => `가장 새로운 ${version} 버전에는 여기서 설치하는 데 필요한 정보가 없습니다.`,
      python: (version) => `가장 새로운 ${version} 버전은 AutomaticDB가 사용하는 Python 버전에서 실행되지 않습니다.`,
    },
    update: "업데이트",
    look: "새 버전 확인",
    newest: (time) => `최신 버전입니다. (${time} 확인)`,
    open: "열기",
    openLink: (name) => `${name} 열기`,
    start: "시작",
    stop: "중지",
    again: "다시 설치",
    goBack: (version) => `${version} 버전으로 되돌리기`,
    backTitle: (name, version) => `${name} 프로그램을 ${version} 버전으로 되돌릴까요?`,
    backAbout: "프로그램만 되돌리고 저장한 자료는 그대로 둡니다. 새 버전에서 저장한 자료는 이전 버전에서 열리지 않을 수 있습니다.",
    back: "되돌리기",
    remove: "삭제",
    removeTitle: (name) => `${name} 프로그램을 삭제할까요?`,
    removeAbout:
      "프로그램이 저장한 자료에는 작업 기록과 가린 값을 되돌리는 키가 있습니다. " +
      "프로그램만 삭제하면 자료가 남아 있어, 다시 설치하면 이어서 사용할 수 있습니다. 자료까지 삭제하면 되돌릴 수 없습니다.",
    removeOnly: "프로그램만 삭제",
    removeAll: "자료까지 모두 삭제",
    withdrawn: "배포한 쪽에서 이 버전을 회수했습니다. 새 버전을 확인하세요.",
    crashed: "여러 번 시도해도 실행되지 않아 멈췄습니다. '시작'을 누르면 다시 시도합니다. 원인은 AutomaticDB를 실행한 터미널에서 확인하세요.",
    broken: "이 PC의 Python이 바뀌어 실행할 수 없습니다. 다시 설치하세요. 저장한 자료는 그대로 있습니다.",
    failed: {
      network: "필요한 파일을 받지 못했습니다. 인터넷 연결을 확인하고 다시 시도하세요. 어디에 연결하지 못했는지는 AutomaticDB를 실행한 터미널에 있습니다.",
      no_release: "PyPI에 설치할 수 있는 버전이 없습니다.",
      nothing_fits: "이 PC에 설치할 수 있는 버전이 없습니다.",
      needs_update: "지금 사용하는 AutomaticDB와 맞는 버전이 없습니다. AutomaticDB를 먼저 업데이트하세요.",
      not_genuine:
        "받은 파일이 공식 저장소에서 배포한 것인지 확인하지 못해 설치하지 않았습니다. 다시 시도해도 같으면 설치하지 말고 배포한 쪽에 알리세요.",
      no_space: "디스크 공간이 부족합니다. 2GB 이상 비우고 다시 시도하세요.",
      not_placed: "설치하지 못했습니다. AutomaticDB를 실행한 터미널의 기록을 확인하세요.",
      not_starting: "새로 설치한 버전이 실행되지 않아 이전 상태로 되돌렸습니다. 원인은 AutomaticDB를 실행한 터미널에서 확인하세요.",
      not_stopped: "프로그램은 삭제했지만, 실행 중이던 것이 멈췄는지 확인하지 못했습니다. AutomaticDB를 다시 시작하세요.",
      data_left: "프로그램은 삭제했지만, 저장한 자료를 모두 지우지는 못했습니다. AutomaticDB의 데이터 폴더에서 extensions 안을 확인하세요.",
      interrupted: "작업하던 중에 AutomaticDB가 종료되어 마치지 못했습니다. 다시 시도하세요.",
      python_changed: "이 PC의 Python이 바뀌어 다시 설치해야 합니다.",
    },
  },
  // 이 컴퓨터에서 실행하는 AI.
  ai: {
    title: "AI 추천",
    about:
      "새로 들어온 데이터의 컬럼 이름을 보고, 알아보기 쉬운 이름을 추천하고 개인정보로 보이는 컬럼을 찾아냅니다. " +
      "추천한 값은 표를 만들기 전에 바꿀 수 있습니다.",
    private: "이 컴퓨터에서만 실행하며, 데이터를 외부로 보내지 않습니다. 컬럼 이름과 타입만 보고 저장된 값은 보지 않습니다.",
    states: { unavailable: "사용할 수 없음", off: "사용 안 함", loading: "내려받는 중", ready: "사용 중", failed: "내려받지 못함" },
    offer: (model, size, uses) =>
      `이 컴퓨터에 맞는 ${model} 모델을 내려받습니다(${size}). 이름을 추천하는 동안 메모리를 ${uses}까지 사용하고, 5분 동안 할 일이 없으면 반환합니다.`,
    use: "내려받고 사용",
    loading: (model, done, size) => `${model} 모델을 내려받고 있습니다. ${size} 중 ${done}`,
    loadingAbout: "다른 화면으로 이동해도 계속 내려받습니다.",
    progress: "내려받은 양",
    ready: (model, uses) => `${model} 모델을 사용하고 있습니다. 이름을 추천하는 동안 메모리를 ${uses}까지 사용합니다.`,
    trouble:
      "최근에 이름을 추천하지 못했습니다. 모델이 실행되지 않거나 제때 응답하지 않았습니다. 계속되면 '사용 안 함'을 눌러 모델을 삭제하고 다시 내려받으세요.",
    stop: "사용 안 함",
    stopAsk: (size) => `모델 파일(${size})을 삭제합니다. 다시 사용하려면 새로 내려받아야 합니다.`,
    stopSure: "삭제",
    unavailable: {
      not_built: () =>
        "이 설치에는 AI 실행 파일이 없습니다. 서버 PC의 설치 폴더에서 `uv run --with cmake --with ninja python tools/build_llama.py`를 실행하고 다시 시작하세요.",
      small_memory: (memory) => `메모리가 8GB 이상인 컴퓨터에서 사용할 수 있습니다. 이 컴퓨터의 메모리: ${memory}`,
      not_running: () =>
        "AI가 실행되고 있지 않습니다. 서버를 관리자 권한으로 실행한다면 서버 PC에서 `automaticdb setup-accounts`를 실행하고 다시 시작하세요.",
    },
    failed: {
      no_space: (size) => `디스크 공간이 부족합니다. 모델(${size})을 저장하고도 2GB가 남아야 합니다. 공간을 확보하고 다시 시도하세요.`,
      network: () => "연결이 끊겨 내려받지 못했습니다. 인터넷 연결을 확인하고 다시 시도하세요. 받은 데까지는 남아 있습니다.",
      wrong_file: () => "받은 파일이 올바르지 않아 삭제했습니다. 다시 시도하세요.",
    },
  },

  types: {
    text: "텍스트",
    bigint: "정수",
    numeric: "소수",
    date: "날짜",
    timestamp: "날짜와 시간",
    timestamptz: "날짜와 시간(시간대 포함)",
    boolean: "참/거짓",
  },
  levels: {
    none: "아직 분류하지 않음",
    L0: "일반",
    L1: "주의(사업자등록번호 등)",
    L2: "개인정보(이름, 연락처 등)",
    L3: "고유식별정보(주민등록번호 등)",
  },
  hiding: {
    resident: "주민등록번호 가리기",
    foreigner: "외국인등록번호 가리기",
    passport: "여권번호 가리기",
    license: "운전면허번호 가리기",
    identity: "통관부호 등 기타 신분 번호 가리기",
    card: "카드번호 가리기",
    account: "계좌번호 가리기",
    other: "값 전체 가리기",
    inside: "텍스트에 포함된 번호만 가리기",
    keep: "가리지 않음(개인 번호가 아님)",
    asIs: "그대로 저장",
  },
  // 누구의 정보가 들어 있는가.
  privacy: {
    title: "개인정보 포함 여부",
    nobody: "개인정보 없음",
    noColumn: "개인정보 있음, 누구인지 구분하는 컬럼은 없음",
    column: (label) => `개인정보 있음, '${label}' 컬럼으로 누구인지 구분`,
    system: "번호 종류",
    systemNew: "새로운 번호",
    systemSame: (label) => `'${label}'${josa(label, "와")} 같은 번호`,
  },
  rowUnit: "행 단위",
  rowUnitAsk: "행 단위(선택)",
  rowUnitExample: "예: 발주 1건",

  numberKey: {
    notKept:
      "가려진 번호를 푸는 암호화 키를 아직 백업하지 않았습니다. 이 PC가 고장 나면 원래 번호를 다시 볼 수 없습니다. " +
      "서버 PC의 터미널에서 `automaticdb number-key`를 실행하고, 표시된 키를 다른 곳에 보관하세요.",
    missing:
      "가려진 번호를 푸는 암호화 키가 서버 PC에 없습니다. " +
      "서버 PC의 터미널에서 `automaticdb number-key --restore`를 실행하고, 보관해 둔 키를 입력하세요.",
  },

  imports: {
    title: "파일 가져오기",
    about:
      "CSV 파일을 50MB까지 가져올 수 있습니다. 엑셀에서는 'CSV UTF-8(쉼표로 분리)' 형식으로 저장하세요. " +
      "검사 결과를 확인한 뒤에 저장하며, 저장한 뒤에도 되돌릴 수 있습니다.",
    file: "파일",
    into: "저장할 표",
    newTable: "새 표 만들기",
    read: "파일 불러오기",
    noTable: "저장할 수 있는 표가 없습니다. 관리자에게 표를 만들어 달라고 요청하세요.",
    tooLarge: "파일이 50MB를 넘습니다.",
    tooLargeFix: "파일을 나누어 올리세요. 나눈 파일마다 첫 줄에 제목이 있어야 합니다.",
    history: "가져오기 기록",
    none: "아직 가져온 파일이 없습니다.",
    id: "번호",
    added: "추가",
    changed: "변경",
    deleted: "삭제",
    wrong: "오류",
    at: "저장 일시",
    by: "작업자",
    loaded: "저장됨",
    rolledBack: "되돌림",
    notLoaded: "저장 전",

    reading: "파일을 분석하고 있습니다.",
    delimiters: { comma: "쉼표(,)", tab: "탭", semicolon: "세미콜론(;)", pipe: "세로줄(|)" },
    found: (name, rows, columns) => `${name}: 행 ${count(rows)}개, 컬럼 ${count(columns)}개, 구분 기호 `,
    sameFile: (id) => `같은 파일이 이미 저장되어 있습니다(${id}번). 다시 저장하려면 먼저 되돌리세요.`,
    misaligned: (n, lines, more, shown) =>
      `칸 수가 제목과 다른 행이 ${count(n)}개 있습니다. 값이 옆 칸으로 밀렸을 수 있어 이 행은 저장하지 않습니다. ` +
      `줄 번호: ${lines}${more ? ` 외 ${count(more)}개` : ""}.${shown < n ? ` 아래 표에는 처음 ${count(shown)}개만 표시합니다.` : ""}`,
    line: "줄",
    cells: "내용",
    blankCell: "(빈 칸)",
    dropTail: "남는 칸이 비어 있으면 무시하고 저장",
    fillShort: "모자란 칸은 빈 값으로 저장",
    lineBreaks: (n) => `줄바꿈이 들어 있는 칸이 ${count(n)}개 있습니다. 그대로 저장합니다.`,
    numbersSeen: (n, line) => `주민등록번호나 카드번호로 보이는 값 ${count(n)}개(${line}번째 줄부터)`,
    contactsSeen: (n) => `연락처로 보이는 값 ${count(n)}개`,
    money: "금액으로 저장하려면 파일에서 쉼표와 통화 기호를 빼고 다시 올리세요",
    allBlank: "모든 값이 비어 있음",
    untitled: (n) => `(제목 없음, ${n}번째 컬럼)`,

    similar: (label, name) => `비슷한 표가 이미 있습니다: ${label} (${name}). `,
    useSimilar: "이 표에 저장",
    tableName: "표 이름",
    tableDbName: "DB 이름(영문 소문자)",
    optionalAbout: "설명(선택)",
    columns: "컬럼",
    keyAbout:
      "키는 사번이나 발주번호처럼 행을 구분하는 컬럼입니다. 키가 있어야 다음에 올린 파일로 기존 행을 덮어쓸 수 있습니다. " +
      "키를 선택하지 않으면 일련번호를 자동으로 붙입니다. 가려진 번호의 원래 값은 암호화해서 따로 보관합니다.",
    fromFile: "파일의 컬럼",
    nameAndDbName: "이름, DB 이름",
    typeAndKey: "타입, 키",
    numberAndLevel: "번호 처리, 민감도",
    askNumber: (title) => `'${title}' 컬럼에 주민등록번호나 카드번호로 보이는 값이 있습니다. 번호 처리 방법을 선택하세요.`,
    askPrivacy: "개인정보 포함 여부를 선택하세요.",
    check: "저장 전 검사",

    intoTitle: (label) => `${label}에 저장`,
    toColumn: "저장할 컬럼",
    addColumn: "새 컬럼으로 추가",
    firstSeen: "처음 보는 컬럼입니다",
    mode: "저장 방식",
    modes: {
      append: "추가: 새 행만 저장하고, 키가 같은 행은 건너뜁니다",
      upsert: "덮어쓰기: 키가 같은 행은 덮어쓰고, 새 행은 추가합니다",
      replace: "전체 교체: 파일에 없는 행은 삭제합니다",
    },
    addNote: "새 컬럼은 '저장 전 검사'를 누를 때 표에 추가되며, 저장을 취소해도 남습니다.",

    checking: "검사하고 있습니다.",
    checkedTitle: "검사 결과",
    beforeNew: (file, table) => `${file}: 아직 표를 만들지 않았습니다. '저장'을 누르면 ${table} 표를 만들고 데이터를 저장합니다.`,
    beforeInto: (file, table) => `${file}: 아직 저장하지 않았습니다. ${table} 표는 그대로입니다.`,
    missing: (names) => `이 파일에 없는 컬럼: ${names}`,
    sealedNote: (names) =>
      `가려진 번호(${names})는 기존 값과 비교할 수 없어서, 바뀌지 않은 행도 새 파일의 값으로 저장합니다.`,
    nothing: "저장할 수 있는 행이 없습니다. 파일을 수정해서 다시 올리세요.",
    saving: "저장하고 있습니다.",
    again: "다시 검사",
    report: {
      read: "전체 행",
      added: "추가",
      changed: "변경",
      unchanged: "변경 없음",
      deleted: "삭제",
      keptNewer: "더 최신 데이터가 있어 유지",
      linked: "삭제되는 행을 참조하는 다른 표의 행",
      sameTwice: "완전히 같은 행이라 하나만 저장",
      superseded: "키가 같은 다음 행으로 대체",
      quarantined: "보내는 프로그램이 제외",
      rejected: (why) => `저장 제외: ${why}`,
    },
    // 넣지 않은 까닭.
    wrongs: {
      misaligned_row: "칸 수가 제목과 다름",
      cast_error: "타입에 맞지 않는 값",
      not_null_violation: "필수 값이 비어 있음",
      pk_duplicate: "키 중복",
      fk_orphan: "연결된 표에 없는 값",
      superseded: "키가 같은 다음 행으로 대체됨",
    },
    stops: {
      too_many_wrong: "오류가 있는 행이 5%를 넘습니다. 이 행들을 제외하고 저장합니다.",
      too_many_superseded: "키는 같고 값이 다른 행이 5%를 넘습니다. 마지막 행만 저장합니다.",
      wrong_and_deleted: (n) => `저장에서 제외되는 행이 ${count(n)}개 있습니다. 표에 이미 있는 행이면, 파일에 들어 있어도 표에서 삭제됩니다.`,
      too_many_deleted: (n) => `기존 행의 20%가 넘는 ${count(n)}개 행을 삭제합니다.`,
      missing_columns: (names) => `파일에 없는 컬럼이 있습니다(${names}). 새로 저장되는 행은 이 컬럼이 비게 됩니다.`,
    },
    rejected: (total, shown) =>
      `저장하지 않는 행 ${count(total)}개의 줄 번호${shown < total ? `(처음 ${count(shown)}개만 표시)` : ""}`,
    fileLine: "파일의 줄",

    oneTitle: (id, file) => `${id}번: ${file}`,
    viewTable: "표 보기",
    undo: "되돌리기",
    undoAsk: "이 파일로 추가한 행은 삭제하고, 변경하거나 삭제한 행은 이전 값으로 복원합니다. 되돌릴까요?",
    undone: "되돌렸습니다.",
  },

  tables: {
    title: "표",
    rows: "행 수(추정)",
    open: "열기",
    none: "아직 표가 없습니다. '파일 가져오기'에서 CSV 파일로 만들 수 있습니다.",
    hidden: "숨긴 항목",
    hiddenAt: "숨긴 날짜",
    dropAt: "삭제 가능일",
    hiddenColumn: (table, column, path) => `${table}의 ${column} (${path})`,
    restore: "복원",
    restored: "복원했습니다.",
    drop: "영구 삭제",
    dropped: "영구 삭제했습니다.",
    rowIs: (unit) => `행 단위: ${unit}`,
    importHere: "이 표에 파일 가져오기",
    settings: "표 설정",
    reveal: "가려진 번호의 원래 값은 패스키로 확인한 뒤에 볼 수 있습니다. 누가 어떤 행을 봤는지 기록됩니다. ",
    revealOne: (label) => `${label} 원래 값 보기`,

    settingsTitle: (label) => `${label} 설정`,
    back: "표로 돌아가기",
    columns: "컬럼",
    relation: "연결된 표",
    isKey: " · 키",
    isSubject: " · 개인 구분",
    addColumn: "컬럼 추가",
    renameNote: "이 이름을 사용하는 프로그램이 있으면 그 프로그램의 설정도 함께 바꿔야 합니다.",
    rename: "DB 이름 변경",
    hideNote: "숨기면 조회와 저장 대상에서 빠집니다. 30일이 지나면 영구 삭제할 수 있습니다.",
    hiddenDone: "숨겼습니다. '표' 화면의 '숨긴 항목'에서 복원할 수 있습니다.",
    history: "변경 기록",
    at: "일시",
    what: "작업",
    who: "작업자",
    whats: {
      "table.create": "표 생성",
      "table.describe": "표 정보 수정",
      "table.rename": "표의 DB 이름 변경",
      "table.subject": "개인정보 포함 여부 변경",
      "table.restore": "표 복원",
      "column.describe": "컬럼 정보 수정",
      "column.add": "컬럼 추가",
      "column.rename": "컬럼의 DB 이름 변경",
      "column.type": "컬럼 타입 변경",
      "column.replacement": "번호 처리 방법 변경",
      "column.relation": "표 연결 변경",
      "column.restore": "컬럼 복원",
      "feed.confirm": "프로그램 연동 설정",
      "schema.hide": "숨김",
      "schema.drop": "영구 삭제",
    },

    columnName: "컬럼 이름",
    columnExample: "예: memo",
    columnAdded: "컬럼을 추가했습니다. 기존 행에서는 이 컬럼이 비어 있습니다.",
    columnTitle: (table, column) => `${table}의 ${column}`,
    columnBack: "표 설정으로 돌아가기",
    unitExample: "예: 원",
    typeNote: "변환했을 때 값이 달라지는 행이 하나라도 있으면 바꾸지 않습니다.",
    typeChange: "타입 변경",
    numberNote: "앞으로 저장하는 값에 적용됩니다. 이미 값이 있으면 바꿀 수 없는 경우도 있습니다.",
    numberChange: "번호 처리 방법 변경",
    // 등급을 먼저 채워 둔 뒤로 사람이 보지 않은 컬럼. 앞의 것은 찾은 것이 없었다는 뜻이다.
    notFound: (level) => `${level} · 확인 전`,
    detected: (level) => `${level} · 자동 분류`,
    levelJudged: "프로그램의 표시, 이전 데이터, 값의 모양을 보고 자동으로 분류했습니다. 사람 이름처럼 찾아내지 못하는 것도 있습니다. 저장하면 확인한 것으로 기록합니다.",
    link: "다른 표와 연결",
    linkNote: "연결하면, 연결한 표의 키에 없는 값이 들어 있는 행은 저장하지 않습니다.",
    linkTo: "연결할 표",
    linkNone: "연결 안 함",
    linkChange: "연결 변경",
    linked: (orphans) => `연결했습니다. 연결한 표에 없는 값이 들어 있는 행이 ${count(orphans)}개 있습니다.`,
  },
  feeds: {
    ways: { append: "추가", upsert: "덮어쓰기", replace: "그룹별 교체" },
    // 사람에게 물어야 하는 까닭.
    asks: {
      newColumns: (names) => `새 컬럼이 있습니다: ${names}.`,
      missing: (names) => `필수 컬럼이 빠져 있습니다(${names}). 보내는 프로그램을 확인하세요.`,
      nothing: "저장할 컬럼이 하나도 없습니다. 보내는 프로그램을 확인하세요.",
      hidden: "저장할 표가 숨겨져 있습니다. '표'에서 복원하면 다시 저장됩니다.",
      toGroups:
        "프로그램이 이번부터 그룹 전체를 교체하는 방식으로 보냅니다. 지금 방식대로 저장하면 같은 행이 중복됩니다. 저장 방식을 다시 선택하세요.",
      toChanges: "그룹별로 교체하던 데이터인데, 이번에는 변경된 행만 들어왔습니다. 저장 방식을 다시 선택하세요.",
      keysChanged: (names) => `그룹을 나누는 컬럼이 바뀌었습니다(${names}). 저장 방식을 다시 선택하세요.`,
      other: "저장 방식을 다시 선택하세요.",
    },
    stops: {
      numbers: (names) => `주민등록번호나 카드번호로 보이는 값이 있습니다(${names}). 이 컬럼의 번호 처리 방법을 선택하세요.`,
      deleted: (n) => `전체 또는 일부 그룹에서 기존 행의 20%가 넘게 사라집니다. 삭제되는 행은 모두 ${count(n)}개입니다.`,
      deletedBut: (names, n) =>
        ` 새로 보낼 때마다 바뀌는 것으로 보이는 컬럼(${names})을 빼고 비교하면, 실제로 사라지거나 바뀌는 행은 ${count(n)}개입니다.`,
      deletedReally: (n) => ` 이 중 실제로 사라지거나 내용이 바뀌는 행은 ${count(n)}개입니다.`,
      hiddenColumns: (n) => `숨긴 컬럼 ${count(n)}개`,
      lost: (names) => `삭제되는 행에 있던 값이 새 행에는 없습니다(${names}).`,
      blank: (names) => ` 모든 값이 비어 있는 컬럼이 있습니다(${names}). 보내는 프로그램을 확인하세요.`,
      wrongAndDeleted: (n) => `저장에서 제외되는 행이 ${count(n)}개 있습니다. 표에 이미 있는 행이면 표에서 삭제됩니다.`,
      groupSplit: "같은 수집의 다른 전송으로 저장한 행을 삭제합니다. 한 그룹을 여러 번에 나누어 보낸 것일 수 있습니다.",
    },
    waiting: "보류된 데이터",
    list: "연동된 데이터",
    publicOnly: "백업과 접근 기록 기능이 아직 없으니, 공시처럼 공개된 데이터만 받으세요.",
    runs: "최근 수집",

    turns: (n) => `설정이 필요한 항목이 ${count(n)}건 있습니다`,
    turnsForAdmin: (n) => `관리자의 설정을 기다리는 항목이 ${count(n)}건 있습니다`,
    turnsAbout: "한 번 설정하면 다음부터는 자동으로 저장합니다.",
    addOne: (dataset) => `${dataset} 데이터를 추가할까요?`,
    addMany: (n) => `새 데이터 ${count(n)}종을 추가할까요?`,
    firstAbout: (service, names) =>
      `${service} 프로그램이 처음 보낸 데이터입니다. ${names ? `${names}. ` : ""}이름과 타입을 자동으로 채웠습니다.`,
    personal: (names) => `개인정보로 분류하는 컬럼: ${names}.`,
    masked: (names) => `번호를 가려서 저장하는 컬럼: ${names}.`,
    toCheckFound: (names) => `주민등록번호나 카드번호로 보이는 값이 있어 확인이 필요한 컬럼: ${names}.`,
    toCheck: (names) => `개인 번호인지 확인이 필요한 컬럼: ${names}.`,
    renewed: (names) => `값이 바뀌거나 비어도 확인 없이 저장하는 컬럼: ${names}.`,
    namedByAi: "AI가 추천한 이름이 있습니다.",
    rowUnitByAi: (units) => `AI가 추천한 행 단위가 있습니다: ${units}`,
    naming: "AI가 이름을 추천하고 있습니다. 기다리지 않고 추가해도 됩니다.",
    aiOffer: "이름이 없는 컬럼이 있습니다. AI 추천을 켜면 알아보기 쉬운 이름을 추천합니다.",
    aiSettings: "AI 추천 설정",
    reason: (names, reason) => `프로그램의 설명 (${names}): ${reason}`,
    addAll: "모두 추가",
    look: "자세히 보기",
    checkAndAdd: "확인하고 추가",
    dismiss: "무시",
    addAndTake: "컬럼 추가하고 받기",
    chooseColumns: "컬럼 설정",
    chooseAgain: "다시 설정",
    numbers: (names) => `주민등록번호나 카드번호로 보이는 값이 있어 보류했습니다: ${names}.`,
    mask: "가려서 저장",
    keep: "개인 번호가 아님",
    keepAsk: "가리지 않고 그대로 저장합니다. 저장한 뒤에는 가릴 수 없습니다.",
    keepSure: "가리지 않고 저장",
    oneByOne: "컬럼별로 선택",
    settled: "설정했습니다. 프로그램이 다시 보내면 저장됩니다.",
    lookAgain: "목록을 새로 불러왔습니다. 확인하고 다시 누르세요.",
    dismissed: "무시했습니다. 프로그램이 다시 보내면 다시 표시됩니다.",

    stopped: (n) => `보류된 전송이 ${count(n)}건 있습니다`,
    stoppedAbout: "사유를 확인하고, 저장할지 거부할지 선택하세요.",
    calm: "설정할 항목이 없습니다",
    none: "아직 연동된 데이터가 없습니다. '토큰'에서 쓰기 전용 토큰을 발급해 프로그램에 입력하세요.",
    flowing: (n, time) => `데이터 ${count(n)}종을 자동으로 저장하고 있습니다. 마지막 저장: ${time}`,
    awaiting: (n) => `데이터 ${count(n)}종의 설정을 마쳤습니다. 프로그램이 보내기를 기다리고 있습니다.`,

    runDone: (name) => `${name} 저장 완료`,
    runStopped: (name) => `${name} 저장 중 보류됨`,
    runUndone: (name) => `${name} 되돌림`,
    runNothing: (name) => `${name} 저장된 데이터 없음`,
    received: (pieces, rows) => `전송 ${count(pieces)}건으로 행 ${count(rows)}개를 받았습니다`,
    receivedNone: "저장된 전송이 없습니다",
    receivedStops: (n) => `. 보류된 전송은 ${count(n)}건입니다`,
    stopOne: (n) => `${count(n)}번째 전송 보류`,
    stopMany: (n) => `전송 ${count(n)}건 보류`,
    viewStop: "보류된 데이터 보기",

    dataset: "데이터",
    arrived: "받은 시각",
    lastArrived: "마지막 수신",
    states: {
      needed: "설정 필요",
      neededByAdmin: "관리자 설정 대기",
      hidden: "표 숨김",
      stopped: "보류",
      done: "정상",
      waiting: "수신 대기",
    },
    noTable: (service) => `${service} · 아직 표 없음`,
    inTable: (table) => ` · 표 ${table}`,
    notSet: "미설정",
    setUpShort: "설정하기",

    run: "수집",
    pieces: "전송",
    added: "추가",
    changed: "변경",
    deleted: "삭제",
    leftOut: "제외",
    collected: "수집 시각",
    pieceStates: { loaded: "저장", waiting: "보류", rolledBack: "되돌림" },
    missingColumns: (names) => `빠진 컬럼: ${names}`,
    nothingSaved: "저장 안 됨",
    undoAsk: "이 수집으로 저장한 데이터를 모두 되돌리고, 남은 전송도 받지 않습니다. ",
    undoSure: "모두 되돌리기",
    undone: (n) => `전송 ${count(n)}건을 되돌렸습니다.`,

    pieceTitle: (id, dataset) => `${id}번 전송: ${dataset}`,
    pieceAbout: (run, n, time, slice) => `수집 ${run}의 ${n}번째 전송 · ${time} · ${slice}`,
    pieceRow: "전송의 행",
    pieceNotSaved: "이 데이터는 아직 저장하지 않았습니다.",
    pieceNote:
      "저장하기로 하면, 프로그램이 같은 데이터를 다시 보낼 때 저장됩니다. " +
      "그때 제외, 변경, 삭제되는 행이나 사라지는 값이 지금보다 많으면 다시 보류합니다.",
    accept: "그대로 저장",
    accepted: "저장하기로 했습니다. 프로그램이 다시 보내면 저장됩니다.",
    setUpAfter: "보류된 뒤에 저장 방식을 설정했습니다. 프로그램이 다시 보내면 처음부터 다시 검사합니다.",
    refuse: "거부",
    refused: "거부했습니다.",
    chooseNumbers: "번호 처리 방법 선택",
    chooseRenewed: "비교에서 제외할 컬럼 선택",
    toList: "목록으로",
  },

  decide: {
    title: (dataset) => `${dataset} 저장 설정`,
    titleMany: (n) => `새 데이터 ${count(n)}종 저장 설정`,
    back: "프로그램 연동으로 돌아가기",
    about: (service) =>
      `${service} 프로그램이 보낸 데이터입니다. 표시된 값은 받은 데이터와 프로그램의 설명을 보고 미리 입력한 것입니다. 바꾸려면 값을 누르세요.`,
    // 칸이 든 문장. 칸의 앞과 뒤에 놓을 말이다.
    saveTo: ["", "에 저장합니다. "],
    perKey: ["", "마다 한 행씩 저장하고, 같은 행이 다시 들어오면 "],
    perNothing: ["", " 들어오는 순서대로 저장하고, 같은 행이 다시 들어오면 "],
    noKey: "키 없이",
    rowPer: (keys) => `${keys}마다 한 행`,
    again: (isKeyed) => (isKeyed ? "같은 키의 행이 다시 들어오면 " : "같은 행이 다시 들어오면 "),
    groupAgain: (groups) => `${groups} 값이 같은 행을 한 그룹으로 보고, 같은 그룹이 다시 들어오면 `,
    ways: { append: "건너뜁니다", upsert: "덮어씁니다", replace: "전체를 교체합니다" },
    addAgain: "새 행으로 추가합니다",
    renewedIs: [" 비교에서 제외할 컬럼: ", "."],
    noRenewed: "없음",

    table: "저장할 표",
    newTable: "새 표",
    oldTable: (label) => `기존 표 '${label}'`,
    mode: "저장 방식",
    wholeNote: "그룹별로 교체하면, 새로 받은 그룹에 없는 행은 삭제됩니다. 파일로 가져온 행도 같은 그룹이면 교체됩니다.",
    appendNote: "프로그램은 그룹 전체를 교체하는 방식으로 보냅니다. 이 방식으로 저장하면 다시 보낸 행이 중복될 수 있습니다.",
    renewed: "비교에서 제외",
    renewedNote:
      "'비교에서 제외'는 접수번호나 버전 번호처럼, 새로 보낼 때마다 모든 행에서 바뀌는 컬럼에 선택하세요. " +
      "선택한 컬럼은 값이 바뀌거나 비어 있어도 확인 없이 저장하므로, 금액 같은 중요한 컬럼에는 선택하지 마세요.",
    renewedPicked: (names, go) =>
      `보류된 데이터에서 찾은 컬럼을 '비교에서 제외'로 선택해 두었습니다(${names}). 맞지 않는 컬럼은 선택을 해제하고 '${go}'${josa(go, "를")} 누르세요.`,

    numbersNote:
      "금액처럼 긴 숫자가 주민등록번호로 보이면 저장이 보류됩니다. 개인 번호가 아닌 컬럼은 '번호 처리'에서 미리 선택해 두세요. " +
      "선택하지 않으면 그런 값이 나올 때 확인을 요청합니다.",
    numbersIn: (names) => `${names} 컬럼에 주민등록번호나 카드번호가 들어 있나요?`,
    numbersFound: (names) => `주민등록번호나 카드번호로 보이는 값이 있는 컬럼: ${names}.`,
    looksAmount: (names) => `값의 자릿수가 고르지 않아 금액으로 보이는 컬럼: ${names}. 개인 번호가 섞여 있지 않은지 확인하세요.`,
    numbersHelp: "금액이나 회사 번호도 비슷하게 보일 수 있습니다. 가리면 화면과 표에는 번호의 종류만 표시되고, 원래 번호는 암호화해서 따로 보관합니다. 그대로 저장한 번호는 나중에 가릴 수 없습니다.",
    numbersMask: "예, 가려서 저장",
    numbersKeep: "아니요, 그대로 저장",
    numbersEach: "컬럼별로 선택",
    askNumber: (name) => `'${name}' 컬럼의 번호 처리 방법을 선택하세요.`,
    explained: (n) => `프로그램이 개인 번호가 아니라고 설명한 컬럼이 ${count(n)}개 있습니다.`,
    columnOf: (dataset, column) => `${dataset}의 ${column}`,
    because: (names, reason) => `${names}: ${reason}`,
    explainedAbout: "설명이 맞으면 한 번에 선택할 수 있습니다. 그대로 저장한 번호는 나중에 가릴 수 없습니다.",
    explainedBut: (names) => `주민등록번호나 카드번호로 보이는 값이 있는 컬럼은 아래에서 따로 선택하세요: ${names}.`,
    keepAll: "모두 그대로 저장으로 선택",
    keptAll: (n) => `컬럼 ${count(n)}개를 '아니요, 그대로 저장'으로 선택했습니다.`,
    looksNumber: "주민등록번호나 카드번호로 보이는 값이 있습니다",

    markedAs: (types) => `프로그램이 표시한 유형: ${types}`,
    aboutColumn: (about, unit) => [about, unit && `단위: ${unit}`].filter(Boolean).join(" · "),
    // 먼저 채워 둔 값이 어디서 왔는가. 사람이 정한 것에는 적지 않는다.
    sources: { sender: "프로그램이 표시", known: "이전 데이터와 동일", rule: "자동 추정", ai: "AI 추천" },
    tableByAi: (isNamed, unit) =>
      `${[isNamed && "표 이름", unit && `행 단위(${unit})`].filter(Boolean).join("과 ")}${unit ? "는" : "은"} AI 추천입니다.`,
    withSource: (name, source) => (source ? `${name} (${source})` : name),

    columns: (taken, left) => `컬럼 ${count(taken)}개${left ? `(저장 안 함 ${count(left)}개)` : ""}와 DB 이름 보기`,
    columnsLeft: (n) => `나머지 컬럼 ${count(n)}개 보기`,
    columnsAll: (n) => `컬럼 ${count(n)}개 보기`,
    keyAbout: "키는 행을 구분하는 컬럼입니다. 키가 있어야 덮어쓸 수 있습니다. 저장하지 않는 컬럼의 값은 버립니다.",
    fromProgram: "받은 컬럼",
    toColumn: "저장할 컬럼",
    ofNewColumn: "번호 처리, 새 컬럼의 타입과 민감도",
    toHidden: "숨긴 컬럼에 저장하던 값입니다. 그대로 두면, 그 컬럼을 복원했을 때 다시 저장됩니다.",

    needLabel: "표 이름을 입력하세요.",
    needName: "DB 이름을 입력하세요.",
    needColumns: "저장할 컬럼을 하나 이상 선택하세요.",
    needKey: "덮어쓰려면 키를 선택하세요.",
    needMode: "저장 방식을 선택하세요.",
    needColumnName: "추가하는 컬럼의 이름을 입력하세요.",
    tableExists: "같은 이름의 표가 이미 있는 데이터가 있습니다. 저장할 표를 확인하세요.",
    needAnswers: "아직 선택하지 않은 항목이 있습니다. 선택하거나, 그 데이터의 체크를 해제하고 나머지만 저장하세요.",
    // 함께 저장하는 데이터끼리 맞지 않을 때.
    clash: "서로 맞지 않는 데이터가 있어 아무것도 저장하지 않았습니다.",
    sameTable: (other, table) =>
      `'${other}' 데이터도 같은 이름의 표(${table})를 만듭니다. 한 표에 함께 저장하려면 이 데이터의 체크를 해제하고 ` +
      "나머지를 먼저 저장한 뒤, 여기에서 그 표를 선택하세요. 따로 저장하려면 DB 이름을 바꾸세요.",
    sameColumn: (other, column) =>
      `'${other}' 데이터도 같은 표에 '${column}' 컬럼을 추가합니다. 이 데이터의 체크를 해제하고 나머지를 먼저 저장한 뒤, ` +
      "여기에서 그 컬럼을 선택하세요.",
    otherNumbers: (other, column) =>
      `'${other}' 데이터에서는 같은 표의 '${column}' 컬럼에 다른 번호 처리 방법을 선택했습니다. 같은 방법을 선택하세요.`,
    nothingDone: "저장하지 않았습니다.",
    nothingDoneFor: (dataset) => `'${dataset}' 때문에 아무것도 저장하지 않았습니다.`,

    go: "설정 저장",
    goNew: "표 만들고 연동 시작",
    goMany: (n) => `데이터 ${count(n)}종 설정 저장`,
    goManyNew: (n) => `표 ${count(n)}개 만들고 연동 시작`,
  },
};
