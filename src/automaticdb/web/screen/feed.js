"use strict";

// 프로그램이 넣기 전용 토큰으로 보낸 자료를 보고, 어디에 넣을지 확정하는 화면.

const FEED_MODES = [
  ["append", "더하기: 새 행만 넣고, 키가 이미 있는 행은 넣지 않습니다"],
  ["upsert", "덮어쓰기: 키가 같은 행은 바꾸고, 없는 행은 더합니다"],
  ["replace", "묶음마다 바꾸기: 보낸 묶음의 행을 모두 새것으로 바꿉니다. 새것에 없는 행은 지웁니다"],
];
const ASKS = {
  new_table: () => "처음 온 자료입니다. 넣을 표를 정하세요.",
  new_columns: (proposal, known) => {
    const names = proposal.columns.map((c) => c.name).filter((name) => !(name in known));
    return `처음 보는 컬럼이 왔습니다(${names.join(", ")}). 넣을 곳을 정하세요.`;
  },
  missing_required: ({ missing }) =>
    `${missing.length ? `있어야 하는 컬럼이 오지 않았습니다(${missing.join(", ")})` : "넣을 컬럼이 하나도 오지 않았습니다"}. 보내는 프로그램을 확인하세요.`,
  table_not_available: () => "넣을 표를 숨겨 두었습니다. '표'에서 되살리면 들어갑니다.",
  mode_changed: ({ mode }) =>
    mode === "replace"
      ? "이번부터 묶음을 통째로 바꾸라고 보냅니다. 하던 대로 넣으면 같은 행이 겹칩니다. 넣는 방법을 다시 정하세요."
      : "묶음마다 바꾸던 자료인데, 이번에는 바뀐 행만 보냈습니다. 넣는 방법을 다시 정하세요.",
  keys_changed: ({ keys }) => `묶음을 가르는 컬럼이 달라졌습니다(${keys.join(", ")}). 넣는 방법을 다시 정하세요.`,
};
const PIECE_STOPS = {
  numbers_found: (report) =>
    `주민등록번호나 카드번호 같은 모양이 있습니다(${report.columns.join(", ")}). 그 컬럼의 번호를 어떻게 할지 고르세요.`,
  too_many_wrong: () => "틀린 행이 5%를 넘습니다. 그 행을 빼고 넣습니다.",
  too_many_superseded: () => "키는 같은데 값이 다른 행이 5%를 넘습니다. 마지막에 나온 행만 넣습니다.",
  too_many_deleted: ({ deleted, renewed = [], vanished = deleted }) =>
    `보낸 묶음 전체나 그 가운데 하나에서, 있던 행의 20%가 넘게 없어집니다. 모두 ${count(deleted)}행을 지웁니다.` +
    (renewed.length
      ? ` 그런데 새로 낼 때마다 달라지는 것으로 보이는 컬럼(${renewed.join(", ")})을 빼고 보면 ${count(vanished)}행만 없어지거나 바뀝니다.`
      : "") +
    // 앞에 정한 컬럼은 이미 빼고 셌다.
    (!renewed.length && vanished !== deleted ? ` 그 가운데 ${count(vanished)}행은 정말 없어지거나 내용이 바뀝니다.` : ""),
  missing_columns: ({ lost, lost_hidden, blank = [] }) => {
    const names = [...lost, ...(lost_hidden ? [`숨긴 컬럼 ${count(lost_hidden)}개`] : [])];
    return (
      `지우는 행에 있던 값이 새 행에는 없습니다(${names.join(", ")}).` +
      (blank.length ? ` 모두 비어서 온 컬럼이 있습니다(${blank.join(", ")}). 보내는 프로그램을 확인하세요.` : "")
    );
  },
  wrong_and_deleted: (report) =>
    `넣지 않는 행이 ${count(report.left_out)}개 있습니다. 표에 있던 행이면, 보냈는데도 지워집니다.`,
  group_split: () => "같은 수집의 다른 조각이 넣은 행을 지웁니다. 한 묶음을 조각 둘에 나눠 보낸 것일 수 있습니다.",
};

