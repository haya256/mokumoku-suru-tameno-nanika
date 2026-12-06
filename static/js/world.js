// ワールドマップ(3×3のマス)と、マスの中の部屋(9セル)の描画。
// マスや部屋セルの中身のうち種別ごとに違う部分は、kinds/ の各種別に任せる

// マスは9つ作ったきり使い回す。毎pollで作り直すとキャラのCSSアニメーションがリセットされるため
const tiles = [];
for (let i = 0; i < 9; i++) {
  const el = document.createElement("div");
  el.className = "tile empty";
  const img = document.createElement("img");
  img.alt = "";
  img.addEventListener("error", () => img.classList.add("missing"));
  img.addEventListener("load", () => img.classList.remove("missing"));
  const overlay = document.createElement("div");
  overlay.className = "room-overlay";
  for (let r = 0; r < ROOM_COUNT; r++) {
    const cell = document.createElement("div");
    cell.className = "cell";
    overlay.appendChild(cell);
  }
  // チャットの吹き出し専用の層。部屋セルは入退室のたびに作り直されるので(renderRoomInto)、
  // 同じ場所に置くと吹き出しの出し入れのたびにキャラのアニメーションがリセットされてしまう。
  // 別の層にしておけば互いに干渉しない。クリックはpointer-events:noneで下のキャラに通す
  const bubbleOverlay = document.createElement("div");
  bubbleOverlay.className = "bubble-overlay";
  for (let r = 0; r < ROOM_COUNT; r++) {
    const slot = document.createElement("div");
    slot.className = "bubble-slot";
    bubbleOverlay.appendChild(slot);
  }
  const label = document.createElement("span");
  label.className = "tile-label";
  const status = document.createElement("span");
  status.className = "tile-status";
  status.hidden = true;
  // 自分のルームが「準備中/Closed」のときだけ使う演出用オーバーレイ(管理者操作、renderWorld参照)
  const roomStateOverlay = document.createElement("div");
  roomStateOverlay.className = "tile-room-state";
  roomStateOverlay.hidden = true;
  const roomStateText = document.createElement("span");
  roomStateOverlay.appendChild(roomStateText);
  const tile = { el, img, overlay, label, status,
                 roomStateOverlay, roomStateText,
                 // 部屋セルのうち、見えている間は毎pollの手入れが要るもの(時計NPCの位相合わせなど)。
                 // occupant id -> 手入れ関数。renderRoomIntoがセルを作り直すたびに詰め直す
                 liveCells: new Map(),
                 // 部屋セル内で再生中のYouTube NPC(あれば)のid/表示名。tile.playing(エリア用)とは
                 // 別に持つ(1つのtileが同時に両方を再生することはない設計だが、意味が違うので分ける)
                 playingNpcId: null, playingNpcName: null,
                 cells: [...overlay.children], bubbleSlots: [...bubbleOverlay.children],
                 key: null, lastState: "" };
  // 種別ごとの常設部品(YouTubeのプレイヤー、時計の文字盤など)。普段は隠れていて、
  // そのマスがその種別になったときだけCSS(.tile.<種別>)で出す
  const parts = kindList().flatMap(k => k.buildTileParts?.(tile) || []);
  el.append(img, overlay, bubbleOverlay, label, status, ...parts, roomStateOverlay);
  worldMapEl.appendChild(el);
  tiles.push(tile);
}

