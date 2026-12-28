"use strict";

// 프로그램이 보낸 자료를 어디에 어떻게 넣을지 정하는 화면.
// 미리 채운 것은 문장으로 보이고 문장 속에서 고친다. 칸은 사람이 답해야 하는 것에만 연다.

// 새로 낼 때 접수번호 같은 것이 모든 행에서 달라지면, 한 줄만 고쳐도 모두 지워지는 것으로 센다.
const RENEWED = "새로 낼 때마다 달라짐";
const RENEWED_NOTE =
  `'${RENEWED}'은 접수번호나 판의 번호처럼, 고치거나 새로 내면 모든 행에서 바뀌는 컬럼에 고릅니다. ` +
  "그 컬럼의 값은 바뀌거나 비어서 와도 묻지 않고 넣으니, 금액 같은 내용에는 고르지 마세요.";
const NUMBERS_NOTE =
  "금액처럼 긴 숫자가 주민등록번호처럼 보이면 조각이 멈춥니다. 그런 번호가 아닌 컬럼은 '번호'에서 미리 고르세요. " +
  "고르지 않으면 그런 모양이 나올 때 묻습니다.";
const NOBODY = "사람의 정보가 없음";
const NO_COLUMN = "사람의 정보가 있지만, 누구인지 알려 주는 컬럼이 없음";
// 사람보다 먼저 골라 둔 답이 어디서 왔는가. 보호를 낮추는 답은 먼저 고르지 않는다.
const GUESSED = { rule: "추측해서 골라 두었습니다." };

// 통째로 바꾸는 것은 보내는 쪽이 그렇게 보낸 자료에서만 고른다. 바뀐 행만 보내는 자료이면 나머지가 지워진다.
const sentAs = (feed) => feed.proposal || feed.sent || { mode: feed.mode || "append", keys: [] };
const groupsOf = (feed) => (sentAs(feed).mode === "replace" ? sentAs(feed).keys : []);
// 묶음을 가르는 컬럼의 값은 가릴 수 없다.
const hidingFor = (group) => [["", "아직 답하지 않음"], ...HIDING.filter(([one]) => !group || !seals(one))];

// 받침에 맞는 조사를 붙인다. 한글로 끝나지 않으면 읽는 소리를 알 수 없어 둘 다 적는다.
const JOSA = { 로: ["으로", "로", "(으)로"], 는: ["은", "는", "은(는)"], 가: ["이", "가", "이(가)"], 를: ["을", "를", "을(를)"] };

function josa(word, kind) {
  const [closed, open, either] = JOSA[kind];
  const place = word.charCodeAt(word.length - 1) - 0xac00;
  if (!(place >= 0 && place < 11172)) return either;
  const last = place % 28;
  return last && !(kind === "로" && last === 8) ? closed : open;
}

// 앞에 정한 컬럼과 이번에 온 컬럼을 모두 보인다.
function columnsOf(feed) {
  const told = new Map((feed.proposal ? feed.proposal.columns : []).map((c) => [c.name, c]));
  for (const name of Object.keys(feed.columns)) {
    if (!told.has(name)) told.set(name, { name, source: name, type: "text", sensitivity: null, pii_types: [] });
  }
  return [...told.values()];
}

// 고른 것을 담아 두고, 바뀔 때마다 규칙에 맞춘 뒤 보이는 것을 모두 고친다.
function sheet(rules) {
  const shown = [];
  const settle = () => {
    rules();
    for (const refresh of shown) refresh();
  };
  const follow = (refresh) => {
    shown.push(refresh);
    refresh();
  };
  const bind = (control, place, key, off = () => false) => {
    const value = control.type === "checkbox" ? "checked" : "value";
    control.addEventListener(control.tagName === "INPUT" ? "input" : "change", () => {
      place[key] = control[value];
      settle();
    });
    follow(() => {
      if (control[value] !== place[key]) control[value] = place[key];
      control.disabled = off();
    });
    return control;
  };
  return { settle, follow, bind };
}

// 가리는 컬럼은 글자이고 등급이 L3이다. 가리지 않기로 되돌리면 앞에 고른 것도 되돌린다.
function settleHiding(row, hidden) {
  if (hidden && !row.before) row.before = [row.type, row.level];
  if (hidden) [row.type, row.level] = ["text", "L3"];
  else if (row.before) [[row.type, row.level], row.before] = [row.before, null];
}

// 사람이 답해야 하는 칸. 답이 비면 할 말을 칸 아래에 적는다.
function asking(label, control, ...notes) {
  const wrong = make("small", { className: "wrong", hidden: true });
  return {
    control,
    field: make("label", { className: "field" }, label, control, ...notes, wrong),
    complain(text) {
      wrong.textContent = text;
      wrong.hidden = !text;
      control.setAttribute("aria-invalid", String(Boolean(text)));
      return text ? control : null;
    },
  };
}

