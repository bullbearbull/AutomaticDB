"use strict";

// CSV를 올려 표에 넣는 화면. 파일을 읽어 보고, 넣을 곳을 정하고, 검사한 다음에 넣는다.

const TYPES = [
  ["text", "글자"],
  ["bigint", "정수"],
  ["numeric", "소수"],
  ["date", "날짜"],
  ["timestamp", "날짜와 시각"],
  ["timestamptz", "날짜와 시각(시간대)"],
  ["boolean", "참/거짓"],
];
const LEVELS = [
  ["", "아직 보지 않음"],
  ["L0", "해당 없음"],
  ["L1", "주의(사업자등록번호 등)"],
  ["L2", "개인정보(이름, 연락처 등)"],
  ["L3", "고유한 번호(주민등록번호 등)"],
];
const HIDING = [
  ["resident", "주민등록번호 가리기"],
  ["foreigner", "외국인등록번호 가리기"],
  ["passport", "여권번호 가리기"],
  ["license", "운전면허번호 가리기"],
  ["identity", "통관부호 등 신분 번호 가리기"],
  ["card", "카드번호 가리기"],
  ["account", "계좌번호 가리기"],
  ["other", "그 밖의 값 전체 가리기"],
  ["inside", "글 속의 번호만 가리기"],
  ["keep", "그런 번호가 아님"],
];
const ROW_ASK = "한 줄에 담긴 것(없어도 됩니다)";
const ROW_EXAMPLE = "예: 발주 한 건";
const DELIMITERS = [
  [",", "쉼표"],
  ["\t", "탭"],
  [";", "쌍반점(;)"],
  ["|", "세로줄(|)"],
];
const MODES = [
  ["append", "더하기: 새 행만 넣고, 키가 이미 있는 행은 넣지 않습니다"],
  ["upsert", "덮어쓰기: 키가 같은 행은 바꾸고, 없는 행은 더합니다"],
  ["replace", "통째로 바꾸기: 파일에 없는 행은 지웁니다"],
];
const WRONG = {
  misaligned_row: "칸 수가 제목과 다른 행",
  cast_error: "타입에 맞지 않는 값이 있는 행",
  not_null_violation: "비면 안 되는 칸이 빈 행",
  pk_duplicate: "키가 이미 있거나 겹친 행",
  fk_orphan: "이은 표에 없는 값을 가리키는 행",
  superseded: "같은 키의 뒤 행이 대신한 행",
};
const STOPS = {
  too_many_wrong: () => "틀린 행이 5%를 넘습니다. 그 행을 빼고 넣습니다.",
  too_many_superseded: () => "키는 같은데 값이 다른 행이 5%를 넘습니다. 마지막에 나온 행만 넣습니다.",
  wrong_and_deleted: (report) =>
    `넣지 않는 행이 ${count(wrongRows(report))}개 있습니다. 표에 이미 있던 행이면, 파일에 있어도 표에서 지워집니다.`,
  too_many_deleted: (report) => `표에 있던 행의 20%가 넘는 ${count(report.deleted)}행을 지웁니다.`,
  missing_columns: (report) =>
    `파일에 없는 컬럼이 있습니다(${report.missing_columns.join(", ")}). 새로 들어오는 행은 그 칸이 빕니다.`,
};
const LOADED = { loaded: "들어 있음", rolled_back: "되돌림" };
// 서버가 한 번에 받는 크기와 같다. 보내기 전에 알려 준다.
const MOST_BYTES = 50 * 1024 * 1024;

const count = (number) => Number(number).toLocaleString("ko-KR");
const seals = (replacement) => Boolean(replacement) && replacement !== "keep";
const labelOf = (pairs, key) => (pairs.find(([one]) => one === key) || [null, key])[1];

// 여는 열쇠를 잃으면 원래 값을 다시 볼 수 없으므로, 적어 둘 때까지 알린다.
async function keyNotice() {
  if (person.role !== "admin") return null;
  const key = (await call("/v1/number-key")).data.number_key;
  if (!key || (key.available && (key.shown_at || !key.in_use))) return null;
  return make(
    "p",
    { className: "notice" },
    key.available
      ? "가린 번호를 여는 열쇠를 아직 적어 두지 않았습니다. 이 PC가 망가지면 원래 값을 다시 볼 수 없습니다. " +
          "서버 PC의 터미널에서 automaticdb number-key 를 실행해 나온 글자를 다른 곳에 보관하세요."
      : "가린 번호를 여는 열쇠가 서버 PC에 없습니다. " +
          "서버 PC의 터미널에서 automaticdb number-key --restore 로 적어 둔 열쇠를 되살리세요.",
  );
}

