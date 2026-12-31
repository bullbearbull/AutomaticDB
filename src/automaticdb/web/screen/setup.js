"use strict";

// 처음 설정 창. 등록한 사람이 없는 데이터에서만 시작하고, 하던 단계는 이 브라우저에 적어 두어
// 창을 닫았다 열어도 이어서 한다. 등록은 다른 때와 똑같이 서버 PC의 설정 코드가 있어야 된다.

const SETUP_KEY = "automaticdb.setup";
const SETUP_STEPS = ["language", "admin", "safety", "ai", "connect", "extensions"];
const SETUP = {
  language: showSetupLanguage,
  admin: showSetupAdmin,
  safety: showSetupSafety,
  ai: showSetupAi,
  connect: showSetupConnect,
  extensions: showSetupExtensions,
  done: showSetupDone,
};

function setupLeft() {
  const step = localStorage.getItem(SETUP_KEY) || "";
  return Object.hasOwn(SETUP, step) ? step : null;
}

async function goSetup(step) {
  // 창을 열어 둔 사이에 다른 탭에서 마쳤거나 다른 곳에서 등록했으면 더 잇지 않는다.
  if (person && !setupLeft()) return enter();
  if (step === "admin" && !person && !(await isNew())) return showTaken();
  await SETUP[step]();
  localStorage.setItem(SETUP_KEY, step);
}

// 이 브라우저에서 등록하기 전에 다른 곳에서 등록했다.
function showTaken() {
  localStorage.removeItem(SETUP_KEY);
  showLogin();
  tell(T.setup.taken);
}

function setupFrame(step, ...parts) {
  const now = step === "done" ? SETUP_STEPS.length : SETUP_STEPS.indexOf(step);
  const mark = (i) => (i === now ? { "aria-current": "step" } : { className: i < now ? "done" : "" });
  speaker.hidden = true;
  show(
    make(
      "section",
      { className: "setup" },
      make(
        "ol",
        { className: "steps", "aria-label": T.setup.title },
        ...SETUP_STEPS.map((name, i) => make("li", mark(i), T.setup.steps[name])),
      ),
      ...parts,
    ),
  );
  // 화면 낭독기와 키보드가 새 단계의 제목부터 이어 간다.
  const title = main.querySelector("h1");
  title.tabIndex = -1;
  title.focus();
}

const setupBack = (step) => button(T.setup.back, () => goSetup(step));
const setupNext = (step) => button(T.setup.next, () => goSetup(step), { className: "main" });

function showSetupLanguage() {
  setupFrame(
    "language",
    make("h1", {}, T.setup.languageTitle),
    field(T.settings.language, languageChoice()),
    make("p", { className: "quiet" }, T.setup.languageAbout),
    make("p", { className: "actions" }, setupNext("admin")),
  );
}

function showSetupAdmin() {
  if (person) {
    setupFrame(
      "admin",
      make("h1", {}, T.register.first),
      make("p", {}, T.setup.adminDone(person.name)),
      make("p", { className: "actions" }, setupBack("language"), setupNext("safety")),
    );
    return;
  }
  const after = async () => {
    localStorage.setItem(SETUP_KEY, "safety");
    await enter();
  };
  setupFrame(
    "admin",
    make("h1", {}, T.register.first),
    make("p", { className: "quiet" }, ...prose(T.register.firstAbout)),
    registration(false, after, setupBack("language")),
  );
}

// `picked`는 패스키를 추가하러 가기 전에 골라 둔 수.
async function showSetupSafety(picked) {
  const { devices } = (await call("/v1/admin/devices")).data;
  const { login_policy: policy, lasting_devices: lasting } = (await call("/v1/admin/settings")).data;
  const { count, meaning } = deviceCount(policy.devices_for_change, lasting, picked);
  const next = async () => {
    if (Number(count.value) !== policy.devices_for_change) {
      await change({ action: "change_devices.set", devices: Number(count.value) });
    }
    await goSetup("ai");
  };
  setupFrame(
    "safety",
    make("h1", {}, T.setup.safetyTitle),
    make("p", { className: "quiet" }, T.setup.safetyAbout),
    make("p", {}, T.settings.changeAdvice),
    field(T.settings.changeCount, count),
    meaning,
    make("h2", {}, T.setup.registered),
    make(
      "ul",
      {},
      ...devices.map((device) => make("li", {}, device.is_current ? T.passkeys.current(device.label) : device.label)),
    ),
    addDevice(() => showSetupSafety(Number(count.value)), (...parts) => setupFrame("safety", ...parts)),
    make("p", { className: "actions" }, setupBack("admin"), button(T.setup.next, next, { className: "main" })),
  );
}

