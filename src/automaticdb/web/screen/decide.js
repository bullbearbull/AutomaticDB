"use strict";

// 프로그램이 보낸 자료를 어디에 어떻게 넣을지 정하는 화면.
// 미리 채운 것은 문장으로 보이고 문장 속에서 고친다. 칸은 사람이 답해야 하는 것에만 연다.

// 새로 낼 때 접수번호 같은 것이 모든 행에서 달라지면, 한 줄만 고쳐도 모두 지워지는 것으로 센다.
const RENEWED = T.decide.renewed;
const RENEWED_NOTE = T.decide.renewedNote;
const NUMBERS_NOTE = T.decide.numbersNote;

// 통째로 바꾸는 것은 보내는 쪽이 그렇게 보낸 자료에서만 고른다. 바뀐 행만 보내는 자료이면 나머지가 지워진다.
const sentAs = (feed) => feed.proposal || feed.sent || { mode: feed.mode || "append", keys: [] };
const groupsOf = (feed) => (sentAs(feed).mode === "replace" ? sentAs(feed).keys : []);
// 묶음을 가르는 컬럼의 값은 가릴 수 없다.
const hidingFor = (group) => [["", T.word.unanswered], ...HIDING.filter(([one]) => !group || !seals(one))];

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

// 사람보다 먼저 채워 둔 것. 앞에 정한 컬럼에는 없다.
function filledOf(column) {
  const filled = column.filled || {};
  return {
    label: plainName(filled.label || column.source, column.name),
    type: filled.type || column.type,
    level: filled.sensitivity || column.sensitivity || "",
    hide: filled.replacement || "",
    description: filled.description || "",
    unit: filled.unit || null,
    from: filled.from || {},
  };
}

// 채워 둔 값의 출처. 사람이 고친 값에는 없다. 번호를 어떻게 할지 바꾸면 등급도 사람이 정한 것이다.
function sourceOf(row, what) {
  const { filled } = row;
  const isSame = what === "level" && seals(row.hide) ? row.hide === filled.hide : row[what] === filled[what];
  return (isSame && filled.from[{ level: "sensitivity", hide: "replacement" }[what] || what]) || "person";
}

// 새 컬럼으로 만들 때 서버에 보낼 것.
const columnToAdd = (row) => ({
  name: row.column.name,
  label: row.label,
  description: row.filled.description,
  unit: row.filled.unit,
  type: row.type,
  sensitivity: row.level || null,
  replacement: row.hide || null,
  judged_by: sourceOf(row, "level"),
});

// 채워 둔 값 아래에, 그것이 어디서 왔는지 적는다. 받은 그대로인 이름과 글자 타입에는 적지 않는다.
function sourceNote(row, what, { follow }, isShown = () => true) {
  const note = make("span", { className: "quiet" });
  follow(() => {
    const isPlain = {
      label: row.filled.label === plainName(row.column.source, row.column.name),
      type: row.filled.type === "text",
    }[what];
    const source = sourceOf(row, what);
    note.hidden = !isShown() || !row[what] || source === "person" || (source === "sender" && isPlain);
    note.textContent = note.hidden ? "" : T.decide.sources[source];
  });
  return note;
}

// 먼저 올려 둔 보호를 문장으로 보인다. 누르면 표에서 그 칸으로 간다.
function protectionTale(rows, { follow }, openTable) {
  const say = (what, tale, isIt) => {
    const names = make("span", {});
    const go = () => openTable(what, rows.find(isIt).column.name);
    const place = make("p", {}, names, " ", make("button", { type: "button", className: "link", onclick: go }, T.word.change));
    follow(() => {
      const some = rows.filter(isIt);
      place.hidden = !some.length;
      names.textContent = tale(
        some.map((row) => T.decide.withSource(row.label, T.decide.sources[sourceOf(row, "level")])).join(", "),
      );
    });
    return place;
  };
  const isNew = (row) => row.take || row.into === "+";
  return [
    say(T.word.level, T.feeds.personal, (row) => isNew(row) && isPersonal(row.level) && !seals(row.hide)),
    say(T.word.number, T.feeds.masked, (row) => isNew(row) && seals(row.hide)),
  ];
}

