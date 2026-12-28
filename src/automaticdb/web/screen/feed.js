"use strict";

// 프로그램이 넣기 전용 토큰으로 보낸 자료를 보는 화면. 사람이 정할 것을 맨 앞에 모은다.

const ASKS = {
  new_columns: (proposal, known) => {
    const names = newOf(proposal, known).map((c) => {
      const { label } = filledOf(c);
      return label === c.name ? c.name : T.named(label, c.name);
    });
    return T.feeds.asks.newColumns(names.join(", "));
  },
  missing_required: ({ missing }) =>
    missing.length ? T.feeds.asks.missing(missing.join(", ")) : T.feeds.asks.nothing,
  table_not_available: () => T.feeds.asks.hidden,
  mode_changed: ({ mode }) =>
    mode === "replace"
      ? T.feeds.asks.toGroups
      : T.feeds.asks.toChanges,
  keys_changed: ({ keys }) => T.feeds.asks.keysChanged(keys.join(", ")),
};
const PIECE_STOPS = {
  numbers_found: (report) =>
    T.feeds.stops.numbers(report.columns.join(", ")),
  too_many_wrong: () => T.imports.stops.too_many_wrong,
  too_many_superseded: () => T.imports.stops.too_many_superseded,
  too_many_deleted: ({ deleted, renewed = [], vanished = deleted }) =>
    T.feeds.stops.deleted(deleted) +
    (renewed.length
      ? T.feeds.stops.deletedBut(renewed.join(", "), vanished)
      : "") +
    // 앞에 정한 컬럼은 이미 빼고 셌다.
    (!renewed.length && vanished !== deleted ? T.feeds.stops.deletedReally(vanished) : ""),
  missing_columns: ({ lost, lost_hidden, blank = [] }) => {
    const names = [...lost, ...(lost_hidden ? [T.feeds.stops.hiddenColumns(lost_hidden)] : [])];
    return (
      T.feeds.stops.lost(names.join(", ")) +
      (blank.length ? T.feeds.stops.blank(blank.join(", ")) : "")
    );
  },
  wrong_and_deleted: (report) =>
    T.feeds.stops.wrongAndDeleted(report.left_out),
  group_split: () => T.feeds.stops.groupSplit,
};

// 막대로 그리는 조각의 수.
const MOST_STROKES = 200;

const isAdmin = () => person.role === "admin";
const newOf = (proposal, known) => proposal.columns.filter((column) => !Object.hasOwn(known, column.name));
// 보내온 이름을 화면에 적을 이름으로 다듬는다. 줄바꿈이나 보이지 않는 글자가 있으면 저장할 수 없다.
const plainName = (text, other) => {
  const shown = text.replace(/\p{Cf}/gu, "").replace(/[\p{C}\p{Z}]+/gu, " ").trim();
  return [...shown].slice(0, 60).join("").trim() || other;
};
// 받은 이름으로 찾는다. constructor처럼 어디에나 있는 이름이면, 적지 않은 것도 있는 것으로 보인다.
const own = (object, name) => (Object.hasOwn(object, name) ? object[name] : undefined);
const nameOf = (feed) => feed.table_label || plainName(feed.described.label || feed.guess.label || "", feed.dataset);
// 프로그램이 그런 번호가 아니라고 적은 까닭을, 까닭이 같은 컬럼끼리 묶는다. 까닭 하나는 한 줄이다. 줄을
// 바꿔 적은 까닭이 화면의 다른 말처럼 보이지 않게 한다.
function reasonsFor(pairs, say = T.feeds.reason) {
  const found = new Map();
  for (const [name, told] of pairs) {
    const reason = (told || "").replace(/\s+/g, " ").trim();
    if (reason) found.set(reason, [...(found.get(reason) || []), name]);
  }
  return [...found].map(([reason, names]) => say(listOf([...new Set(names)]), reason));
}
const listOf = (names, most = 6) =>
  names.length > most ? T.andMore(names.slice(0, most).join(", "), names.length - most) : names.join(", ");
// 이름과, 그 아래에 한 줄씩 적을 말.
const titled = (name, ...lines) =>
  make("span", {}, make("span", { className: "name" }, name), ...lines.map((line) => make("small", {}, line)));