// 1部屋ぶんの中身(キャラと名前バッジ)を描く。自分のルームにもピアのルームにも使う。
// charaUrl はカスタム画像のURLを組み立てる関数(自分とピアで参照先が変わる)。
// roomLabel はステータスウィンドウでの表示用(自分ならnull、ピアなら相手ルーム名)
// visible はこのタイルが今画面に見えているか(時計エリアと同じ意味・同じ値)。
// 時計NPCの位相合わせは下部でfingerprintの変化と無関係に毎回チェックするため必要。
// messages はその部屋のチャット(吹き出しを出すのに使う)
function renderRoomInto(tile, entries, charaUrl, roomLabel, visible, messages) {
  // ポーズ(0〜2)は入室時にサーバーが決めて退室まで固定。ピア由来の値は信用せず範囲に丸める。
  // npc/kindはNPC機能由来のフィールドで、実参加者やkind未指定のNPCはbasic扱いにフォールバックする
  const occupants = (entries || []).map(e => ({
    id: String(e.id ?? ""), room: e.room, name: String(e.name ?? ""), task: String(e.task ?? ""),
    start: String(e.start ?? ""), end: String(e.end ?? ""),
    pose: Math.min(2, Math.max(0, Math.trunc(e.pose) || 0)), imgv: e.imgv || 0,
    npc: !!e.npc, kind: e.kind || "basic", videoId: String(e.videoId ?? ""),
    // 相手ルームの住人ならそのエリアのid(自分のルームならnull)。NPCの絵の参照先を切り替えるのに使う
    peerId: tile.key === "self" ? null : tile.key,
    // コーヒーブレイク中(/coffeebreak)。自分のルームの中だけの演出なので、相手ルームの値は使わない
    coffee: tile.key === "self" && e.coffee === true,
  }));
  // 再生中のYouTube NPCが退室していたら再生状態を破棄する(次のポーリングで気づく)
  if (tile.playingNpcId && !occupants.some(o => o.id === tile.playingNpcId)) {
    tile.playingNpcId = null;
    tile.playingNpcName = null;
  }
  // 変化があればDOMを作り直す(作り直すとCSSアニメーションがリセットされるので、変化が
  // 無ければ触らない)。種別によっては入退室が無くても描き直したいので(カレンダーNPCなら
  // 日付が変わったとき)、その種別が出す値もフィンガープリントに足す。再生中のNPCも
  // フィンガープリントに含め、再生開始/停止の切り替わりを確実に1回は反映させる
  const extra = [...new Set(occupants.map(o => occupantKind(o.kind).cellFingerprint?.()).filter(v => v != null))];
  const state = JSON.stringify({ occupants, extra, playing: tile.playingNpcId });
  if (state !== tile.lastState) {
    tile.lastState = state;
    // 再生中のYouTube NPCが入っているセルは、他の入退室で作り直すと再生が途切れて
    // しまうので触らない。ただし「DOMに.npc-youtube-playingがある」だけでは、そのNPCが
    // 片付けられた後も(tile.playingNpcIdは上でnullに戻っているのに)古いiframeを
    // 温存し続けてしまう(退室後も再生が止まらないバグの原因だった)。
    // 今のoccupantsと照らして「まだそのマスに居る、かつ今も再生対象である」ときだけ温存する
    const stillPlayingRoom = occupants.find(o => o.id === tile.playingNpcId)?.room;
    tile.cells.forEach((cell, i) => {
      if (i + 1 === stillPlayingRoom && cell.querySelector(".npc-youtube-playing")) return;
      cell.innerHTML = "";
    });
    tile.liveCells.clear();
    occupants.forEach(o => {
      const cell = tile.cells[o.room - 1];
      if (!cell) return;
      if (o.room === stillPlayingRoom && o.id === tile.playingNpcId && cell.querySelector(".npc-youtube-playing")) return;
      occupantKind(o.kind).renderCell(cell, o, { tile, roomLabel, charaUrl });
    });
  }
  // 見えている間はfingerprintが変わらなくても毎pollチェックする(時計の位相合わせなど。
  // 非表示中に直しても無駄なうえ、表示された瞬間にCSSアニメーションが作り直した時刻で復活するため)
  if (visible) tile.liveCells.forEach(upkeep => upkeep());
  applyCellPositions(tile, entries);
  applyCoffeePositions(tile, entries);
  renderBubbles(tile, occupants, messages);
}

// コーヒーブレイク中のマグカップを、ドラッグで置いた位置(キャラの絵に対する%)に出す。
// キャラの位置と同じく、フィンガープリントに入れずCSS変数で動かす(入れると動かすたびにセルが作り直される)。
// マグは自分のルームの中だけの演出なので、相手のマスでは何もしない
function applyCoffeePositions(tile, entries) {
  if (tile.key !== "self") return;
  (entries || []).forEach(e => {
    const cup = e.coffee === true && tile.cells[e.room - 1]?.querySelector(".coffee");
    if (!cup) return;
    const p = e.coffeePos;
    if (p && Number.isFinite(p.x) && Number.isFinite(p.y)) {
      cup.style.setProperty("--cup-x", clampCoffee("x", p.x));
      cup.style.setProperty("--cup-y", clampCoffee("y", p.y));
    } else {
      cup.style.removeProperty("--cup-x");
      cup.style.removeProperty("--cup-y");
    }
  });
}

