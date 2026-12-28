"use strict";

// CSV를 올려 표에 넣는 화면. 파일을 읽어 보고, 넣을 곳을 정하고, 검사한 다음에 넣는다.

const TYPES = [
  ["text", T.types.text],
  ["bigint", T.types.bigint],
  ["numeric", T.types.numeric],
  ["date", T.types.date],
  ["timestamp", T.types.timestamp],
  ["timestamptz", T.types.timestamptz],
  ["boolean", T.types.boolean],
];
const LEVELS = [
  ["", T.levels.none],
  ["L0", T.levels.L0],
  ["L1", T.levels.L1],
  ["L2", T.levels.L2],
  ["L3", T.levels.L3],
];
const HIDING = [
  ["resident", T.hiding.resident],
  ["foreigner", T.hiding.foreigner],
  ["passport", T.hiding.passport],
  ["license", T.hiding.license],
  ["identity", T.hiding.identity],
  ["card", T.hiding.card],
  ["account", T.hiding.account],
  ["other", T.hiding.other],
  ["inside", T.hiding.inside],
  ["keep", T.hiding.keep],
];
const DELIMITERS = [
  [",", T.imports.delimiters.comma],
  ["\t", T.imports.delimiters.tab],
  [";", T.imports.delimiters.semicolon],
  ["|", T.imports.delimiters.pipe],
];
const MODES = [
  ["append", T.imports.modes.append],
  ["upsert", T.imports.modes.upsert],
  ["replace", T.imports.modes.replace],
];
const WRONG = T.imports.wrongs;
const STOPS = {
  too_many_wrong: () => T.imports.stops.too_many_wrong,
  too_many_superseded: () => T.imports.stops.too_many_superseded,
  wrong_and_deleted: (report) =>
    T.imports.stops.wrong_and_deleted(wrongRows(report)),
  too_many_deleted: (report) => T.imports.stops.too_many_deleted(report.deleted),
  missing_columns: (report) =>
    T.imports.stops.missing_columns(report.missing_columns.join(", ")),
};
const LOADED = { loaded: T.imports.loaded, rolled_back: T.imports.rolledBack };
// 서버가 한 번에 받는 크기와 같다. 보내기 전에 알려 준다.
const MOST_BYTES = 50 * 1024 * 1024;

const count = (number) => Number(number).toLocaleString(language);
const isPersonal = (level) => level === "L2" || level === "L3";
const seals = (replacement) => Boolean(replacement) && replacement !== "keep";
const labelOf = (pairs, key) => (pairs.find(([one]) => one === key) || [null, key])[1];

// 여는 열쇠를 잃으면 원래 값을 다시 볼 수 없으므로, 적어 둘 때까지 알린다.
async function keyNotice() {
  if (person.role !== "admin") return null;
  const key = (await call("/v1/number-key")).data.number_key;
  if (!key || (key.available && (key.shown_at || !key.in_use))) return null;
  return make("p", { className: "notice" }, ...prose(key.available ? T.numberKey.notKept : T.numberKey.missing));
}

async function showLoads(chosen = "") {
  const { tables } = (await call("/v1/tables")).data;
  const { loads } = (await call("/v1/loads")).data;
  const places = tables.filter((table) => table.accepts_files).map((t) => [t.name, T.named(t.label, t.name)]);
  if (person.role === "admin") places.unshift(["", T.imports.newTable]);
  const file = make("input", { type: "file", required: true, accept: ".csv,.tsv,.txt,text/csv" });
  const table = choice(places, chosen);
  // 맥은 한글 파일 이름을 자모로 풀어서 준다.
  const read = () => {
    const [one] = file.files;
    if (one.size > MOST_BYTES) {
      throw new ApiError({
        code: "too_large",
        message: T.imports.tooLarge,
        what_to_do: T.imports.tooLargeFix,
      });
    }
    return readFile({ file: one, name: one.name.normalize("NFC"), table: table.value || null, reading: {} });
  };
  frame(
    showLoads,
    make("h1", {}, T.imports.title),
    await keyNotice(),
    make("p", { className: "quiet" }, T.imports.about),
    places.length
      ? make(
          "form",
          { onsubmit: action(read) },
          field(T.imports.file, file),
          field(T.imports.into, table),
          make("button", { type: "submit", className: "main" }, T.imports.read),
        )
      : make("p", {}, T.imports.noTable),
    make("h2", {}, T.imports.history),
    loads.length ? loadList(loads) : make("p", { className: "quiet" }, T.imports.none),
  );
}