// 번호의 모양이 나온 컬럼을 한데 묻는다. 컬럼마다 다르게 정하려면 아래의 표에서 한다.
function numberQuestion(rows, { settle, follow }, isAsked, openTable, canSeal = (row) => !row.group) {
  const asked = () => rows.filter((row) => row.found && isAsked(row));
  const names = make("span", {});
  const answer = choice([
    ["", "고르세요"],
    ["inside", "번호를 가려서 넣기"],
    ["keep", "그런 번호가 아님"],
    ["each", "컬럼마다 따로 정하기"],
  ]);
  const question = asking(
    names,
    answer,
    make("small", {}, "금액이나 회사의 번호도 같은 모양일 수 있습니다. 가리면 화면과 표에는 번호의 종류만 보입니다."),
  );
  answer.addEventListener("change", () => {
    if (answer.value === "each") return openTable("번호", asked()[0].column.name);
    for (const row of asked()) row.hide = answer.value;
    settle();
  });
  follow(() => {
    const now = asked();
    const answers = new Set(now.map((row) => row.hide));
    const [one] = answers;
    question.field.hidden = !now.length;
    names.textContent = `주민등록번호나 카드번호와 같은 모양이 있습니다: ${now.map((row) => row.column.name).join(", ")}`;
    answer.value = answers.size === 1 && ["", "inside", "keep"].includes(one) ? one : "each";
    answer.options[1].disabled = now.some((row) => !canSeal(row));
  });
  return {
    field: question.field,
    check() {
      const left = asked().find((row) => !row.hide);
      return question.complain(left ? `'${left.column.name}' 컬럼에 번호 모양이 있습니다. 어떻게 할지 고르세요.` : "");
    },
  };
}

function toldColumn(column) {
  return make(
    "div",
    { className: "looks" },
    make("strong", {}, column.name),
    column.source === column.name ? null : make("span", { className: "quiet" }, column.source),
    column.pii_types.length
      ? make("span", { className: "warned" }, `보내는 쪽의 표시: ${column.pii_types.join(", ")}`)
      : null,
  );
}

function renewedBox(row, { settle, follow }, picked, isUsed) {
  const box = make("input", { type: "checkbox", "aria-label": `${row.column.name} ${RENEWED}` });
  const label = make("label", {}, box, ` ${RENEWED}`);
  box.addEventListener("change", () => {
    if (box.checked) picked.add(row.column.name);
    else picked.delete(row.column.name);
    settle();
  });
  follow(() => {
    box.checked = picked.has(row.column.name);
    label.hidden = !isUsed(row);
  });
  return label;
}

// 표에서 그 컬럼의 칸으로 옮겨 간다. 컬럼을 적지 않으면 그런 칸 가운데 처음 것이다.
function goTo(place, what, column = null) {
  const isIt = (name) => (column === null ? name.endsWith(` ${what}`) : name === `${column} ${what}`);
  const some = [...place.querySelectorAll("[aria-label]:not(:disabled)")];
  const found = some.find((one) => isIt(one.getAttribute("aria-label")) && one.offsetParent);
  if (found) found.focus();
  return Boolean(found);
}

// 접어 둔 표. 컬럼이 많은 자료가 여럿이어도 느려지지 않게, 펼칠 때 그린다.
function folded(title, draw) {
  const summary = make("summary", {});
  const place = make("details", {}, summary);
  const open = (what = "", column = null) => {
    if (place.children.length === 1) place.append(...draw().filter((child) => child !== null));
    place.open = true;
    if (what) goTo(place, what, column);
  };
  summary.addEventListener("click", (event) => {
    event.preventDefault();
    if (place.open) place.open = false;
    else open();
  });
  const settle = () => (summary.textContent = title());
  return { place, open, settle };
}

// 문장 속의 이름은 적은 만큼만 자리를 차지한다. 스스로 하지 못하는 브라우저에는 길이를 알려 준다.
const widthOf = (text) => Math.max(4, [...text].reduce((sum, letter) => sum + (letter > "\u00ff" ? 2 : 1), 0));

