// 自分のキャラを自分のセルの中で上下左右に動かす隠し機能。画面にはボタンなどを出さない。
// 自分のルームを拡大表示している間だけ、矢印キーと自分のキャラのドラッグが効く(入力欄で文字を打っている間はキーは効かない)。
// スクリプトから動かしたい人向けに、開発者ツールのコンソールで mokumokuApi() と打つと
// idと入室証、curlの例を出す(使い方はREADMEの「応用編」)。位置はサーバーの /board/move に送る

const MOVE_STEP = 5;          // 1回のキーで動く量(位置は0〜100)
const MOVE_SEND_MS = 150;     // 押しっぱなしでも、送るのはこの間隔に1回(最後の位置だけ)
const MOVE_HOLD_MS = 3000;    // 最後に動かしてからこの間は、pollで届いた古い位置より手元の位置を優先する

let localPos = null;          // 手元で動かした最新の位置 {x, y}
let localPosAt = 0;           // 最後に動かした時刻
let moveSendTimer = null;
// コーヒーブレイク中のマグカップの位置(キャラの絵に対する%)。考え方はキャラの位置と同じ
let localCupPos = null;
let localCupPosAt = 0;
let cupSendTimer = null;

const MOVE_KEYS = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] };

// renderBoardから呼ばれる。動かした直後は、送信前・送信中の古い位置がpollで届いて
// 一瞬戻って見えるので、自分の位置だけ手元の値に差し替える
function keepLocalPos(entries) {
  const now = Date.now();
  const pos = localPos && now - localPosAt <= MOVE_HOLD_MS ? localPos : null;
  const cup = localCupPos && now - localCupPosAt <= MOVE_HOLD_MS ? localCupPos : null;
  if (!pos && !cup) return entries;
  return entries.map(e => e.id === clientId && !e.npc
    ? { ...e, ...(pos && { pos: { ...pos } }), ...(cup && e.coffee && { coffeePos: { ...cup } }) }
    : e);
}

function isTypingTarget(el) {
  return !!el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
}

function selfTileFocused() {
  return !!worldMapEl.querySelector(".tile.self.focused");
}

function sendMove() {
  moveSendTimer = null;
  if (!localPos) return;
  fetch("/board/move", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: clientId, seat: seatToken(), x: localPos.x, y: localPos.y }),
  }).catch(() => {});
}

function sendCupMove() {
  cupSendTimer = null;
  if (!localCupPos) return;
  fetch("/board/coffee/move", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: clientId, seat: seatToken(), x: localCupPos.x, y: localCupPos.y }),
  }).catch(() => {});
}

document.addEventListener("keydown", e => {
  const dir = MOVE_KEYS[e.key];
  if (!dir || e.ctrlKey || e.altKey || e.metaKey || isTypingTarget(e.target)) return;
  if (!charaStatusOverlay.hidden || !selfTileFocused()) return;
  const me = lastEntries.find(en => en.id === clientId && !en.npc);
  if (!me) return;
  e.preventDefault();
  const base = (localPos && Date.now() - localPosAt <= MOVE_HOLD_MS) ? localPos : (me.pos || { x: 50, y: 50 });
  const clamp = v => Math.min(100, Math.max(0, v));
  localPos = { x: clamp(base.x + dir[0] * MOVE_STEP), y: clamp(base.y + dir[1] * MOVE_STEP) };
  localPosAt = Date.now();
  lastEntries = keepLocalPos(lastEntries);
  renderWorld();
  if (!moveSendTimer) moveSendTimer = setTimeout(sendMove, MOVE_SEND_MS);
});

// ---- ドラッグ(スマホの指・PCのマウス共通、Pointer Events) ----
// 拡大表示中の自分のルームで、自分のキャラ(.cell.mine .chara)を掴んだときだけ動かす。
// 他人やNPCのキャラ、マップの小さいマス、上部に小さく固定中は今までどおり(タップで状態ウィンドウ)。
// 少しでも動いたらドラッグとみなし、離したあとのclickを1回だけ握りつぶして状態ウィンドウを開かせない。
// コーヒーブレイク中のマグカップ(.coffee)を掴んだときは、マグだけをキャラの周りで動かす。
// キャラを掴んだときは、マグはキャラの中にあるので一緒に動く
const DRAG_THRESHOLD_PX = 6;
// style.cssの translate の係数(セル幅・高さに対する%/位置1あたり)と揃える。指の動いた量を位置に直すのに使う
const MOVE_SCALE_X = 0.0066;
const MOVE_SCALE_Y = 0.003;

