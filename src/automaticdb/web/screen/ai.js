"use strict";

// 이름을 지어 주는 이 컴퓨터의 AI. 켜면 모델을 내려받고, 끄면 지운다.

const AI_LOOK_MS = 2000;
const NAMES_LOOK_MS = 4000;

const gigabytes = (bytes) =>
  `${(bytes / 1e9).toLocaleString(language, { minimumFractionDigits: 1, maximumFractionDigits: 1 })}GB`;

// 설정과 처음 설정에서 함께 쓴다. 내려받는 동안에는 스스로 고쳐 보인다.
async function aiPart() {
  const place = make("div", { className: "ai" });
  const change = (use) => async () => draw((await call("/v1/admin/ai", { use })).data);
  const draw = (status) => place.replaceChildren(...PARTS[status.state](status));
  // 다시 받으려면 오래 걸린다. 한 번 잘못 누른 것으로 지우지 않게 다시 묻는다.
  const ask = (status) => {
    const buttons = make("p", { className: "actions" }, button(T.ai.stop, () => buttons.replaceChildren(
      T.ai.stopAsk(gigabytes(status.size)),
      button(T.ai.stopSure, change(false)),
      button(T.word.cancel, () => draw(status), { className: "link" }),
    )));
    return buttons;
  };
  const PARTS = {
    unavailable: ({ why, memory }) => [
      make("p", { className: "notice plain" }, ...prose(T.ai.unavailable[why](memory && gigabytes(memory)))),
    ],
    off: ({ model, size, uses }) => [
      make("p", {}, T.ai.offer(model, gigabytes(size), gigabytes(uses))),
      make("p", { className: "actions" }, button(T.ai.use, change(true))),
    ],
    loading: (status) => {
      const said = make("p", {});
      const bar = make("progress", { max: status.size, "aria-label": T.ai.progress });
      const fill = ({ model, size, done }) => {
        said.textContent = T.ai.loading(model, gigabytes(done), gigabytes(size));
        bar.value = done;
      };
      fill(status);
      // 누르려던 단추가 사라지지 않게, 달라진 숫자만 고친다.
      keepAsking(bar, "/v1/admin/ai", AI_LOOK_MS, (now) => {
        if (now.state === "loading") fill(now);
        else draw(now);
        return now.state === "loading";
      });
      return [
        said,
        bar,
        make("p", { className: "quiet" }, T.ai.loadingAbout),
        make("p", { className: "actions" }, button(T.word.cancel, change(false))),
      ];
    },
    ready: (status) => [
      make("p", {}, T.ai.ready(status.model, gigabytes(status.uses))),
      status.trouble ? make("p", { className: "notice bad" }, T.ai.trouble) : "",
      ask(status),
    ],
    failed: ({ why, size }) => [
      make("p", { className: "notice bad" }, T.ai.failed[why](gigabytes(size))),
      make(
        "p",
        { className: "actions" },
        button(T.trouble.retry, change(true)),
        button(T.word.cancel, change(false)),
      ),
    ],
  };
  draw((await call("/v1/admin/ai")).data);
  return place;
}

// `place`가 화면에 있는 동안 되풀이해 묻는다. 한 번 틀렸다고 그만두지 않고, `take`가 거짓을 돌려주면
// 더 묻지 않는다.
function keepAsking(place, path, every, take) {
  setTimeout(async () => {
    if (!place.isConnected) return;
    let data = null;
    try {
      // 사람이 쓰는 것이 아니라고 알린다. 화면을 켜 두기만 해도 로그인이 이어지면 안 된다.
      ({ data } = await call(path, undefined, "GET", { "X-AutomaticDB-Watch": "1" }));
    } catch (error) {
      // 로그인이 끝났으면 다음에 누를 때 알린다.
      if (error instanceof ApiError && error.code === "not_authenticated") return;
    }
    if (!place.isConnected) return;
    if (!data || take(data)) keepAsking(place, path, every, take);
  }, every);
}

// AI가 이름을 짓는 동안 새로 지은 것을 가져온다.
const watchNames = (place, take) => keepAsking(place, "/v1/feeds", NAMES_LOOK_MS, take);

// 이름을 짓고 있는 자료가 있는가.
const isNaming = (feeds) => feeds.some((feed) => feed.proposal && feed.guess.pending);