// 통째로 바꾸는 것은 보내는 쪽이 그렇게 보낸 자료에서만 고른다. 바뀐 행만 보내는 자료이면 나머지가 지워진다.
const sentAs = (feed) => feed.proposal || feed.sent || { mode: feed.mode || "append", keys: [] };
const groupsOf = (feed) => (sentAs(feed).mode === "replace" ? sentAs(feed).keys : []);

function groupNote(groups, mode) {
  const note = make("p", {});
  const settle = () => {
    const whole = mode.value === "replace";
    note.className = whole ? "quiet" : "notice";
    note.hidden = !mode.value;
    note.textContent = whole
      ? `${groups.join(", ")}의 값이 같은 행이 한 묶음입니다. 파일로 넣은 행도 묶음이 같으면 바뀝니다.`
      : "프로그램은 묶음을 통째로 바꾸라고 보냅니다. 이 방법으로 넣으면 다시 보낸 행이 겹쳐 쌓일 수 있습니다.";
  };
  mode.addEventListener("change", settle);
  settle();
  return note;
}

// 고치거나 새로 낼 때 접수번호 같은 것이 모든 행에서 달라지면, 한 줄만 고쳐도 모두 지워지는 것으로 센다.
const RENEWED = "새로 낼 때마다 달라짐";
const CHOICES_NOTE =
  "금액처럼 긴 숫자가 주민등록번호처럼 보이면 조각이 멈춥니다. 그런 번호가 아닌 컬럼은 '번호'에서 미리 고르세요. " +
  "고르지 않으면 그런 모양이 나올 때 묻습니다.";
const RENEWED_NOTE =
  `'${RENEWED}'은 접수번호나 판의 번호처럼, 고치거나 새로 내면 모든 행에서 바뀌는 컬럼에 고릅니다. ` +
  "그 컬럼의 값은 바뀌거나 비어서 와도 묻지 않고 넣으니, 금액 같은 내용에는 고르지 마세요.";

const feedName = (feed) => `${feed.dataset} (${feed.service})`;

async function showFeeds() {
  const { feeds, waiting, runs } = (await call("/v1/feeds")).data;
  const asked = feeds.filter((feed) => feed.proposal);
  const settled = feeds.filter((feed) => feed.table);
  frame(
    showFeeds,
    make("h1", {}, "프로그램 자료"),
    make(
      "p",
      { className: "quiet" },
      "프로그램이 넣기 전용 토큰으로 보낸 자료입니다. 처음 온 자료와 처음 보는 컬럼이 온 자료는 여기에서 정해야 들어갑니다. " +
        "정한 뒤에는 묻지 않고 넣습니다. 백업과 접근 기록이 아직 없으니 공시 같은 공개 자료만 받으세요.",
    ),
    asked.length ? make("h2", {}, "정해야 하는 자료") : null,
    asked.length
      ? grid(
          ["자료", "까닭", "온 때", ""],
          asked.map((feed) => [
            feedName(feed),
            feed.proposal.reasons.map((reason) => ASKS[reason](feed.proposal, feed.columns)).join(" "),
            when(feed.proposed_at),
            person.role === "admin"
              ? make("span", {}, button("정하기", () => showFeed(feed)), " ", button("치우기", () => dismissFeed(feed)))
              : "관리자가 정합니다",
          ]),
        )
      : null,
    waiting.length ? make("h2", {}, "멈춘 조각") : null,
    waiting.length
      ? grid(
          ["번호", "자료", "까닭", "온 때", ""],
          waiting.map((piece) => [
            piece.batch_id,
            `${piece.dataset} (${piece.service})`,
            piece.accepted
              ? "넣기로 했습니다. 다시 보내면 들어갑니다."
              : piece.report.stops.map((stop) => PIECE_STOPS[stop](piece.report)).join(" "),
            when(piece.created_at),
            button("자세히", () => showPiece(piece, feeds)),
          ]),
        )
      : null,
    make("h2", {}, "들어오는 자료"),
    settled.length
      ? grid(
          ["자료", "넣는 표", "넣는 방법", "정한 때", ""],
          settled.map((feed) => [
            feedName(feed),
            `${feed.table_label} (${feed.table})${feed.table_hidden ? " · 숨김" : ""}`,
            labelOf(FEED_MODES, feed.mode).split(":")[0] + (feed.group_by.length ? ` (${feed.group_by.join(", ")})` : ""),
            when(feed.confirmed_at),
            feed.table_hidden || person.role !== "admin" ? "" : button("바꾸기", () => showFeed(feed)),
          ]),
        )
      : make("p", { className: "quiet" }, "아직 정한 자료가 없습니다. '토큰'에서 넣기 전용 토큰을 발급해 프로그램에 넣으세요."),
    runs.length ? make("h2", {}, "최근의 수집") : null,
    runs.length ? runList(runs) : null,
  );
}

