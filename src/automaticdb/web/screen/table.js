"use strict";

// 표를 보고 바꾸는 화면.

const FROM_DB = { "timestamp without time zone": "timestamp", "timestamp with time zone": "timestamptz" };
const WHAT = T.tables.whats;

const typeOf = (column) => labelOf(TYPES, FROM_DB[column.type] || column.type);
const edit = (what) => call("/v1/changes", what);

// 등급을 먼저 채워 둔 뒤로 사람이 보지 않은 컬럼에 덧붙일 말.
const JUDGED = { not_found: T.tables.notFound, detected: T.tables.detected };

function levelText({ sensitivity, sensitivity_status: status }) {
  if (status === "unreviewed") return LEVELS[0][1];
  const level = labelOf(LEVELS, sensitivity);
  return JUDGED[status] ? JUDGED[status](level) : level;
}

async function showTables() {
  const admin = person.role === "admin";
  const { tables } = (await call("/v1/tables")).data;
  const { hidden } = admin ? (await call("/v1/hidden")).data : { hidden: [] };
  frame(
    showTables,
    make("h1", {}, T.tables.title),
    await keyNotice(),
    tables.length
      ? grid(
          [T.word.name, T.rowUnit, T.tables.rows, ""],
          tables.map((table) => [
            T.named(table.label, table.name),
            table.row_meaning || "-",
            table.approx_rows,
            button(T.tables.open, () => showRows(table.name)),
          ]),
        )
      : make("p", { className: "quiet" }, T.tables.none),
    hidden.length ? make("h2", {}, T.tables.hidden) : null,
    hidden.length ? hiddenList(hidden) : null,
  );
}

function hiddenList(hidden) {
  const restore = (one) => async () => {
    await edit(
      one.column
        ? { action: "column.restore", table: one.table, column: one.column }
        : { action: "table.restore", table: one.table },
    );
    await showTables();
    tell(T.tables.restored);
  };
  const drop = (one) => async () => {
    await change({ action: "schema.drop", table: one.table, column: one.column });
    await showTables();
    tell(T.tables.dropped);
  };
  return grid(
    [T.tables.hidden, T.tables.hiddenAt, T.tables.dropAt, ""],
    hidden.map((one) => [
      one.column ? T.tables.hiddenColumn(one.table_label, one.column_label, `${one.table}.${one.column}`) : T.named(one.table_label, one.table),
      when(one.hidden_at),
      when(one.can_drop_at),
      make(
        "span",
        {},
        button(T.tables.restore, restore(one)),
        " ",
        button(T.tables.drop, drop(one), { disabled: new Date(one.can_drop_at) > new Date() }),
      ),
    ]),
  );
}

async function showRows(name) {
  const table = (await call(`/v1/tables/${encodeURIComponent(name)}`)).data;
  const answer = await call("/v1/query", { table: name, limit: 100 });
  drawRows(table, answer, {});
}

// `opened`는 원래 값을 본 컬럼마다, 행의 차례대로 적은 값이다. 이 화면을 떠나면 사라진다.
function drawRows(table, answer, opened) {
  const { columns, rows } = answer.data;
  const admin = person.role === "admin";
  const keys = columns.map((c, i) => (c.is_key ? i : -1)).filter((i) => i >= 0);
  const about = table.description || (table.row_meaning && T.tables.rowIs(table.row_meaning));
  const reveal = (column) => async () => {
    const wanted = { action: "number.reveal", table: table.name, column: column.name };
    const done = await change({ ...wanted, rows: rows.map((row) => keys.map((i) => row[i])) });
    drawRows(table, answer, { ...opened, [column.name]: done.values });
  };
  const sealed = admin && rows.length ? columns.filter((c) => seals(c.replacement) && !opened[c.name]) : [];
  const shown = rows.map((row, at) =>
    row.map((value, i) => {
      const original = (opened[columns[i].name] || [])[at];
      return original ? make("mark", {}, original) : value;
    }),
  );
  frame(
    null,
    make("h1", {}, table.label),
    about ? make("p", { className: "quiet" }, about) : null,
    make(
      "p",
      {},
      person.role !== "viewer" && table.accepts_files ? button(T.tables.importHere, () => showLoads(table.name)) : null,
      " ",
      admin ? button(T.tables.settings, () => showTable(table.name)) : null,
    ),
    sealed.length
      ? make(
          "p",
          {},
          T.tables.reveal,
          ...sealed.flatMap((c) => [button(T.tables.revealOne(c.label), reveal(c)), " "]),
        )
      : null,
    grid(
      columns.map((c) => (c.unit ? T.named(c.label, c.unit) : c.label)),
      shown,
    ),
    ...answer.notes.map((note) => make("p", { className: "quiet" }, note.message)),
  );
}

