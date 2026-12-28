"use strict";

// 표를 보고 바꾸는 화면.

const FROM_DB = { "timestamp without time zone": "timestamp", "timestamp with time zone": "timestamptz" };
const WHAT = {
  "table.create": "표를 만듦",
  "table.describe": "표의 뜻을 바꿈",
  "table.rename": "표의 DB 이름을 바꿈",
  "table.subject": "누구의 정보인지 바꿈",
  "table.restore": "표를 되살림",
  "column.describe": "컬럼의 뜻을 바꿈",
  "column.add": "컬럼을 더함",
  "column.rename": "컬럼의 DB 이름을 바꿈",
  "column.type": "컬럼의 타입을 바꿈",
  "column.replacement": "번호를 가리는 방법을 바꿈",
  "column.relation": "다른 표와 잇는 것을 바꿈",
  "column.restore": "컬럼을 되살림",
  "feed.confirm": "프로그램이 보내는 자료를 넣기로 함",
  "schema.hide": "숨김",
  "schema.drop": "지움",
};

const typeOf = (column) => labelOf(TYPES, FROM_DB[column.type] || column.type);
const edit = (what) => call("/v1/changes", what);

async function showTables() {
  const admin = person.role === "admin";
  const { tables } = (await call("/v1/tables")).data;
  const { hidden } = admin ? (await call("/v1/hidden")).data : { hidden: [] };
  frame(
    showTables,
    make("h1", {}, "표"),
    await keyNotice(),
    tables.length
      ? grid(
          ["이름", "한 줄에 담긴 것", "줄 수(어림)", ""],
          tables.map((table) => [
            `${table.label} (${table.name})`,
            table.row_meaning || "-",
            table.approx_rows,
            button("열기", () => showRows(table.name)),
          ]),
        )
      : make("p", { className: "quiet" }, "아직 표가 없습니다. '넣기'에서 CSV 파일로 만들 수 있습니다."),
    hidden.length ? make("h2", {}, "숨긴 것") : null,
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
    tell("되살렸습니다.");
  };
  const drop = (one) => async () => {
    await change({ action: "schema.drop", table: one.table, column: one.column });
    await showTables();
    tell("지웠습니다.");
  };
  return grid(
    ["숨긴 것", "숨긴 때", "지울 수 있는 때", ""],
    hidden.map((one) => [
      one.column ? `${one.table_label}의 ${one.column_label} (${one.table}.${one.column})` : `${one.table_label} (${one.table})`,
      when(one.hidden_at),
      when(one.can_drop_at),
      make(
        "span",
        {},
        button("되살리기", restore(one)),
        " ",
        button("아주 지우기", drop(one), { disabled: new Date(one.can_drop_at) > new Date() }),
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
  const about = table.description || (table.row_meaning && `한 줄에 담긴 것: ${table.row_meaning}`);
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
      person.role !== "viewer" && table.accepts_files ? button("이 표에 넣기", () => showLoads(table.name)) : null,
      " ",
      admin ? button("표 바꾸기", () => showTable(table.name)) : null,
    ),
    sealed.length
      ? make(
          "p",
          {},
          "가린 번호의 원래 값을 기기로 확인하고 봅니다. 누가 어느 행을 봤는지 남습니다. ",
          ...sealed.flatMap((c) => [button(`${c.label} 원래 값 보기`, reveal(c)), " "]),
        )
      : null,
    grid(
      columns.map((c) => (c.unit ? `${c.label} (${c.unit})` : c.label)),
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
  return button("숨기기", async () => {
    await change({ action: "schema.hide", table, column });
    if (column) await showTable(table);
    else await showTables();
    tell("숨겼습니다. '표' 화면의 '숨긴 것'에서 되살릴 수 있습니다.");
  });
}

async function showTable(name) {
  const table = (await call(`/v1/tables/${encodeURIComponent(name)}`)).data;
  const { changes } = (await call(`/v1/changes?table=${encodeURIComponent(name)}`)).data;
  const systems = (await call("/v1/number-systems")).data.number_systems;
  const save = (what, next = name) => async () => {
    await edit({ table: name, ...what() });
    await showTable(typeof next === "function" ? next() : next);
    tell("바꿨습니다.");
  };
  const label = make("input", { required: true, maxLength: 60, value: table.label });
  const meaning = make("input", { maxLength: 60, value: table.row_meaning, placeholder: ROW_EXAMPLE });
  const about = make("input", { maxLength: 1000, value: table.description });
  const to = make("input", { required: true, maxLength: 63, value: table.name, spellcheck: false });
  const now = table.columns.find((c) => c.is_subject);
  const whose = choice(
    [
      ["", "아직 답하지 않음"],
      ["nobody", "사람의 정보가 없음"],
      ["no_column", "사람의 정보가 있지만, 누구인지 알려 주는 컬럼이 없음"],
      ...table.columns
        .filter((c) => !seals(c.replacement))
        .map((c) => [`column:${c.name}`, `'${c.label}' 컬럼이 누구인지 알려 줌`]),
    ],
    now ? `column:${now.name}` : table.subject,
  );
  const system = choice([["", "새 번호"], ...systems.map((s) => [s.system_id, `${s.label}와 같은 번호`])]);
  const subject = () => {
    const [answer, column] = whose.value.split(":");
    const system_id = (column && system.value) || null;
    return { action: "table.subject", subject: { answer, column: column || null, system_id } };
  };
  frame(
    null,
    make("h1", {}, `${table.label} 바꾸기`),
    make("p", {}, button("표로 돌아가기", () => showRows(name))),
    form(
      save(() => ({ action: "table.describe", label: label.value, row_meaning: meaning.value, description: about.value })),
      "뜻 바꾸기",
      make("div", { className: "pair" }, field("표의 이름", label), field(ROW_ASK, meaning), field("설명", about)),
    ),
    make("h2", {}, "컬럼"),
    grid(
      ["이름", "DB 이름", "타입", "뜻", "등급", "번호", "잇는 표", ""],
      table.columns.map((c) => [
        (c.unit ? `${c.label} (${c.unit})` : c.label) + (c.is_key ? " · 키" : "") + (c.is_subject ? " · 누구" : ""),
        c.name,
        typeOf(c),
        c.description || "-",
        c.sensitivity_status === "unreviewed" ? LEVELS[0][1] : labelOf(LEVELS, c.sensitivity),
        c.replacement ? labelOf(HIDING, c.replacement) : "-",
        c.refers_to || "-",
        button("바꾸기", () => showColumn(name, c.name)),
      ]),
    ),
    make("h2", {}, "컬럼 더하기"),
    newColumn(name),
    make("h2", {}, "누구의 정보인가"),
    form(save(subject), "답 바꾸기", field("누구의 정보인가", whose), systems.length ? field("그 번호는", system) : null),
    make("h2", {}, "DB 이름"),
    make("p", { className: "quiet" }, "이 이름을 쓰는 프로그램이 있으면 그쪽도 함께 고쳐야 합니다."),
    form(save(() => ({ action: "table.rename", to: to.value }), () => to.value), "DB 이름 바꾸기", field("DB 이름", to)),
    make("h2", {}, "숨기기"),
    make("p", { className: "quiet" }, "숨기면 조회와 넣기에서 빠집니다. 30일이 지나면 아주 지울 수 있습니다."),
    hideButton(name, null),
    make("h2", {}, "바꾼 기록"),
    grid(
      ["때", "한 일", "컬럼", "사람"],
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
  const name = make("input", { required: true, maxLength: 63, spellcheck: false, placeholder: "예: memo" });
  const type = choice(TYPES, "text");
  const hide = choice([["", "그대로 두기"], ...HIDING]);
  const level = choice(LEVELS);
  const add = async () => {
    const replacement = hide.value || null;
    const made = { name: name.value, label: label.value, type: type.value, sensitivity: level.value || null, replacement };
    await edit({ action: "column.add", table, new: made });
    await showTable(table);
    tell("더했습니다. 이미 있는 행은 이 컬럼이 비어 있습니다.");
  };
  return form(
    add,
    "컬럼 더하기",
    make(
      "div",
      { className: "pair" },
      field("컬럼의 이름", label),
      field("컬럼의 DB 이름", name),
      field("타입", type),
      field("번호 가리기", hide),
      field("등급", level),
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
    tell(orphans ? `이었습니다. 그 표에 없는 값을 가리키는 행이 ${count(orphans)}개 있습니다.` : "바꿨습니다.");
  };
  const label = make("input", { required: true, maxLength: 60, value: column.label });
  const about = make("input", { maxLength: 1000, value: column.description });
  const unit = make("input", { maxLength: 30, value: column.unit || "", placeholder: "예: 원" });
  // 아직 보지 않은 컬럼이면 사람이 골라야 넘어간다.
  const unseen = column.sensitivity_status === "unreviewed";
  const level = choice(
    [...(unseen ? [["", "고르세요"]] : []), ...LEVELS.slice(1)],
    unseen ? "" : column.sensitivity,
    { required: true, disabled: seals(column.replacement) },
  );
  const to = make("input", { required: true, maxLength: 63, value: column.name, spellcheck: false });
  const type = choice(TYPES, FROM_DB[column.type] || column.type);
  const hide = choice([["", "아직 답하지 않음"], ...HIDING], column.replacement);
  const parent = choice(
    [["", "잇지 않음"], ...tables.filter((t) => t.name !== tableName).map((t) => [t.name, `${t.label} (${t.name})`])],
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
    make("h1", {}, `${table.label}의 ${column.label}`),
    make("p", {}, button("표 바꾸기로 돌아가기", () => showTable(tableName))),
    form(
      save(describe),
      "뜻 바꾸기",
      make(
        "div",
        { className: "pair" },
        field("이름", label),
        field("뜻", about),
        field("단위", unit),
        field("등급", level),
      ),
    ),
    make("h2", {}, "DB 이름"),
    form(save(() => ({ action: "column.rename", to: to.value }), () => to.value), "DB 이름 바꾸기", field("DB 이름", to)),
    make("h2", {}, "타입"),
    make("p", { className: "quiet" }, "바꾸면 달라지는 값이 하나라도 있으면 바꾸지 않습니다."),
    form(save(() => ({ action: "column.type", type: type.value })), "타입 바꾸기", field("타입", type)),
    make("h2", {}, "번호 가리기"),
    make("p", { className: "quiet" }, "앞으로 들어오는 값에 씁니다. 이미 값이 있으면 바꾸지 못하는 것도 있습니다."),
    form(save(() => ({ action: "column.replacement", replacement: hide.value })), "가리는 방법 바꾸기", field("번호 가리기", hide)),
    make("h2", {}, "다른 표와 잇기"),
    make("p", { className: "quiet" }, "이으면 그 표의 키에 없는 값이 든 행은 넣지 않습니다."),
    form(save(() => ({ action: "column.relation", to_table: parent.value || null })), "잇기 바꾸기", field("이을 표", parent)),
    column.is_key || column.is_subject ? null : make("h2", {}, "숨기기"),
    column.is_key || column.is_subject ? null : hideButton(tableName, name),
  );
}