async function showFeeds() {
  const { data } = await call("/v1/feeds");
  const { feeds, waiting, runs } = data;
  const stopped = stoppedIn(data);
  const [top, list] = [topPart(data), listPart(data)];
  refreshNames(data, [top, list]);
  frame(
    showFeeds,
    top,
    runs.length ? lastRun(runs, feeds, stopped) : null,
    waiting.length ? make("h2", {}, T.feeds.waiting) : null,
    waiting.length ? stoppedList(waiting, feeds) : null,
    list ? make("h2", {}, T.feeds.list) : null,
    make("p", { className: "quiet" }, T.feeds.publicOnly),
    list,
    runs.length ? make("h2", {}, T.feeds.runs) : null,
    runs.length ? runList(runs) : null,
  );
}

const stoppedIn = ({ waiting }) => waiting.filter((piece) => !piece.answered);

function topPart(data) {
  const { feeds, ai } = data;
  const turns = turnsOf(feeds, stoppedIn(data));
  if (turns.length) return turnBand(turns, namingNote(feeds, ai));
  return calm(feeds.filter((feed) => feed.table), stoppedIn(data));
}

function listPart(data) {
  const listed = data.feeds.filter((feed) => feed.table || feed.proposal);
  return listed.length ? feedList(listed, stoppedIn(data)) : null;
}