// マグカップを動かせる範囲(キャラの絵の左上を0、右下を100とした%)。サーバーのCOFFEE_POS_MIN/MAXとそろえる
const COFFEE_MIN = { x: -42, y: 0 };
const COFFEE_MAX = { x: 100, y: 70 };
const COFFEE_DEFAULT = { x: 52, y: 41 };
function clampCoffee(axis, v) {
  return Math.round(Math.min(COFFEE_MAX[axis], Math.max(COFFEE_MIN[axis], v)));
}

// セルの中でキャラを動かした位置(隠し機能、move.js)をCSS変数に入れる。実際にずらすのは
// 拡大表示中の自分のルームだけ(style.cssの.tile.self.focused)。位置はフィンガープリントに入れない
// (入れると動くたびにセルが作り直されてbobアニメーションがリセットされる)。
// 旧方式の相手の/boardは検証なしで届くので、相手のマスでは位置を一切使わない
function applyCellPositions(tile, entries) {
  const posByRoom = new Map();
  // 自分のキャラが居るセル(ドラッグで動かせるのはここだけ。move.js参照)
  let myRoom = null;
  if (tile.key === "self") {
    (entries || []).forEach(e => {
      if (e.id === clientId && !e.npc) myRoom = e.room;
      if (!e.pos || typeof e.pos !== "object") return;
      const clamp = v => Number.isFinite(v) ? Math.min(100, Math.max(0, v)) : 50;
      posByRoom.set(e.room, { x: clamp(e.pos.x), y: clamp(e.pos.y) });
    });
  }
  tile.cells.forEach((cell, i) => {
    cell.classList.toggle("mine", i + 1 === myRoom);
    const pos = posByRoom.get(i + 1);
    [cell, tile.bubbleSlots[i]].forEach(el => {
      if (pos) {
        el.style.setProperty("--pos-x", pos.x);
        el.style.setProperty("--pos-y", pos.y);
      } else {
        el.style.removeProperty("--pos-x");
        el.style.removeProperty("--pos-y");
      }
    });
  });
}

// 発言してからこの秒数のあいだ、キャラの上に吹き出しを出す
const BUBBLE_SECONDS = 60;

// 各キャラの直近の発言を吹き出しで出す。pollのたびに呼ばれるので、時間切れの吹き出しはここで消える
// (発言時刻はサーバーのts、今の時刻は端末の時計で比べる)。本文を出すか「…」だけにするかは
// 拡大表示かどうかでCSSが切り替える(.cell .badge と同じ流儀)
function renderBubbles(tile, occupants, messages) {
  const now = Date.now() / 1000;
  const latest = new Map(); // uid -> 吹き出しに出す文字列
  (messages || []).forEach(m => {
    if (m.system || !m.uid || typeof m.ts !== "number" || now - m.ts > BUBBLE_SECONDS) return;
    // 配列は古い順なので、後から来たもので上書きすれば最新の発言が残る
    latest.set(String(m.uid), String(m.text ?? "") || (m.image ? "📷" : ""));
  });
  tile.bubbleSlots.forEach((slot, i) => {
    const o = occupants.find(o => o.room === i + 1);
    const text = (o && latest.get(o.id)) || "";
    // 前回と同じなら触らない(毎pollでDOMを作り直さない)
    if (slot.dataset.text === text) return;
    slot.dataset.text = text;
    slot.innerHTML = "";
    if (!text) return;
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    const body = document.createElement("span");
    body.className = "bubble-text";
    body.textContent = text;
    const dots = document.createElement("span");
    dots.className = "bubble-dots";
    dots.textContent = "…";
    bubble.append(body, dots);
    slot.appendChild(bubble);
  });
}

// 部屋セルの名前バッジ
function buildBadge(name) {
  const badge = document.createElement("span");
  badge.className = "badge";
  badge.textContent = name;
  return badge;
}

// セルの中身をクリックしたらステータスウィンドウを開く。portraitは肖像のクロップ情報(無ければnull)
function openStatusOnClick(el, o, portrait, tile, roomLabel) {
  el.addEventListener("click", e => {
    // 縮小表示中は何もしない。タイル全体クリック(ズーム用)にそのまま委ねる
    if (!tile.el.classList.contains("focused")) return;
    e.stopPropagation();
    openCharaStatus(o, portrait, roomLabel);
  });
}

function selfCharaUrl(o) {
  return `/chara-custom/${encodeURIComponent(o.id)}.png?v=${encodeURIComponent(o.imgv)}`;
}

