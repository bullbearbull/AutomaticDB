"use strict";

// 받은 값은 모두 textContent로만 넣는다. HTML로 읽히는 길을 두지 않는다.

const PAGE_KEY = "automaticdb.page";
const main = document.getElementById("main");
const message = document.getElementById("message");
const who = document.getElementById("who");
const logoutButton = document.getElementById("logout");
logoutButton.textContent = T.logout;
// 들어온 뒤에는 '설정'에서 고른다.
const speaker = languageChoice({ hidden: true, "aria-label": T.settings.language });
logoutButton.before(speaker);

let person = null;

// ---------- 화면을 만드는 도구 ----------

function make(tag, properties = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (name in element) element[name] = value;
    else element.setAttribute(name, value);
  }
  element.append(...children.filter((child) => child !== null));
  return element;
}

function show(...children) {
  main.replaceChildren(...children.filter((child) => child !== null));
}

function tell(text, bad = false) {
  message.replaceChildren(...prose(text));
  message.classList.toggle("bad", bad);
  message.hidden = !text;
}

// 글 속의 `automaticdb ...`와 `uv ...`는 명령으로 보인다. 컬럼이나 파일의 이름에 든 `는 그대로 둔다.
function prose(text) {
  return text.split(/`((?:automaticdb|uv) [^`]+)`/).map((part, i) => (i % 2 ? make("code", {}, part) : part));
}

function field(label, control) {
  return make("label", { className: "field" }, label, control);
}

// `numbers`에 적은 차례의 칸은 숫자라 오른쪽에 맞춘다.
function grid(titles, rows, numbers = []) {
  const align = (one, index) => {
    if (numbers.includes(index)) one.className = "num";
    return one;
  };
  return make(
    "div",
    { className: "scroll" },
    make(
      "table",
      {},
      make("thead", {}, make("tr", {}, ...titles.map((t, i) => align(make("th", { scope: "col" }, t), i)))),
      make("tbody", {}, ...rows.map((row) => make("tr", {}, ...row.map((one, i) => align(cell(one), i))))),
    ),
  );
}

function cell(value) {
  if (value instanceof Node) return make("td", {}, value);
  if (value === null || value === undefined) {
    return make("td", {}, make("span", { className: "empty" }, T.empty));
  }
  return make("td", {}, typeof value === "boolean" ? (value ? T.yes : T.no) : String(value));
}

// 값과 보일 글자를 짝지은 것에서 하나를 고른다.
function choice(options, value = "", properties = {}) {
  const select = make(
    "select",
    properties,
    ...options.map(([key, text]) => make("option", { value: key }, text)),
  );
  select.value = value ?? "";
  return select;
}

function button(text, work, properties = {}) {
  return make("button", { type: "button", onclick: action(work), ...properties }, text);
}

function when(text) {
  return text ? new Date(text).toLocaleString(language, { dateStyle: "medium", timeStyle: "short" }) : "-";
}

// 누르는 동안 두 번 눌리지 않게 하고, 틀리면 알린다.
function action(work) {
  return async (event) => {
    event.preventDefault();
    const source = event.submitter || event.currentTarget;
    source.disabled = true;
    tell("");
    try {
      await work();
    } catch (error) {
      report(error);
    } finally {
      source.disabled = false;
    }
  };
}

function report(error) {
  if (error instanceof ApiError) {
    if (error.code === "not_authenticated" && person) {
      forget();
      showLogin();
    }
    tell(`${error.message} ${error.whatToDo}`, true);
  } else if (error instanceof DOMException) {
    tell(error.name === "InvalidStateError" ? T.trouble.passkeyKnown : T.trouble.passkey, true);
  } else {
    tell(T.trouble.screen, true);
    console.error(error);
  }
}

// ---------- API ----------

class ApiError extends Error {
  constructor(error) {
    super(error.message);
    this.code = error.code;
    this.where = error.where;
    this.whatToDo = error.what_to_do;
  }
}

// 파일은 그대로 보내고, 나머지는 JSON으로 보낸다.
async function call(path, body, method = body === undefined ? "GET" : "POST", extra = {}) {
  const headers = { "Accept-Language": language, ...extra };
  const key = localStorage.getItem(PAGE_KEY);
  if (key) headers["X-AutomaticDB-Page"] = key;
  const isFile = body instanceof Blob;
  if (body !== undefined) headers["Content-Type"] = isFile ? "text/csv" : "application/json";
  let answer;
  try {
    const response = await fetch(path, {
      method,
      headers,
      body: body === undefined || isFile ? body : JSON.stringify(body),
    });
    answer = await response.json();
  } catch {
    throw new ApiError({
      code: "unavailable",
      message: T.trouble.offline,
      what_to_do: T.trouble.offlineFix,
    });
  }
  if (!answer.ok) throw new ApiError(answer.error);
  return answer;
}

// ---------- 기기 ----------

function toBytes(text) {
  const plain = atob(text.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(plain, (letter) => letter.charCodeAt(0));
}

function toText(buffer) {
  const plain = String.fromCharCode(...new Uint8Array(buffer));
  return btoa(plain).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}

const readIds = (items) => (items || []).map((item) => ({ ...item, id: toBytes(item.id) }));

async function register(options) {
  const made = await navigator.credentials.create({
    publicKey: {
      ...options,
      challenge: toBytes(options.challenge),
      user: { ...options.user, id: toBytes(options.user.id) },
      excludeCredentials: readIds(options.excludeCredentials),
    },
  });
  const transports = made.response.getTransports ? made.response.getTransports() : [];
  return {
    id: made.id,
    rawId: toText(made.rawId),
    type: made.type,
    response: {
      clientDataJSON: toText(made.response.clientDataJSON),
      attestationObject: toText(made.response.attestationObject),
      transports,
    },
  };
}

async function sign(options) {
  const signed = await navigator.credentials.get({
    publicKey: {
      ...options,
      challenge: toBytes(options.challenge),
      allowCredentials: readIds(options.allowCredentials),
    },
  });
  const { clientDataJSON, authenticatorData, signature, userHandle } = signed.response;
  return {
    id: signed.id,
    rawId: toText(signed.rawId),
    type: signed.type,
    response: {
      clientDataJSON: toText(clientDataJSON),
      authenticatorData: toText(authenticatorData),
      signature: toText(signature),
      userHandle: userHandle && userHandle.byteLength ? toText(userHandle) : null,
    },
  };
}

// 바꿀 것을 적고, 기기로 확인하고, 바꾼다.
async function change(what) {
  const asked = (await call("/v1/admin/confirmations", { change: what })).data;
  tell(T.confirmPasskey);
  const credential = await sign(asked.options);
  const done = (await call(`/v1/admin/confirmations/${asked.confirmation_id}`, { credential })).data;
  tell("");
  return done;
}

// ---------- 들어오기 ----------

function remember(answer) {
  localStorage.setItem(PAGE_KEY, answer.data.page_key);
}

function forget() {
  localStorage.removeItem(PAGE_KEY);
  person = null;
  who.textContent = "";
  logoutButton.hidden = true;
}

function showLogin() {
  speaker.hidden = false;
  show(
    make(
      "section",
      { className: "narrow" },
      make("h1", {}, T.login.title),
      make("p", { className: "quiet" }, T.login.about),
      make("p", {}, make("button", { type: "button", className: "main", onclick: action(logIn) }, T.login.go)),
      make("p", {}, make("button", { type: "button", onclick: showRecovery }, T.login.recover)),
    ),
  );
}

async function logIn() {
  const asked = (await call("/v1/login", {})).data;
  const credential = await sign(asked.options);
  remember(await call(`/v1/login/${asked.login_id}`, { credential }));
  await enter();
}

// 설정 코드로 하는 등록. 처음 온 관리자와, 기기를 모두 잃은 관리자가 쓴다.
function registration(isRecovery, after, back) {
  const code = make("input", { required: true, autocomplete: "off", spellcheck: false, maxLength: 100 });
  const name = make("input", { required: !isRecovery, maxLength: 60, autocomplete: "name" });
  const label = make("input", { required: true, maxLength: 60, value: T.register.labelValue });
  const send = action(async () => {
    if (!isRecovery && !(await isNew())) return showTaken();
    const wanted = { code: code.value, name: name.value.trim() || null, label: label.value };
    const asked = (await call("/v1/registrations", wanted)).data;
    const credential = await register(asked.options);
    remember(await call(`/v1/registrations/${asked.registration_id}`, { credential }));
    await after();
  });
  return make(
    "form",
    { onsubmit: send },
    field(T.register.code, code),
    isRecovery ? null : field(T.word.name, name),
    field(T.register.label, label),
    make("p", { className: "actions" }, back, make("button", { type: "submit", className: "main" }, T.register.go)),
  );
}

function showRecovery() {
  const after = async () => {
    localStorage.removeItem(SETUP_KEY);
    await enter(true);
  };
  speaker.hidden = false;
  show(
    make(
      "section",
      { className: "narrow" },
      make("h1", {}, T.register.recover),
      make("p", { className: "quiet" }, ...prose(T.register.recoverAbout)),
      registration(true, after, button(T.word.cancel, showLogin)),
    ),
  );
}

// ---------- 들어온 뒤 ----------

const TABS = [
  [T.tabs.tables, showTables],
  [T.tabs.imports, showLoads],
  [T.tabs.feeds, showFeeds],
  [T.tabs.passkeys, showDevices],
  [T.tabs.tokens, showTokens],
  [T.tabs.extensions, showExtensions],
  [T.tabs.settings, showSettings],
];

function frame(current, ...children) {
  const hidden = { admin: [], editor: [showExtensions], viewer: [showLoads, showFeeds, showExtensions] }[person.role];
  const tabs = TABS.filter(([, draw]) => !hidden.includes(draw));
  show(
    make(
      "nav",
      {},
      ...tabs.map(([name, draw]) =>
        make(
          "button",
          { type: "button", onclick: action(draw), "aria-current": draw === current ? "page" : "false" },
          name,
        ),
      ),
    ),
    ...children,
  );
}

const AT_SETTINGS = "#settings";

// 처음 설정을 하다 말았으면 이어서 하고, 되살렸거나 기기가 모자라면 기기 화면부터 연다.
async function enter(recovered = false) {
  const answer = await call("/v1/session");
  person = answer.data;
  who.textContent = person.name;
  logoutButton.hidden = false;
  speaker.hidden = true;
  const toSettings = location.hash === AT_SETTINGS;
  history.replaceState(null, "", location.pathname);
  const left = person.role === "admin" ? setupLeft() : null;
  if (left) await SETUP[left]();
  else if (toSettings) await showSettings();
  else if (recovered || answer.notes.some((note) => note.code === "more_devices_needed")) await showDevices();
  else await showTables();
}

async function showDevices() {
  const { devices, devices_for_change: needed } = (await call("/v1/admin/devices")).data;
  const remove = (device) =>
    action(async () => {
      await change({ action: "device.remove", device_id: device.device_id });
      if (device.is_current) {
        forget();
        showLogin();
      } else {
        await showDevices();
      }
      tell(T.passkeys.removed);
    });
  const usable = devices.filter((device) => device.usable).length;
  frame(
    showDevices,
    make("h1", {}, T.passkeys.title),
    usable < 2
      ? make(
          "p",
          { className: "notice" },
          ...prose(T.passkeys.onlyOne),
        )
      : null,
    usable < needed ? make("p", { className: "notice" }, ...prose(T.passkeys.tooFew(usable, needed))) : null,
    grid(
      [T.word.name, T.passkeys.kind, T.passkeys.created, T.passkeys.lastUsed, T.word.status, ""],
      devices.map((device) => [
        device.is_current ? T.passkeys.current(device.label) : device.label,
        device.synced ? T.passkeys.synced : T.passkeys.single,
        when(device.created_at),
        when(device.last_used_at),
        !device.usable
          ? T.passkeys.unusable
          : device.usable_until
            ? T.passkeys.usableUntil(when(device.usable_until))
            : T.passkeys.usable,
        make("button", { type: "button", disabled: devices.length < 2, onclick: remove(device) }, T.passkeys.remove),
      ]),
    ),
    make("h2", {}, T.passkeys.addTitle),
    make("p", { className: "quiet" }, T.passkeys.addAbout),
    addDevice(showDevices, (...parts) => frame(showDevices, ...parts)),
  );
}

// 지금 기기로 확인하고 새 기기를 등록한다. 마치면 `back`으로 돌아가고, 그 사이의 화면은 `around`로 감싼다.
function addDevice(back, around) {
  const label = make("input", { required: true, maxLength: 60, placeholder: T.passkeys.addExample });
  const add = action(async () => {
    const asked = await change({ action: "device.add", label: label.value });
    const finish = async () => {
      const credential = await register(asked.options);
      await call("/v1/admin/devices", { registration_id: asked.registration_id, credential });
      await back();
      tell(T.passkeys.added);
    };
    // 새 기기를 꽂거나 고를 틈을 준다. 한 번 누른 것으로 두 번 확인하게 하지 않는 브라우저도 있다.
    around(
      make("h1", {}, T.passkeys.newTitle),
      make("p", {}, T.passkeys.newAbout(label.value)),
      make(
        "p",
        { className: "actions" },
        button(T.word.cancel, back),
        button(T.passkeys.newGo, finish, { className: "main" }),
      ),
    );
  });
  return make(
    "form",
    { onsubmit: add },
    field(T.passkeys.addLabel, label),
    make("button", { type: "submit" }, T.passkeys.addTitle),
  );
}

const USES = [
  ["data:read", T.tokens.read],
  ["data:load", T.tokens.load],
];
const STATUS = { active: T.tokens.active, stopped: T.tokens.stopped, expired: T.tokens.expired, idle: T.tokens.idle };

function issuedToken(text) {
  const shown = make("code", { className: "secret", id: "token" }, text);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      tell(T.tokens.copied);
    } catch {
      // 브라우저가 막으면 골라 두어 사람이 복사하게 한다.
      getSelection().selectAllChildren(shown);
      tell(T.tokens.notCopied, true);
    }
  };
  return make("div", { className: "notice" }, T.tokens.issued, shown, button(T.tokens.copy, copy));
}

function periodChoice() {
  return choice([1, 7, 30, 90, 365].map((n) => [n, T.tokens.days(n)]), 90);
}

// 쓰기 전용 토큰에 적을 표의 이름. 적은 것이 없으면 알리고 아무것도 주지 않는다.
function targetNames() {
  const names = make("input", { maxLength: 2000, spellcheck: false, placeholder: T.tokens.targetsExample });
  return {
    part: make(
      "div",
      {},
      field(T.tokens.targets, names),
      make("p", { className: "quiet" }, T.tokens.targetsAbout),
    ),
    picked() {
      const found = [...new Set(names.value.split(",").map((name) => name.trim()).filter(Boolean))];
      const wrong = found.filter((name) => !/^[a-z][a-z0-9_]{0,62}$/.test(name));
      if (found.length && !wrong.length) return found;
      tell(wrong.length ? T.tokens.wrongTargets(wrong.join(", ")) : T.tokens.needTargets, true);
      return null;
    },
  };
}

// `tables`가 없으면 모든 표이다.
async function issueToken(label, ability, tables, days) {
  // 토큰은 한 번만 온다. 답을 기다리는 사이에 다른 화면으로 가서 놓치지 않게 한다.
  main.inert = true;
  try {
    return await change({ action: "token.issue", label, abilities: [ability], tables: tables || [], all_tables: !tables, days });
  } finally {
    main.inert = false;
  }
}

async function showTokens(issued = null) {
  const { tokens } = (await call("/v1/admin/tokens")).data;
  const { tables } = (await call("/v1/tables")).data;
  // 발급한 토큰만 먼저 보인 사이에 다른 화면으로 갔으면 덮지 않는다.
  if (issued && !document.getElementById("token")) return;
  const label = make("input", { required: true, maxLength: 60, placeholder: T.tokens.example });
  const use = choice(USES, "data:read");
  const days = periodChoice();
  const boxes = tables.map((table) => make("input", { type: "checkbox", value: table.name }));
  const all = make("input", { type: "checkbox" });
  all.addEventListener("change", () => boxes.forEach((box) => (box.disabled = all.checked)));
  const readable = make(
    "fieldset",
    {},
    make("legend", {}, T.tokens.readable),
    ...tables.map((table, i) => make("label", {}, boxes[i], ` ${table.label} (${table.name})`)),
    make("label", {}, all, ` ${T.tokens.everyTableToCome}`),
  );
  const targets = targetNames();
  const settle = () => {
    targets.part.hidden = use.value !== "data:load";
    readable.hidden = !targets.part.hidden;
  };
  use.addEventListener("change", settle);
  settle();
  const issue = action(async () => {
    let chosen;
    if (use.value === "data:load") {
      chosen = targets.picked();
      if (!chosen) return;
    } else if (!all.checked) {
      chosen = boxes.filter((box) => box.checked).map((box) => box.value);
      if (!chosen.length) {
        tell(T.tokens.needTables, true);
        return;
      }
    }
    const done = await issueToken(label.value, use.value, chosen, Number(days.value));
    // 다시 받을 수 없으므로, 목록을 받지 못해도 남도록 먼저 보여 준다.
    frame(showTokens, make("h1", {}, T.tokens.title), issuedToken(done.token));
    await showTokens(done.token);
  });
  const stop = (path) =>
    action(async () => {
      const { stopped } = (await call(path, {})).data;
      await showTokens();
      tell(T.tokens.stoppedCount(stopped));
    });
  frame(
    showTokens,
    make("h1", {}, T.tokens.title),
    make("p", { className: "quiet" }, T.tokens.about),
    issued ? issuedToken(issued) : null,
    tokens.length
      ? grid(
          [T.word.name, T.tokens.use, T.word.table, T.tokens.expires, T.tokens.lastUsed, T.word.status, ""],
          tokens.map((token) => [
            token.label,
            labelOf(USES, token.abilities[0]),
            token.all_tables ? T.tokens.everyTable : token.tables.join(", "),
            when(token.expires_at),
            when(token.last_used_at),
            STATUS[token.status],
            token.status === "active"
              ? make("button", { type: "button", onclick: stop(`/v1/admin/tokens/${token.token_id}/stop`) }, T.tokens.stop)
              : "",
          ]),
        )
      : make("p", {}, T.tokens.none),
    tokens.some((token) => token.status === "active")
      ? make("p", {}, make("button", { type: "button", onclick: stop("/v1/admin/tokens/stop-all") }, T.tokens.stopAll))
      : null,
    make("h2", {}, T.tokens.newTitle),
    make(
      "form",
      { onsubmit: issue },
      field(T.word.name, label),
      field(T.tokens.use, use),
      field(T.tokens.period, days),
      readable,
      targets.part,
      make("button", { type: "submit", className: "main" }, T.tokens.issue),
    ),
  );
}

async function showSettings() {
  const more = person.role === "admin" ? [...(await loginPolicy()), ...(await aiSettings())] : [];
  frame(
    showSettings,
    make("h1", {}, T.settings.title),
    make("h2", {}, T.settings.language),
    field(T.settings.languageAbout, languageChoice()),
    ...more,
  );
}

async function aiSettings() {
  return [
    make("h2", { id: "ai" }, T.ai.title),
    make("p", {}, T.ai.about),
    make("p", { className: "quiet" }, T.ai.private),
    await aiPart(),
  ];
}

function languageChoice(properties = {}) {
  const select = choice(Object.entries(LANGUAGES).map(([one, [name]]) => [one, name]), language, properties);
  select.addEventListener("change", () => {
    // 설정에서 바꾸었으면 새로 연 뒤에도 설정을 보인다.
    if (person) location.hash = AT_SETTINGS;
    speak(select.value);
  });
  return select;
}

async function loginPolicy() {
  const { login_policy: policy, usable_devices: usable, lasting_devices: lasting } = (await call("/v1/admin/settings")).data;
  const needed = policy.devices_for_change;
  const allowed = policy.synced_devices === "allowed";
  const turn = action(async () => {
    await change({ action: "login_policy.set", synced_devices: allowed ? "restricted" : "allowed" });
    await showSettings();
    tell(T.word.saved);
  });
  return [
    ...changeDevices(needed, usable, lasting),
    make("h2", {}, T.settings.syncedTitle),
    make("p", {}, allowed ? T.settings.syncedAllowed : T.settings.syncedSince(when(policy.changed_at))),
    make("p", { className: "quiet" }, T.settings.syncedAbout(needed)),
    make("button", { type: "button", onclick: turn }, allowed ? T.settings.syncedBlock : T.settings.syncedAllow),
  ];
}

// 변경에 필요한 기기의 수를 고르는 칸과 고른 수의 뜻. 지금 가진 것보다 많은 수로는 올리지 못한다.
function deviceCount(needed, lasting, picked = needed) {
  const most = Math.max(2, needed, lasting);
  const numbers = Array.from({ length: most }, (_, i) => i + 1);
  const count = choice(numbers.map((n) => [n, T.settings.changeOption(n)]), Math.min(picked, Math.max(needed, lasting)));
  for (const option of count.options) {
    if (Number(option.value) > Math.max(needed, lasting)) {
      option.disabled = true;
      option.textContent = T.settings.changeLater(option.textContent);
    }
  }
  const meaning = make("p");
  const settle = () => {
    const one = count.value === "1";
    meaning.className = one && needed > 1 ? "notice" : "quiet";
    meaning.replaceChildren(...prose(one ? T.settings.changeOne : T.settings.changeMany(count.value)));
  };
  count.addEventListener("change", settle);
  settle();
  return { count, meaning };
}

function changeDevices(needed, usable, lasting) {
  const { count, meaning } = deviceCount(needed, lasting);
  const save = button(T.word.save, async () => {
    await change({ action: "change_devices.set", devices: Number(count.value) });
    await showSettings();
    tell(T.word.saved);
  });
  const settle = () => (save.disabled = Number(count.value) === needed || usable < needed);
  count.addEventListener("change", settle);
  settle();
  return [
    make("h2", {}, T.settings.changeTitle),
    make("p", {}, T.settings.changeAbout),
    make("p", {}, T.settings.changeAdvice),
    usable < needed ? make("p", { className: "notice" }, ...prose(T.passkeys.tooFew(usable, needed))) : null,
    field(T.settings.changeCount, count),
    meaning,
    save,
  ];
}

// ---------- 시작 ----------

logoutButton.addEventListener(
  "click",
  action(async () => {
    await call("/v1/logout", {});
    forget();
    showLogin();
  }),
);

// 아직 아무도 등록하지 않은 데이터인가.
async function isNew() {
  return (await call("/v1/health")).notes.some((note) => note.code === "no_person");
}

async function begin() {
  if (await isNew()) {
    forget();
    await goSetup(setupLeft() === "admin" ? "admin" : "language");
  } else if (localStorage.getItem(PAGE_KEY)) {
    try {
      await enter();
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== "not_authenticated") throw error;
      forget();
      showLogin();
    }
  } else if (["language", "admin"].includes(setupLeft())) {
    showTaken();
  } else {
    showLogin();
  }
}

begin().catch((error) => {
  report(error);
  // 아직 아무 화면도 띄우지 못했으면 다시 해 볼 단추를 둔다.
  if (!main.querySelector("h1")) {
    show(
      make("h1", {}, T.trouble.notOpened),
      make("p", {}, make("button", { type: "button", className: "main", onclick: action(begin) }, T.trouble.retry)),
    );
  }
});