function loadList(loads) {
  return grid(
    [T.imports.id, T.word.table, T.imports.file, T.imports.added, T.imports.changed, T.imports.deleted, T.imports.wrong, T.imports.at, T.imports.by, T.word.status, ""],
    loads.map((load) => [
      load.batch_id,
      load.table_label || load.table,
      load.source_name,
      count(load.report.added),
      count(load.report.changed),
      count(load.report.deleted),
      count(wrongRows(load.report)),
      when(load.loaded_at),
      load.by,
      LOADED[load.status],
      button(T.word.details, () => showLoad(load.batch_id)),
    ]),
  );
}

const wrongRows = (report) => Object.values(report.rejected).reduce((sum, n) => sum + n, 0);

// ---------- 넣을 곳 정하기 ----------

async function readFile(job) {
  tell(T.imports.reading);
  const words = new URLSearchParams({ name: job.name });
  if (job.table) words.set("table", job.table);
  for (const [name, value] of Object.entries(job.reading)) words.set(name, value);
  const found = (await call(`/v1/loads/inspect?${words}`, job.file)).data;
  const target = job.table ? (await call(`/v1/tables/${encodeURIComponent(job.table)}`)).data : null;
  const systems = target ? [] : (await call("/v1/number-systems")).data.number_systems;
  tell("");
  if (target) drawInto(job, found, target);
  else drawNew(job, found, systems);
}

function readingNotes(job, found) {
  const again = (reading) => readFile({ ...job, reading: { ...job.reading, ...reading } });
  const delimiter = choice(DELIMITERS, found.delimiter);
  delimiter.addEventListener("change", action(() => again({ delimiter: delimiter.value })));
  // 서버는 줄 번호와 보기를 앞부분만 보낸다. 전부인 것처럼 보이지 않게 몇 개인지 적는다.
  const { misaligned } = found;
  return [
    make(
      "p",
      {},
      T.imports.found(job.name, found.rows, found.columns.length),
      delimiter,
    ),
    found.loaded_batch_id
      ? make("p", { className: "notice" }, T.imports.sameFile(found.loaded_batch_id))
      : null,
    misaligned.count
      ? make(
          "div",
          { className: "notice" },
          T.imports.misaligned(
            misaligned.count,
            misaligned.lines.join(", "),
            misaligned.count - misaligned.lines.length,
            misaligned.rows.length,
          ),
          grid(
            [T.imports.line, T.imports.cells],
            misaligned.rows.map((row) => [row.line, row.cells.map((c) => c || T.imports.blankCell).join(" ｜ ")]),
          ),
          misaligned.by_reason.empty_tail ? button(T.imports.dropTail, () => again({ drop_empty_tail: true })) : null,
          misaligned.by_reason.short ? button(T.imports.fillShort, () => again({ fill_short: true })) : null,
        )
      : null,
    found.line_breaks.cells
      ? make("p", { className: "quiet" }, T.imports.lineBreaks(found.line_breaks.cells))
      : null,
  ];
}

function looks(column) {
  const notes = [];
  const numbers = column.numbers.whole + column.numbers.inside;
  if (numbers) notes.push(T.imports.numbersSeen(numbers, column.numbers_line));
  if (column.contacts) notes.push(T.imports.contactsSeen(column.contacts));
  if (column.money) notes.push(T.imports.money);
  if (!column.filled) notes.push(T.imports.allBlank);
  return make(
    "div",
    { className: "looks" },
    make("strong", {}, column.title || T.imports.untitled(column.index + 1)),
    make("span", { className: "quiet" }, column.samples.join(" ｜ ")),
    ...notes.map((note) => make("span", { className: "warned" }, note)),
  );
}

function reading(job, found) {
  return {
    delimiter: found.delimiter,
    drop_empty_tail: Boolean(job.reading.drop_empty_tail),
    fill_short: Boolean(job.reading.fill_short),
  };
}

const CODE = /번호|코드|사번|(^|[^a-z])(no|id|code)([^a-z]|$)/i;
// userId처럼 대문자로 이어 붙인 Id, Code, No. video처럼 낱말 속에 든 id와 구별하려고
// 이것만 대소문자를 구별해 따로 본다.
const CODE_CAMEL = /[a-z](Id|ID|Code|CODE|No|NO)(?![a-z])/;
const isCode = (title) => CODE.test(title) || CODE_CAMEL.test(title);

