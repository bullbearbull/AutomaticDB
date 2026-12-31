"use strict";

// 함께 쓰는 프로그램(확장). 설치를 한 번 누르면 가장 새 버전을 찾아 출처를 확인하고, 패스키를 묻고, 놓는다.

const EXTENSIONS_PATH = "/v1/admin/extensions";
const EXTENSIONS_LOOK_MS = 2000;
const EXTENSION_STEP_MS = 500;

const day = (text) => new Date(text).toLocaleDateString(language, { dateStyle: "medium" });

// 확장 화면과 처음 설정에서 함께 쓴다. 보이는 동안 스스로 고쳐 보인다.
async function extensionsPart() {
  const { extensions, shared_account: shared } = (await call(EXTENSIONS_PATH)).data;
  const cards = new Map(extensions.map((one) => [one.key, extensionCard(one)]));
  const place = make(
    "div",
    {},
    make("p", { className: shared ? "notice" : "quiet" }, shared ? T.extensions.shared : T.extensions.apart),
    ...[...cards.values()].map((card) => card.place),
    lockedCard(T.extensions.rest),
  );
  keepAsking(place, EXTENSIONS_PATH, EXTENSIONS_LOOK_MS, (data) => {
    for (const one of data.extensions) cards.get(one.key).draw(one);
    return true;
  });
  return place;
}

const extensionHead = (name, look, text) =>
  make("div", { className: "run-head" }, make("h2", {}, name), make("span", { className: `state ${look}`, role: "status" }, text));

const skippedNote = ({ version, why }) => make("p", { className: "notice" }, T.extensions.skipped[why](version));

// 아직 설치할 수 없는 것. 까닭을 적어 둔다.
function lockedCard({ name, about, why }) {
  return make(
    "section",
    { className: "each extension" },
    extensionHead(name, "off", T.extensions.locked),
    make("p", {}, about),
    make("p", { className: "notice plain" }, why),
  );
}

