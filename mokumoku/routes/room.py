import os
import random
import re
import secrets
import time
from datetime import datetime

from flask import Blueprint, jsonify

from mokumoku import settings, state
from mokumoku.auth import admin_label, check_passphrase, is_admin_passphrase, require_admin, seat_entry
from mokumoku.forms import json_body, number_field, text_field
from mokumoku.kinds.base import clean_name
from mokumoku.media import decode_chara_image, decode_chat_image
from mokumoku.notify import add_system_message, discord_status, post_to_discord
from mokumoku.settings import PASSPHRASE_MAX_LEN, ROOM_FAVICON_MAX_LEN, ROOM_IMAGE_DIR, ROOM_TITLE_MAX_LEN, closing_at, list_room_images, passphrase_file, read_secret_file, room_favicon, room_title, set_room_favicon_setting, set_room_image_setting, set_room_state_setting, set_room_title_setting, write_passphrase
from mokumoku.state import _board_lock, board, bump_room_image_version, custom_images, message_images, messages, next_img_seq, pick_free_room, seat_tokens, zoom

# 自分のルーム: チャット・入退室・管理者によるルームの見た目の操作
bp = Blueprint("room", __name__)

# ルームの見た目状態(通常/準備中/Closed)。管理者専用の演出切り替え用
ROOM_STATES = ("normal", "preparing", "closed")
ROOM_STATE_LABELS = {"preparing": "準備中", "closed": "Closed"}  # システムメッセージ表示用

# 入室フォームと発言の長さの上限。名前とやることはNPC(kinds/basic.py)と同じ長さに揃える。
# どれも全員の画面・つながった相手ルーム・Discordに流れるので、サーバー側でも必ず切る
NAME_MAX_LEN = 40
TASK_MAX_LEN = 80
MESSAGE_MAX_LEN = 2000
# 開始・終了時刻は画面の時刻入力が送る「HH:MM」だけを受け付ける(それ以外は未入力として扱う)
CLOCK_PATTERN = re.compile(r"\d{1,2}:\d{2}")

def clock_field(data, key):
    value = text_field(data, key)
    return value if CLOCK_PATTERN.fullmatch(value) else ""

# Discord連携の現在状態: off=URL未設定 / on=設定済み / error=直近の送信が失敗(URL失効など)
@bp.route("/status")
def get_status():
    discord = discord_status()
    current = settings.load_settings()
    room_state = current.get("appearance", {}).get("room_state", "normal")
    return jsonify({"discord": discord, "roomImageVersion": state.room_image_version, "roomState": room_state, "title": room_title(current), "favicon": room_favicon(current), "closingAt": closing_at(), "zoomId": zoom["id"]})

@bp.route("/messages", methods=["GET"])
def get_messages():
    return jsonify(messages)

@bp.route("/messages", methods=["POST"])
def post_message():
    data = json_body()
    # 発言できるのは入室中の本人だけ(入室証で確認)。名前も送られてきた値ではなく入室時に登録した名前を使う。
    # NPCには入室証を発行しないので、NPCのidを名乗った発言もここで断られる
    entry = seat_entry(data)
    if not entry:
        joined = text_field(data, "id") in board
        return jsonify({"error": "not your seat" if joined else "not joined"}), 403
    name = entry["name"]
    text = text_field(data, "text")
    if len(text) > MESSAGE_MAX_LEN:
        return jsonify({"error": "text too long"}), 400
    image = data.get("image")
    image_id = None
    if image:
        raw = decode_chat_image(image)
        if raw is None:
            return jsonify({"error": "invalid image"}), 400
        image_id = secrets.token_urlsafe(8)
        message_images[image_id] = raw
    if not text and not image_id:
        return jsonify({"error": "text or image required"}), 400
    # idは管理者が発言を削除するときの指定用。uidは発言者の入室ID(/boardで公開済みの値)で、
    # ルームのキャラに吹き出しを出すときに発言とキャラを結び付けるのに使う(名前は重複しうるため)
    msg = {
        "id": secrets.token_urlsafe(8),
        "uid": entry["id"],
        "name": name,
        "text": text,
        "time": datetime.now().strftime("%H:%M"),
        "ts": time.time(),
    }
    if image_id:
        msg["image"] = image_id
    messages.append(msg)
    # 画像はDiscordにも添付して送る(Discordに流れた分は、ここで発言を消しても残る)
    post_to_discord(f"**{name}**: {text}" if text else f"**{name}**:", message_images.get(image_id))
    return jsonify(msg), 201

