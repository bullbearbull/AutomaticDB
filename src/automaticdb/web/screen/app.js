"use strict";

// 받은 값은 모두 textContent로만 넣는다. HTML로 읽히는 길을 두지 않는다.

const PAGE_KEY = "automaticdb.page";
const main = document.getElementById("main");
const message = document.getElementById("message");
const who = document.getElementById("who");
const logoutButton = document.getElementById("logout");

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
  message.textContent = text;
  message.classList.toggle("bad", bad);
  message.hidden = !text;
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
    return make("td", {}, make("span", { className: "empty" }, "빈 값"));
  }
  return make("td", {}, typeof value === "boolean" ? (value ? "예" : "아니요") : String(value));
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
  return text ? new Date(text).toLocaleString("ko-KR", { dateStyle: "medium", timeStyle: "short" }) : "-";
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
    const already = error.name === "InvalidStateError";
    tell(
      already
        ? "이미 등록한 기기입니다. 같은 계정으로 동기화되는 기기들은 하나로 셉니다. 보안 키나 다른 기기로 등록하세요."
        : "기기 확인을 마치지 못했습니다. 다시 해 보세요.",
      true,
    );
  } else {
    tell("화면을 처리하지 못했습니다. 새로 고쳐 보세요.", true);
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
async function call(path, body, method = body === undefined ? "GET" : "POST") {
  const headers = {};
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
      message: "서버가 답하지 않습니다.",
      what_to_do: "프로그램이 켜져 있는지 확인하세요.",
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
  tell("등록한 기기로 확인하세요.");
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
  show(
    make(
      "section",
      { className: "narrow" },
      make("h1", {}, "로그인"),
      make("p", { className: "quiet" }, "비밀번호가 없습니다. 등록한 기기의 지문, 얼굴, PIN으로 들어옵니다."),
      make(
        "p",
        {},
        make("button", { type: "button", className: "main", onclick: action(logIn) }, "기기로 로그인"),
      ),
      make(
        "p",
        {},
        make("button", { type: "button", onclick: () => showSetup(true) }, "설정 코드가 있습니다"),
      ),
    ),
  );
}

async function logIn() {
  const asked = (await call("/v1/login", {})).data;
  const credential = await sign(asked.options);
  remember(await call(`/v1/login/${asked.login_id}`, { credential }));
  await open();
}

function showSetup(someone) {
  const code = make("input", { required: true, autocomplete: "off", spellcheck: false, maxLength: 100 });
  const name = make("input", { required: !someone, maxLength: 60, autocomplete: "name" });
  const label = make("input", { required: true, maxLength: 60, value: "내 기기" });
  const send = action(async () => {
    const wanted = { code: code.value, name: name.value.trim() || null, label: label.value };
    const asked = (await call("/v1/registrations", wanted)).data;
    const credential = await register(asked.options);
    remember(await call(`/v1/registrations/${asked.registration_id}`, { credential }));
    await open(true);
  });
  show(
    make(
      "section",
      { className: "narrow" },
      make("h1", {}, someone ? "설정 코드로 되살리기" : "첫 관리자 등록"),
      make(
        "p",
        { className: "quiet" },
        `서버 PC의 터미널에서 automaticdb setup-code${someone ? " --recover" : ""} 를 실행하면 코드가 나옵니다.`,
      ),
      make(
        "form",
        { onsubmit: send },
        field("설정 코드", code),
        someone ? null : field("이름", name),
        field("기기의 이름", label),
        make("button", { type: "submit", className: "main" }, "기기 등록"),
      ),
      someone
        ? make("p", {}, make("button", { type: "button", onclick: showLogin }, "로그인으로 돌아가기"))
        : null,
    ),
  );
}

// ---------- 들어온 뒤 ----------

const TABS = [
  ["표", showTables],
  ["넣기", showLoads],
  ["프로그램 자료", showFeeds],
  ["기기", showDevices],
  ["토큰", showTokens],
  ["설정", showSettings],
];

function frame(current, ...children) {
  const hidden = { admin: [], editor: [showSettings], viewer: [showSettings, showLoads, showFeeds] }[person.role];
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

// 방금 등록했거나 기기가 모자라면 기기 화면부터 연다.
async function open(registered = false) {
  const answer = await call("/v1/session");
  person = answer.data;
  who.textContent = person.name;
  logoutButton.hidden = false;
  if (registered || answer.notes.some((note) => note.code === "more_devices_needed")) await showDevices();
  else await showTables();
}

async function showDevices() {
  const { devices, devices_for_change: needed } = (await call("/v1/admin/devices")).data;
  const label = make("input", { required: true, maxLength: 60, placeholder: "예: 보안 키" });
  const add = action(async () => {
    const asked = await change({ action: "device.add", label: label.value });
    showNewDevice(asked, label.value);
  });
  const remove = (device) =>
    action(async () => {
      await change({ action: "device.remove", device_id: device.device_id });
      if (device.is_current) {
        forget();
        showLogin();
      } else {
        await showDevices();
      }
      tell("기기를 지웠습니다.");
    });
  const usable = devices.filter((device) => device.usable).length;
  frame(
    showDevices,
    make("h1", {}, "내 기기"),
    usable < 2
      ? make(
          "p",
          { className: "notice" },
          "쓸 수 있는 기기가 하나뿐입니다. 잃어버려도 들어올 수 있도록 하나 더 등록하기를 권합니다. " +
            "하나뿐인 기기를 잃으면 서버 PC에서 automaticdb setup-code --recover 로 되살려야 합니다.",
        )
      : null,
    usable < needed ? make("p", { className: "notice" }, tooFewDevices(usable, needed)) : null,
    grid(
      ["이름", "종류", "등록한 때", "마지막으로 쓴 때", "상태", ""],
      devices.map((device) => [
        device.label + (device.is_current ? " (지금 쓰는 기기)" : ""),
        device.synced ? "여러 기기로 동기화됨" : "이 기기에만 있음",
        when(device.created_at),
        when(device.last_used_at),
        !device.usable
          ? "쓸 수 없음"
          : device.usable_until
            ? `${when(device.usable_until)}까지`
            : "쓸 수 있음",
        make("button", { type: "button", disabled: devices.length < 2, onclick: remove(device) }, "지우기"),
      ]),
    ),
    make("h2", {}, "기기 더하기"),
    make("p", { className: "quiet" }, "지금 쓰는 기기로 먼저 확인하고, 이어서 새 기기로 확인합니다."),
    make(
      "form",
      { onsubmit: add },
      field("새 기기의 이름", label),
      make("button", { type: "submit", className: "main" }, "더하기"),
    ),
  );
}

function tooFewDevices(usable, needed) {
  return (
    `토큰 발급, 표 숨기기와 지우기, 설정 변경은 쓸 수 있는 기기가 ${needed}개 이상일 때 할 수 있습니다. ` +
    `지금은 ${usable}개입니다. 기기를 더 등록하거나, 서버 PC에서 automaticdb change-devices ${usable} 을 실행해 낮추세요.`
  );
}

// 새 기기를 꽂거나 고를 틈을 준다. 한 번 누른 것으로 두 번 확인하게 하지 않는 브라우저도 있다.
function showNewDevice(asked, label) {
  const finish = action(async () => {
    const credential = await register(asked.options);
    await call("/v1/admin/devices", { registration_id: asked.registration_id, credential });
    await showDevices();
    tell("기기를 등록했습니다.");
  });
  frame(
    showDevices,
    make("h1", {}, "새 기기 등록"),
    make("p", {}, `지금 쓰는 기기로 확인했습니다. 이제 새 기기(${label})를 준비하고 5분 안에 누르세요.`),
    make("button", { type: "button", className: "main", onclick: finish }, "새 기기로 확인"),
  );
}

const USES = [
  ["data:read", "조회"],
  ["data:load", "넣기 전용"],
];
const STATUS = { active: "쓸 수 있음", stopped: "멈춤", expired: "기한이 지남", idle: "오래 쓰지 않아 멈춤" };

function issuedToken(text) {
  return make(
    "div",
    { className: "notice" },
    "토큰을 지금 옮겨 적으세요. 다시 보여 주지 않습니다.",
    make("code", { className: "secret", id: "token" }, text),
  );
}

async function showTokens(issued = null) {
  const { tokens } = (await call("/v1/admin/tokens")).data;
  const { tables } = (await call("/v1/tables")).data;
  const label = make("input", { required: true, maxLength: 60, placeholder: "예: 보고서 만들기" });
  const use = choice(USES, "data:read");
  const names = make("input", { maxLength: 2000, spellcheck: false, placeholder: "예: filings, companies" });
  const days = make("select", {}, ...[1, 7, 30, 90, 365].map((n) => make("option", { value: n }, `${n}일`)));
  days.value = "90";
  const boxes = tables.map((table) => make("input", { type: "checkbox", value: table.name }));
  const all = make("input", { type: "checkbox" });
  all.addEventListener("change", () => boxes.forEach((box) => (box.disabled = all.checked)));
  const readable = make(
    "fieldset",
    {},
    make("legend", {}, "볼 수 있는 표"),
    ...tables.map((table, i) => make("label", {}, boxes[i], ` ${table.label} (${table.name})`)),
    make("label", {}, all, " 모든 표(앞으로 생기는 표도)"),
  );
  const fillable = make(
    "div",
    {},
    field("프로그램이 부르는 표의 이름(여럿이면 쉼표로)", names),
    make(
      "p",
      { className: "quiet" },
      "아직 없는 표의 이름도 됩니다. 처음 온 자료는 '프로그램 자료'에서 어느 표에 넣을지 정한 뒤에 들어갑니다. " +
        "백업과 접근 기록이 아직 없으니 공시 같은 공개 자료를 넣는 프로그램에만 주세요.",
    ),
  );
  const settle = () => {
    fillable.hidden = use.value !== "data:load";
    readable.hidden = !fillable.hidden;
  };
  use.addEventListener("change", settle);
  settle();
  const issue = action(async () => {
    const loads = use.value === "data:load";
    const every = !loads && all.checked;
    const picked = boxes.filter((box) => box.checked).map((box) => box.value);
    const chosen = loads ? names.value.split(",").map((name) => name.trim()).filter(Boolean) : every ? [] : picked;
    if (!every && !chosen.length) {
      tell(loads ? "표의 이름을 하나 이상 적으세요." : "표를 하나 이상 고르거나 모든 표를 고르세요.", true);
      return;
    }
    const done = await change({
      action: "token.issue",
      label: label.value,
      abilities: [use.value],
      tables: chosen,
      all_tables: every,
      days: Number(days.value),
    });
    // 다시 받을 수 없으므로, 목록을 받지 못해도 남도록 먼저 보여 준다.
    frame(showTokens, make("h1", {}, "토큰"), issuedToken(done.token));
    await showTokens(done.token);
  });
  const stop = (path) =>
    action(async () => {
      const { stopped } = (await call(path, {})).data;
      await showTokens();
      tell(`토큰 ${stopped}개를 멈췄습니다.`);
    });
  frame(
    showTokens,
    make("h1", {}, "토큰"),
    make(
      "p",
      { className: "quiet" },
      "프로그램이나 AI 에이전트가 쓰는 열쇠입니다. 조회하는 토큰은 내보내기로 정한 컬럼만 볼 수 있는데, " +
        "컬럼마다 내보내기를 정하는 기능이 아직 없어서 지금은 볼 수 있는 표가 없습니다. " +
        "넣기 전용 토큰은 자료를 넣기만 하고, 표를 보거나 바꾸지 못합니다.",
    ),
    issued ? issuedToken(issued) : null,
    tokens.length
      ? grid(
          ["이름", "쓰임", "표", "기한", "마지막으로 쓴 때", "상태", ""],
          tokens.map((token) => [
            token.label,
            labelOf(USES, token.abilities[0]),
            token.all_tables ? "모든 표" : token.tables.join(", "),
            when(token.expires_at),
            when(token.last_used_at),
            STATUS[token.status],
            token.status === "active"
              ? make("button", { type: "button", onclick: stop(`/v1/admin/tokens/${token.token_id}/stop`) }, "멈추기")
              : "",
          ]),
        )
      : make("p", {}, "발급한 토큰이 없습니다."),
    tokens.some((token) => token.status === "active")
      ? make("p", {}, make("button", { type: "button", onclick: stop("/v1/admin/tokens/stop-all") }, "모두 멈추기"))
      : null,
    make("h2", {}, "토큰 발급"),
    make(
      "form",
      { onsubmit: issue },
      field("이름", label),
      field("쓰임", use),
      field("기한", days),
      readable,
      fillable,
      make("button", { type: "submit", className: "main" }, "발급"),
    ),
  );
}

async function showSettings() {
  const { login_policy: policy, usable_devices: usable, lasting_devices: lasting } = (await call("/v1/admin/settings")).data;
  const needed = policy.devices_for_change;
  const allowed = policy.synced_devices === "allowed";
  const turn = action(async () => {
    await change({ action: "login_policy.set", synced_devices: allowed ? "restricted" : "allowed" });
    await showSettings();
    tell("바꿨습니다.");
  });
  frame(
    showSettings,
    make("h1", {}, "설정"),
    ...changeDevices(needed, usable, lasting),
    make("h2", {}, "여러 기기로 동기화되는 패스키"),
    make("p", {}, allowed ? "지금은 받습니다." : `${when(policy.changed_at)}부터 새로 받지 않습니다.`),
    make(
      "p",
      { className: "quiet" },
      "iCloud 키체인이나 구글 계정에 저장되는 패스키입니다. 편하지만 그 계정이 새면 함께 샙니다. " +
        "막으면 이미 등록한 것은 14일 동안만 더 쓸 수 있습니다. " +
        `막으려면 동기화되지 않는 기기(보안 키 등)가 ${needed}개 이상 있어야 합니다.`,
    ),
    make("button", { type: "button", onclick: turn }, allowed ? "막기" : "다시 받기"),
  );
}

// 변경에 필요한 기기의 수. 지금 가진 것보다 많은 수로는 올리지 못한다.
function changeDevices(needed, usable, lasting) {
  const most = Math.max(2, needed, lasting);
  const numbers = Array.from({ length: most }, (_, i) => i + 1);
  const count = choice(numbers.map((n) => [n, `${n}개${n === 1 ? " (처음 값)" : ""}`]), needed);
  for (const option of count.options) {
    if (Number(option.value) > Math.max(needed, lasting)) {
      option.disabled = true;
      option.textContent += " (기기를 더 등록한 뒤에)";
    }
  }
  const meaning = make("p");
  const save = button("바꾸기", async () => {
    await change({ action: "change_devices.set", devices: Number(count.value) });
    await showSettings();
    tell("바꿨습니다.");
  });
  const settle = () => {
    const one = count.value === "1";
    meaning.className = one && needed > 1 ? "notice" : "quiet";
    meaning.textContent = one
      ? "1개이면 기기 하나로 토큰 발급, 표 숨기기와 지우기, 설정 변경이 모두 됩니다. " +
        "하나뿐인 기기를 잃으면 서버 PC에서 automaticdb setup-code --recover 로 되살려야 하고, " +
        "그때까지는 들어와서 토큰을 멈출 수도 없습니다."
      : `쓸 수 있는 기기가 ${count.value}개보다 적은 사람은 토큰 발급, 표 숨기기와 지우기, 설정 변경을 하지 못합니다. ` +
        "하나를 잃어도 다른 기기로 들어와 토큰을 멈추고 잃은 기기를 지울 수 있습니다.";
    save.disabled = Number(count.value) === needed || usable < needed;
  };
  count.addEventListener("change", settle);
  settle();
  return [
    make("h2", {}, "변경에 필요한 기기 수"),
    make(
      "p",
      {},
      "되돌리기 어려운 변경은 등록한 기기로 다시 확인합니다. 그런 변경을 하려면 기기를 몇 개 등록해 두어야 하는지 정합니다. " +
        "확인은 그 가운데 하나로 합니다. 기기를 더하고 지우는 일과 가린 번호를 보는 일은 이 수와 상관없이 기기 하나로 됩니다.",
    ),
    make("p", {}, "엄격하게 관리하려면 2개 이상을 권합니다."),
    usable < needed ? make("p", { className: "notice" }, tooFewDevices(usable, needed)) : null,
    field("필요한 기기 수", count),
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

async function begin() {
  const health = await call("/v1/health");
  if (health.notes.some((note) => note.code === "no_person")) {
    forget();
    showSetup(false);
  } else if (localStorage.getItem(PAGE_KEY)) {
    try {
      await open();
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== "not_authenticated") throw error;
      forget();
      showLogin();
    }
  } else {
    showLogin();
  }
}

begin().catch((error) => {
  report(error);
  // 아직 아무 화면도 띄우지 못했으면 다시 해 볼 단추를 둔다.
  if (!main.querySelector("h1")) {
    show(
      make("h1", {}, "열지 못했습니다"),
      make("p", {}, make("button", { type: "button", className: "main", onclick: action(begin) }, "다시 시도")),
    );
  }
});