let drag = null; // {pointerId, startX, startY, base, cell, moved, cup(マグを掴んだときだけ: キャラの要素)}
let suppressNextClick = false;

worldMapEl.addEventListener("pointerdown", e => {
  if (drag || (e.pointerType === "mouse" && e.button !== 0)) return;
  const chara = e.target.closest(".chara");
  const cell = chara && chara.closest(".cell.mine");
  if (!cell || !cell.closest(".tile.self.focused") || roomViewEl.classList.contains("docked")) return;
  const me = lastEntries.find(en => en.id === clientId && !en.npc);
  if (!me) return;
  const cupEl = e.target.closest(".coffee");
  if (cupEl && me.coffee) {
    const base = (localCupPos && Date.now() - localCupPosAt <= MOVE_HOLD_MS) ? localCupPos : (me.coffeePos || COFFEE_DEFAULT);
    drag = { pointerId: e.pointerId, startX: e.clientX, startY: e.clientY, base: { ...base }, cell, moved: false, cup: chara };
    cupEl.setPointerCapture?.(e.pointerId);
    return;
  }
  const base = (localPos && Date.now() - localPosAt <= MOVE_HOLD_MS) ? localPos : (me.pos || { x: 50, y: 50 });
  drag = { pointerId: e.pointerId, startX: e.clientX, startY: e.clientY, base: { ...base }, cell, moved: false };
  chara.setPointerCapture?.(e.pointerId);
});

worldMapEl.addEventListener("pointermove", e => {
  if (!drag || e.pointerId !== drag.pointerId) return;
  const dx = e.clientX - drag.startX;
  const dy = e.clientY - drag.startY;
  if (!drag.moved) {
    if (Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;
    drag.moved = true;
    drag.cell.closest(".tile").classList.add("dragging");
  }
  if (drag.cup) {
    // マグの位置はキャラの絵の大きさに対する%。指の動いた量をキャラの幅・高さで割って直す
    const box = drag.cup.getBoundingClientRect();
    if (!box.width || !box.height) return;
    localCupPos = { x: clampCoffee("x", drag.base.x + dx / box.width * 100),
                    y: clampCoffee("y", drag.base.y + dy / box.height * 100) };
    localCupPosAt = Date.now();
    lastEntries = keepLocalPos(lastEntries);
    renderWorld();
    if (!cupSendTimer) cupSendTimer = setTimeout(sendCupMove, MOVE_SEND_MS);
    return;
  }
  const rect = drag.cell.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const clamp = v => Math.round(Math.min(100, Math.max(0, v)));
  localPos = { x: clamp(drag.base.x + dx / (rect.width * MOVE_SCALE_X)),
               y: clamp(drag.base.y + dy / (rect.height * MOVE_SCALE_Y)) };
  localPosAt = Date.now();
  lastEntries = keepLocalPos(lastEntries);
  renderWorld();
  if (!moveSendTimer) moveSendTimer = setTimeout(sendMove, MOVE_SEND_MS);
});

function endDrag(e) {
  if (!drag || e.pointerId !== drag.pointerId) return;
  if (drag.moved) {
    drag.cell.closest(".tile").classList.remove("dragging");
    suppressNextClick = e.type === "pointerup";
    // 離した位置は間引かずにすぐ送る
    if (drag.cup) {
      localCupPosAt = Date.now();
      clearTimeout(cupSendTimer);
      sendCupMove();
    } else {
      localPosAt = Date.now();
      clearTimeout(moveSendTimer);
      sendMove();
    }
  }
  drag = null;
}
worldMapEl.addEventListener("pointerup", endDrag);
worldMapEl.addEventListener("pointercancel", endDrag);

// キャラのclick(状態ウィンドウを開く)より先に、捕捉フェーズで止める
document.addEventListener("click", e => {
  if (!suppressNextClick) return;
  suppressNextClick = false;
  e.stopPropagation();
  e.preventDefault();
}, true);
// clickが来ない環境(離した場所が別の要素など)で、次の普通のクリックまで潰さないように
document.addEventListener("pointerdown", () => { suppressNextClick = false; }, true);

// コンソール用。画面には何も出さない
window.mokumokuApi = () => {
  const info = { url: location.origin, id: clientId, seat: seatToken() };
  if (!info.seat) {
    console.log("まだ入室していません。先にブラウザで入室してください");
    return info;
  }
  console.log(`curl -X POST ${info.url}/board/move -H 'Content-Type: application/json' ` +
    `-d '{"id": "${info.id}", "seat": "${info.seat}", "dx": 10}'`);
  return info;
};