// 묶음과, 달라지는 컬럼과, 넣는 방법을 적은 문장의 뒷부분. `keyText`가 null이면 키는 말하지 않는다.
function methodTale({ groups, mode, isWhole, isKeyed, keyText, renewedNames, openTable }, { follow }) {
  const before = make("span", {});
  const key = make("button", { type: "button", className: "given", onclick: () => openTable("키") });
  const after = make("span", {});
  const renewed = make("button", { type: "button", className: "given", onclick: () => openTable(RENEWED) });
  const renewedAfter = make("span", {});
  const renewedPart = make("span", {}, " ", renewed, renewedAfter);
  follow(() => {
    const keys = keyText();
    const whole = isWhole();
    key.hidden = whole || keys === null;
    key.textContent = keys || "없고";
    if (whole) before.textContent = `${groups.join(", ")}의 값이 같은 줄을 한 묶음으로 보고, 묶음이 다시 오면 `;
    else if (keys === null) before.textContent = "같은 것이 다시 오면 ";
    else before.textContent = keys ? "줄은 " : "줄을 구분하는 컬럼은 ";
    if (whole || keys === null) after.textContent = "";
    else after.textContent = keys ? `${josa(keys, "로")} 구분하고, 같은 것이 다시 오면 ` : ", 같은 것이 다시 오면 ";
    const skips = [...mode.options].find((option) => option.value === "append");
    if (skips) skips.textContent = isKeyed() ? WAYS.append : "새 줄로 더합니다";
    const names = renewedNames();
    renewedPart.hidden = !whole;
    renewed.textContent = names.length ? names.join(", ") : "없습니다";
    renewedPart.firstChild.textContent = names.length ? " " : " 새로 낼 때마다 달라지는 컬럼은 ";
    renewedAfter.textContent = names.length
      ? `${josa(names.at(-1), "는")} 새로 낼 때마다 달라지므로 견줄 때 빼고 봅니다.`
      : ".";
  });
  return [before, key, after, mode, ".", renewedPart];
}

const WAYS = { append: "넣지 않고 넘깁니다", upsert: "덮어씁니다", replace: "통째로 바꿉니다" };
const WHOLE_NOTE = "통째로 바꾸면, 새로 온 묶음에 없는 행은 지웁니다. 파일로 넣은 행도 묶음이 같으면 바뀝니다.";

function modeNote(groups, isWhole, { follow }, state) {
  const note = make(
    "p",
    { className: "notice" },
    "프로그램은 묶음을 통째로 바꾸라고 보냅니다. 이 방법으로 넣으면 다시 보낸 행이 겹쳐 쌓일 수 있습니다.",
  );
  follow(() => (note.hidden = !groups.length || isWhole() || !state.mode));
  return note;
}

// ---------- 새 표로 만들기 ----------

// 누구의 정보인가에 먼저 골라 둘 답. 보내는 쪽이 개인정보라고 표시한 자료에만 있다.
function guessWhose(columns) {
  const marked = columns.filter((c) => c.pii_types.length || ["L2", "L3"].includes(c.sensitivity));
  if (!marked.length) return { value: "" };
  const names = marked.map((c) => c.source).join(", ");
  return { value: "no_column", from: "rule", why: `보내는 쪽이 개인정보라고 표시한 컬럼이 있습니다: ${names}` };
}

