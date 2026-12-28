"use strict";

// 프로그램이 넣기 전용 토큰으로 보낸 자료를 보는 화면. 사람이 정할 것을 맨 앞에 모은다.

const FEED_WAYS = { append: "더하기", upsert: "덮어쓰기", replace: "묶음마다 바꾸기" };
const ASKS = {
  new_columns: (proposal, known) => {
    const names = newOf(proposal, known).map((c) => (c.source === c.name ? c.name : `${c.source}(${c.name})`));
    return `처음 보는 컬럼이 왔습니다: ${names.join(", ")}.`;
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

// 막대로 그리는 조각의 수.
const MOST_STROKES = 200;

const isAdmin = () => person.role === "admin";
const nameOf = (feed) => feed.table_label || feed.dataset;
const newOf = (proposal, known) => proposal.columns.filter((column) => !Object.hasOwn(known, column.name));
// 보내온 이름을 화면에 적을 이름으로 다듬는다. 줄바꿈이나 보이지 않는 글자가 있으면 저장할 수 없다.
const plainName = (text, other) => {
  const shown = text.replace(/\p{Cf}/gu, "").replace(/[\p{C}\p{Z}]+/gu, " ").trim();
  return [...shown].slice(0, 60).join("").trim() || other;
};
const listOf = (names, most = 6) =>
  names.length > most ? `${names.slice(0, most).join(", ")} 외 ${count(names.length - most)}가지` : names.join(", ");
const titled = (name, small) => make("span", {}, make("span", { className: "name" }, name), make("small", {}, small));

async function showFeeds() {
  const { feeds, waiting, runs } = (await call("/v1/feeds")).data;
  const settled = feeds.filter((feed) => feed.table);
  const listed = feeds.filter((feed) => feed.table || feed.proposal);
  const stopped = waiting.filter((piece) => !piece.answered);
  const turns = turnsOf(feeds, stopped);
  frame(
    showFeeds,
    turns.length ? turnBand(turns) : calm(settled, stopped),
    runs.length ? lastRun(runs, feeds, stopped) : null,
    waiting.length ? make("h2", {}, "멈춘 조각") : null,
    waiting.length ? stoppedList(waiting, feeds) : null,
    listed.length ? make("h2", {}, "들어오는 자료") : null,
    make("p", { className: "quiet" }, "백업과 접근 기록이 아직 없으니 공시 같은 공개 자료만 받으세요."),
    listed.length ? feedList(listed, stopped) : null,
    runs.length ? make("h2", {}, "최근의 수집") : null,
    runs.length ? runList(runs) : null,
  );
}

// ---------- 사람이 정할 것 ----------

// 번호의 모양이 나왔는데 아직 답하지 않은 컬럼. `kind`가 "not_sealable"이면 그 가운데 가릴 수 없는 것.
function numbersIn(feed, stopped, kind = "numbers") {
  const pieces = stopped.filter((piece) => piece.feed_id === feed.feed_id);
  return [...new Set(pieces.flatMap((piece) => piece[kind]))];
}

function turnsOf(feeds, stopped) {
  const asked = feeds.filter((feed) => feed.proposal);
  // 한 프로그램이 처음 보낸 자료는 몇 가지든 한 건으로 묻는다.
  const fresh = new Map();
  for (const feed of asked.filter((one) => !one.table)) {
    fresh.set(feed.service, [...(fresh.get(feed.service) || []), feed]);
  }
  return [
    ...[...fresh.values()].map(newTurn),
    ...asked.filter((feed) => feed.table).map((feed) => askedTurn(feed, numbersIn(feed, stopped))),
    ...feeds
      .filter((feed) => feed.table && !feed.table_hidden && !feed.proposal && numbersIn(feed, stopped).length)
      .map((feed) => numbersTurn(feed, numbersIn(feed, stopped), numbersIn(feed, stopped, "not_sealable"))),
  ];
}

function turnBand(turns) {
  return make(
    "section",
    { className: "turn-band" },
    make("h1", {}, `${isAdmin() ? "정해 주실" : "관리자가 정할"} 것이 ${count(turns.length)}건 있습니다`),
    make("p", {}, "정하고 나면 다음부터는 묻지 않고 넣습니다."),
    make(
      "ul",
      { className: "turn-list" },
      ...turns.map(([name, small, ...buttons]) =>
        make(
          "li",
          {},
          make("p", {}, titled(name, small)),
          isAdmin() ? make("div", { className: "actions" }, ...buttons.filter(Boolean)) : null,
        ),
      ),
    ),
  );
}

function newTurn(feeds) {
  const [feed] = feeds;
  const alone = feeds.length === 1;
  const columns = feeds.reduce((sum, one) => sum + one.proposal.columns.length, 0);
  return [
    alone ? feed.dataset : `처음 온 자료 ${count(feeds.length)}가지`,
    `${feed.service} 프로그램이 처음 보냈습니다. ${alone ? "" : `${listOf(feeds.map((one) => one.dataset))}. `}` +
      `컬럼 ${count(columns)}개의 이름과 타입은 채워 두었습니다.`,
    button("넣을 곳 정하기", () => showDecide(feeds), { className: "main" }),
    alone ? button("치우기", () => dismissFeed(feed), { className: "link" }) : null,
  ];
}

function askedTurn(feed, numbers) {
  const { proposal, columns } = feed;
  const { reasons } = proposal;
  const added = newOf(proposal, columns);
  const told = proposal.numbers || [];
  // 보낸 쪽이 이름을 적었고 살필 것이 없는 컬럼은 바로 더한다. 표에 이미 있는 이름이면 더할 수 없다.
  const plain = added.every(
    (c) => c.source !== c.name && !c.pii_types.length && !told.includes(c.name) && !feed.existing.includes(c.name),
  );
  const simple = reasons.length === 1 && reasons[0] === "new_columns" && plain && !numbers.length && !feed.table_hidden;
  const add = () =>
    settleFeed(feed, {
      add: added.map((c) => ({
        name: c.name,
        label: plainName(c.source, c.name),
        type: c.type,
        sensitivity: c.sensitivity,
      })),
      columns: [...sameColumns(feed), ...added.map(({ name }) => ({ name, column: name }))],
    });
  return [
    nameOf(feed),
    reasons.map((reason) => (ASKS[reason] || (() => "넣을 곳을 다시 정하세요."))(proposal, columns)).join(" "),
    simple ? button("더하고 받기", add, { className: "main" }) : null,
    button(
      reasons.includes("new_columns") ? "컬럼 정하기" : "다시 정하기",
      () => showDecide([feed], { numbers, renewed: [] }),
      { className: simple ? "" : "main" },
    ),
    button("치우기", () => dismissFeed(feed), { className: "link" }),
  ];
}

// 번호의 모양이 나온 컬럼은 이 자리에서 답한다. 하나라도 가릴 수 없는 컬럼이면 표에서 정한다.
function numbersTurn(feed, numbers, notSealable) {
  const answer = (replacement) => () =>
    settleFeed(feed, {
      columns: sameColumns(feed).map((one) => ({
        ...one,
        replacement: numbers.includes(one.name) ? replacement : null,
      })),
    });
  // 가리지 않고 넣은 번호는 다시 가릴 수 없다. 한 번 잘못 누른 것으로 넣지 않게 다시 묻는다.
  const keep = button("그런 번호가 아님", () => keep.parentElement.replaceChildren(
    "가리지 않고 그대로 저장합니다.",
    button("정말 그런 번호가 아님", answer("keep")),
    button("그만두기", showFeeds, { className: "link" }),
  ));
  return [
    nameOf(feed),
    `주민등록번호나 카드번호와 같은 모양이 나온 컬럼이 있어 멈췄습니다: ${numbers.join(", ")}.`,
    notSealable.length || numbers.some((name) => feed.group_by.includes(name))
      ? null
      : button("가려서 넣기", answer("inside"), { className: "main" }),
    keep,
    button("하나씩 정하기", () => showDecide([feed], { numbers, renewed: [] }), { className: "link" }),
  ];
}

const sameColumns = (feed) => Object.entries(feed.columns).map(([name, column]) => ({ name, column }));

// 확정할 자료 하나. 이 화면을 연 뒤에 누가 다시 정했으면 서버가 거절한다.
const seenAs = ({ feed_id, confirmed_at }, plan) => ({ feed_id, confirmed_at, plan });

// 넣는 표와 방법은 그대로 두고, 적은 것만 바꿔 확정한다.
async function settleFeed(feed, change) {
  const { table, mode, group_by } = feed;
  // 숨긴 컬럼에 정해 둔 것은 서버가 그대로 둔다.
  const renewed = feed.renewed.filter((name) => feed.columns[name]);
  await call("/v1/feeds/confirm", {
    feeds: [seenAs(feed, { table, mode, group_by, renewed, ...change })],
  });
  await showFeeds();
  tell("정했습니다. 프로그램이 다시 보내면 들어갑니다.");
}

async function dismissFeed(feed) {
  await call(`/v1/feeds/${feed.feed_id}/dismiss`, {});
  await showFeeds();
  tell("치웠습니다. 프로그램이 다시 보내면 다시 묻습니다.");
}

// 정할 것이 없을 때의 머리말.
function calm(settled, stopped) {
  if (stopped.length) {
    return make(
      "section",
      {},
      make("h1", {}, `조각 ${count(stopped.length)}개가 멈췄습니다`),
      make("p", {}, "까닭을 보고, 넣을지 받지 않을지 정해 주세요."),
    );
  }
  const last = settled.map((feed) => feed.loaded_at).filter(Boolean).sort().at(-1);
  let text = "아직 정한 자료가 없습니다. '토큰'에서 넣기 전용 토큰을 발급해 프로그램에 넣으세요.";
  if (last) text = `자료 ${count(settled.length)}가지가 묻지 않고 들어옵니다. 마지막으로 온 때는 ${when(last)}입니다.`;
  else if (settled.length) text = `자료 ${count(settled.length)}가지를 받기로 했습니다. 프로그램이 보내기를 기다립니다.`;
  return make("section", { className: "blank" }, make("h1", {}, "정할 것이 없습니다"), make("p", {}, text));
}

// ---------- 들어오는 것 ----------

// 마지막 수집을 조각마다의 막대로 보인다. 모두 몇 조각인지는 보내오지 않으므로 온 것만 그린다.
function lastRun(runs, feeds, stopped) {
  const stopsIn = (run) => stopped.filter((piece) => piece.service === run.service && piece.run_id === run.run_id);
  const run = runs.find((one) => stopsIn(one).length) || runs[0];
  const stops = stopsIn(run);
  const names = feeds.filter((feed) => run.feeds.includes(feed.feed_id)).map(nameOf);
  const name = names.length > 1 ? `${names[0]} 외 ${count(names.length - 1)}가지` : names[0];
  const loaded = run.bars.filter(([, status]) => status === "loaded");
  const rows = loaded.reduce((sum, [, , n]) => sum + (n || 0), 0);
  const said = loaded.length ? `조각 ${count(loaded.length)}개, ${count(rows)}행을 받았습니다` : "들어간 조각이 없습니다";
  const isStopped = new Set(stops.map((piece) => piece.piece_no));
  const shown = run.bars.slice(-MOST_STROKES);
  const tallest = Math.max(1, ...shown.map(([, , n]) => n || 0));
  let end = `${josa(name, "가")} 들어왔습니다`;
  if (stops.length) end = `${josa(name, "가")} 들어오다 멈췄습니다`;
  else if (!loaded.length) end = run.rolled_back ? `${josa(name, "를")} 되돌렸습니다` : `${josa(name, "는")} 들어오지 않았습니다`;
  return make(
    "section",
    { className: "run" },
    make(
      "div",
      { className: "run-head" },
      make("h2", {}, `${name}${end}`),
      make("span", { className: "quiet" }, when(run.collected_at)),
    ),
    make(
      "div",
      { className: "strokes", role: "img", "aria-label": `${said}${stops.length ? `. 멈춘 조각은 ${count(stops.length)}개입니다` : ""}` },
      ...shown.map(([piece_no, status, n]) => {
        const kind = { loaded: "in", waiting: isStopped.has(piece_no) ? "stop" : "" }[status] || "";
        const stroke = make("i", { className: kind });
        stroke.style.setProperty("--h", `${Math.round(((n || 0) / tallest) * 100)}%`);
        return stroke;
      }),
    ),
    make(
      "div",
      { className: "run-head" },
      make("span", {}, said),
      stops.length
        ? make(
            "span",
            {},
            make(
              "span",
              { className: "state stop" },
              stops.length === 1 ? `${count(stops[0].piece_no)}번째 조각이 멈춤` : `조각 ${count(stops.length)}개가 멈춤`,
            ),
            " ",
            button("멈춘 조각 보기", () => showPiece(stops.at(-1), feeds), { className: "link" }),
          )
        : null,
    ),
  );
}

// 사람이 답해 두어, 다시 오기를 기다리는 조각에 적을 말.
const waitingFor = (piece) =>
  piece.accepted
    ? "넣기로 했습니다. 프로그램이 다시 보내면 들어갑니다."
    : "멈춘 뒤에 넣는 방법을 정했습니다. 프로그램이 다시 보내면 처음부터 다시 검사합니다.";

function stoppedList(waiting, feeds) {
  return grid(
    ["번호", "자료", "까닭", "온 때", ""],
    waiting.map((piece) => [
      piece.batch_id,
      titled(nameOf(feeds.find((feed) => feed.feed_id === piece.feed_id)), `${piece.service} · ${piece.dataset}`),
      piece.answered
        ? waitingFor(piece)
        : piece.report.stops.map((stop) => PIECE_STOPS[stop](piece.report)).join(" "),
      when(piece.created_at),
      button("자세히", () => showPiece(piece, feeds)),
    ]),
  );
}

function stateOf(feed, stopped) {
  const state = (kind, text) => make("span", { className: `state ${kind}` }, text);
  if (feed.proposal) return state("turn", isAdmin() ? "정해 주세요" : "관리자가 정합니다");
  if (feed.table_hidden) return state("off", "표를 숨김");
  if (stopped.some((piece) => piece.feed_id === feed.feed_id)) return state("stop", "멈춤");
  if (feed.loaded_at && new Date(feed.loaded_at) >= new Date(feed.confirmed_at)) return state("done", "들어감");
  return make("span", { className: "quiet" }, "보내기를 기다리는 중");
}

// 누가 무엇이라고 부르며 보내고, 어느 표에 넣는가. 같은 이름은 한 번만 적는다.
function whereOf({ service, dataset, table }) {
  if (!table) return `${service} · 아직 표가 없음`;
  return `${service} · ${dataset}${table === dataset ? "" : ` · 표 ${table}`}`;
}

function feedList(feeds, stopped) {
  const change = (feed) =>
    button(feed.table ? "바꾸기" : "정하기", () => showDecide([feed], { numbers: numbersIn(feed, stopped), renewed: [] }));
  return grid(
    ["자료", "상태", "넣는 방법", "표의 행", "마지막으로 온 때", ""],
    feeds.map((feed) => [
      titled(nameOf(feed), whereOf(feed)),
      stateOf(feed, stopped),
      feed.table
        ? FEED_WAYS[feed.mode] + (feed.group_by.length ? ` (${feed.group_by.join(", ")})` : "")
        : make("span", { className: "empty" }, "정하지 않음"),
      feed.approx_rows === null ? "-" : count(feed.approx_rows),
      when(feed.proposal ? feed.proposed_at : feed.loaded_at),
      isAdmin() && !feed.table_hidden ? change(feed) : "",
    ]),
    [3],
  );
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
    [3, 4, 5, 6],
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
  const hints = { numbers: piece.numbers, renewed: report.renewed || [] };
  const usable = person.role === "admin" && feed.table && !feed.table_hidden;
  frame(
    showFeeds,
    make("h1", {}, `${piece.batch_id}번 조각: ${piece.dataset}`),
    make("p", { className: "quiet" }, `수집 ${piece.run_id}의 ${piece.piece_no}번째 · ${when(piece.collected_at)} · ${piece.slice}`),
    ...report.stops.map((stop) => make("p", { className: "notice" }, PIECE_STOPS[stop](report))),
    piece.answered ? make("p", {}, waitingFor(piece)) : null,
    reportList(report),
    await rejectedList(piece.batch_id, report, "조각의 행"),
    make(
      "p",
      { className: "quiet" },
      "행은 저장하지 않았습니다. " +
        (piece.answered && !piece.accepted
          ? ""
          : "넣기로 하면 프로그램이 다음에 같은 것을 다시 보낼 때 들어갑니다. " +
            "그때 빼거나, 바꾸거나, 지우는 행이나 잃는 값이 이보다 늘었으면 다시 멈춥니다."),
    ),
    make(
      "p",
      {},
      numbers || piece.answered ? null : button("그래도 넣기", accept, { className: "main" }),
      " ",
      hints.numbers.length && usable ? button("번호를 어떻게 할지 고르기", () => showDecide([feed], hints), { className: "main" }) : null,
      !piece.answered && hints.renewed.length && usable
        ? button("달라져도 묻지 않을 컬럼 정하기", () => showDecide([feed], hints))
        : null,
      " ",
      button("받지 않기", refuse),
      " ",
      button("목록으로", showFeeds),
    ),
  );
}