async function showLoads(chosen = "") {
  const { tables } = (await call("/v1/tables")).data;
  const { loads } = (await call("/v1/loads")).data;
  const places = tables.filter((table) => table.accepts_files).map((t) => [t.name, `${t.label} (${t.name})`]);
  if (person.role === "admin") places.unshift(["", "새 표로 만들기"]);
  const file = make("input", { type: "file", required: true, accept: ".csv,.tsv,.txt,text/csv" });
  const table = choice(places, chosen);
  // 맥은 한글 파일 이름을 자모로 풀어서 준다.
  const read = () => {
    const [one] = file.files;
    if (one.size > MOST_BYTES) {
      throw new ApiError({
        code: "too_large",
        message: "파일이 50MB를 넘습니다.",
        what_to_do: "파일을 나누어 올리세요. 나눈 파일마다 제목 줄이 있어야 합니다.",
      });
    }
    return readFile({ file: one, name: one.name.normalize("NFC"), table: table.value || null, reading: {} });
  };
  frame(
    showLoads,
    make("h1", {}, "넣기"),
    await keyNotice(),
    make(
      "p",
      { className: "quiet" },
      "CSV 파일을 50MB까지 받습니다. 엑셀에서는 'CSV UTF-8(쉼표로 분리)'로 저장하세요. " +
        "검사한 결과를 보고 나서 넣으며, 넣은 뒤에도 되돌릴 수 있습니다.",
    ),
    places.length
      ? make(
          "form",
          { onsubmit: action(read) },
          field("파일", file),
          field("넣을 표", table),
          make("button", { type: "submit", className: "main" }, "파일 읽기"),
        )
      : make("p", {}, "넣을 수 있는 표가 없습니다. 관리자에게 표를 만들어 달라고 하세요."),
    make("h2", {}, "넣은 기록"),
    loads.length ? loadList(loads) : make("p", { className: "quiet" }, "아직 넣은 것이 없습니다."),
  );
}

function loadList(loads) {
  return grid(
    ["번호", "표", "파일", "더함", "바뀜", "지움", "틀림", "넣은 때", "넣은 사람", "상태", ""],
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
      button("자세히", () => showLoad(load.batch_id)),
    ]),
  );
}

const wrongRows = (report) => Object.values(report.rejected).reduce((sum, n) => sum + n, 0);

// ---------- 넣을 곳 정하기 ----------

async function readFile(job) {
  tell("파일을 읽는 중입니다.");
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
  const reasons = found.misaligned.by_reason;
  // 서버는 줄 번호와 보기를 앞부분만 보낸다. 전부인 것처럼 보이지 않게 몇 개인지 적는다.
  const firstLines =
    found.misaligned.lines.length < found.misaligned.count
      ? ` 가운데 처음 ${count(found.misaligned.lines.length)}개`
      : "";
  const firstRows =
    found.misaligned.rows.length < found.misaligned.count
      ? ` 아래에는 처음 ${count(found.misaligned.rows.length)}개만 보입니다.`
      : "";
  return [
    make(
      "p",
      {},
      `${job.name}: ${count(found.rows)}행, ${found.columns.length}열, 칸을 나누는 글자 `,
      delimiter,
    ),
    found.loaded_batch_id
      ? make("p", { className: "notice" }, `같은 파일이 이미 ${found.loaded_batch_id}번으로 들어 있습니다. 다시 넣으려면 먼저 되돌리세요.`)
      : null,
    found.misaligned.count
      ? make(
          "div",
          { className: "notice" },
          `칸 수가 제목과 다른 행이 ${count(found.misaligned.count)}개 있습니다(줄 번호${firstLines} ${found.misaligned.lines.join(", ")}). ` +
            `값이 옆 칸으로 밀렸을 수 있어 이 행은 넣지 않습니다.${firstRows}`,
          grid(
            ["줄", "받은 칸"],
            found.misaligned.rows.map((row) => [row.line, row.cells.map((c) => c || "(빈 칸)").join(" ｜ ")]),
          ),
          reasons.empty_tail ? button("넘친 칸이 비어 있으면 버리고 넣기", () => again({ drop_empty_tail: true })) : null,
          reasons.short ? button("모자란 칸은 빈 값으로 보고 넣기", () => again({ fill_short: true })) : null,
        )
      : null,
    found.line_breaks.cells
      ? make("p", { className: "quiet" }, `칸 안에 줄바꿈이 있는 곳이 ${count(found.line_breaks.cells)}군데 있습니다. 그대로 넣습니다.`)
      : null,
  ];
}