function draftNew(feed, place, hints) {
  const sent = sentAs(feed);
  const groups = groupsOf(feed);
  const guess = guessWhose(columnsOf(feed));
  const state = {
    label: plainName(feed.dataset, feed.target),
    name: feed.target,
    meaning: "",
    about: "",
    whose: guess.value,
    // 사람이 이 자료에서 따로 답했는가.
    isOwn: false,
    mode: sent.mode,
  };
  const rows = columnsOf(feed).map((column) => ({
    column,
    take: true,
    label: plainName(column.source, column.name),
    type: column.type,
    key: !groups.length && (sent.keys || []).includes(column.name),
    level: column.sensitivity || "",
    hide: "",
    before: null,
    group: groups.includes(column.name),
    found: hints.numbers.includes(column.name),
  }));
  const isWhole = () => state.mode === "replace";
  const isRenewable = (row) => isWhole() && row.take && !row.group;
  const isRenewed = (row) => isRenewable(row) && hints.picked.has(row.column.name);
  const taken = () => rows.filter((row) => row.take);
  const kept = sheet(() => {
    for (const row of rows) {
      settleHiding(row, seals(row.hide));
      // 묶음을 가르는 컬럼은 꼭 넣고, 값이 달라지지 않게 글자로 둔다.
      if (isWhole() && row.group) [row.take, row.type] = [true, "text"];
      if (isWhole() || seals(row.hide)) row.key = false;
    }
  });
  const { bind, follow } = kept;

  const table = folded(
    () => {
      const left = rows.length - taken().length;
      return `채워 둔 컬럼 ${count(taken().length)}개${left ? `(넣지 않음 ${count(left)}개)` : ""}와 DB 이름 보기`;
    },
    () => [
      make("p", { className: "quiet" }, "키는 줄을 구분하는 컬럼입니다. 키가 있어야 덮어쓸 수 있습니다. 넣지 않는 컬럼은 와도 버립니다."),
      make("p", { className: "quiet" }, NUMBERS_NOTE),
      groups.length ? make("p", { className: "quiet" }, `${WHOLE_NOTE} ${RENEWED_NOTE}`) : null,
      grid(["넣기", "보내는 컬럼", "이름", "타입과 키", "번호와 등급"], rows.map(drawRow)),
      make(
        "div",
        { className: "pair" },
        field("DB에서 쓸 이름(영어 소문자)", bind(make("input", { maxLength: 63, spellcheck: false }), state, "name")),
        field(ROW_ASK, bind(make("input", { maxLength: 60, placeholder: ROW_EXAMPLE }), state, "meaning")),
        field("설명(없어도 됩니다)", bind(make("input", { maxLength: 1000 }), state, "about")),
      ),
    ],
  );
  function drawRow(row) {
    const named = (text) => ({ "aria-label": `${row.column.name} ${text}` });
    const left = () => !row.take;
    const fixed = () => isWhole() && row.group;
    const hidden = () => seals(row.hide);
    return [
      bind(make("input", { type: "checkbox", ...named("넣기") }), row, "take", fixed),
      toldColumn(row.column),
      bind(make("input", { maxLength: 60, ...named("이름") }), row, "label", left),
      make(
        "div",
        { className: "stack" },
        bind(choice(TYPES, row.type, named("타입")), row, "type", () => fixed() || hidden() || left()),
        make(
          "label",
          {},
          bind(make("input", { type: "checkbox", ...named("키") }), row, "key", () => isWhole() || hidden() || left()),
          " 키",
        ),
        renewedBox(row, kept, hints.picked, isRenewable),
      ),
      make(
        "div",
        { className: "stack" },
        bind(choice(hidingFor(row.group), row.hide, named("번호")), row, "hide", left),
        bind(choice(LEVELS, row.level, named("등급")), row, "level", () => hidden() || left()),
      ),
    ];
  }

  const label = bind(make("input", { className: "given", maxLength: 60, "aria-label": "표의 이름" }), state, "label");
  follow(() => (label.size = widthOf(state.label)));
  const mode = bind(
    choice(
      Object.entries(WAYS).filter(([one]) => one !== "replace" || groups.length),
      state.mode,
      { className: "given", "aria-label": "넣는 방법" },
    ),
    state,
    "mode",
  );
  const keyText = () => taken().filter((row) => row.key).map((row) => row.label).join(", ");
  const renewedNames = () => rows.filter(isRenewed).map((row) => row.label);
  const numbers = numberQuestion(rows, kept, (row) => row.take, table.open);
  const guessed = guess.from ? make("small", { className: "guess" }, `${GUESSED[guess.from]} 다르면 바꾸세요.`) : null;
  if (guessed) follow(() => (guessed.hidden = state.whose !== guess.value));
  const whose = asking(
    "누구의 정보인가",
    bind(
      choice([
        ["", "고르세요"],
        ["nobody", NOBODY],
        ["no_column", NO_COLUMN],
        ...rows.map(({ column }) => [`column:${column.name}`, `'${column.source}' 컬럼이 누구인지 알려 줌`]),
      ]),
      state,
      "whose",
    ),
    guessed,
    guess.from ? make("small", {}, guess.why) : null,
  );
  whose.control.addEventListener("change", () => (state.isOwn = Boolean(whose.control.value)));
  const wrongWhose = () => {
    if (!state.whose) return "고르세요. 사람의 정보가 없는 것도 답입니다.";
    const personal = taken().some((row) => row.level === "L2" || row.level === "L3");
    if (state.whose === "nobody" && personal) return "개인정보로 고른 컬럼이 있습니다. 다른 답을 고르세요.";
    const [, name] = state.whose.split(":");
    const fits = !name || taken().some((row) => row.column.name === name && !seals(row.hide));
    return fits ? "" : "넣지 않거나 가리는 컬럼은 고를 수 없습니다.";
  };
  const tale = methodTale(
    { groups, mode, isWhole, isKeyed: () => Boolean(keyText()), keyText, renewedNames, openTable: table.open },
    kept,
  );
  follow(table.settle);
  kept.settle();
  return {
    isNew: true,
    parts: [
      make("p", { className: "tale" }, place, " ", label, "에 넣습니다. ", ...tale),
      modeNote(groups, isWhole, kept, state),
      whose.field,
      numbers.field,
      table.place,
    ],
    open: table.open,
    settle: kept.settle,
    // 번호를 어떻게 할지 답한 컬럼.
    hiding: () => [],
    // 여러 자료에 같은 답을 한 번에 적는다. 이미 따로 답한 것과 추측해 둔 것은 그대로 둔다.
    fillWhose(answer) {
      if (state.isOwn || guess.from) return;
      state.whose = answer;
      kept.settle();
    },
    check() {
      const wrong = [
        whose.complain(wrongWhose()),
        numbers.check(),
      ];
      const inTable = (what) => ({ focus: () => table.open(what) });
      const [why, place] = [
        [!state.label.trim(), "표의 이름을 적으세요.", label],
        [!state.name.trim(), "DB에서 쓸 이름을 적으세요.", inTable()],
        [!taken().length, "넣을 컬럼을 하나 이상 고르세요.", inTable("넣기")],
        [state.mode === "upsert" && !keyText(), "덮어쓰려면 줄을 구분하는 키를 고르세요.", inTable("키")],
      ].find(([isWrong]) => isWrong)?.slice(1) || ["", null];
      return { why, control: wrong.find(Boolean) || place };
    },
    plan() {
      const [answer, column = null] = state.whose.split(":");
      return {
        table: state.name,
        mode: state.mode,
        group_by: isWhole() ? groups : [],
        renewed: rows.filter(isRenewed).map((row) => row.column.name),
        columns: rows.map((row) => ({ name: row.column.name, column: row.take ? row.column.name : null })),
        new_table: {
          name: state.name,
          label: state.label,
          row_meaning: state.meaning,
          description: state.about,
          subject: { answer, column },
          columns: taken().map((row) => ({
            name: row.column.name,
            label: row.label,
            type: row.type,
            is_key: row.key,
            sensitivity: row.level || null,
            replacement: row.hide || null,
          })),
        },
      };
    },
  };
}