// AI가 지은 이름이 오면 그 이름이 보이는 곳만 새로 그린다. 다른 곳에서 하던 일은 그대로 둔다.
function refreshNames(data, parts) {
  if (!isNaming(data.feeds)) return;
  // 누르려던 단추나 답하던 물음이 사라지지 않게, 그 안을 보고 있으면 기다린다.
  const isUsed = (part) => part.contains(document.activeElement) || part.querySelector("[data-asking]");
  watchNames(parts[0], (now) => {
    if (namesIn(now.feeds) === namesIn(data.feeds) || parts.some(isUsed)) return true;
    const fresh = [topPart(now), listPart(now) || make("div", {})];
    fresh.forEach((part, index) => parts[index].replaceWith(part));
    refreshNames(now, fresh);
    return false;
  });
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

// 화면에 보이는 이름과 등급. 달라졌을 때만 새로 그린다.
const namesIn = (feeds) =>
  JSON.stringify(feeds.map(({ feed_id, proposal, guess }) => [feed_id, guess, proposal?.columns.map((c) => c.filled)]));

// 이름 없이 온 컬럼이 있을 때, AI가 짓고 있는지나 켤 수 있는지 알린다.
function namingNote(feeds, ai) {
  if (!isAdmin()) return null;
  if (isNaming(feeds)) return make("p", { className: "naming", "aria-live": "polite" }, T.feeds.naming);
  const isUnnamed = (column) => column.filled && !column.filled.label;
  if (ai !== "off" || !feeds.some((feed) => feed.proposal?.columns.some(isUnnamed))) return null;
  return make("p", {}, T.feeds.aiOffer, " ", button(T.feeds.aiSettings, showSettings, { className: "link" }));
}

function turnBand(turns, note) {
  return make(
    "section",
    { className: "turn-band" },
    make("h1", {}, isAdmin() ? T.feeds.turns(turns.length) : T.feeds.turnsForAdmin(turns.length)),
    make("p", {}, T.feeds.turnsAbout),
    note,
    make(
      "ul",
      { className: "turn-list" },
      ...turns.map(([name, lines, ...buttons]) =>
        make(
          "li",
          {},
          make("p", {}, titled(name, ...lines)),
          isAdmin() ? make("div", { className: "actions" }, ...buttons.filter(Boolean)) : null,
        ),
      ),
    ),
  );
}

// 채워 둔 것 가운데 추가하기 전에 사람이 알아야 하는 것. 올려 둔 보호와, 답해야 하는 번호다. 번호로
// 보이는 값이 나온 것과, 프로그램의 설명만 있는 것은 따로 적는다.
function noticeOf(columns, asks) {
  const masked = columns.filter((c) => seals(filledOf(c).hide));
  const personal = columns.filter((c) => !masked.includes(c) && isPersonal(filledOf(c).level));
  return [
    [personal, T.feeds.personal],
    [masked, T.feeds.masked],
    [asks.flatMap((one) => one.found), T.feeds.toCheckFound],
    [asks.flatMap((one) => one.told), T.feeds.toCheck],
  ].filter(([some]) => some.length).map(([some, say]) => say(listOf([...new Set(some.map((c) => filledOf(c).label))])));
}

// 번호의 모양이 나왔는데 가리기로 골라 두지 않은 컬럼은 사람이 답한다. 프로그램이 그런 번호가 아니라고
// 적은 새 컬럼은 뒤에 그런 모양이 나와 멈추기 쉬우므로, 아직 나오지 않았어도 함께 묻는다.
function unansweredIn({ proposal, columns, described }) {
  const open = proposal.columns.filter((c) => !filledOf(c).hide);
  const isFound = (c) => (proposal.numbers || []).includes(c.name);
  const isTold = (c) => own(described.reasons, c.name) && !Object.hasOwn(columns, c.name);
  return { found: open.filter(isFound), told: open.filter((c) => !isFound(c) && isTold(c)) };
}
const isAnswered = ({ found, told }) => !found.length && !told.length;

// 프로그램이 그룹을 비교할 때 빼라고 알린 컬럼. 값이 바뀌거나 비어도 묻지 않게 되므로 모두 보인다.
function renewedIn({ proposal, described }) {
  if (proposal.mode !== "replace") return [];
  const wanted = new Set(described.renewed || []);
  return proposal.columns.filter((c) => wanted.has(c.name) && !proposal.keys.includes(c.name));
}

// 추가하면 AI가 지은 이름이나 행 단위가 그대로 저장되는가.
function noticeOfAi(columns, feeds = []) {
  const isNamed =
    columns.some((c) => filledOf(c).from.label === "ai") ||
    feeds.some(({ described, guess }) => !described.label && guess.label);
  if (isNamed) return [T.feeds.namedByAi];
  const units = feeds.filter(({ described, guess }) => !described.row_meaning && guess.row_meaning);
  return units.length ? [T.feeds.rowUnitByAi(listOf([...new Set(units.map((one) => one.guess.row_meaning))]))] : [];
}

function newTurn(feeds) {
  const [feed] = feeds;
  const alone = feeds.length === 1;
  const columns = feeds.flatMap((one) => one.proposal.columns);
  const asks = feeds.map(unansweredIn);
  const renewed = feeds.flatMap((one) =>
    renewedIn(one).map((c) => (alone ? filledOf(c).label : T.decide.columnOf(nameOf(one), filledOf(c).label))),
  );
  const look = () => showDecide(feeds);
  const add = () => showDecide(feeds, undefined, true);
  return [
    alone ? T.feeds.addOne(nameOf(feed)) : T.feeds.addMany(feeds.length),
    [
      T.feeds.firstAbout(feed.service, alone ? "" : listOf(feeds.map(nameOf))),
      ...noticeOfAi(columns, feeds),
      ...noticeOf(columns, asks),
      ...(renewed.length ? [T.feeds.renewed(renewed.join(", "))] : []),
    ],
    ...(asks.every(isAnswered)
      ? [button(alone ? T.word.add : T.feeds.addAll, add, { className: "main" }), button(T.feeds.look, look)]
      : [button(T.feeds.checkAndAdd, look, { className: "main" })]),
    alone ? button(T.feeds.dismiss, () => dismissFeed(feed), { className: "link" }) : null,
  ];
}

function askedTurn(feed, numbers) {
  const { proposal, columns } = feed;
  const { reasons } = proposal;
  const added = newOf(proposal, columns);
  const asks = unansweredIn(feed);
  // 답할 것이 없는 컬럼은 채워 둔 대로 바로 더한다. 표에 이미 있는 이름이면 더할 수 없다.
  const plain = isAnswered(asks) && added.every((c) => !feed.existing.includes(c.name));
  const simple = reasons.length === 1 && reasons[0] === "new_columns" && plain && !numbers.length && !feed.table_hidden;
  const add = () =>
    settleFeed(feed, {
      add: added.map((column) => {
        const filled = filledOf(column);
        return columnToAdd({ column, filled, ...filled });
      }),
      columns: [...sameColumns(feed), ...added.map(({ name }) => ({ name, column: name }))],
    });
  return [
    nameOf(feed),
    [
      ...reasons.map((reason) => (ASKS[reason] || (() => T.feeds.asks.other))(proposal, columns)),
      ...noticeOfAi(added),
      ...noticeOf(added, [asks]),
    ],
    simple ? button(T.feeds.addAndTake, add, { className: "main" }) : null,
    button(
      reasons.includes("new_columns") ? T.feeds.chooseColumns : T.feeds.chooseAgain,
      () => showDecide([feed], { numbers, renewed: [] }),
      { className: simple ? "" : "main" },
    ),
    button(T.feeds.dismiss, () => dismissFeed(feed), { className: "link" }),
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
  const keep = button(T.feeds.keep, () => {
    const place = keep.parentElement;
    place.dataset.asking = "";
    place.replaceChildren(
      T.feeds.keepAsk,
      button(T.feeds.keepSure, answer("keep")),
      button(T.word.cancel, showFeeds, { className: "link" }),
    );
  });
  return [
    nameOf(feed),
    [T.feeds.numbers(numbers.join(", ")), ...reasonsFor(numbers.map((name) => [name, own(feed.described.reasons, name)]))],
    notSealable.length || numbers.some((name) => feed.group_by.includes(name))
      ? null
      : button(T.feeds.mask, answer("inside"), { className: "main" }),
    keep,
    button(T.feeds.oneByOne, () => showDecide([feed], { numbers, renewed: [] }), { className: "link" }),
  ];
}

const sameColumns = (feed) => Object.entries(feed.columns).map(([name, column]) => ({ name, column }));

// 확정할 자료 하나. 이 화면을 연 뒤에 누가 다시 정했거나, 새로 묻거나 알린 것이 있으면 서버가 거절한다.
const seenAs = ({ feed_id, confirmed_at, proposed_at, described_at }, plan) => ({
  feed_id, confirmed_at, proposed_at, described_at, plan,
});

// 자료에서 사람이 보고 답한 것. 훑은 값이 늘었을 뿐이면 같다.
function askOf({ proposal, described }) {
  // 이미 정한 자료에서는 번호가 아니라고 적은 까닭만 보인다.
  if (!proposal) return JSON.stringify(described.reasons);
  return JSON.stringify([
    described, proposal.reasons, proposal.missing, proposal.mode, proposal.keys, [...(proposal.numbers || [])].sort(),
    proposal.columns
      .map(({ name, source, type, pii_types, filled, seen }) => [name, source, type, pii_types, filled, seen?.number])
      .sort(([one], [other]) => (one < other ? -1 : 1)),
  ]);
}

// 확정한다. 그 사이에 새 데이터가 왔어도 사람이 본 것이 그대로이면 그대로 확정한다.
async function confirmFeeds(choices) {
  const send = () => call("/v1/feeds/confirm", { feeds: choices.map(([feed, plan]) => seenAs(feed, plan)) });
  try {
    return await send();
  } catch (error) {
    if (!isAskedAgain(error)) throw error;
    const now = new Map((await call("/v1/feeds")).data.feeds.map((feed) => [feed.feed_id, feed]));
    for (const [feed] of choices) {
      const one = now.get(feed.feed_id);
      if (!one || askOf(one) !== askOf(feed)) throw error;
    }
    for (const [feed] of choices) {
      const { proposed_at, described_at } = now.get(feed.feed_id);
      Object.assign(feed, { proposed_at, described_at });
    }
    return send();
  }
}

const isAskedAgain = (error) => error instanceof ApiError && /\.(proposed|described)_at$/.test(error.where || "");

// 채워 둔 값이 달라졌으면 목록을 새로 그려 다시 보게 한다.
async function lookAgain(error) {
  await showFeeds();
  tell(`${error.message} ${T.feeds.lookAgain}`, true);
}

// 넣는 표와 방법은 그대로 두고, 적은 것만 바꿔 확정한다.
async function settleFeed(feed, change) {
  const { table, mode, group_by } = feed;
  // 숨긴 컬럼에 정해 둔 것은 서버가 그대로 둔다.
  const renewed = feed.renewed.filter((name) => own(feed.columns, name));
  try {
    await confirmFeeds([[feed, { table, mode, group_by, renewed, ...change }]]);
  } catch (error) {
    if (isAskedAgain(error)) return lookAgain(error);
    throw error;
  }
  await showFeeds();
  tell(T.feeds.settled);
}

async function dismissFeed(feed) {
  await call(`/v1/feeds/${feed.feed_id}/dismiss`, {});
  await showFeeds();
  tell(T.feeds.dismissed);
}

// 정할 것이 없을 때의 머리말.
function calm(settled, stopped) {
  if (stopped.length) {
    return make(
      "section",
      {},
      make("h1", {}, T.feeds.stopped(stopped.length)),
      make("p", {}, T.feeds.stoppedAbout),
    );
  }
  const last = settled.map((feed) => feed.loaded_at).filter(Boolean).sort().at(-1);
  let text = T.feeds.none;
  if (last) text = T.feeds.flowing(settled.length, when(last));
  else if (settled.length) text = T.feeds.awaiting(settled.length);
  return make("section", { className: "blank" }, make("h1", {}, T.feeds.calm), make("p", {}, text));
}

// ---------- 들어오는 것 ----------

// 마지막 수집을 조각마다의 막대로 보인다. 모두 몇 조각인지는 보내오지 않으므로 온 것만 그린다.
function lastRun(runs, feeds, stopped) {
  const stopsIn = (run) => stopped.filter((piece) => piece.service === run.service && piece.run_id === run.run_id);
  const run = runs.find((one) => stopsIn(one).length) || runs[0];
  const stops = stopsIn(run);
  const names = feeds.filter((feed) => run.feeds.includes(feed.feed_id)).map(nameOf);
  const name = names.length > 1 ? T.andMore(names[0], names.length - 1) : names[0];
  const loaded = run.bars.filter(([, status]) => status === "loaded");
  const rows = loaded.reduce((sum, [, , n]) => sum + (n || 0), 0);
  const said = loaded.length ? T.feeds.received(loaded.length, rows) : T.feeds.receivedNone;
  const isStopped = new Set(stops.map((piece) => piece.piece_no));
  const shown = run.bars.slice(-MOST_STROKES);
  const tallest = Math.max(1, ...shown.map(([, , n]) => n || 0));
  let end = T.feeds.runDone(name);
  if (stops.length) end = T.feeds.runStopped(name);
  else if (!loaded.length) end = run.rolled_back ? T.feeds.runUndone(name) : T.feeds.runNothing(name);
  return make(
    "section",
    { className: "run" },
    make(
      "div",
      { className: "run-head" },
      make("h2", {}, end),
      make("span", { className: "quiet" }, when(run.collected_at)),
    ),
    make(
      "div",
      { className: "strokes", role: "img", "aria-label": said + (stops.length ? T.feeds.receivedStops(stops.length) : "") },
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
              stops.length === 1 ? T.feeds.stopOne(stops[0].piece_no) : T.feeds.stopMany(stops.length),
            ),
            " ",
            button(T.feeds.viewStop, () => showPiece(stops.at(-1), feeds), { className: "link" }),
          )
        : null,
    ),
  );
}