function looks(column) {
  const notes = [];
  const numbers = column.numbers.whole + column.numbers.inside;
  if (numbers) notes.push(`주민등록번호나 카드번호 같은 모양 ${count(numbers)}칸(${column.numbers_line}번째 줄부터)`);
  if (column.contacts) notes.push(`연락처 모양 ${count(column.contacts)}칸`);
  if (column.money) notes.push("금액으로 쓰려면 쉼표와 원 표시를 빼고 저장하세요");
  if (!column.filled) notes.push("모두 비어 있음");
  return make(
    "div",
    { className: "looks" },
    make("strong", {}, column.title || `(제목 없음, ${column.index + 1}번째 열)`),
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
      take: make("input", { type: "checkbox", checked: column.filled > 0, "aria-label": `${column.title} 넣기` }),
      label: make("input", { value: column.label, maxLength: 60, "aria-label": `${column.title} 이름` }),
      name: make("input", { value: column.name, maxLength: 63, spellcheck: false, "aria-label": `${column.title} DB 이름` }),
      type: choice(TYPES, column.type, { "aria-label": `${column.title} 타입` }),
      key: make("input", { type: "checkbox", checked: column === key, "aria-label": `${column.title} 키` }),
      hide: choice([["", asked ? "고르세요" : "그대로 두기"], ...HIDING], column.replacement, {
        "aria-label": `${column.title} 번호`,
      }),
      level: choice(LEVELS, column.contacts ? "L2" : "", { "aria-label": `${column.title} 등급` }),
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
  const meaning = make("input", { maxLength: 60, placeholder: ROW_EXAMPLE });
  const about = make("input", { maxLength: 1000 });
  const whose = choice([
    ["", "고르세요"],
    ["nobody", "사람의 정보가 없음"],
    ["no_column", "사람의 정보가 있지만, 누구인지 알려 주는 열이 없음"],
    ...found.columns.map((c) => [`column:${c.name}`, `'${c.title}' 열이 누구인지 알려 줌`]),
  ]);
  const system = choice([["", "이 표에서 처음 쓰는 번호"], ...systems.map((s) => [s.system_id, `${s.label}와 같은 번호`])]);
  const systemField = field("그 번호는", system);
  const askSystem = () => (systemField.hidden = !systems.length || !whose.value.startsWith("column:"));
  whose.addEventListener("change", askSystem);
  askSystem();

  const send = action(async () => {
    const taken = rows.filter((row) => row.take.checked);
    const left = taken.find((row) => row.asked && !row.hide.value);
    if (left) return tell(`'${left.column.title}' 열에 번호 모양이 있습니다. 어떻게 할지 고르세요.`, true);
    if (!whose.value) return tell("누구의 정보인지 고르세요. 사람의 정보가 없는 것도 답입니다.", true);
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
      `제목이 비슷한 표가 이미 있습니다: ${table.label} (${table.name}). `,
      button("그 표에 넣기", () => readFile({ ...job, table: table.name })),
    ),
  );
  frame(
    showLoads,
    make("h1", {}, "새 표로 만들기"),
    ...readingNotes(job, found),
    ...similar,
    make(
      "form",
      { onsubmit: send },
      make(
        "div",
        { className: "pair" },
        field("표의 이름", label),
        field("DB에서 쓸 이름(영어 소문자)", name),
        field(ROW_ASK, meaning),
        field("설명(없어도 됩니다)", about),
      ),
      make("h2", {}, "열"),
      make(
        "p",
        { className: "quiet" },
        "키는 줄을 구분하는 열입니다(사번, 발주번호 등). 키가 있어야 다음 파일로 덮어쓸 수 있습니다. " +
          "키를 고르지 않으면 프로그램이 번호를 붙입니다. 가린 번호의 원래 값은 잠가서 따로 둡니다.",
      ),
      grid(
        ["넣기", "파일의 열", "이름과 DB 이름", "타입과 키", "번호 가리기와 등급"],
        rows.map((row) => [
          row.take,
          looks(row.column),
          make("div", { className: "stack" }, row.label, row.name),
          make("div", { className: "stack" }, row.type, make("label", {}, row.key, " 키")),
          make("div", { className: "stack" }, row.hide, row.level),
        ]),
      ),
      field("누구의 정보인가", whose),
      systemField,
      make("button", { type: "submit", className: "main" }, "검사하기"),
    ),
  );
}

function drawInto(job, found, target) {
  const known = new Map(target.columns.map((c) => [c.name, c]));
  const admin = person.role === "admin";
  const rows = found.columns.map((column) => {
    const into = choice(
      [
        ["", "넣지 않음"],
        ...target.columns.map((c) => [c.name, `${c.label} (${c.name})`]),
        ...(admin ? [["+", "새 컬럼으로 더하기"]] : []),
      ],
      column.column,
      { "aria-label": `${column.title} 넣을 컬럼` },
    );
    const hide = choice([["", "고르세요"], ...HIDING], "", { "aria-label": `${column.title} 번호` });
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
    if (left) return tell(`'${left.column.title}' 열에 번호 모양이 있습니다. 어떻게 할지 고르세요.`, true);
    for (const row of rows) {
      if (row.into.value === "+") {
        const { name, label, type } = row.column;
        const replacement = row.hide.value || null;
        const made = { name, label: label || name, type: seals(replacement) ? "text" : type, replacement };
        await call("/v1/changes", { action: "column.add", table: target.name, new: made });
        // 뒤에서 멈춰 다시 눌러도 두 번 더하지 않는다.
        known.set(name, made);
        row.into.append(make("option", { value: name }, `${made.label} (${name})`));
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
    make("h1", {}, `${target.label}에 넣기`),
    ...readingNotes(job, found),
    make(
      "form",
      { onsubmit: send },
      grid(
        ["파일의 열", "넣을 컬럼", "번호 가리기"],
        rows.map((row) => [
          looks(row.column),
          make(
            "div",
            {},
            row.into,
            !row.column.column && !row.column.skipped_before
              ? make("span", { className: "warned" }, "처음 보는 열입니다")
              : null,
          ),
          row.hide,
        ]),
      ),
      field("넣는 방법", mode),
      admin ? make("p", { className: "quiet" }, "새 컬럼은 '검사하기'를 누를 때 표에 더합니다. 넣지 않고 그만두어도 남습니다.") : null,
      make("button", { type: "submit", className: "main" }, "검사하기"),
    ),
  );
}

// ---------- 검사하고 넣기 ----------

async function check(job, plan) {
  const { batch_id } = (await call("/v1/loads", plan)).data;
  await sendRows(job, plan, batch_id);
}

async function sendRows(job, plan, batch_id) {
  tell("검사하는 중입니다.");
  const { report } = (await call(`/v1/loads/${batch_id}/rows`, job.file, "PUT")).data;
  tell("");
  await drawCheck(job, plan, batch_id, report);
}

function reportList(report) {
  const lines = [
    ["읽은 행", report.rows_read],
    ["더하는 행", report.added],
    ["바뀌는 행", report.changed],
    ["그대로인 행", report.unchanged],
    ["지우는 행", report.deleted],
    ["더 새것이 있어 그대로 두는 행", report.kept_newer],
    ["지우는 행을 가리키는 다른 표의 행", report.linked],
    ["똑같이 겹쳐 하나만 남긴 행", report.same_twice],
    [WRONG.superseded, report.superseded],
    ["보내는 프로그램이 뺀 행", report.quarantined],
    ...Object.entries(report.rejected).map(([error, n]) => [`넣지 않음: ${WRONG[error] || error}`, n]),
  ];
  return make(
    "dl",
    {},
    ...lines
      .filter(([, n], i) => n || i < 2)
      .flatMap(([text, n]) => [make("dt", {}, text), make("dd", {}, count(n))]),
  );
}

async function rejectedList(batch_id, report, where = "파일의 줄") {
  if (!wrongRows(report) && !report.superseded) return null;
  const { rejected_rows } = (await call(`/v1/loads/${batch_id}`)).data;
  const total = wrongRows(report) + report.superseded;
  const shown = rejected_rows.length < total ? ` 가운데 처음 ${count(rejected_rows.length)}개` : "";
  return make(
    "details",
    {},
    make("summary", {}, `넣지 않는 행의 줄 번호 ${count(total)}개${shown}`),
    grid(
      [where, "까닭", "컬럼"],
      rejected_rows.map((row) => [row.line, WRONG[row.error] || row.error, row.column || "-"]),
    ),
  );
}

async function drawCheck(job, plan, batch_id, report) {
  const accepted = report.stops.map((stop) => make("input", { type: "checkbox", value: stop }));
  const total = report.added + report.changed + report.unchanged;
  const load = make("button", { type: "submit", className: "main" }, "넣기");
  // 확인할 것을 모두 확인해야 누를 수 있다.
  const settle = () => (load.disabled = !total || accepted.some((box) => !box.checked));
  accepted.forEach((box) => box.addEventListener("change", settle));
  settle();
  const send = async (event) => {
    await action(async () => {
      tell("넣는 중입니다.");
      const accept = accepted.map((box) => box.value);
      await call(`/v1/loads/${batch_id}/finish`, { accept });
      await showLoad(batch_id);
      tell("넣었습니다.");
    })(event);
    settle();
  };
  frame(
    showLoads,
    make("h1", {}, "검사한 결과"),
    make("p", { className: "quiet" }, plan.new_table
        ? `${plan.source.name}: 아직 표를 만들지 않았습니다. 넣기를 누르면 ${plan.table} 표를 만들고 넣습니다.`
        : `${plan.source.name}: 아직 넣지 않았습니다. ${plan.table} 표의 행은 그대로입니다.`),
    reportList(report),
    report.missing_columns.length
      ? make("p", { className: "quiet" }, `이 파일에 없는 컬럼: ${report.missing_columns.join(", ")}`)
      : null,
    report.changed + report.unchanged && report.sealed_columns.length
      ? make(
          "p",
          { className: "quiet" },
          `가린 번호(${report.sealed_columns.join(", ")})는 앞의 값과 견줄 수 없어, 그대로인 행도 새 파일의 것으로 바꿉니다.`,
        )
      : null,
    await rejectedList(batch_id, report),
    total ? null : make("p", { className: "notice" }, "넣을 수 있는 행이 없습니다. 파일을 고쳐서 다시 올리세요."),
    make(
      "form",
      { onsubmit: send },
      ...accepted.map((box) => make("label", { className: "notice block" }, box, ` ${STOPS[box.value](report)}`)),
      load,
      " ",
      button("다시 검사하기", () => sendRows(job, plan, batch_id)),
      " ",
      button("그만두기", showLoads),
    ),
  );
}

async function showLoad(batch_id) {
  const load = (await call(`/v1/loads/${batch_id}`)).data;
  const undo = async () => {
    await call(`/v1/loads/${batch_id}/rollback`, {});
    await showLoad(batch_id);
    tell("되돌렸습니다.");
  };
  // 한 번 잘못 누른 것으로 되돌리지 않게 다시 묻는다.
  const ask = make("p", {}, button("되돌리기", () => ask.replaceChildren(
    "이 파일이 더한 행을 지우고, 바꾸거나 지운 행을 앞의 값으로 돌립니다. ",
    button("정말 되돌리기", undo),
    " ",
    button("그만두기", () => showLoad(batch_id)),
  )));
  frame(
    showLoads,
    make("h1", {}, `${load.batch_id}번: ${load.source_name}`),
    make(
      "p",
      { className: "quiet" },
      `${load.table_label || load.table} (${load.table}) · ${load.by} · ${when(load.loaded_at)} · ${LOADED[load.status] || "아직 넣지 않음"}` +
        (load.rolled_back_at ? ` (${when(load.rolled_back_at)})` : ""),
    ),
    reportList(load.report),
    await rejectedList(batch_id, load.report),
    load.status === "loaded" ? make("p", {}, button("표 보기", () => showRows(load.table), { className: "main" })) : null,
    load.status === "loaded" ? ask : null,
  );
}