async function dismissFeed(feed) {
  await call(`/v1/feeds/${feed.feed_id}/dismiss`, {});
  await showFeeds();
  tell("치웠습니다. 프로그램이 다시 보내면 다시 묻습니다.");
}

function runList(runs) {
  return grid(
    ["수집", "자료", "조각", "더함", "바뀜", "지움", "뺀 행", "수집한 때", ""],
    runs.map((run) => {
      const missing = [...new Set((run.missing || []).flat())];
      const undo = async () => {
        const { rolled_back } = (await call("/v1/feeds/runs/rollback", { service: run.service, run_id: run.run_id })).data;
        await showFeeds();
        tell(`조각 ${count(rolled_back)}개를 되돌렸습니다.`);
      };
      // 한 번 잘못 누른 것으로 되돌리지 않게 다시 묻는다.
      const ask = make("span", {}, button("되돌리기", () => ask.replaceChildren(
        "이 수집이 넣은 것을 모두 되돌리고, 남은 조각도 받지 않습니다. ",
        button("정말 되돌리기", undo),
        " ",
        button("그만두기", showFeeds),
      )));
      const states = [
        [run.loaded, "들어감"],
        [run.waiting, "멈춤"],
        [run.rolled_back, "되돌림"],
      ];
      return [
        run.run_id,
        make(
          "div",
          { className: "looks" },
          `${run.datasets.join(", ")} (${run.service})`,
          missing.length ? make("span", { className: "warned" }, `오지 않은 컬럼: ${missing.join(", ")}`) : null,
        ),
        states.filter(([n]) => n).map(([n, text]) => `${text} ${count(n)}`).join(", ") || "넣지 않음",
        count(run.added || 0),
        count(run.changed || 0),
        count(run.deleted || 0),
        count(run.left_out || 0),
        when(run.collected_at),
        run.loaded ? ask : "",
      ];
    }),
  );
}