// 사람이 답해 두어, 다시 오기를 기다리는 조각에 적을 말.
const waitingFor = (piece) => (piece.accepted ? T.feeds.accepted : T.feeds.setUpAfter);

function stoppedList(waiting, feeds) {
  return grid(
    [T.imports.id, T.feeds.dataset, T.word.reason, T.feeds.arrived, ""],
    waiting.map((piece) => [
      piece.batch_id,
      titled(nameOf(feeds.find((feed) => feed.feed_id === piece.feed_id)), `${piece.service} · ${piece.dataset}`),
      piece.answered
        ? waitingFor(piece)
        : piece.report.stops.map((stop) => PIECE_STOPS[stop](piece.report)).join(" "),
      when(piece.created_at),
      button(T.word.details, () => showPiece(piece, feeds)),
    ]),
  );
}

function stateOf(feed, stopped) {
  const state = (kind, text) => make("span", { className: `state ${kind}` }, text);
  if (feed.proposal) return state("turn", isAdmin() ? T.feeds.states.needed : T.feeds.states.neededByAdmin);
  if (feed.table_hidden) return state("off", T.feeds.states.hidden);
  if (stopped.some((piece) => piece.feed_id === feed.feed_id)) return state("stop", T.feeds.states.stopped);
  if (feed.loaded_at && new Date(feed.loaded_at) >= new Date(feed.confirmed_at)) return state("done", T.feeds.states.done);
  return make("span", { className: "quiet" }, T.feeds.states.waiting);
}