// ---------- 표 바꾸기 ----------

function form(submit, text, ...children) {
  return make("form", { onsubmit: action(submit) }, ...children, make("button", { type: "submit" }, text));
}

// 숨기는 일은 기기로 확인한다.
function hideButton(table, column) {
  return button(T.word.hide, async () => {
    await change({ action: "schema.hide", table, column });
    if (column) await showTable(table);
    else await showTables();
    tell(T.tables.hiddenDone);
  });
}

async function showTable(name) {
  const table = (await call(`/v1/tables/${encodeURIComponent(name)}`)).data;
  const { changes } = (await call(`/v1/changes?table=${encodeURIComponent(name)}`)).data;
  const systems = (await call("/v1/number-systems")).data.number_systems;
  const save = (what, next = name) => async () => {
    await edit({ table: name, ...what() });
    await showTable(typeof next === "function" ? next() : next);
    tell(T.word.saved);
  };
  const label = make("input", { required: true, maxLength: 60, value: table.label });
  const meaning = make("input", { maxLength: 60, value: table.row_meaning, placeholder: T.rowUnitExample });
  const about = make("input", { maxLength: 1000, value: table.description });
  const to = make("input", { required: true, maxLength: 63, value: table.name, spellcheck: false });
  const now = table.columns.find((c) => c.is_subject);
  const whose = choice(
    [
      ["", T.word.unanswered],
      ["nobody", T.privacy.nobody],
      ["no_column", T.privacy.noColumn],
      ...table.columns
        .filter((c) => !seals(c.replacement))
        .map((c) => [`column:${c.name}`, T.privacy.column(c.label)]),
    ],
    now ? `column:${now.name}` : table.subject,
  );
  const system = choice([["", T.privacy.systemNew], ...systems.map((s) => [s.system_id, T.privacy.systemSame(s.label)])]);
  const subject = () => {
    const [answer, column] = whose.value.split(":");
    const system_id = (column && system.value) || null;
    return { action: "table.subject", subject: { answer, column: column || null, system_id } };
  };
  frame(
    null,
    make("h1", {}, T.tables.settingsTitle(table.label)),
    make("p", {}, button(T.tables.back, () => showRows(name))),
    form(
      save(() => ({ action: "table.describe", label: label.value, row_meaning: meaning.value, description: about.value })),
      T.word.save,
      make("div", { className: "pair" }, field(T.imports.tableName, label), field(T.rowUnitAsk, meaning), field(T.word.description, about)),
    ),
    make("h2", {}, T.tables.columns),
    grid(
      [T.word.name, T.word.dbName, T.word.type, T.word.description, T.word.level, T.word.number, T.tables.relation, ""],
      table.columns.map((c) => [
        (c.unit ? T.named(c.label, c.unit) : c.label) + (c.is_key ? T.tables.isKey : "") + (c.is_subject ? T.tables.isSubject : ""),
        c.name,
        typeOf(c),
        c.description || "-",
        levelText(c),
        c.replacement ? labelOf(HIDING, c.replacement) : "-",
        c.refers_to || "-",
        button(T.word.edit, () => showColumn(name, c.name)),
      ]),
    ),
    make("h2", {}, T.tables.addColumn),
    newColumn(name),
    make("h2", {}, T.privacy.title),
    form(save(subject), T.word.save, field(T.privacy.title, whose), systems.length ? field(T.privacy.system, system) : null),
    make("h2", {}, T.word.dbName),
    make("p", { className: "quiet" }, T.tables.renameNote),
    form(save(() => ({ action: "table.rename", to: to.value }), () => to.value), T.tables.rename, field(T.word.dbName, to)),
    make("h2", {}, T.word.hide),
    make("p", { className: "quiet" }, T.tables.hideNote),
    hideButton(name, null),
    make("h2", {}, T.tables.history),
    grid(
      [T.tables.at, T.tables.what, T.word.column, T.tables.who],
      changes.map((one) => [
        when(one.at),
        WHAT[one.what] || one.what,
        one.detail.column || (one.detail.new && one.detail.new.name) || "-",
        one.by,
      ]),
    ),
  );
}