// ---------- 이미 있는 표에 넣기 ----------

function draftInto(feed, place, hints, target) {
  const known = feed.table === target.name ? feed.columns : {};
  const hiddenBefore = feed.table === target.name ? feed.hidden : [];
  const usable = target.columns.filter((c) => c.name !== "row_no");
  const groups = groupsOf(feed);
  const hasKey = usable.some((c) => c.is_key);
  const wanted = feed.mode || sentAs(feed).mode;
  const fitting = { append: true, upsert: hasKey, replace: groups.length && !hasKey };
  const modes = Object.entries(WAYS).filter(([one]) => fitting[one]);
  // 쓰던 방법을 쓸 수 없으면 다른 것을 골라 주지 않는다. 덮어쓰던 것을 더하면 같은 행이 겹친다.
  const fits = modes.some(([one]) => one === wanted);
  const state = { mode: fits ? wanted : "" };
  const inTarget = new Map(target.columns.map((c) => [c.name, c]));
  const rows = columnsOf(feed).map((column) => {
    const isNew = !Object.hasOwn(known, column.name);
    const same = usable.some((c) => c.name === column.name);
    return {
      column,
      isNew,
      // 처음 보는 컬럼은 버리지 않고 더하기를 먼저 권한다.
      into: isNew ? (same ? column.name : "+") : known[column.name] || "",
      canAdd: !same,
      label: plainName(column.source, column.name),
      type: column.type,
      level: column.sensitivity || "",
      hide: "",
      before: null,
      group: groups.includes(column.name),
      found: hints.numbers.includes(column.name),
    };
  });
  const isWhole = () => state.mode === "replace";
  const isRenewable = (row) => isWhole() && row.into && !row.group;
  const isRenewed = (row) => isRenewable(row) && hints.picked.has(row.column.name);
  // 이미 답한 컬럼의 번호는 '표'에서 바꾼다.
  const canHide = (row) => row.into && !inTarget.get(row.into)?.replacement;
  // 가리는 컬럼은 글자여야 하고, 행을 찾거나 잇는 데에 쓰는 컬럼은 가릴 수 없다.
  const canSeal = (row) => {
    const into = inTarget.get(row.into);
    return !row.group && !(into && (into.type !== "text" || into.is_key || into.is_subject || into.refers_to));
  };
  const kept = sheet(() => {
    for (const row of rows) {
      if (!canHide(row)) row.hide = "";
      settleHiding(row, row.into === "+" && seals(row.hide));
      if (row.group) row.type = "text";
    }
  });
  const { bind, follow, settle } = kept;

  const looked = rows.filter((row) => row.isNew || hints.renewed.includes(row.column.name));
  const rest = rows.filter((row) => !looked.includes(row));
  const draw = (some) =>
    grid(["보내는 컬럼", "넣을 컬럼", "번호, 새 컬럼의 타입과 등급"], some.map(drawRow));
  const table = folded(
    () => `${looked.length ? "나머지 " : ""}컬럼 ${count(rest.length)}개 보기`,
    () => [
      make("p", { className: "quiet" }, NUMBERS_NOTE),
      groups.length && !hasKey ? make("p", { className: "quiet" }, RENEWED_NOTE) : null,
      draw(rest),
    ],
  );
  function drawRow(row) {
    const named = (text) => ({ "aria-label": `${row.column.name} ${text}` });
    const into = choice(
      [
        ["", "넣지 않음"],
        ...usable.map((c) => [c.name, `${c.label} (${c.name})`]),
        ...(row.canAdd ? [["+", "새 컬럼으로 더하기"]] : []),
      ],
      row.into,
      named("넣을 컬럼"),
    );
    into.addEventListener("change", () => {
      // 번호의 답은 고른 컬럼에 한 것이다. 다른 컬럼으로 옮기지 않는다.
      [row.into, row.hide] = [into.value, ""];
      settle();
    });
    const type = bind(choice(TYPES, row.type, named("타입")), row, "type", () => row.group || seals(row.hide));
    const level = bind(choice(LEVELS, row.level, named("등급")), row, "level", () => seals(row.hide));
    const hide = bind(choice(hidingFor(row.group), row.hide, named("번호")), row, "hide");
    follow(() => {
      for (const one of hide.options) one.disabled = seals(one.value) && !canSeal(row);
    });
    const label = bind(make("input", { maxLength: 60, ...named("이름") }), row, "label");
    follow(() => {
      label.hidden = type.hidden = level.hidden = row.into !== "+";
      hide.hidden = !canHide(row);
    });
    return [
      toldColumn(row.column),
      make(
        "div",
        {},
        make("div", { className: "stack" }, into, label),
        row.isNew ? make("span", { className: "warned" }, "처음 보는 컬럼입니다") : null,
        row.found ? make("span", { className: "warned" }, "주민등록번호나 카드번호 같은 모양이 있습니다") : null,
        hiddenBefore.includes(row.column.name)
          ? make("span", { className: "quiet" }, "숨긴 컬럼에 넣던 것입니다. 그대로 두면, 되살렸을 때 다시 들어갑니다.")
          : null,
      ),
      make("div", { className: "stack" }, hide, type, level, renewedBox(row, kept, hints.picked, isRenewable)),
    ];
  }

  const openTable = (what, column) => goTo(shownRows, what, column) || table.open(what, column);
  const shownRows = make("div", {}, looked.length ? draw(looked) : "");
  const mode = bind(
    choice(fits ? modes : [["", "고르세요"], ...modes], state.mode, { className: "given", "aria-label": "넣는 방법" }),
    state,
    "mode",
  );
  const numbers = numberQuestion(rows, kept, canHide, openTable, canSeal);
  const tale = methodTale(
    {
      groups,
      mode,
      isWhole,
      // 키는 표에 이미 정해져 있다.
      isKeyed: () => hasKey,
      keyText: () => null,
      renewedNames: () => rows.filter(isRenewed).map((row) => row.column.name),
      openTable,
    },
    kept,
  );
  follow(table.settle);
  settle();
  // 멈춘 까닭 없이 바꾸러 왔으면 처음부터 펼쳐 둔다.
  if (!looked.length && !hints.numbers.length) table.open();
  return {
    isNew: false,
    parts: [
      make("p", { className: "tale" }, place, "에 넣습니다. ", ...tale),
      fitting.replace ? make("p", { className: "quiet" }, WHOLE_NOTE) : null,
      modeNote(hasKey ? [] : groups, isWhole, kept, state),
      hints.renewed.length && groups.length && !hasKey
        ? make(
            "p",
            { className: "notice" },
            `멈춘 조각에서 찾은 컬럼을 '${RENEWED}'으로 골라 두었습니다(${hints.renewed.join(", ")}). 맞지 않는 것은 빼고 '이대로 받기'를 누르세요.`,
          )
        : null,
      numbers.field,
      shownRows,
      rest.length ? table.place : null,
    ],
    open: table.open,
    settle,
    hiding: () => rows.filter((row) => row.hide && row.into !== "+").map((row) => [row.into, row.hide]),
    fillWhose() {},
    check() {
      const wrong = numbers.check();
      const unnamed = rows.find((row) => row.into === "+" && !row.label.trim());
      const [why, place] = [
        [!state.mode, "넣는 방법을 고르세요.", mode],
        [unnamed, "더하는 컬럼의 이름을 적으세요.", { focus: () => openTable("이름", unnamed.column.name) }],
      ].find(([isWrong]) => isWrong)?.slice(1) || ["", null];
      return { why, control: wrong || place };
    },
    plan() {
      return {
        table: target.name,
        mode: state.mode,
        group_by: isWhole() ? groups : [],
        renewed: rows.filter(isRenewed).map((row) => row.column.name),
        add: rows
          .filter((row) => row.into === "+")
          .map((row) => ({
            name: row.column.name,
            label: row.label,
            type: row.type,
            sensitivity: row.level || null,
            replacement: row.hide || null,
          })),
        columns: rows.map((row) => ({
          name: row.column.name,
          column: row.into === "+" ? row.column.name : row.into || null,
          replacement: row.into === "+" ? null : row.hide || null,
        })),
      };
    },
  };
}