@bp.route("/board", methods=["GET"])
def get_board():
    return jsonify(list(board.values()))

# board はクライアントID(ブラウザごとに固定)をキーに持つ。名前は表示用で変更可
@bp.route("/board/join", methods=["POST"])
def join_board():
    data = json_body()
    cid = text_field(data, "id")
    # 入室中の人の編集は入室証で本人確認する(合言葉は新規入室のときだけ)
    if cid in board:
        if not seat_entry(data):
            return jsonify({"error": "not your seat"}), 403
    else:
        err = check_passphrase(data)
        if err:
            return err
    # 改行を潰して長さを切る(名前はシステムメッセージにも載る)
    name = clean_name(data.get("name"), NAME_MAX_LEN)
    task = clean_name(data.get("task"), TASK_MAX_LEN)
    if not cid or not name or not task:
        return jsonify({"error": "id, name and task required"}), 400
    start = clock_field(data, "start") or datetime.now().strftime("%H:%M")
    end = clock_field(data, "end")
    # 画像は任意。部屋を仮予約する前に検証する(後で断ると、名前のない仮予約が部屋をふさいだまま残る)
    image = data.get("image")
    raw = None
    if image:
        raw = decode_chara_image(image)
        if raw is None:
            return jsonify({"error": "invalid image"}), 400
    is_new = cid not in board
    if is_new:
        with _board_lock:
            room = pick_free_room()
            if room is None:
                return jsonify({"roomFull": True}), 200
            pose = random.randint(0, 2)
            # 次のpick_free_room()にこの部屋を空きと見せないための仮予約。
            # 下の本書き込みで同じcidのまま完全な内容に上書きされる
            board[cid] = {"id": cid, "room": room, "pose": pose}
    else:
        room = board[cid]["room"]
        pose = board[cid]["pose"]
        old_name = board[cid]["name"]
        if old_name != name:
            add_system_message(f"✏️ {old_name} が {name} に名前を変更")
    # 未送信なら既存のカスタム画像を維持(imgvはcustom_imagesから再計算)
    if raw is not None:
        custom_images[cid] = {"data": raw, "v": next_img_seq()}
    imgv = custom_images.get(cid, {}).get("v", 0)
    pos = None if is_new else board[cid].get("pos")
    kept = {} if is_new else {k: board[cid][k] for k in ("coffee", "coffeePos") if k in board[cid]}
    board[cid] = {"id": cid, "name": name, "start": start, "end": end, "task": task, "room": room, "pose": pose, "imgv": imgv}
    # 入室中の編集では、動かしたセル内の位置・コーヒーブレイク中かどうか・マグカップの位置をそのまま引き継ぐ
    if pos:
        board[cid]["pos"] = pos
    board[cid].update(kept)
    if is_new:
        admin_suffix = "（管理者）" if is_admin_passphrase(text_field(data, "passphrase")) else ""
        until = f"〜{end}" if end else "〜"
        add_system_message(f"🟢 {name}{admin_suffix} がルーム{room}に入室してもくもく開始({start}{until}): {task}")
        seat_tokens[cid] = secrets.token_urlsafe(16)
        return jsonify({**board[cid], "seatToken": seat_tokens[cid]}), 201
    return jsonify(board[cid]), 201