async function showPiece(piece, feeds) {
  const { report } = piece;
  const feed = feeds.find((one) => one.feed_id === piece.feed_id);
  const path = `/v1/feeds/pieces/${piece.batch_id}`;
  const numbers = report.stops.includes("numbers_found");
  const accept = async () => {
    const { stops, changed, deleted, left_out, vanished, losing } = report;
    await call(`${path}/accept`, { stops, changed, deleted, left_out, vanished, losing });
    await showFeeds();
    tell("넣기로 했습니다. 프로그램이 다시 보내면 들어갑니다.");
  };
  const refuse = async () => {
    await call(`${path}/refuse`, {});
    await showFeeds();
    tell("받지 않기로 했습니다.");
  };
  // 이 조각을 보고 정할 것. 번호를 어떻게 할지와, 달라져도 묻지 않을 컬럼이다.
  const hints = { numbers: numbers ? report.columns : [], renewed: report.renewed || [] };
  const usable = person.role === "admin" && feed.table && !feed.table_hidden;
  frame(
    showFeeds,
    make("h1", {}, `${piece.batch_id}번 조각: ${piece.dataset}`),
    make("p", { className: "quiet" }, `수집 ${piece.run_id}의 ${piece.piece_no}번째 · ${when(piece.collected_at)} · ${piece.slice}`),
    ...report.stops.map((stop) => make("p", { className: "notice" }, PIECE_STOPS[stop](report))),
    reportList(report),
    await rejectedList(piece.batch_id, report, "조각의 행"),
    make(
      "p",
      { className: "quiet" },
      "행은 저장하지 않았습니다. 넣기로 하면 프로그램이 다음에 같은 것을 다시 보낼 때 들어갑니다. " +
        "그때 빼거나, 바꾸거나, 지우는 행이나 잃는 값이 이보다 늘었으면 다시 멈춥니다.",
    ),
    make(
      "p",
      {},
      numbers || piece.accepted ? null : button("그래도 넣기", accept, { className: "main" }),
      " ",
      numbers && usable ? button("번호를 어떻게 할지 고르기", () => showFeed(feed, undefined, hints), { className: "main" }) : null,
      !numbers && hints.renewed.length && usable
        ? button("달라져도 묻지 않을 컬럼 정하기", () => showFeed(feed, undefined, hints))
        : null,
      " ",
      button("받지 않기", refuse),
      " ",
      button("목록으로", showFeeds),
    ),
  );
}

// ---------- 넣을 곳 정하기 ----------

// `hints`는 멈춘 조각을 보고 왔을 때, 그 조각에서 찾은 것이다.
async function showFeed(feed, chosen = undefined, hints = { numbers: [], renewed: [] }) {
  // 넣을 표를 바꿔 보아도, 고르거나 뺀 것이 남는다.
  hints.picked ??= new Set([...feed.renewed, ...hints.renewed]);
  const { tables } = (await call("/v1/tables")).data;
  const places = tables.filter((table) => table.accepts_files);
  // 같은 이름의 표가 이미 있으면 그 표를 먼저 권한다.
  const same = places.find((table) => table.name === feed.target);
  const table = chosen ?? feed.table ?? (same ? same.name : "");
  const place = choice([["", "새 표로 만들기"], ...places.map((t) => [t.name, `${t.label} (${t.name})`])], table);
  place.addEventListener("change", action(() => showFeed(feed, place.value, hints)));
  // 앞에 정한 컬럼과 이번에 온 컬럼을 모두 보인다.
  const told = new Map((feed.proposal ? feed.proposal.columns : []).map((c) => [c.name, c]));
  for (const name of Object.keys(feed.columns)) {
    if (!told.has(name)) told.set(name, { name, source: name, type: "text", sensitivity: null });
  }
  const columns = [...told.values()];
  const save = async (plan) => {
    await call(`/v1/feeds/${feed.feed_id}/confirm`, plan);
    await showFeeds();
    tell("정했습니다. 프로그램이 다시 보내면 들어갑니다.");
  };
  const target = table ? (await call(`/v1/tables/${encodeURIComponent(table)}`)).data : null;
  frame(
    showFeeds,
    make("h1", {}, `${feed.dataset} 넣을 곳 정하기`),
    make("p", { className: "quiet" }, `${feed.service} 프로그램이 ${feed.target}(이)라는 이름으로 보냅니다.`),
    field("넣을 표", place),
    target ? feedInto(feed, columns, target, save, hints) : feedNew(feed, columns, save, hints),
  );
}

function toldColumn(column) {
  return make(
    "div",
    { className: "looks" },
    make("strong", {}, column.name),
    column.source === column.name ? null : make("span", { className: "quiet" }, column.source),
    column.pii_types && column.pii_types.length
      ? make("span", { className: "warned" }, `보내는 쪽의 표시: ${column.pii_types.join(", ")}`)
      : null,
  );
}