// ---------- 화면 ----------

// 자료 하나의 문장과, 답이 빈 칸.
async function draftOf(feed, tables, found) {
  const numbers = [...new Set([...found.numbers, ...((feed.proposal && feed.proposal.numbers) || [])])];
  // 넣을 표를 바꿔 보아도, 고르거나 뺀 것이 남는다.
  const hints = { numbers, renewed: found.renewed, picked: new Set([...feed.renewed, ...found.renewed]) };
  const body = make("div", {});
  const wrong = make("p", { className: "notice bad", hidden: true });
  const one = { feed, draft: null, place: make("div", {}, wrong, body), onDraw() {} };
  // 다른 표를 골라 보고 돌아와도 적은 것이 남는다.
  const drafts = new Map();
  const draw = async (table) => {
    if (!drafts.has(table)) drafts.set(table, await draftFor(table));
    one.draft = drafts.get(table);
    // 달라지는 컬럼은 함께 쓰므로, 그 사이에 바뀐 것을 보인다.
    one.draft.settle();
    one.complain("");
    body.replaceChildren(...one.draft.parts.filter((part) => part !== null));
    one.onDraw();
  };
  const draftFor = async (table) => {
    const place = choice(
      [["", "새 표"], ...tables.map((t) => [t.name, `이미 있는 표 '${t.label}'`])],
      table,
      { className: "given", "aria-label": "넣을 표" },
    );
    place.addEventListener(
      "change",
      action(() => {
        const wanted = place.value;
        // 표를 읽지 못하면 지금 보이는 것이 그대로 남는다.
        place.value = table;
        return draw(wanted);
      }),
    );
    const target = table ? (await call(`/v1/tables/${encodeURIComponent(table)}`)).data : null;
    return target ? draftInto(feed, place, hints, target) : draftNew(feed, place, hints);
  };
  one.complain = (text) => {
    wrong.textContent = text;
    wrong.hidden = !text;
  };
  // 넣던 표가 없으면, 같은 이름의 표가 있는지 보고 먼저 권한다.
  const usable = [feed.table, feed.target].find((name) => tables.some((table) => table.name === name));
  await draw(usable || "");
  return one;
}