// 누가 무엇이라고 부르며 보내고, 어느 표에 넣는가. 같은 이름은 한 번만 적는다.
function whereOf(feed) {
  const { service, dataset, table } = feed;
  if (!table) return T.feeds.noTable(nameOf(feed) === dataset ? service : `${service} · ${dataset}`);
  return `${service} · ${dataset}${table === dataset ? "" : T.feeds.inTable(table)}`;
}

function feedList(feeds, stopped) {
  const change = (feed) =>
    button(feed.table ? T.word.change : T.feeds.setUpShort, () => showDecide([feed], { numbers: numbersIn(feed, stopped), renewed: [] }));
  return grid(
    [T.feeds.dataset, T.word.status, T.imports.mode, T.tables.rows, T.feeds.lastArrived, ""],
    feeds.map((feed) => [
      titled(nameOf(feed), whereOf(feed)),
      stateOf(feed, stopped),
      feed.table
        ? T.feeds.ways[feed.mode] + (feed.group_by.length ? ` (${feed.group_by.join(", ")})` : "")
        : make("span", { className: "empty" }, T.feeds.notSet),
      feed.approx_rows === null ? "-" : count(feed.approx_rows),
      when(feed.proposal ? feed.proposed_at : feed.loaded_at),
      isAdmin() && !feed.table_hidden ? change(feed) : "",
    ]),
    [3],
  );
}