function drawNew(job, found, systems) {
  const key = found.columns.find((c) => c.unique && !c.replacement && isCode(c.title));
  const rows = found.columns.map((column) => {
    const asked = column.numbers.whole + column.numbers.inside > 0 && !column.replacement;
    const row = {
      column,
      take: make("input", { type: "checkbox", checked: column.filled > 0, "aria-label": T.aria(column.title, T.word.save) }),
      label: make("input", { value: column.label, maxLength: 60, "aria-label": T.aria(column.title, T.word.name) }),
      name: make("input", { value: column.name, maxLength: 63, spellcheck: false, "aria-label": T.aria(column.title, T.word.dbName) }),
      type: choice(TYPES, column.type, { "aria-label": T.aria(column.title, T.word.type) }),
      key: make("input", { type: "checkbox", checked: column === key, "aria-label": T.aria(column.title, T.word.key) }),
      hide: choice([["", asked ? T.word.pick : T.hiding.asIs], ...HIDING], column.replacement, {
        "aria-label": T.aria(column.title, T.word.number),
      }),
      level: choice(LEVELS, column.contacts ? "L2" : "", { "aria-label": T.aria(column.title, T.word.level) }),
      asked,
    };
    // 가리는 번호는 글자로 두고, 키로 쓰지 않고, 가장 높은 등급이다.
    const settle = () => {
      const hidden = seals(row.hide.value);
      if (hidden) {
        row.type.value = "text";
        row.key.checked = false;
        row.level.value = "L3";
      }
      for (const control of [row.type, row.key, row.level]) control.disabled = hidden || !row.take.checked;
      for (const control of [row.label, row.name, row.hide]) control.disabled = !row.take.checked;
    };
    row.take.addEventListener("change", settle);
    row.hide.addEventListener("change", settle);
    settle();
    return row;
  });
  const label = make("input", { required: true, maxLength: 60, value: found.new_table.label });
  const name = make("input", { required: true, maxLength: 63, value: found.new_table.name, spellcheck: false });
  const meaning = make("input", { maxLength: 60, placeholder: T.rowUnitExample });
  const about = make("input", { maxLength: 1000 });
  const whose = choice([
    ["", T.word.pick],
    ["nobody", T.privacy.nobody],
    ["no_column", T.privacy.noColumn],
    ...found.columns.map((c) => [`column:${c.name}`, T.privacy.column(c.title)]),
  ]);
  const system = choice([["", T.privacy.systemNew], ...systems.map((s) => [s.system_id, T.privacy.systemSame(s.label)])]);
  const systemField = field(T.privacy.system, system);
  const askSystem = () => (systemField.hidden = !systems.length || !whose.value.startsWith("column:"));
  whose.addEventListener("change", askSystem);
  askSystem();

  const send = action(async () => {
    const taken = rows.filter((row) => row.take.checked);
    const left = taken.find((row) => row.asked && !row.hide.value);
    if (left) return tell(T.imports.askNumber(left.column.title), true);
    if (!whose.value) return tell(T.imports.askPrivacy, true);
    const [answer, original] = whose.value.split(":");
    const owner = rows.find((row) => row.column.name === original);
    await check(job, {
      source: { name: job.name.slice(-60), sha256: found.sha256 },
      reading: reading(job, found),
      table: name.value,
      mode: "append",
      columns: rows.map((row) => ({
        index: row.column.index,
        title: row.column.title,
        column: row.take.checked ? row.name.value : null,
      })),
      new_table: {
        name: name.value,
        label: label.value,
        row_meaning: meaning.value,
        description: about.value,
        subject: {
          answer,
          column: owner ? owner.name.value : null,
          system_id: (answer === "column" && system.value) || null,
        },
        columns: taken.map((row) => ({
          name: row.name.value,
          label: row.label.value,
          type: row.type.value,
          is_key: row.key.checked,
          sensitivity: row.level.value || null,
          replacement: row.hide.value || null,
        })),
      },
    });
  });
  const similar = (found.similar_tables || []).map((table) =>
    make(
      "p",
      { className: "notice" },
      T.imports.similar(table.label, table.name),
      button(T.imports.useSimilar, () => readFile({ ...job, table: table.name })),
    ),
  );
  frame(
    showLoads,
    make("h1", {}, T.imports.newTable),
    ...readingNotes(job, found),
    ...similar,
    make(
      "form",
      { onsubmit: send },
      make(
        "div",
        { className: "pair" },
        field(T.imports.tableName, label),
        field(T.imports.tableDbName, name),
        field(T.rowUnitAsk, meaning),
        field(T.imports.optionalAbout, about),
      ),
      make("h2", {}, T.imports.columns),
      make("p", { className: "quiet" }, T.imports.keyAbout),
      grid(
        [T.word.save, T.imports.fromFile, T.imports.nameAndDbName, T.imports.typeAndKey, T.imports.numberAndLevel],
        rows.map((row) => [
          row.take,
          looks(row.column),
          make("div", { className: "stack" }, row.label, row.name),
          make("div", { className: "stack" }, row.type, make("label", {}, row.key, ` ${T.word.key}`)),
          make("div", { className: "stack" }, row.hide, row.level),
        ]),
      ),
      field(T.privacy.title, whose),
      systemField,
      make("button", { type: "submit", className: "main" }, T.imports.check),
    ),
  );
}