// `found`는 멈춘 조각을 보고 왔을 때, 그 조각에서 찾은 것이다.
async function showDecide(feeds, found = { numbers: [], renewed: [] }) {
  const tables = (await call("/v1/tables")).data.tables.filter((table) => table.accepts_files);
  const title = make("h1", {});
  const send = make("button", { type: "submit", className: "main" });
  const drafts = [];
  const chosen = () => drafts.filter((one) => one.take.checked);
  const settle = () => {
    const some = chosen();
    const isNew = some.every((one) => one.draft.isNew);
    for (const one of drafts) one.place.hidden = !one.take.checked;
    title.textContent =
      drafts.length === 1
        ? `${drafts[0].feed.dataset} 넣을 곳 정하기`
        : `처음 온 자료 ${count(drafts.length)}가지 넣을 곳 정하기`;
    if (drafts.length === 1) send.textContent = isNew ? "표를 만들고 받기" : "이대로 받기";
    else send.textContent = isNew ? `표 ${count(some.length)}개를 만들고 받기` : `자료 ${count(some.length)}가지 받기`;
    send.disabled = !some.length;
  };
  for (const one of await Promise.all(feeds.map((feed) => draftOf(feed, tables, found)))) {
    one.take = make("input", { type: "checkbox", checked: true, onchange: settle });
    one.onDraw = settle;
    drafts.push(one);
  }
  settle();

  const confirm = action(async () => {
    const some = chosen();
    let first = null;
    for (const one of some) {
      const { control, why } = one.draft.check();
      one.complain(why);
      first ||= control;
    }
    if (first) {
      if (some.length > 1) tell("아직 답하지 않은 것이 있습니다. 답하거나, 그 자료의 체크를 풀고 나머지만 받으세요.", true);
      return first.focus();
    }
    const clash = clashIn(some);
    if (clash) {
      clash.one.complain(clash.why);
      clash.one.place.scrollIntoView({ block: "start" });
      return tell("서로 맞지 않는 자료가 있어 아무것도 바꾸지 않았습니다.", true);
    }
    try {
      await call("/v1/feeds/confirm", { feeds: some.map((one) => seenAs(one.feed, one.draft.plan())) });
    } catch (error) {
      const at = error instanceof ApiError && /^feeds\[(\d+)\]/.exec(error.where || "");
      if (!at) throw error;
      const one = some[Number(at[1])];
      one.complain(`${error.message} ${error.whatToDo}`);
      one.draft.open();
      one.place.scrollIntoView({ block: "start" });
      return tell(some.length > 1 ? `'${one.feed.dataset}' 때문에 아무것도 바꾸지 않았습니다.` : "아무것도 바꾸지 않았습니다.", true);
    }
    await showFeeds();
    tell("정했습니다. 프로그램이 다시 보내면 들어갑니다.");
  });

  // 여럿 가운데 하나를 치워도 나머지에 적은 것은 남는다.
  const dismiss = (one, block) => async () => {
    await call(`/v1/feeds/${one.feed.feed_id}/dismiss`, {});
    drafts.splice(drafts.indexOf(one), 1);
    block.remove();
    if (drafts.length) settle();
    else await showFeeds();
    tell("치웠습니다. 프로그램이 다시 보내면 다시 묻습니다.");
  };
  const listed = (one) => {
    const { dataset } = one.feed;
    const block = make("section", { className: "each", role: "group", "aria-label": dataset });
    block.append(
      make(
        "div",
        { className: "run-head" },
        make("h2", {}, make("label", {}, one.take, ` ${dataset}`)),
        button("치우기", dismiss(one, block), { className: "link" }),
      ),
      one.place,
    );
    return block;
  };
  const [only] = drafts;
  const alone = drafts.length === 1;
  frame(
    showFeeds,
    make("p", {}, button("프로그램 자료로 돌아가기", showFeeds, { className: "link" })),
    make(
      "form",
      { className: "turn-band", noValidate: true, onsubmit: confirm },
      title,
      make(
        "p",
        {},
        `${only.feed.service} 프로그램이 보냅니다. 표시한 값은 보내온 자료를 보고 채웠습니다. 다르면 눌러서 바꾸세요.`,
      ),
      drafts.filter((one) => one.draft.isNew).length > 1 ? sameWhose(drafts) : null,
      ...drafts.map((one) => (alone ? one.place : listed(one))),
      make(
        "div",
        { className: "actions" },
        send,
        alone && only.feed.proposal ? button("치우기", () => dismissFeed(only.feed)) : null,
      ),
    ),
  );
}