function runList(runs) {
  return grid(
    [T.feeds.run, T.feeds.dataset, T.feeds.pieces, T.feeds.added, T.feeds.changed, T.feeds.deleted, T.feeds.leftOut, T.feeds.collected, ""],
    runs.map((run) => {
      const missing = [...new Set((run.missing || []).flat())];
      const undo = async () => {
        const { rolled_back } = (await call("/v1/feeds/runs/rollback", { service: run.service, run_id: run.run_id })).data;
        await showFeeds();
        tell(T.feeds.undone(rolled_back));
      };
      // 한 번 잘못 누른 것으로 되돌리지 않게 다시 묻는다.
      const ask = make("span", {}, button(T.imports.undo, () => ask.replaceChildren(
        T.feeds.undoAsk,
        button(T.feeds.undoSure, undo),
        " ",
        button(T.word.cancel, showFeeds),
      )));
      const states = [
        [run.loaded, T.feeds.pieceStates.loaded],
        [run.waiting, T.feeds.pieceStates.waiting],
        [run.rolled_back, T.feeds.pieceStates.rolledBack],
      ];
      return [
        run.run_id,
        make(
          "div",
          { className: "looks" },
          `${run.datasets.join(", ")} (${run.service})`,
          missing.length ? make("span", { className: "warned" }, T.feeds.missingColumns(missing.join(", "))) : null,
        ),
        states.filter(([n]) => n).map(([n, text]) => `${text} ${count(n)}`).join(", ") || T.feeds.nothingSaved,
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
    tell(T.feeds.accepted);
  };
  const refuse = async () => {
    await call(`${path}/refuse`, {});
    await showFeeds();
    tell(T.feeds.refused);
  };
  // 이 조각을 보고 정할 것. 번호를 어떻게 할지와, 달라져도 묻지 않을 컬럼이다.
  const hints = { numbers: piece.numbers, renewed: report.renewed || [] };
  const usable = person.role === "admin" && feed.table && !feed.table_hidden;
  frame(
    showFeeds,
    make("h1", {}, T.feeds.pieceTitle(piece.batch_id, piece.dataset)),
    make("p", { className: "quiet" }, T.feeds.pieceAbout(piece.run_id, piece.piece_no, when(piece.collected_at), piece.slice)),
    ...report.stops.map((stop) => make("p", { className: "notice" }, PIECE_STOPS[stop](report))),
    piece.answered ? make("p", {}, waitingFor(piece)) : null,
    reportList(report),
    await rejectedList(piece.batch_id, report, T.feeds.pieceRow),
    make("p", { className: "quiet" }, T.feeds.pieceNotSaved, piece.answered && !piece.accepted ? "" : ` ${T.feeds.pieceNote}`),
    make(
      "p",
      {},
      numbers || piece.answered ? null : button(T.feeds.accept, accept, { className: "main" }),
      " ",
      hints.numbers.length && usable
        ? button(T.feeds.chooseNumbers, () => showDecide([feed], hints), { className: "main" })
        : null,
      !piece.answered && hints.renewed.length && usable
        ? button(T.feeds.chooseRenewed, () => showDecide([feed], hints))
        : null,
      " ",
      button(T.feeds.refuse, refuse),
      " ",
      button(T.feeds.toList, showFeeds),
    ),
  );
}