async function showSetupAi() {
  setupFrame(
    "ai",
    make("h1", {}, T.setup.aiTitle),
    make("p", {}, T.ai.about),
    make("p", { className: "quiet" }, T.ai.private),
    await aiPart(),
    make("p", { className: "actions" }, setupBack("safety"), setupNext("connect")),
  );
}

function showSetupConnect() {
  const label = make("input", { required: true, maxLength: 60, placeholder: T.tokens.example });
  const days = periodChoice();
  const targets = targetNames();
  const issue = action(async () => {
    const tables = targets.picked();
    if (!tables) return;
    const done = await issueToken(label.value, "data:load", tables, Number(days.value));
    // 토큰은 다시 볼 수 없으니, 창을 닫았다 열면 발급을 마친 것으로 이어 간다.
    localStorage.setItem(SETUP_KEY, "extensions");
    setupFrame(
      "connect",
      make("h1", {}, T.setup.connected),
      issuedToken(done.token),
      make("p", {}, T.setup.connectedAbout),
      make("p", { className: "actions" }, setupNext("extensions")),
    );
  });
  setupFrame(
    "connect",
    make("h1", {}, T.setup.connectTitle),
    make("p", { className: "quiet" }, T.setup.connectAbout),
    make(
      "form",
      { onsubmit: issue },
      field(T.setup.program, label),
      targets.part,
      field(T.tokens.period, days),
      make(
        "p",
        { className: "actions" },
        setupBack("ai"),
        make("button", { type: "submit", className: "main" }, T.tokens.issue),
        button(T.setup.later, () => goSetup("extensions"), { className: "link" }),
      ),
    ),
  );
}

async function showSetupExtensions() {
  setupFrame(
    "extensions",
    make("h1", {}, T.setup.extensionsTitle),
    make("p", { className: "quiet" }, T.setup.extensionsAbout),
    await extensionsPart(),
    make("p", { className: "actions" }, setupBack("connect"), setupNext("done")),
  );
}

async function showSetupDone() {
  const { devices, devices_for_change: needed } = (await call("/v1/admin/devices")).data;
  const { tokens } = (await call("/v1/admin/tokens")).data;
  const { state: ai } = (await call("/v1/admin/ai")).data;
  const { extensions } = (await call(EXTENSIONS_PATH)).data;
  const installed = extensions.filter((one) => one.version).map((one) => one.name);
  const issued = tokens.filter((token) => token.status === "active").length;
  const summary = [
    [T.settings.language, LANGUAGES[language][0]],
    [T.setup.steps.admin, person.name],
    [T.setup.registered, T.setup.howMany(devices.length)],
    [T.settings.changeTitle, T.setup.howMany(needed)],
    [T.setup.steps.ai, T.ai.states[ai]],
    [T.setup.steps.connect, issued ? T.setup.issued(issued) : T.setup.notConnected],
    [T.setup.steps.extensions, installed.join(", ") || T.extensions.states.none],
  ];
  const start = async () => {
    localStorage.removeItem(SETUP_KEY);
    await showTables();
  };
  setupFrame(
    "done",
    make("h1", {}, T.setup.doneTitle),
    make("dl", {}, ...summary.flatMap(([name, value]) => [make("dt", {}, name), make("dd", {}, value)])),
    devices.length < 2 ? make("p", { className: "notice" }, ...prose(T.passkeys.onlyOne)) : null,
    make("p", {}, T.setup.doneAbout),
    make("p", { className: "actions" }, setupBack("extensions"), button(T.setup.start, start, { className: "main" })),
  );
}