function newColumn(table) {
  const label = make("input", { required: true, maxLength: 60 });
  const name = make("input", { required: true, maxLength: 63, spellcheck: false, placeholder: T.tables.columnExample });
  const type = choice(TYPES, "text");
  const hide = choice([["", T.hiding.asIs], ...HIDING]);
  const level = choice(LEVELS);
  const add = async () => {
    const replacement = hide.value || null;
    const made = { name: name.value, label: label.value, type: type.value, sensitivity: level.value || null, replacement };
    await edit({ action: "column.add", table, new: made });
    await showTable(table);
    tell(T.tables.columnAdded);
  };
  return form(
    add,
    T.tables.addColumn,
    make(
      "div",
      { className: "pair" },
      field(T.tables.columnName, label),
      field(T.word.dbName, name),
      field(T.word.type, type),
      field(T.word.number, hide),
      field(T.word.level, level),
    ),
  );
}

async function showColumn(tableName, name) {
  const table = (await call(`/v1/tables/${encodeURIComponent(tableName)}`)).data;
  const { tables } = (await call("/v1/tables")).data;
  const column = table.columns.find((c) => c.name === name);
  const save = (what, next = () => name) => async () => {
    const { orphans } = (await edit({ table: tableName, column: name, ...what() })).data;
    await showColumn(tableName, next());
    tell(orphans ? T.tables.linked(orphans) : T.word.saved);
  };
  const label = make("input", { required: true, maxLength: 60, value: column.label });
  const about = make("input", { maxLength: 1000, value: column.description });
  const unit = make("input", { maxLength: 30, value: column.unit || "", placeholder: T.tables.unitExample });
  // 아직 보지 않은 컬럼이면 사람이 골라야 넘어간다.
  const unseen = column.sensitivity_status === "unreviewed";
  const judged = JUDGED[column.sensitivity_status] ? make("small", {}, T.tables.levelJudged) : null;
  const level = choice(
    [...(unseen ? [["", T.word.pick]] : []), ...LEVELS.slice(1)],
    unseen ? "" : column.sensitivity,
    { required: true, disabled: seals(column.replacement) },
  );
  const to = make("input", { required: true, maxLength: 63, value: column.name, spellcheck: false });
  const type = choice(TYPES, FROM_DB[column.type] || column.type);
  const hide = choice([["", T.word.unanswered], ...HIDING], column.replacement);
  const parent = choice(
    [["", T.tables.linkNone], ...tables.filter((t) => t.name !== tableName).map((t) => [t.name, T.named(t.label, t.name)])],
    (column.refers_to || "").split(".")[0],
  );
  const describe = () => ({
    action: "column.describe",
    label: label.value,
    description: about.value,
    unit: unit.value || null,
    sensitivity: level.value,
  });
  frame(
    null,
    make("h1", {}, T.tables.columnTitle(table.label, column.label)),
    make("p", {}, button(T.tables.columnBack, () => showTable(tableName))),
    form(
      save(describe),
      T.word.save,
      make(
        "div",
        { className: "pair" },
        field(T.word.name, label),
        field(T.word.description, about),
        field(T.word.unit, unit),
        make("label", { className: "field" }, T.word.level, level, judged),
      ),
    ),
    make("h2", {}, T.word.dbName),
    form(save(() => ({ action: "column.rename", to: to.value }), () => to.value), T.tables.rename, field(T.word.dbName, to)),
    make("h2", {}, T.word.type),
    make("p", { className: "quiet" }, T.tables.typeNote),
    form(save(() => ({ action: "column.type", type: type.value })), T.tables.typeChange, field(T.word.type, type)),
    make("h2", {}, T.word.number),
    make("p", { className: "quiet" }, T.tables.numberNote),
    form(save(() => ({ action: "column.replacement", replacement: hide.value })), T.tables.numberChange, field(T.word.number, hide)),
    make("h2", {}, T.tables.link),
    make("p", { className: "quiet" }, T.tables.linkNote),
    form(save(() => ({ action: "column.relation", to_table: parent.value || null })), T.tables.linkChange, field(T.tables.linkTo, parent)),
    column.is_key || column.is_subject ? null : make("h2", {}, T.word.hide),
    column.is_key || column.is_subject ? null : hideButton(tableName, name),
  );
}