function peerCharaUrl(peerId) {
  // imgvは相手サーバーの値がそのまま届きうる。生で入れるとCSSのurl()を閉じて別のURLを足せてしまう
  return o => `/peer-chara/${encodeURIComponent(peerId)}/${encodeURIComponent(o.id)}.png?v=${encodeURIComponent(o.imgv)}`;
}

const charaStatusOverlay = document.getElementById("charaStatusOverlay");
const charaStatusWindow = document.getElementById("charaStatusWindow");
const charaStatusName = document.getElementById("charaStatusName");
const charaStatusPortrait = document.getElementById("charaStatusPortrait");
const charaStatusText = document.getElementById("charaStatusText");
const charaStatusCloseBtn = document.getElementById("charaStatusCloseBtn");

function statusRoomText(o, roomLabel) {
  return roomLabel ? `${roomLabel} #${o.room}` : `Room ${o.room}`;
}

// ステータスウィンドウの「見出し: 値」の行。rowsは [見出し, 値] の配列
function appendStatusRows(container, rows) {
  rows.forEach(([label, value]) => {
    const row = document.createElement("div");
    row.className = "row";
    const l = document.createElement("span"); l.className = "label"; l.textContent = label;
    const v = document.createElement("span"); v.className = "value"; v.textContent = value;
    row.append(l, v);
    container.appendChild(row);
  });
}

// アバタークリックで開くステータスウィンドウ。中身は種別ごとに出し分ける(renderStatus)
function openCharaStatus(o, portrait, roomLabel, opts = {}) {
  const kind = KINDS[o.kind]?.renderStatus ? KINDS[o.kind] : KINDS.basic;
  charaStatusWindow.classList.toggle("wide", !!kind.statusWide);
  charaStatusName.textContent = o.name;
  charaStatusPortrait.hidden = !portrait;
  if (portrait) {
    charaStatusPortrait.classList.toggle("custom", portrait.custom);
    charaStatusPortrait.style.backgroundImage = portrait.custom ? `url(${portrait.url})` : "";
    charaStatusPortrait.style.backgroundPosition = portrait.custom ? "" : portrait.position;
  }
  charaStatusText.innerHTML = "";
  kind.renderStatus(charaStatusText, o, roomLabel, opts);
  setCharaStatusOffset(0, 0); // 開くたびに中央に戻す
  charaStatusOverlay.hidden = false;
}

// 名前プレートをつかんでのドラッグ移動。中央からのずれをtransformで持ち、
// ウィンドウ(名前プレートと白枠の外側まで含む)が#roomViewからはみ出さない範囲に制限する
const charaStatusNamePlate = document.getElementById("charaStatusNamePlate");
let charaStatusOffset = { x: 0, y: 0 };
let charaStatusDrag = null;

function setCharaStatusOffset(x, y) {
  charaStatusOffset = { x, y };
  charaStatusWindow.style.transform = x || y ? `translate(${x}px, ${y}px)` : "";
}

charaStatusNamePlate.addEventListener("pointerdown", e => {
  if (e.button !== 0) return;
  const FRAME = 6; // box-shadowで描いている白の二重線ぶん
  const win = charaStatusWindow.getBoundingClientRect();
  const plate = charaStatusNamePlate.getBoundingClientRect();
  const area = charaStatusOverlay.getBoundingClientRect();
  const left = Math.min(win.left, plate.left) - FRAME - charaStatusOffset.x;
  const right = Math.max(win.right, plate.right) + FRAME - charaStatusOffset.x;
  const top = Math.min(win.top, plate.top) - FRAME - charaStatusOffset.y;
  const bottom = Math.max(win.bottom, plate.bottom) + FRAME - charaStatusOffset.y;
  charaStatusDrag = {
    pointerId: e.pointerId,
    grabX: e.clientX - charaStatusOffset.x,
    grabY: e.clientY - charaStatusOffset.y,
    minX: area.left - left, maxX: area.right - right,
    minY: area.top - top, maxY: area.bottom - bottom,
  };
  charaStatusNamePlate.setPointerCapture(e.pointerId);
  charaStatusWindow.classList.add("dragging");
  e.preventDefault();
});

charaStatusNamePlate.addEventListener("pointermove", e => {
  const d = charaStatusDrag;
  if (!d || e.pointerId !== d.pointerId) return;
  // ウィンドウが#roomViewより大きいとmin>maxになるが、そのときは左上側(max)に寄せる
  const clamp = (v, min, max) => Math.min(Math.max(v, min), max);
  setCharaStatusOffset(clamp(e.clientX - d.grabX, d.minX, d.maxX),
                       clamp(e.clientY - d.grabY, d.minY, d.maxY));
});