// 함께 확정하는 자료끼리 맞지 않는 것. 같은 표나 컬럼을 둘이 만들거나, 같은 컬럼의 번호에 다르게 답한 것이다.
function clashIn(some) {
  const made = new Map();
  const hidden = new Map();
  for (const one of some) {
    const { table, new_table, add = [] } = one.draft.plan();
    if (new_table && made.has(table)) {
      const why =
        `'${made.get(table)}'에서도 같은 이름의 표(${table})를 만듭니다. 한 표에 함께 넣으려면 이 자료의 체크를 풀고 ` +
        "나머지를 먼저 받은 뒤에, 여기서 그 표를 고르세요. 따로 넣으려면 DB에서 쓸 이름을 바꾸세요.";
      return { one, why };
    }
    if (new_table) made.set(table, one.feed.dataset);
    for (const { name } of add) {
      const key = JSON.stringify([table, name]);
      if (made.has(key)) {
        const why =
          `'${made.get(key)}'에서도 같은 표에 '${name}' 컬럼을 더합니다. 이 자료의 체크를 풀고 나머지를 먼저 받은 뒤에, ` +
          "여기서 그 컬럼을 고르세요.";
        return { one, why };
      }
      made.set(key, one.feed.dataset);
    }
    for (const [column, hide] of one.draft.hiding()) {
      const key = JSON.stringify([table, column]);
      const [other, before] = hidden.get(key) || [one.feed.dataset, hide];
      if (before !== hide) {
        const why = `'${other}'에서는 같은 표의 '${column}' 컬럼에 든 번호를 다르게 정했습니다. 같은 답을 고르세요.`;
        return { one, why };
      }
      hidden.set(key, [other, before]);
    }
  }
  return null;
}

function sameWhose(drafts) {
  const answer = choice([
    ["", "자료마다 따로 고르기"],
    ["nobody", `모두 ${NOBODY}`],
    ["no_column", `모두 ${NO_COLUMN}`],
  ]);
  answer.addEventListener("change", () => {
    for (const one of drafts) one.draft.fillWhose(answer.value);
  });
  return field("누구의 정보인지 한 번에 답하기", answer);
}