function drawInto(job, found, target) {
  const known = new Map(target.columns.map((c) => [c.name, c]));
  const admin = person.role === "admin";
  const rows = found.columns.map((column) => {
    const into = choice(
      [
        ["", T.word.notSaved],
        ...target.columns.map((c) => [c.name, T.named(c.label, c.name)]),
        ...(admin ? [["+", T.imports.addColumn]] : []),
      ],
      column.column,
      { "aria-label": T.aria(column.title, T.imports.toColumn) },
    );
    const hide = choice([["", T.word.pick], ...HIDING], "", { "aria-label": T.aria(column.title, T.word.number) });
    const numbers = column.numbers.whole + column.numbers.inside > 0;
    const row = { column, into, hide, asks: () => false };
    row.asks = () => numbers && into.value !== "" && !(known.get(into.value) || {}).replacement;
    const settle = () => (hide.hidden = !row.asks());
    into.addEventListener("change", settle);
    settle();
    return row;
  });
  const hasKey = target.columns.some((c) => c.is_key && c.name !== "row_no");
  const mode = choice(MODES.filter(([one]) => hasKey || one !== "upsert"), hasKey ? "upsert" : "append");

  const send = action(async () => {
    const left = rows.find((row) => row.asks() && !row.hide.value);
    if (left) return tell(T.imports.askNumber(left.column.title), true);
    for (const row of rows) {
      if (row.into.value === "+") {
        const { name, label, type } = row.column;
        const replacement = row.hide.value || null;
        const made = { name, label: label || name, type: seals(replacement) ? "text" : type, replacement };
        await call("/v1/changes", { action: "column.add", table: target.name, new: made });
        // 뒤에서 멈춰 다시 눌러도 두 번 더하지 않는다.
        known.set(name, made);
        row.into.append(make("option", { value: name }, T.named(made.label, name)));
        row.into.value = name;
      } else if (row.asks()) {
        const replacement = row.hide.value;
        await call("/v1/changes", { action: "column.replacement", table: target.name, column: row.into.value, replacement });
        known.set(row.into.value, { ...known.get(row.into.value), replacement });
      }
    }
    await check(job, {
      source: { name: job.name.slice(-60), sha256: found.sha256 },
      reading: reading(job, found),
      table: target.name,
      mode: mode.value,
      columns: rows.map((row) => ({
        index: row.column.index,
        title: row.column.title,
        column: row.into.value || null,
      })),
    });
  });
  frame(
    showLoads,
    make("h1", {}, T.imports.intoTitle(target.label)),
    ...readingNotes(job, found),
    make(
      "form",
      { onsubmit: send },
      grid(
        [T.imports.fromFile, T.imports.toColumn, T.word.number],
        rows.map((row) => [
          looks(row.column),
          make(
            "div",
            {},
            row.into,
            !row.column.column && !row.column.skipped_before
              ? make("span", { className: "warned" }, T.imports.firstSeen)
              : null,
          ),
          row.hide,
        ]),
      ),
      field(T.imports.mode, mode),
      admin ? make("p", { className: "quiet" }, T.imports.addNote) : null,
      make("button", { type: "submit", className: "main" }, T.imports.check),
    ),
  );
}

// ---------- 검사하고 넣기 ----------

async function check(job, plan) {
  const { batch_id } = (await call("/v1/loads", plan)).data;
  await sendRows(job, plan, batch_id);
}

async function sendRows(job, plan, batch_id) {
  tell(T.imports.checking);
  const { report } = (await call(`/v1/loads/${batch_id}/rows`, job.file, "PUT")).data;
  tell("");
  await drawCheck(job, plan, batch_id, report);
}