function endCharaStatusDrag(e) {
  if (!charaStatusDrag || e.pointerId !== charaStatusDrag.pointerId) return;
  charaStatusDrag = null;
  charaStatusWindow.classList.remove("dragging");
}
charaStatusNamePlate.addEventListener("pointerup", endCharaStatusDrag);
charaStatusNamePlate.addEventListener("pointercancel", endCharaStatusDrag);

function closeCharaStatus() {
  charaStatusOverlay.hidden = true;
  // hiddenだけではYouTube NPCのiframeの音が止まらないので中身ごと破棄する
  // (stopTilePlaybackがreplaceChildren()で確実に取り除いているのと同じ理由)
  charaStatusText.innerHTML = "";
}

charaStatusCloseBtn.addEventListener("click", closeCharaStatus);
// 幕がなく外側のクリックは家の操作に使うので、閉じるのは「とじる」ボタンとEscだけ
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && !charaStatusOverlay.hidden) closeCharaStatus();
});

// エリアをマスに割り当てる。slotが重複・欠損していても(設定を手で編集した場合など)
// 空いているマスに寄せて必ずどこかに出す
function assignTiles() {
  const assigned = new Array(9).fill(null);
  assigned[SELF_INDEX] = { self: true };
  const overflow = [];
  areas.forEach(a => {
    const idx = SLOT_TO_INDEX[a.slot];
    if (idx !== undefined && !assigned[idx]) assigned[idx] = { area: a };
    else overflow.push(a);
  });
  overflow.forEach(a => {
    const idx = assigned.findIndex(x => !x);
    if (idx >= 0) assigned[idx] = { area: a };
  });
  return assigned;
}

function setClass(el, cls) {
  if (el.className !== cls) el.className = cls;
}

// サーバーがマス絵をまだ中継できない間はsrcを付けない。
// ここで404を踏ませると、あとで取得できてもURLが変わらず再読み込みが走らないため、
// 画像が出ないまま(キャラだけが浮いた状態)になってしまう。
// verは変化検知用で、ピアなら相手の部屋画像バージョン、YouTubeなら動画IDを渡す
function setTileImage(tile, area, ver) {
  if (!area.hasImage) {
    if (tile.img.getAttribute("src")) tile.img.removeAttribute("src");
    tile.img.classList.add("missing");
    return;
  }
  // 拡張子は付けない。webp(native)/png(fork)/jpeg(youtube)と形式が違うので、mimeはサーバーが返す
  const src = `/area-image/${encodeURIComponent(area.id)}?v=${encodeURIComponent(ver || 0)}`;
  if (tile.img.getAttribute("src") !== src) tile.img.src = src;
}

// マスを別のエリアに明け渡す前の後始末。種別ごとの部品(再生中のiframeなど)は各種別が片付ける
// (.tile.empty のCSSはimg/overlay/label/statusしか隠さない)
function resetTile(tile) {
  tile.key = null;
  delete tile.el.dataset.zoomRoom;
  tile.lastState = "";
  tile.status.hidden = true;
  tile.roomStateOverlay.hidden = true;
  // 部屋を持たない種別(時計など)はrenderRoomIntoを呼ばないので、前のエリアの吹き出しをここで消す
  tile.bubbleSlots.forEach(slot => { slot.innerHTML = ""; slot.dataset.text = ""; });
  kindList().forEach(k => k.resetTile?.(tile));
}