// 묶음을 가르는 컬럼의 값은 가릴 수 없다.
const hidingFor = (group) => [["", "아직 답하지 않음"], ...HIDING.filter(([one]) => !group || !seals(one))];

function renewedBox(name, { picked }) {
  const box = make("input", { type: "checkbox", checked: picked.has(name), "aria-label": `${name} ${RENEWED}` });
  box.addEventListener("change", () => (box.checked ? picked.add(name) : picked.delete(name)));
  return { box, label: make("label", {}, box, ` ${RENEWED}`) };
}

// 가리는 컬럼은 글자이고 등급이 L3이다. 가리지 않기로 되돌리면 앞에 고른 것도 되돌린다.
function hidingSwitch(type, level) {
  let before = null;
  return (hidden) => {
    if (hidden && !before) before = [type.value, level.value];
    if (hidden) [type.value, level.value] = ["text", "L3"];
    else if (before) [[type.value, level.value], before] = [before, null];
  };
}

function feedNew(feed, columns, save, hints) {
  const groups = groupsOf(feed);
  const keys = feed.proposal && !groups.length ? feed.proposal.keys : [];
  const mode = choice(
    FEED_MODES.filter(([one]) => one !== "replace" || groups.length),
    sentAs(feed).mode,
  );
  const rows = columns.map((column) => {
    const named = (control, text) => {
      control.setAttribute("aria-label", `${column.name} ${text}`);
      return control;
    };
    const row = {
      column,
      take: named(make("input", { type: "checkbox", checked: true }), "넣기"),
      label: named(make("input", { value: column.source.slice(0, 60).trim() || column.name, maxLength: 60 }), "이름"),
      type: named(choice(TYPES, column.type), "타입"),
      key: named(make("input", { type: "checkbox", checked: keys.includes(column.name) }), "키"),
      level: named(choice(LEVELS, column.sensitivity), "등급"),
      hide: named(choice(hidingFor(groups.includes(column.name))), "번호"),
      renewed: renewedBox(column.name, hints),
    };
    const turn = hidingSwitch(row.type, row.level);
    const settle = () => {
      const whole = mode.value === "replace";
      const group = whole && groups.includes(column.name);
      const hidden = seals(row.hide.value);
      // 묶음을 가르는 컬럼은 꼭 넣고, 값이 달라지지 않게 글자로 둔다.
      turn(hidden);
      if (group) [row.take.checked, row.type.value] = [true, "text"];
      if (whole || hidden) row.key.checked = false;
      row.take.disabled = group;
      row.label.disabled = row.hide.disabled = !row.take.checked;
      row.level.disabled = hidden || !row.take.checked;
      row.type.disabled = group || hidden || !row.take.checked;
      row.key.disabled = whole || hidden || !row.take.checked;
      row.renewed.label.hidden = !whole || group || !row.take.checked;
    };
    row.take.addEventListener("change", settle);
    row.hide.addEventListener("change", settle);
    mode.addEventListener("change", settle);
    settle();
    return row;
  });
  const label = make("input", { required: true, maxLength: 60, value: feed.dataset.slice(0, 60) });
  const name = make("input", { required: true, maxLength: 63, value: feed.target, spellcheck: false });
  const meaning = make("input", { required: true, maxLength: 60, placeholder: "예: 공시 한 건" });
  const about = make("input", { maxLength: 1000 });
  const whose = choice([
    ["", "고르세요"],
    ["nobody", "사람의 정보가 없음"],
    ["no_column", "사람의 정보가 있지만, 누구인지 알려 주는 컬럼이 없음"],
    ...columns.map((c) => [`column:${c.name}`, `'${c.source}' 컬럼이 누구인지 알려 줌`]),
  ]);
  const send = action(async () => {
    const taken = rows.filter((row) => row.take.checked);
    if (!whose.value) return tell("누구의 정보인지 고르세요. 사람의 정보가 없는 것도 답입니다.", true);
    if (mode.value === "upsert" && !taken.some((row) => row.key.checked)) {
      return tell("덮어쓰려면 줄을 구분하는 키를 고르세요.", true);
    }
    const [answer, column = null] = whose.value.split(":");
    await save({
      table: name.value,
      mode: mode.value,
      group_by: mode.value === "replace" ? groups : [],
      renewed: rows.filter(isRenewed).map((row) => row.column.name),
      columns: rows.map((row) => ({ name: row.column.name, column: row.take.checked ? row.column.name : null })),
      new_table: {
        name: name.value,
        label: label.value,
        row_meaning: meaning.value,
        description: about.value,
        subject: { answer, column },
        columns: taken.map((row) => ({
          name: row.column.name,
          label: row.label.value,
          type: row.type.value,
          is_key: row.key.checked,
          sensitivity: row.level.value || null,
          replacement: row.hide.value || null,
        })),
      },
    });
  });
  return make(
    "form",
    { onsubmit: send },
    make(
      "div",
      { className: "pair" },
      field("표의 이름", label),
      field("DB에서 쓸 이름(영어 소문자)", name),
      field("한 줄은 무엇인가", meaning),
      field("설명(없어도 됩니다)", about),
    ),
    make("h2", {}, "컬럼"),
    make("p", { className: "quiet" }, "키는 줄을 구분하는 컬럼입니다. 키가 있어야 덮어쓸 수 있습니다. 넣지 않는 컬럼은 와도 버립니다."),
    make("p", { className: "quiet" }, CHOICES_NOTE),
    groups.length ? make("p", { className: "quiet" }, RENEWED_NOTE) : null,
    grid(
      ["넣기", "보내는 컬럼", "이름", "타입과 키", "번호와 등급"],
      rows.map((row) => [
        row.take,
        toldColumn(row.column),
        row.label,
        make("div", { className: "stack" }, row.type, make("label", {}, row.key, " 키"), row.renewed.label),
        make("div", { className: "stack" }, row.hide, row.level),
      ]),
    ),
    field("누구의 정보인가", whose),
    field("넣는 방법", mode),
    groups.length ? groupNote(groups, mode) : null,
    make("button", { type: "submit", className: "main" }, "표를 만들고 받기"),
  );
}