# 自分のキャラを自分のセルの中で動かす(隠し機能。画面の矢印キーとスクリプトの両方から呼ばれる)。
# 位置は x, y とも0〜100(50,50がセルの中央)。x/yは絶対指定、dx/dyは今の位置からの相対指定で、
# 同じ軸に両方あれば絶対指定を優先する。拡大表示した自分のルームでだけ使う値なので、
# v1スナップショット(つながった相手ルーム)には載せない。システムメッセージやDiscordにも流さない
POS_MIN, POS_MAX, POS_CENTER = 0, 100, 50

@bp.route("/board/move", methods=["POST"])
def move_board():
    data = json_body()
    entry = seat_entry(data)
    if not entry:
        joined = text_field(data, "id") in board
        return jsonify({"error": "not your seat" if joined else "not joined"}), 403
    current = entry.get("pos") or {"x": POS_CENTER, "y": POS_CENTER}
    pos = {}
    for axis in ("x", "y"):
        absolute = number_field(data, axis)
        delta = number_field(data, "d" + axis)
        if absolute is not None:
            value = absolute
        elif delta is not None:
            value = current[axis] + delta
        else:
            value = current[axis]
        pos[axis] = int(round(min(POS_MAX, max(POS_MIN, value))))
    if all(number_field(data, k) is None for k in ("x", "y", "dx", "dy")):
        return jsonify({"error": "x, y, dx or dy required"}), 400
    entry["pos"] = pos
    return jsonify({"pos": pos})

# コーヒーブレイク: チャット欄の /coffeebreak から呼ばれる。呼ぶたびに、キャラの手前に☕を出す・消すを切り替える。
# 自分のルームの中だけの演出なので、v1スナップショット(つながった相手ルーム)には載せない
@bp.route("/board/coffee", methods=["POST"])
def toggle_coffee():
    data = json_body()
    entry = seat_entry(data)
    if not entry:
        joined = text_field(data, "id") in board
        return jsonify({"error": "not your seat" if joined else "not joined"}), 403
    coffee = not entry.get("coffee", False)
    if coffee:
        entry["coffee"] = True
        add_system_message(f"☕ {entry['name']} がコーヒーブレイク中")
    else:
        entry.pop("coffee", None)
        add_system_message(f"☕ {entry['name']} がコーヒーブレイクから戻りました")
    return jsonify({"coffee": coffee})

# マグカップの位置: キャラの絵の左上を(0,0)、右下を(100,100)としたときの、マグの左上の位置(%)。
# 動かせるのはキャラの周りだけ。横はマグ1個分(幅42%)まで左右にはみ出せ、縦は頭の高さから足もとまで。
# 画面側(static/js/move.js の COFFEE_MIN/MAX)と同じ値にそろえる
COFFEE_POS_MIN = {"x": -42, "y": 0}
COFFEE_POS_MAX = {"x": 100, "y": 70}

# コーヒーブレイク中のマグカップだけを、キャラの周りで動かす(画面でマグをドラッグしたときに呼ばれる)。
# キャラごと動かしたときは、マグはキャラの中にあるので一緒に動く(ここは呼ばれない)
@bp.route("/board/coffee/move", methods=["POST"])
def move_coffee():
    data = json_body()
    entry = seat_entry(data)
    if not entry:
        joined = text_field(data, "id") in board
        return jsonify({"error": "not your seat" if joined else "not joined"}), 403
    if not entry.get("coffee"):
        return jsonify({"error": "not on coffee break"}), 400
    pos = {}
    for axis in ("x", "y"):
        value = number_field(data, axis)
        if value is None:
            return jsonify({"error": "x and y required"}), 400
        pos[axis] = int(round(min(COFFEE_POS_MAX[axis], max(COFFEE_POS_MIN[axis], value))))
    entry["coffeePos"] = pos
    return jsonify({"coffeePos": pos})

# クライアントが今保持している合言葉が管理者合言葉と一致するか確認するだけの読み取り専用エンドポイント。
# 一致すればクライアント側で「強制退出」ボタンを表示する(実際の実行権限はkick側でも都度検証する)
@bp.route("/admin/status", methods=["POST"])
def admin_status():
    data = json_body()
    supplied = text_field(data, "passphrase")
    return jsonify({"isAdmin": is_admin_passphrase(supplied)})