function reportList(report) {
  const lines = [
    [T.imports.report.read, report.rows_read],
    [T.imports.report.added, report.added],
    [T.imports.report.changed, report.changed],
    [T.imports.report.unchanged, report.unchanged],
    [T.imports.report.deleted, report.deleted],
    [T.imports.report.keptNewer, report.kept_newer],
    [T.imports.report.linked, report.linked],
    [T.imports.report.sameTwice, report.same_twice],
    [T.imports.report.superseded, report.superseded],
    [T.imports.report.quarantined, report.quarantined],
    ...Object.entries(report.rejected).map(([error, n]) => [T.imports.report.rejected(WRONG[error] || error), n]),
  ];
  return make(
    "dl",
    {},
    ...lines
      .filter(([, n], i) => n || i < 2)
      .flatMap(([text, n]) => [make("dt", {}, text), make("dd", {}, count(n))]),
  );
}

async function rejectedList(batch_id, report, where = T.imports.fileLine) {
  if (!wrongRows(report) && !report.superseded) return null;
  const { rejected_rows } = (await call(`/v1/loads/${batch_id}`)).data;
  const total = wrongRows(report) + report.superseded;
  return make(
    "details",
    {},
    make("summary", {}, T.imports.rejected(total, rejected_rows.length)),
    grid(
      [where, T.word.reason, T.word.column],
      rejected_rows.map((row) => [row.line, WRONG[row.error] || row.error, row.column || "-"]),
    ),
  );
}

async function drawCheck(job, plan, batch_id, report) {
  const accepted = report.stops.map((stop) => make("input", { type: "checkbox", value: stop }));
  const total = report.added + report.changed + report.unchanged;
  const load = make("button", { type: "submit", className: "main" }, T.word.save);
  // 확인할 것을 모두 확인해야 누를 수 있다.
  const settle = () => (load.disabled = !total || accepted.some((box) => !box.checked));
  accepted.forEach((box) => box.addEventListener("change", settle));
  settle();
  const send = async (event) => {
    await action(async () => {
      tell(T.imports.saving);
      const accept = accepted.map((box) => box.value);
      await call(`/v1/loads/${batch_id}/finish`, { accept });
      await showLoad(batch_id);
      tell(T.word.saved);
    })(event);
    settle();
  };
  frame(
    showLoads,
    make("h1", {}, T.imports.checkedTitle),
    make("p", { className: "quiet" }, plan.new_table
        ? T.imports.beforeNew(plan.source.name, plan.table)
        : T.imports.beforeInto(plan.source.name, plan.table)),
    reportList(report),
    report.missing_columns.length
      ? make("p", { className: "quiet" }, T.imports.missing(report.missing_columns.join(", ")))
      : null,
    report.changed + report.unchanged && report.sealed_columns.length
      ? make(
          "p",
          { className: "quiet" },
          T.imports.sealedNote(report.sealed_columns.join(", ")),
        )
      : null,
    await rejectedList(batch_id, report),
    total ? null : make("p", { className: "notice" }, T.imports.nothing),
    make(
      "form",
      { onsubmit: send },
      ...accepted.map((box) => make("label", { className: "notice block" }, box, ` ${STOPS[box.value](report)}`)),
      load,
      " ",
      button(T.imports.again, () => sendRows(job, plan, batch_id)),
      " ",
      button(T.word.cancel, showLoads),
    ),
  );
}

async function showLoad(batch_id) {
  const load = (await call(`/v1/loads/${batch_id}`)).data;
  const undo = async () => {
    await call(`/v1/loads/${batch_id}/rollback`, {});
    await showLoad(batch_id);
    tell(T.imports.undone);
  };
  // 한 번 잘못 누른 것으로 되돌리지 않게 다시 묻는다.
  const ask = make("p", {}, button(T.imports.undo, () => ask.replaceChildren(
    T.imports.undoAsk, " ",
    button(T.imports.undo, undo),
    " ",
    button(T.word.cancel, () => showLoad(batch_id)),
  )));
  frame(
    showLoads,
    make("h1", {}, T.imports.oneTitle(load.batch_id, load.source_name)),
    make(
      "p",
      { className: "quiet" },
      [T.named(load.table_label || load.table, load.table), load.by, when(load.loaded_at), LOADED[load.status] || T.imports.notLoaded].join(" · ") +
        (load.rolled_back_at ? ` (${when(load.rolled_back_at)})` : ""),
    ),
    reportList(load.report),
    await rejectedList(batch_id, load.report),
    load.status === "loaded" ? make("p", {}, button(T.imports.viewTable, () => showRows(load.table), { className: "main" })) : null,
    load.status === "loaded" ? ask : null,
  );
}