const isRenewed = (row) => row.renewed.box.checked && !row.renewed.label.hidden;

function feedInto(feed, columns, target, save, hints) {
  const known = feed.table === target.name ? feed.columns : {};
  const usable = target.columns.filter((c) => c.name !== "row_no");
  const hidden = feed.table === target.name ? feed.hidden : [];
  const groups = groupsOf(feed);
  const hasKey = usable.some((c) => c.is_key);
  const wanted = feed.mode || sentAs(feed).mode;
  const usableModes = { append: true, upsert: hasKey, replace: groups.length && !hasKey };
  const modes = FEED_MODES.filter(([one]) => usableModes[one]);
  // 쓰던 방법을 쓸 수 없으면 다른 것을 골라 주지 않는다. 덮어쓰던 것을 더하면 같은 행이 겹친다.
  const fits = modes.some(([one]) => one === wanted);
  const mode = choice(fits ? modes : [["", "고르세요"], ...modes], fits ? wanted : "");
  const answered = new Map(target.columns.map((c) => [c.name, c.replacement]));
  const rows = columns.map((column) => {
    const group = groups.includes(column.name);
    const isNew = !(column.name in known);
    const guess = usable.some((c) => c.name === column.name) ? column.name : "";
    const into = choice(
      [
        ["", "넣지 않음"],
        ...usable.map((c) => [c.name, `${c.label} (${c.name})`]),
        ...(usable.some((c) => c.name === column.name) ? [] : [["+", "새 컬럼으로 더하기"]]),
      ],
      isNew ? guess : known[column.name],
      { "aria-label": `${column.name} 넣을 컬럼` },
    );
    const level = choice(LEVELS, column.sensitivity, { "aria-label": `${column.name} 등급` });
    const type = choice(TYPES, column.type, { "aria-label": `${column.name} 타입` });
    const hide = choice(hidingFor(group), "", { "aria-label": `${column.name} 번호` });
    const renewed = renewedBox(column.name, hints);
    const row = { column, into, level, type, hide, renewed, isNew, found: hints.numbers.includes(column.name) };
    const turn = hidingSwitch(type, level);
    const settle = () => {
      const made = into.value === "+";
      const hidden = made && seals(hide.value);
      turn(hidden);
      if (group) type.value = "text";
      level.hidden = type.hidden = !made;
      type.disabled = group || hidden;
      level.disabled = hidden;
      // 이미 답한 컬럼은 '표'에서 바꾼다.
      hide.hidden = !into.value || Boolean(answered.get(into.value));
      renewed.label.hidden = mode.value !== "replace" || group || !into.value;
    };
    // 번호의 답은 고른 컬럼에 한 것이다. 다른 컬럼으로 옮기지 않는다.
    into.addEventListener("change", () => (hide.value = ""));
    for (const control of [into, hide, mode]) control.addEventListener("change", settle);
    settle();
    return row;
  });
  const send = action(async () => {
    if (!mode.value) return tell("넣는 방법을 고르세요.", true);
    const left = rows.find((row) => row.found && !row.hide.hidden && !row.hide.value);
    if (left) return tell(`'${left.column.name}' 컬럼에 번호 모양이 있습니다. 어떻게 할지 고르세요.`, true);
    await save({
      table: target.name,
      mode: mode.value,
      group_by: mode.value === "replace" ? groups : [],
      renewed: rows.filter(isRenewed).map((row) => row.column.name),
      add: rows
        .filter((row) => row.into.value === "+")
        .map((row) => ({
          name: row.column.name,
          label: row.column.source.slice(0, 60).trim() || row.column.name,
          type: row.type.value,
          sensitivity: row.level.value || null,
          replacement: row.hide.value || null,
        })),
      columns: rows.map((row) => ({
        name: row.column.name,
        column: row.into.value === "+" ? row.column.name : row.into.value || null,
        replacement: row.into.value === "+" || row.hide.hidden ? null : row.hide.value || null,
      })),
    });
  });
  return make(
    "form",
    { onsubmit: send },
    hints.renewed.length && groups.length && !hasKey
      ? make(
          "p",
          { className: "notice" },
          `멈춘 조각에서 찾은 컬럼을 '${RENEWED}'으로 골라 두었습니다(${hints.renewed.join(", ")}). 맞지 않는 것은 빼고 '이대로 받기'를 누르세요.`,
        )
      : null,
    make("p", { className: "quiet" }, CHOICES_NOTE),
    groups.length && !hasKey ? make("p", { className: "quiet" }, RENEWED_NOTE) : null,
    grid(
      ["보내는 컬럼", "넣을 컬럼", "번호, 새 컬럼의 타입과 등급"],
      rows.map((row) => [
        toldColumn(row.column),
        make(
          "div",
          {},
          row.into,
          row.isNew ? make("span", { className: "warned" }, "처음 보는 컬럼입니다") : null,
          row.found ? make("span", { className: "warned" }, "주민등록번호나 카드번호 같은 모양이 있습니다") : null,
          hidden.includes(row.column.name)
            ? make("span", { className: "quiet" }, "숨긴 컬럼에 넣던 것입니다. 그대로 두면, 되살렸을 때 다시 들어갑니다.")
            : null,
        ),
        make("div", { className: "stack" }, row.hide, row.type, row.level, row.renewed.label),
      ]),
    ),
    field("넣는 방법", mode),
    groups.length && !hasKey ? groupNote(groups, mode) : null,
    make("button", { type: "submit", className: "main" }, "이대로 받기"),
  );
}