@bp.route("/board/kick", methods=["POST"])
def kick_board():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    cid = text_field(data, "id")
    entry = board.pop(cid, None)
    custom_images.pop(cid, None)
    seat_tokens.pop(cid, None)
    clear_zoom_if(cid)
    if entry:
        add_system_message(f"🚫 {entry['name']} が{admin_label(data)}によりルーム{entry['room']}から強制退室させられました")
    return jsonify({"ok": True})

# ズームイン!: 管理者専用。選んだ在室者の部屋を、全員の画面で建物いっぱいに広げる(/statusのzoomIdで配る)。
# 対象は自分のルームの人間の参加者だけ(NPCは対象外)。他サーバーには見せない(プロトコルには載せない)
@bp.route("/admin/zoom", methods=["POST"])
def admin_zoom():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    action = data.get("action")
    if action == "in":
        cid = text_field(data, "id")
        entry = board.get(cid)
        if not entry or entry.get("npc") or not entry.get("name"):
            return jsonify({"error": "not found"}), 404
        zoom["id"] = cid
        add_system_message(f"🔍 {admin_label(data)}が {entry['name']} にズームイン！しました")
    elif action == "out":
        if zoom["id"] is not None:
            zoom["id"] = None
            add_system_message(f"🔍 {admin_label(data)}が ズームイン！を解除しました")
    else:
        return jsonify({"error": "invalid action"}), 400
    return jsonify({"ok": True, "zoomId": zoom["id"]})

# 退室・強制退出した人がズームイン!の対象なら黙って解除する(退室のお知らせが出るので解除のお知らせは出さない)
def clear_zoom_if(cid):
    if zoom["id"] == cid:
        zoom["id"] = None

# 発言の削除: 管理者専用。跡形なく消す(置き換え表示やお知らせは出さない)。
# 消せるのは自分のルームの参加者の発言だけで、システムメッセージは対象外。
# 全員の画面・つながった相手ルームからは次のpollで消える。Discordに送った分は消せない
@bp.route("/admin/message-delete", methods=["POST"])
def admin_delete_message():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    mid = text_field(data, "id")
    target = next((m for m in messages if mid and m.get("id") == mid and not m.get("system")), None)
    if target is None:
        return jsonify({"error": "not found"}), 404
    # list.removeは1回の操作で済むので、同時に届いた発言のappendを取りこぼさない
    messages.remove(target)
    if target.get("image"):
        message_images.pop(target["image"], None)
    return jsonify({"ok": True})

# ルームの設定パネルを開くときの取得: 管理者合言葉必須(kickと同型のゲート)。
# 画像一覧と、参加者に伝えるための今の参加者合言葉を返す。画像バイト自体はroom_image_previewで別途取得させる
@bp.route("/admin/room-images", methods=["POST"])
def admin_room_images():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    current_path = settings.load_settings().get("appearance", {}).get("room_image") or f"{ROOM_IMAGE_DIR}/room-image-1.webp"
    return jsonify({"images": list_room_images(), "current": os.path.basename(current_path),
                    "passphrase": read_secret_file(passphrase_file()) or ""})

# 画像変更の実行: 一覧取得の成否とは別に、実行時も毎回サーバー側で合言葉を検証する
@bp.route("/admin/room-image", methods=["POST"])
def admin_set_room_image():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    filename = text_field(data, "file")
    if filename not in list_room_images():
        return jsonify({"error": "invalid file"}), 400
    set_room_image_setting(filename)
    version = bump_room_image_version()
    add_system_message(f"🖼️ {admin_label(data)}が部屋画像を {filename} に変更しました")
    return jsonify({"ok": True, "file": filename, "version": version})