function extensionCard(first) {
  const { key, name, repository } = first;
  const place = make("section", { className: "each extension" });
  let shown = null;

  // 달라졌을 때만 다시 그린다. 누르려던 단추나 읽던 글이 사라지지 않게 한다.
  const draw = (one) => {
    if (JSON.stringify(one) !== JSON.stringify(shown)) {
      shown = one;
      place.replaceChildren(...extensionParts(one).filter((part) => part !== null));
    }
    return one;
  };
  const again = () => {
    const one = shown;
    shown = null;
    draw(one);
  };
  const ask = async () => draw((await call(EXTENSIONS_PATH)).data.extensions.find((one) => one.key === key));
  const tellIt = (what) => async () => draw((await call(`${EXTENSIONS_PATH}/${key}/${what}`, {})).data);

  // 하던 일이 끝난 뒤의 상태. 그 사이에 다른 화면으로 갔으면 없다.
  const settle = async () => {
    for (;;) {
      const one = await ask();
      if (!place.isConnected) return null;
      if (!one.step) return one;
      await new Promise((resolve) => setTimeout(resolve, EXTENSION_STEP_MS));
    }
  };
  const allow = async ({ version, sha256 }) => {
    await change({ action: "extension.install", extension: key, version, sha256 });
    await settle();
  };
  // 찾으면 바로 패스키를 묻는다. 묻지 못하는 브라우저이거나 그만두었으면 찾은 것이 남아, 거기서 다시 누른다.
  const install = async () => {
    await tellIt("look")();
    const found = await settle();
    if (found && found.offer) await allow(found.offer);
  };
  const look = async () => {
    await tellIt("look")();
    await settle();
  };
  const goBack = (version) => async () => {
    await change({ action: "extension.go_back", extension: key, version });
    await settle();
  };
  const remove = (forget) => async () => {
    await change({ action: "extension.remove", extension: key, forget });
    await settle();
  };
  const openIt = async () => {
    // 답을 기다린 뒤에 열면 브라우저가 막는다. 빈 창을 먼저 연다.
    const opened = window.open("", "_blank");
    let url;
    try {
      ({ url } = (await call(`${EXTENSIONS_PATH}/${key}/open`, {})).data);
    } catch (error) {
      if (opened) opened.close();
      throw error;
    }
    if (opened) opened.location = url;
    else place.append(make("p", {}, make("a", { href: url, target: "_blank", rel: "noopener" }, T.extensions.openLink(name))));
  };
  const askBack = (version) =>
    place.replaceChildren(
      make("h2", {}, T.extensions.backTitle(name, version)),
      make("p", {}, T.extensions.backAbout),
      make(
        "p",
        { className: "actions" },
        button(T.extensions.back, goBack(version), { className: "main" }),
        button(T.word.cancel, again, { className: "link" }),
      ),
    );
  const askRemove = () =>
    place.replaceChildren(
      make("h2", {}, T.extensions.removeTitle(name)),
      make("p", {}, T.extensions.removeAbout),
      make(
        "p",
        { className: "actions" },
        button(T.extensions.removeOnly, remove(false), { className: "danger" }),
        button(T.extensions.removeAll, remove(true), { className: "danger" }),
        button(T.word.cancel, again, { className: "link" }),
      ),
    );

  function extensionParts(one) {
    if (one.why) {
      return [
        extensionHead(name, "off", T.extensions.locked),
        make("p", {}, T.extensions.programs[key]),
        make("p", { className: "notice plain" }, ...prose(T.extensions.unavailable[one.why])),
      ];
    }
    const parts = [
      extensionHead(name, ...extensionState(one)),
      make("p", {}, T.extensions.programs[key]),
      one.version ? make("p", { className: "quiet" }, T.extensions.version(one.version, day(one.released_at))) : null,
      one.withdrawn ? make("p", { className: "notice" }, T.extensions.withdrawn) : null,
      one.state === "failed" ? make("p", { className: "notice bad" }, T.extensions.crashed) : null,
      one.failure ? make("p", { className: "notice bad" }, T.extensions.failed[one.failure]) : null,
    ];
    if (one.step) {
      const canStop = ["looking", "fetching", "placing"].includes(one.step);
      return [
        ...parts,
        make("p", { role: "status" }, T.extensions.steps[one.step]),
        canStop ? make("p", { className: "actions" }, button(T.word.cancel, tellIt("cancel"))) : null,
      ];
    }
    if (one.offer) return [...parts, ...offered(one)];
    if (one.skipped) parts.push(skippedNote(one.skipped));
    if (!one.version) {
      return [
        ...parts,
        make("p", { className: "quiet" }, T.extensions.installAbout(repository)),
        make(
          "p",
          { className: "actions" },
          button(["data_left", "not_stopped", null].includes(one.failure) ? T.extensions.install : T.trouble.retry, install, { className: "main" }),
        ),
      ];
    }
    const main = { className: "main" };
    return [
      ...parts,
      one.broken ? make("p", { className: "notice bad" }, T.extensions.broken) : null,
      one.checked_at ? make("p", {}, T.extensions.newest(when(one.checked_at))) : null,
      make(
        "p",
        { className: "actions" },
        one.broken ? button(T.extensions.again, install, main) : null,
        one.state === "running" ? button(T.extensions.open, openIt, main) : null,
        ["stopped", "failed"].includes(one.state) && !one.broken ? button(T.extensions.start, tellIt("start"), main) : null,
        ["running", "starting"].includes(one.state) && !one.broken ? button(T.extensions.stop, tellIt("stop")) : null,
        one.broken ? null : button(T.extensions.look, look),
        one.before ? button(T.extensions.goBack(one.before), () => askBack(one.before), { className: "link" }) : null,
        button(T.extensions.remove, askRemove, { className: "link" }),
      ),
    ];
  }

  function offered({ version, offer, skipped }) {
    const go = version ? (version === offer.version ? T.extensions.again : T.extensions.update) : T.extensions.install;
    return [
      make("p", {}, T.extensions.found(offer.version, day(offer.released_at), repository)),
      offer.trial ? make("p", { className: "notice" }, T.extensions.trial) : null,
      skipped ? skippedNote(skipped) : null,
      make(
        "p",
        { className: "actions" },
        button(go, () => allow(offer), { className: "main" }),
        button(T.setup.later, tellIt("cancel")),
      ),
    ];
  }

  draw(first);
  return { place, draw };
}

function extensionState({ version, step, broken, state }) {
  if (step) return ["going", T.extensions.states[step === "looking" ? "looking" : "changing"]];
  if (!version) return ["off", T.extensions.states.none];
  if (broken) return ["stop", T.extensions.states.broken];
  const looks = { none: "going", starting: "going", running: "done", stopped: "off", failed: "stop" };
  return [looks[state], T.extensions.states[state === "none" ? "starting" : state]];
}

async function showExtensions() {
  frame(
    showExtensions,
    make("h1", {}, T.extensions.title),
    make("p", { className: "quiet" }, T.extensions.about),
    await extensionsPart(),
  );
}