// 화면을 연 뒤에 AI가 지은 이름과 올린 등급을, 사람이 고치지 않은 칸에만 채운다.
function refill(rows) {
  for (const row of rows) {
    const before = row.filled;
    row.filled = filledOf(row.column);
    if (row.label === before.label) row.label = row.filled.label;
    // 번호를 가리기로 했으면, 되돌릴 때 쓸 등급을 고친다.
    if (row.before) {
      if (row.before[1] === before.level) row.before[1] = row.filled.level;
    } else if (row.level === before.level) row.level = row.filled.level;
  }
}

// 그 사이에 채워진 것을 옮겨 적는다. 값이나 모양이 달라진 것은 확정할 때 서버가 가려낸다.
function takeNames(feed, now) {
  Object.assign(feed.guess, now.guess);
  const filled = new Map((now.proposal?.columns || []).map((column) => [column.name, column.filled]));
  for (const column of feed.proposal?.columns || []) {
    const { label, sensitivity, from } = filled.get(column.name) || {};
    if (column.filled && from) Object.assign(column.filled, { label, sensitivity, from });
  }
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

// 번호로 보이는 값이 나왔고, 자릿수가 고르지 않은 금액에서 우연히 나온 것으로도 보이지 않는다.
const isLikely = (row) => row.found && row.column.seen?.number !== "amount";

// 프로그램이 까닭을 적은 컬럼과 적지 않은 컬럼을 따로 묻는다. 까닭을 보고 한 답이 다른 컬럼에 가지 않게 한다.
// 까닭과 달리 번호로 보이는 값이 나온 컬럼도 따로 물어, 여러 자료에 한 번에 하는 답이 가지 않게 한다.
function numberQuestions(rows, kept, isAsked, openTable, canSeal = (row) => !row.group) {
  // 가리기로 먼저 골라 둔 컬럼은 묻지 않는다.
  const isFilled = (row) => seals(row.hide) && sourceOf(row, "hide") !== "person";
  const askedAmong = (some) => () => some.filter((row) => isAsked(row) && !isFilled(row));
  const explained = askedAmong(rows.filter((row) => row.reason && (row.found || row.isNew) && !isLikely(row)));
  const doubted = askedAmong(rows.filter((row) => row.reason && isLikely(row)));
  const found = askedAmong(rows.filter((row) => row.found && !row.reason));
  const all = [doubted, explained, found].map((asked) => numberQuestion(asked, kept, openTable, canSeal));
  return {
    explained,
    doubted,
    fields: all.map((one) => one.field),
    check: () => all.map((one) => one.check()).find(Boolean) || null,
  };
}

// 번호의 모양이 나온 컬럼을 한데 묻는다. 컬럼마다 다르게 정하려면 아래의 표에서 한다.
function numberQuestion(asked, { settle, follow }, openTable, canSeal) {
  // 프로그램이 부르는 이름만으로는 무엇인지 알기 어렵다.
  const nameIn = ({ column, filled }) =>
    filled.label === column.name ? column.name : T.named(filled.label, column.name);
  const names = make("span", {});
  const likely = make("small", { className: "warned" });
  const reasons = make("small", { className: "lines" });
  const amounts = make("small", {});
  const answer = choice([
    ["", T.word.pick],
    ["inside", T.decide.numbersMask],
    ["keep", T.decide.numbersKeep],
    ["each", T.decide.numbersEach],
  ]);
  const question = asking(
    names,
    answer,
    likely,
    reasons,
    amounts,
    make("small", {}, T.decide.numbersHelp),
  );
  answer.addEventListener("change", () => {
    if (answer.value === "each") return openTable(T.word.number, asked()[0].column.name);
    for (const row of asked()) row.hide = answer.value;
    settle();
  });
  follow(() => {
    const now = asked();
    const answers = new Set(now.map((row) => row.hide));
    const [one] = answers;
    question.field.hidden = !now.length;
    names.textContent = T.decide.numbersIn(now.map(nameIn).join(", "));
    const seen = now.filter(isLikely).map(nameIn);
    likely.hidden = !seen.length;
    likely.textContent = T.decide.numbersFound(seen.join(", "));
    const told = reasonsFor(now.map((row) => [row.filled.label, row.reason]));
    reasons.hidden = !told.length;
    reasons.textContent = told.join("\n");
    // 금액으로 보이거나 까닭이 있어도 답을 먼저 고르지 않는다. 사람의 번호가 섞인 것은 가려내지 못한다.
    const looksAmount = now.filter((row) => row.column.seen?.number === "amount").map(nameIn);
    amounts.hidden = !looksAmount.length;
    amounts.textContent = T.decide.looksAmount(looksAmount.join(", "));
    answer.value = answers.size === 1 && ["", "inside", "keep"].includes(one) ? one : "each";
    answer.options[1].disabled = now.some((row) => !canSeal(row));
    // 답하고 나면 답하라는 말을 지운다.
    if (now.every((row) => row.hide)) question.complain("");
  });
  return {
    field: question.field,
    check() {
      const left = asked().find((row) => !row.hide);
      return question.complain(left ? T.decide.askNumber(nameIn(left)) : "");
    },
  };
}

function toldColumn(column) {
  const { description, unit } = filledOf(column);
  return make(
    "div",
    { className: "looks" },
    make("strong", {}, column.name),
    column.source === column.name ? null : make("span", { className: "quiet" }, column.source),
    // 표에 함께 적힐 설명이다.
    description || unit ? make("span", { className: "quiet" }, T.decide.aboutColumn(description, unit)) : null,
    column.pii_types.length
      ? make("span", { className: "warned" }, T.decide.markedAs(column.pii_types.join(", ")))
      : null,
  );
}

function renewedBox(row, { settle, follow }, picked, isUsed) {
  const box = make("input", { type: "checkbox", "aria-label": T.aria(row.column.name, RENEWED) });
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
  const isIt = (name) => (column === null ? name.endsWith(T.aria("", what)) : name === T.aria(column, what));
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
function methodTale({ groupText, mode, isWhole, isKeyed, keyText, renewedNames, openTable }, { follow }) {
  const before = make("span", {});
  const key = make("button", { type: "button", className: "given", onclick: () => openTable(T.word.key) });
  const [keyBefore, keyAfter] = [make("span", {}), make("span", {})];
  const keyPart = make("span", {}, keyBefore, key, keyAfter);
  const renewed = make("button", { type: "button", className: "given", onclick: () => openTable(RENEWED) });
  const renewedPart = make("span", {}, T.decide.renewedIs[0], renewed, T.decide.renewedIs[1]);
  follow(() => {
    const keys = keyText();
    keyPart.hidden = isWhole() || keys === null;
    before.hidden = !keyPart.hidden;
    key.textContent = keys || T.decide.noKey;
    [keyBefore.textContent, keyAfter.textContent] = keys ? T.decide.perKey : T.decide.perNothing;
    before.textContent = isWhole() ? T.decide.groupAgain(groupText()) : T.decide.again(isKeyed());
    const skips = [...mode.options].find((option) => option.value === "append");
    if (skips) skips.textContent = isKeyed() ? WAYS.append : T.decide.addAgain;
    renewedPart.hidden = !isWhole();
    renewed.textContent = renewedNames().join(", ") || T.decide.noRenewed;
  });
  // 마침표만 다음 줄로 넘어가지 않게 묶는다.
  return [keyPart, before, make("span", { className: "keep" }, mode, "."), renewedPart];
}

const WAYS = T.decide.ways;
const WHOLE_NOTE = T.decide.wholeNote;

function modeNote(groups, isWhole, { follow }, state) {
  const note = make("p", { className: "notice" }, T.decide.appendNote);
  follow(() => (note.hidden = !groups.length || isWhole() || !state.mode));
  return note;
}

// ---------- 새 표로 만들기 ----------

function draftNew(feed, place, hints) {
  const sent = sentAs(feed);
  const groups = groupsOf(feed);
  const { label: told, row_meaning = "", description = "", reasons } = feed.described;
  const tableLabel = () => plainName(told || feed.guess.label || feed.dataset, feed.target);
  const state = {
    label: tableLabel(),
    name: feed.target,
    meaning: row_meaning,
    // 프로그램도 사람도 적지 않았으면 AI가 지은 것이나 키를 따라 채운다.
    isOwnMeaning: Boolean(row_meaning),
    about: description,
    mode: sent.mode,
  };
  const rows = columnsOf(feed).map((column) => {
    const filled = filledOf(column);
    return {
      column,
      filled,
      isNew: true,
      reason: own(reasons, column.name) || "",
      take: true,
      label: filled.label,
      type: filled.type,
      key: !groups.length && (sent.keys || []).includes(column.name),
      level: filled.level,
      hide: filled.hide,
      before: null,
      group: groups.includes(column.name),
      found: hints.numbers.includes(column.name),
    };
  });
  const isWhole = () => state.mode === "replace";
  const isRenewable = (row) => isWhole() && row.take && !row.group;
  const isRenewed = (row) => isRenewable(row) && hints.picked.has(row.column.name);
  const taken = () => rows.filter((row) => row.take);
  const keyText = () => taken().filter((row) => row.key).map((row) => row.label).join(", ");
  const kept = sheet(() => {
    for (const row of rows) {
      settleHiding(row, seals(row.hide));
      // 묶음을 가르는 컬럼은 꼭 넣고, 값이 달라지지 않게 글자로 둔다.
      if (isWhole() && row.group) [row.take, row.type] = [true, "text"];
      if (isWhole() || seals(row.hide)) row.key = false;
    }
    if (state.isOwnMeaning) return;
    state.meaning = feed.guess.row_meaning || (keyText() && T.decide.rowPer(keyText()));
    // 긴 이름은 저장할 수 없다.
    if ([...state.meaning].length > 60) state.meaning = "";
  });
  const { bind, follow } = kept;
  const ownMeaning = () => (state.isOwnMeaning = true);

  const table = folded(
    () => {
      const left = rows.length - taken().length;
      return T.decide.columns(taken().length, left);
    },
    () => [
      make("p", { className: "quiet" }, T.decide.keyAbout),
      make("p", { className: "quiet" }, NUMBERS_NOTE),
      groups.length ? make("p", { className: "quiet" }, `${WHOLE_NOTE} ${RENEWED_NOTE}`) : null,
      grid([T.word.save, T.decide.fromProgram, T.word.name, T.imports.typeAndKey, T.imports.numberAndLevel], rows.map(drawRow)),
      make(
        "div",
        { className: "pair" },
        field(T.imports.tableDbName, bind(make("input", { maxLength: 63, spellcheck: false }), state, "name")),
        field(T.rowUnitAsk, bind(make("input", { maxLength: 60, placeholder: T.rowUnitExample, oninput: ownMeaning }), state, "meaning")),
        field(T.imports.optionalAbout, bind(make("input", { maxLength: 1000 }), state, "about")),
      ),
    ],
  );
  function drawRow(row) {
    const named = (text) => ({ "aria-label": T.aria(row.column.name, text) });
    const left = () => !row.take;
    const fixed = () => isWhole() && row.group;
    const hidden = () => seals(row.hide);
    return [
      bind(make("input", { type: "checkbox", ...named(T.word.save) }), row, "take", fixed),
      toldColumn(row.column),
      make(
        "div",
        { className: "stack" },
        bind(make("input", { maxLength: 60, ...named(T.word.name) }), row, "label", left),
        sourceNote(row, "label", kept),
      ),
      make(
        "div",
        { className: "stack" },
        bind(choice(TYPES, row.type, named(T.word.type)), row, "type", () => fixed() || hidden() || left()),
        sourceNote(row, "type", kept, () => !hidden()),
        make(
          "label",
          {},
          bind(make("input", { type: "checkbox", ...named(T.word.key) }), row, "key", () => isWhole() || hidden() || left()),
          ` ${T.word.key}`,
        ),
        renewedBox(row, kept, hints.picked, isRenewable),
      ),
      make(
        "div",
        { className: "stack" },
        bind(choice(hidingFor(row.group), row.hide, named(T.word.number)), row, "hide", left),
        bind(choice(LEVELS, row.level, named(T.word.level)), row, "level", () => hidden() || left()),
        sourceNote(row, "level", kept),
      ),
    ];
  }

  const label = bind(make("input", { className: "given", maxLength: 60, "aria-label": T.imports.tableName }), state, "label");
  follow(() => (label.size = widthOf(state.label)));
  let given = state.label;
  const byAi = make("p", { className: "quiet" });
  follow(() => {
    const isNamed = !told && Boolean(feed.guess.label) && state.label === tableLabel();
    const unit = !state.isOwnMeaning && feed.guess.row_meaning ? state.meaning : "";
    byAi.hidden = !isNamed && !unit;
    byAi.textContent = byAi.hidden ? "" : T.decide.tableByAi(isNamed, unit);
  });
  const mode = bind(
    choice(
      Object.entries(WAYS).filter(([one]) => one !== "replace" || groups.length),
      state.mode,
      { className: "given", "aria-label": T.decide.mode },
    ),
    state,
    "mode",
  );
  const renewedNames = () => rows.filter(isRenewed).map((row) => row.label);
  const groupText = () => rows.filter((row) => row.group).map((row) => row.label).join(", ");
  const numbers = numberQuestions(rows, kept, (row) => row.take, table.open);
  const tale = methodTale(
    { groupText, mode, isWhole, isKeyed: () => Boolean(keyText()), keyText, renewedNames, openTable: table.open },
    kept,
  );
  follow(table.settle);
  kept.settle();
  return {
    isNew: true,
    parts: [
      make("p", { className: "tale" }, T.decide.saveTo[0], place, " ", label, T.decide.saveTo[1], ...tale),
      byAi,
      modeNote(groups, isWhole, kept, state),
      ...protectionTale(rows, kept, table.open),
      ...numbers.fields,
      table.place,
    ],
    open: table.open,
    settle: kept.settle,
    refill() {
      refill(rows);
      if (state.label === given) state.label = tableLabel();
      given = tableLabel();
      kept.settle();
    },
    explained: numbers.explained,
    doubted: numbers.doubted,
    // 번호를 어떻게 할지 답한 컬럼.
    hiding: () => [],
    check() {
      const wrong = numbers.check();
      const inTable = (what) => ({ focus: () => table.open(what) });
      const [why, place] = [
        [!state.label.trim(), T.decide.needLabel, label],
        [!state.name.trim(), T.decide.needName, inTable()],
        [!taken().length, T.decide.needColumns, inTable(T.word.save)],
        [state.mode === "upsert" && !keyText(), T.decide.needKey, inTable(T.word.key)],
      ].find(([isWrong]) => isWrong)?.slice(1) || ["", null];
      return { why, control: wrong || place };
    },
    plan() {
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
          columns: taken().map((row) => ({ ...columnToAdd(row), is_key: row.key })),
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
    const filled = filledOf(column);
    return {
      column,
      filled,
      isNew,
      reason: own(feed.described.reasons, column.name) || "",
      // 처음 보는 컬럼은 버리지 않고 더하기를 먼저 권한다.
      into: isNew ? (same ? column.name : "+") : known[column.name] || "",
      canAdd: !same,
      label: filled.label,
      type: filled.type,
      level: filled.level,
      // 이미 있는 컬럼의 번호를 어떻게 할지는 먼저 고르지 않는다.
      hide: isNew && !same ? filled.hide : "",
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
    grid([T.decide.fromProgram, T.decide.toColumn, T.decide.ofNewColumn], some.map(drawRow));
  const table = folded(
    () => looked.length ? T.decide.columnsLeft(rest.length) : T.decide.columnsAll(rest.length),
    () => [
      make("p", { className: "quiet" }, NUMBERS_NOTE),
      groups.length && !hasKey ? make("p", { className: "quiet" }, RENEWED_NOTE) : null,
      draw(rest),
    ],
  );
  function drawRow(row) {
    const named = (text) => ({ "aria-label": T.aria(row.column.name, text) });
    const into = choice(
      [
        ["", T.word.notSaved],
        ...usable.map((c) => [c.name, T.named(c.label, c.name)]),
        ...(row.canAdd ? [["+", T.imports.addColumn]] : []),
      ],
      row.into,
      named(T.decide.toColumn),
    );
    into.addEventListener("change", () => {
      // 번호의 답은 고른 컬럼에 한 것이다. 다른 컬럼으로 옮기지 않는다.
      [row.into, row.hide] = [into.value, into.value === "+" ? row.filled.hide : ""];
      settle();
    });
    const type = bind(choice(TYPES, row.type, named(T.word.type)), row, "type", () => row.group || seals(row.hide));
    const level = bind(choice(LEVELS, row.level, named(T.word.level)), row, "level", () => seals(row.hide));
    const hide = bind(choice(hidingFor(row.group), row.hide, named(T.word.number)), row, "hide");
    follow(() => {
      for (const one of hide.options) one.disabled = seals(one.value) && !canSeal(row);
    });
    const label = bind(make("input", { maxLength: 60, ...named(T.word.name) }), row, "label");
    const isAdded = () => row.into === "+";
    follow(() => {
      label.hidden = type.hidden = level.hidden = !isAdded();
      hide.hidden = !canHide(row);
    });
    return [
      toldColumn(row.column),
      make(
        "div",
        {},
        make("div", { className: "stack" }, into, label, sourceNote(row, "label", kept, isAdded)),
        row.isNew ? make("span", { className: "warned" }, T.imports.firstSeen) : null,
        row.found ? make("span", { className: "warned" }, T.decide.looksNumber) : null,
        hiddenBefore.includes(row.column.name)
          ? make("span", { className: "quiet" }, T.decide.toHidden)
          : null,
      ),
      make(
        "div",
        { className: "stack" },
        hide,
        type,
        sourceNote(row, "type", kept, () => isAdded() && !seals(row.hide)),
        level,
        sourceNote(row, "level", kept, isAdded),
        renewedBox(row, kept, hints.picked, isRenewable),
      ),
    ];
  }

  const openTable = (what, column) => goTo(shownRows, what, column) || table.open(what, column);
  const shownRows = make("div", {}, looked.length ? draw(looked) : "");
  const mode = bind(
    choice(fits ? modes : [["", T.word.pick], ...modes], state.mode, { className: "given", "aria-label": T.decide.mode }),
    state,
    "mode",
  );
  const numbers = numberQuestions(rows, kept, canHide, openTable, canSeal);
  const tale = methodTale(
    {
      groupText: () => groups.join(", "),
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
      make("p", { className: "tale" }, T.decide.saveTo[0], place, T.decide.saveTo[1], ...tale),
      fitting.replace ? make("p", { className: "quiet" }, WHOLE_NOTE) : null,
      modeNote(hasKey ? [] : groups, isWhole, kept, state),
      hints.renewed.length && groups.length && !hasKey
        ? make(
            "p",
            { className: "notice" },
            T.decide.renewedPicked(hints.renewed.join(", "), T.decide.go),
          )
        : null,
      ...protectionTale(rows, kept, openTable),
      ...numbers.fields,
      shownRows,
      rest.length ? table.place : null,
    ],
    open: table.open,
    settle,
    refill() {
      refill(rows);
      settle();
    },
    explained: numbers.explained,
    doubted: numbers.doubted,
    hiding: () => rows.filter((row) => row.hide && row.into !== "+").map((row) => [row.into, row.hide]),
    check() {
      const wrong = numbers.check();
      const unnamed = rows.find((row) => row.into === "+" && !row.label.trim());
      const [why, place] = [
        [!state.mode, T.decide.needMode, mode],
        [unnamed, T.decide.needColumnName, { focus: () => openTable(T.word.name, unnamed.column.name) }],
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
          .map(columnToAdd),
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
  // 프로그램이 알린 것은 처음 정할 때만 따른다. 정한 뒤에는 사람이 고른 것이 남는다.
  const first = feed.table ? [] : feed.described.renewed || [];
  const hints = { numbers, renewed: found.renewed, picked: new Set([...feed.renewed, ...found.renewed, ...first]) };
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
      [["", T.decide.newTable], ...tables.map((t) => [t.name, T.decide.oldTable(t.label)])],
      table,
      { className: "given", "aria-label": T.decide.table },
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
  one.refill = (now) => {
    takeNames(feed, now);
    for (const draft of drafts.values()) draft.refill();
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

// `found`는 멈춘 조각을 보고 왔을 때, 그 조각에서 찾은 것이다. `isSure`이면 채워 둔 대로 바로 확정하고,
// 사람이 보아야 할 것이 남았을 때만 화면을 연다.
async function showDecide(feeds, found = { numbers: [], renewed: [] }, isSure = false) {
  const tables = (await call("/v1/tables")).data.tables.filter((table) => table.accepts_files);
  const title = make("h1", {});
  const send = make("button", { type: "submit", className: "main" });
  const drafts = [];
  const chosen = () => drafts.filter((one) => one.take.checked);
  const settle = () => {
    const some = chosen();
    const isNew = some.every((one) => one.draft.isNew);
    for (const one of drafts) {
      one.place.hidden = !one.take.checked;
      const name = nameOf(one.feed);
      one.name.textContent = name;
      one.block.setAttribute("aria-label", name);
      // 이름을 따로 붙였으면 프로그램이 부르는 이름도 보인다.
      one.sent.hidden = name === one.feed.dataset;
    }
    title.textContent =
      drafts.length === 1
        ? T.decide.title(nameOf(drafts[0].feed))
        : T.decide.titleMany(drafts.length);
    if (drafts.length === 1) send.textContent = isNew ? T.decide.goNew : T.decide.go;
    else send.textContent = isNew ? T.decide.goManyNew(some.length) : T.decide.goMany(some.length);
    send.disabled = !some.length;
  };
  for (const one of await Promise.all(feeds.map((feed) => draftOf(feed, tables, found)))) {
    one.take = make("input", { type: "checkbox", checked: true, onchange: settle });
    one.name = make("span", {});
    one.sent = make("span", { className: "quiet" }, one.feed.dataset);
    one.block = make("section", { className: "each", role: "group" });
    one.onDraw = settle;
    drafts.push(one);
  }
  settle();

  const confirm = async () => {
    const some = chosen();
    let first = null;
    for (const one of some) {
      const { control, why } = one.draft.check();
      one.complain(why);
      first ||= control;
    }
    if (first) {
      if (some.length > 1) tell(T.decide.needAnswers, true);
      return first.focus();
    }
    const clash = clashIn(some);
    if (clash) {
      clash.one.complain(clash.why);
      clash.one.place.scrollIntoView({ block: "start" });
      return tell(T.decide.clash, true);
    }
    try {
      await confirmFeeds(some.map((one) => [one.feed, one.draft.plan()]));
    } catch (error) {
      if (isAskedAgain(error) && !title.isConnected) return lookAgain(error);
      const at = error instanceof ApiError && /^feeds\[(\d+)\]/.exec(error.where || "");
      if (!at) throw error;
      const one = some[Number(at[1])];
      if (!title.isConnected) draw();
      one.complain(`${error.message} ${error.whatToDo}`);
      one.draft.open();
      one.place.scrollIntoView({ block: "start" });
      return tell(some.length > 1 ? T.decide.nothingDoneFor(nameOf(one.feed)) : T.decide.nothingDone, true);
    }
    await showFeeds();
    tell(T.feeds.settled);
  };

  // 여럿 가운데 하나를 치워도 나머지에 적은 것은 남는다.
  const dismiss = (one) => async () => {
    await call(`/v1/feeds/${one.feed.feed_id}/dismiss`, {});
    drafts.splice(drafts.indexOf(one), 1);
    one.block.remove();
    if (drafts.length) settle();
    else await showFeeds();
    tell(T.feeds.dismissed);
  };
  const listed = (one) => {
    one.block.replaceChildren(
      make(
        "div",
        { className: "run-head" },
        make("h2", {}, make("label", {}, one.take, " ", one.name)),
        one.sent,
        button(T.feeds.dismiss, dismiss(one), { className: "link" }),
      ),
      one.place,
    );
    return one.block;
  };
  const [only] = drafts;
  const alone = drafts.length === 1;
  // 이름을 기다리지 않고 저장해도 된다.
  const naming = make("p", { className: "naming", "aria-live": "polite", hidden: true }, T.feeds.naming);
  const watch = () => {
    naming.hidden = !isNaming(drafts.map((one) => one.feed));
    if (naming.hidden) return;
    watchNames(title, (data) => {
      const now = new Map(data.feeds.map((feed) => [feed.feed_id, feed]));
      for (const one of drafts) if (now.has(one.feed.feed_id)) one.refill(now.get(one.feed.feed_id));
      settle();
      watch();
      return false;
    });
  };
  const draw = () => {
    watch();
    frame(
      showFeeds,
      make("p", {}, button(T.decide.back, showFeeds, { className: "link" })),
      make(
        "form",
        { className: "turn-band", noValidate: true, onsubmit: action(confirm) },
        title,
        make("p", {}, T.decide.about(only.feed.service)),
        naming,
        explainedOf(drafts),
        ...drafts.map((one) => (alone ? one.place : listed(one))),
        make(
          "div",
          { className: "actions" },
          send,
          alone && only.feed.proposal ? button(T.feeds.dismiss, () => dismissFeed(only.feed)) : null,
        ),
      ),
    );
  };
  // 이미 있는 표에 넣는 것은 사람이 보고 정한다.
  const isNew = drafts.every((one) => one.draft.isNew);
  const isReady = () => drafts.every((one) => !one.draft.check().why && !one.draft.check().control) && !clashIn(drafts);
  if (!isSure || !isNew || !isReady()) draw();
  if (isSure && isNew) await confirm();
  else if (isSure) tell(T.decide.tableExists);
}

// 프로그램이 개인의 번호가 아니라고 적은 컬럼이 여러 자료에 있으면, 까닭을 모아 보이고 한 번에 답하게 한다.
// 먼저 골라 두지는 않는다.
function explainedOf(drafts) {
  const some = drafts.flatMap((one) => one.draft.explained().map((row) => [one, row]));
  if (new Set(some.map(([one]) => one)).size < 2) return null;
  const keepAll = () => {
    // 그 사이에 치웠거나 이미 답한 것은 건드리지 않는다.
    const left = drafts.flatMap((one) => (one.take.checked ? one.draft.explained() : [])).filter((row) => !row.hide);
    for (const row of left) row.hide = "keep";
    for (const one of drafts) one.draft.settle();
    tell(T.decide.keptAll(left.length));
  };
  const named = ([one, row]) => T.decide.columnOf(nameOf(one.feed), row.label);
  const told = some.map((pair) => [named(pair), pair[1].reason]);
  const doubted = drafts.flatMap((one) => one.draft.doubted().map((row) => named([one, row])));
  return make(
    "div",
    { className: "notice" },
    make("p", {}, T.decide.explained(some.length)),
    make("ul", {}, ...reasonsFor(told, T.decide.because).map((text) => make("li", {}, text))),
    make("p", {}, T.decide.explainedAbout),
    doubted.length ? make("p", {}, T.decide.explainedBut(doubted.join(", "))) : null,
    button(T.decide.keepAll, keepAll),
  );
}

// 함께 확정하는 자료끼리 맞지 않는 것. 같은 표나 컬럼을 둘이 만들거나, 같은 컬럼의 번호에 다르게 답한 것이다.
function clashIn(some) {
  const made = new Map();
  const hidden = new Map();
  for (const one of some) {
    const { table, new_table, add = [] } = one.draft.plan();
    if (new_table && made.has(table)) {
      return { one, why: T.decide.sameTable(made.get(table), table) };
    }
    if (new_table) made.set(table, nameOf(one.feed));
    for (const { name } of add) {
      const key = JSON.stringify([table, name]);
      if (made.has(key)) return { one, why: T.decide.sameColumn(made.get(key), name) };
      made.set(key, nameOf(one.feed));
    }
    for (const [column, hide] of one.draft.hiding()) {
      const key = JSON.stringify([table, column]);
      const [other, before] = hidden.get(key) || [nameOf(one.feed), hide];
      if (before !== hide) return { one, why: T.decide.otherNumbers(other, column) };
      hidden.set(key, [other, before]);
    }
  }
  return null;
}