# ルームの状態変更の実行: 電気を消したような演出(準備中/Closed)をON/OFFする管理者専用操作
@bp.route("/admin/room-state", methods=["POST"])
def admin_set_room_state():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    new_state = text_field(data, "state")
    if new_state not in ROOM_STATES:
        return jsonify({"error": "invalid state"}), 400
    set_room_state_setting(new_state)
    if new_state == "normal":
        add_system_message(f"💡 {admin_label(data)}がルームの状態を通常に戻しました")
    else:
        add_system_message(f"🚪 {admin_label(data)}がルームを「{ROOM_STATE_LABELS[new_state]}」にしました")
    return jsonify({"ok": True, "state": new_state})

# タイトル変更の実行: 画面上部とブラウザのタブに出る名前。settings.jsonに残るので次回起動時もこのタイトルで始まる
@bp.route("/admin/room-title", methods=["POST"])
def admin_set_room_title():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    title = text_field(data, "title")
    if not title or len(title) > ROOM_TITLE_MAX_LEN:
        return jsonify({"error": "invalid title"}), 400
    set_room_title_setting(title)
    add_system_message(f"🏷️ {admin_label(data)}がタイトルを「{title}」に変更しました")
    return jsonify({"ok": True, "title": title})

# ファビコン変更の実行: ブラウザのタブに出る絵文字。タイトルと同じくsettings.jsonに残る。
# 「絵文字1つ」の厳密な判定は画面側に任せ(Intl.Segmenter)、ここでは空白・制御文字を含まないことと長さだけを見る
@bp.route("/admin/room-favicon", methods=["POST"])
def admin_set_room_favicon():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    favicon = text_field(data, "favicon")
    if not favicon or len(favicon) > ROOM_FAVICON_MAX_LEN or not favicon.isprintable() or any(c.isspace() for c in favicon):
        return jsonify({"error": "invalid favicon"}), 400
    set_room_favicon_setting(favicon)
    add_system_message(f"🏷️ {admin_label(data)}がファビコンを「{favicon}」に変更しました")
    return jsonify({"ok": True, "favicon": favicon})

# 参加者合言葉の変更: 管理者合言葉と同じ値にすると参加者全員が管理者になってしまうので断る。
# 入室中の人は入室証で本人確認するので、変更後も聞き直されずに続けられる(auth.seat_entry参照)。
# 合言葉そのものは閲覧自由のチャットに流さない(知った見る専の人が書き込めてしまうため)
@bp.route("/admin/room-passphrase", methods=["POST"])
def admin_set_room_passphrase():
    data = json_body()
    err = require_admin(data)
    if err:
        return err
    value = text_field(data, "value")
    if not value or len(value) > PASSPHRASE_MAX_LEN:
        return jsonify({"error": "invalid passphrase"}), 400
    if is_admin_passphrase(value):
        return jsonify({"error": "same as admin passphrase"}), 400
    write_passphrase(value)
    add_system_message(f"🔑 {admin_label(data)}が参加者合言葉を変更しました")
    return jsonify({"ok": True})

@bp.route("/board/leave", methods=["POST"])
def leave_board():
    data = json_body()
    cid = text_field(data, "id")
    if cid not in board:
        return jsonify({"ok": True})
    if not seat_entry(data):
        return jsonify({"error": "not your seat"}), 403
    entry = board.pop(cid, None)
    custom_images.pop(cid, None)  # 画像はその入室の間だけ有効
    seat_tokens.pop(cid, None)
    clear_zoom_if(cid)
    if not entry:
        return jsonify({"ok": True})
    now = datetime.now()
    end_str = now.strftime("%H:%M")
    try:
        h, m = map(int, entry["start"].split(":"))
        minutes = (now.hour * 60 + now.minute - h * 60 - m) % (24 * 60)
    except ValueError:
        minutes = 0
    # 人間可読かつ機械処理しやすい固定順の1行記録
    record = f"{now.strftime('%Y-%m-%d')} | {entry['start']}〜{end_str} | {minutes}分 | {entry['task']}"
    add_system_message(f"🔴 {entry['name']} がルーム{entry['room']}から退室")
    return jsonify({"ok": True, "record": record})