function renderWorld() {
  // エリアが1つも無いときはマップにせず、今までどおり自分のルームを全画面で出す
  // ズームイン!中は、マップを見ていた人も自分のルームの全画面に切り替える(focusedKeyは残すので解除で元に戻る)
  const zoomRoom = lastEntries.find(e => e.id === zoomId && !e.npc)?.room ?? null;
  const focus = areas.length === 0 || zoomRoom !== null ? "self" : focusedKey;
  worldMapEl.classList.toggle("focus-mode", focus !== null);
  assignTiles().forEach((slot, i) => {
    const tile = tiles[i];
    if (!slot) {
      // 解除した直後は「接続できません」や再生中のプレイヤーが残っているので片付ける
      if (tile.key !== null) resetTile(tile);
      setClass(tile.el, "tile empty");
      return;
    }
    const key = slot.self ? "self" : slot.area.id;
    // 同じマスが別のエリアに変わったときも、前のエリアの残骸を持ち越さない
    if (tile.key !== key) { resetTile(tile); tile.key = key; }
    const focused = focus === key ? " focused" : "";
    // 拡大表示中は他のマスがdisplay:noneになり、CSSアニメーションが破棄される。
    // 見えていないマスの針を合わせても無駄(表示された瞬間にその時刻で復活してしまう)なので、
    // 実際に見えているかどうかを時計エリアにも部屋セル内の時計NPCにも渡す
    const visible = focus === null || focus === key;
    if (slot.self) {
      if (tile.img.getAttribute("src") !== selfRoomImageSrc) tile.img.src = selfRoomImageSrc;
      setClass(tile.el, `tile self${focused}`);
      // その部屋だけを建物いっぱいに広げる(見せ方はCSS。セルを作り直さないのでアニメーションや再生は途切れない)
      if (zoomRoom !== null) tile.el.dataset.zoomRoom = zoomRoom;
      else delete tile.el.dataset.zoomRoom;
      tile.label.textContent = `${roomTitleEl.textContent}（このルーム）`;
      tile.status.hidden = true;
      renderRoomInto(tile, lastEntries, selfCharaUrl, null, visible, localMessages);
      const stateLabel = ROOM_STATE_LABELS[roomState];
      tile.roomStateOverlay.hidden = !stateLabel;
      if (stateLabel) tile.roomStateText.textContent = stateLabel;
      return;
    }
    const kind = KINDS[slot.area.kind];
    if (kind?.renderTile) {
      kind.renderTile(tile, slot.area, { focused, visible });
    } else {
      // 知らない種別(設定を手で編集した場合など)。霧のマスにして何も壊さない
      resetTile(tile);
      setClass(tile.el, "tile empty");
    }
  });
  renderNowPlaying();
  backToMapBtn.hidden = !(areas.length > 0 && focusedKey !== null) || zoomRoom !== null;
}

function toggleTileFocus(tile) {
  focusedKey = focusedKey === tile.key ? null : tile.key;
  renderWorld();
}

// ▶と拡大ボタンは自前のハンドラでstopPropagationしているので、ここには上がってこない
worldMapEl.addEventListener("click", e => {
  if (areas.length === 0) return; // エリアなしのときは常に自分のルームの全画面
  const tile = tiles.find(t => t.el === e.target.closest(".tile"));
  if (!tile || !tile.key || focusedKey === tile.key) return;
  focusedKey = tile.key;
  renderWorld();
});

// タブから戻ってきたときとbfcacheから復元されたとき。タブが隠れていただけなら針は
// 進んでいるが、OSがスリープしていた場合はアニメーションの時計だけが止まって遅れる。
// 2秒後のpollを待たずその場で描き直す(ずれていなければ何も起きない)
const resyncClocks = () => renderWorld();
document.addEventListener("visibilitychange", () => { if (!document.hidden) resyncClocks(); });
window.addEventListener("pageshow", resyncClocks);

backToMapBtn.addEventListener("click", () => {
  focusedKey = null;
  renderWorld();
});

// 狭い画面ではページ全体がスクロールし、チャットを読むと部屋が上に流れて見えなくなる。
// 部屋の下端の目印が画面の上に出たら、部屋を上部に小さく固定する(中身は動かさずCSSだけなので再生も途切れない)
const roomViewSpacerEl = document.getElementById("roomViewSpacer");
const narrowScreen = window.matchMedia("(max-width: 800px)");

function setRoomDocked(docked) {
  roomViewEl.classList.toggle("docked", docked);
  document.body.classList.toggle("room-docked", docked);
  roomViewSpacerEl.hidden = !docked;
}

new IntersectionObserver(([entry]) => {
  setRoomDocked(narrowScreen.matches && !entry.isIntersecting && entry.boundingClientRect.top < 0);
}).observe(document.getElementById("roomViewSentinel"));

narrowScreen.addEventListener("change", () => { if (!narrowScreen.matches) setRoomDocked(false); });

// 小さいあいだは中のマスやキャラには届けず、先頭に戻して元の大きさで見せる
roomViewEl.addEventListener("click", e => {
  if (!roomViewEl.classList.contains("docked")) return;
  e.preventDefault();
  e.stopPropagation();
  window.scrollTo({ top: 0, behavior: "smooth" });
}, true);
