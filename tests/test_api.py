import os
import time

import pytest

from conftest import ADMIN_PASSPHRASE, FAKE_JPEG, PASSPHRASE
from mokumoku import peers, state
from mokumoku.areas import MAX_AREAS


def join(client, cid="u1", name="たろう", task="読書", passphrase=PASSPHRASE, seat=None):
    return client.post("/board/join", json={"id": cid, "name": name, "task": task, "passphrase": passphrase, "seat": seat})


# 入室して入室証を受け取る
def join_seat(client, cid="u1", **kw):
    res = join(client, cid=cid, **kw)
    assert res.status_code == 201
    return res.get_json()["seatToken"]


def leave(client, cid="u1", seat=None):
    return client.post("/board/leave", json={"id": cid, "seat": seat})


def post_message(client, cid="u1", seat=None, text="こんにちは", **extra):
    return client.post("/messages", json={"id": cid, "seat": seat, "text": text, **extra})


def admin_post(client, endpoint, **body):
    return client.post(endpoint, json={"passphrase": ADMIN_PASSPHRASE, **body})


def system_texts(client):
    return [m["text"] for m in client.get("/messages").get_json() if m.get("system")]


# --- 入退室・チャット ---

def test_join_and_leave(client):
    res = join(client)
    assert res.status_code == 201
    entry = res.get_json()
    assert entry["name"] == "たろう" and 1 <= entry["room"] <= 9
    assert [e["id"] for e in client.get("/board").get_json()] == ["u1"]

    res = leave(client, seat=entry["seatToken"])
    assert res.status_code == 200 and "読書" in res.get_json()["record"]
    assert client.get("/board").get_json() == []
    texts = system_texts(client)
    assert any("入室" in t for t in texts) and any("退室" in t for t in texts)


# 画像が不正で断ったときに、部屋の仮予約が残って部屋をふさがないこと
def test_join_with_invalid_image_leaves_no_reservation(client):
    res = client.post("/board/join", json={"id": "u1", "name": "たろう", "task": "読書",
                                           "passphrase": PASSPHRASE, "image": "data:image/png;base64,AAAA"})
    assert res.status_code == 400
    assert client.get("/board").get_json() == []
    assert join(client).status_code == 201


def test_join_requires_passphrase(client):
    assert join(client, passphrase="ちがう").status_code == 401
    assert join(client, passphrase=ADMIN_PASSPHRASE).status_code == 201


def test_rooms_fill_up(client):
    rooms = {join(client, cid=f"u{i}").get_json()["room"] for i in range(9)}
    assert rooms == set(range(1, 10))
    assert join(client, cid="u9").get_json() == {"roomFull": True}


def test_post_message(client):
    seat = join_seat(client)
    # 名前は送られてきた値ではなく入室時の名前になる
    assert post_message(client, seat=seat, name="にせもの").status_code == 201
    last = client.get("/messages").get_json()[-1]
    assert last["text"] == "こんにちは" and last["name"] == "たろう"
    # キャラの吹き出しと結び付けるための発言者ID
    assert last["uid"] == "u1"


def test_post_message_requires_join(client):
    assert post_message(client, cid="nobody").status_code == 403
    admin_post(client, "/admin/npc", action="add", kind="basic", name="NPC", task="見守り")
    npc_id = next(e["id"] for e in client.get("/board").get_json() if e.get("npc"))
    assert post_message(client, cid=npc_id).status_code == 403
    assert leave(client, cid=npc_id).status_code == 403
    seat = join_seat(client)
    leave(client, seat=seat)
    assert post_message(client, seat=seat).status_code == 403


# 入室中の人のIDは/boardで誰でも見られるが、入室証がないとその人として操作できない
def test_seat_prevents_impersonation(client):
    seat_a = join_seat(client, cid="a", name="Aさん")
    seat_b = join_seat(client, cid="b", name="Bさん")
    assert all("seatToken" not in e and "seat" not in e for e in client.get("/board").get_json())
    for seat in (None, "", seat_b):
        assert post_message(client, cid="a", seat=seat).status_code == 403
        assert join(client, cid="a", name="のっとり", seat=seat).status_code == 403
        assert leave(client, cid="a", seat=seat).status_code == 403
    board = {e["id"]: e for e in client.get("/board").get_json()}
    assert board["a"]["name"] == "Aさん"
    # 本人は入室証で編集できる(編集では新しい入室証は発行しない)
    res = join(client, cid="a", name="Aさん2", seat=seat_a)
    assert res.status_code == 201 and "seatToken" not in res.get_json()
    assert post_message(client, cid="a", seat=seat_a).status_code == 201


def test_kicked_seat_is_revoked(client):
    seat = join_seat(client)
    admin_post(client, "/board/kick", id="u1")
    assert post_message(client, seat=seat).status_code == 403
    assert join(client, seat=seat, passphrase="ちがう").status_code == 401


FAKE_WEBP = b"RIFF\x00\x00\x00\x00WEBPfake"


def _data_url(mime, raw):
    import base64
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


# SafariはcanvasでWebPを作れないのでJPEGで送ってくる。中身に合わせたContent-Typeで返す
def test_chat_image_accepts_jpeg(client):
    seat = join_seat(client)
    msg = post_message(client, seat=seat, text="", image=_data_url("image/jpeg", FAKE_JPEG)).get_json()
    res = client.get(f"/message-image/{msg['image']}.webp")
    assert res.status_code == 200 and res.mimetype == "image/jpeg"
    msg = post_message(client, seat=seat, text="", image=_data_url("image/webp", FAKE_WEBP)).get_json()
    assert client.get(f"/message-image/{msg['image']}.webp").mimetype == "image/webp"


# Discord連携中は、チャット画像も添付ファイルとしてDiscordに送る(文字だけの発言はJSONのまま)
def test_chat_image_is_sent_to_discord(client, monkeypatch):
    import json
    import urllib.request
    from mokumoku import notify
    sent = []
    monkeypatch.setattr(notify, "DISCORD_WEBHOOK_URL", "https://discord.example/api/webhooks/1/x")
    monkeypatch.setattr(notify, "discord_last_ok", None)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: sent.append(req))
    seat = join_seat(client)
    sent.clear()  # 入室のお知らせの分
    post_message(client, seat=seat, text="できた", image=_data_url("image/jpeg", FAKE_JPEG))
    post_message(client, seat=seat, text="", image=_data_url("image/webp", FAKE_WEBP))
    post_message(client, seat=seat, text="文字だけ")
    jpeg, webp, text_only = sent
    assert jpeg.get_header("Content-type").startswith("multipart/form-data; boundary=")
    assert b'"content": "**\\u305f\\u308d\\u3046**: \\u3067\\u304d\\u305f"' in jpeg.data
    assert b'filename="image.jpg"' in jpeg.data and FAKE_JPEG in jpeg.data
    assert b'filename="image.webp"' in webp.data and FAKE_WEBP in webp.data
    assert text_only.get_header("Content-type") == "application/json"
    assert json.loads(text_only.data) == {"content": "**たろう**: 文字だけ"}
    assert notify.discord_status() == "on"


@pytest.mark.parametrize("mime,raw", [
    ("image/png", b"\x89PNG\r\n\x1a\nfake"),  # PNGは重いので受け付けない
    ("image/jpeg", FAKE_WEBP),               # 申告と中身が食い違う
])
def test_chat_image_rejects_other_formats(client, mime, raw):
    seat = join_seat(client)
    res = post_message(client, seat=seat, text="", image=_data_url(mime, raw))
    assert res.status_code == 400 and res.get_json()["error"] == "invalid image"


def test_admin_delete_message(client):
    import base64
    seat = join_seat(client)
    image = "data:image/webp;base64," + base64.b64encode(FAKE_WEBP).decode()
    msg = post_message(client, seat=seat, text="けしてね", image=image).get_json()
    keep = post_message(client, seat=seat, text="のこしてね").get_json()
    assert msg["id"] and msg["id"] != keep["id"]
    assert client.get(f"/message-image/{msg['image']}.webp").status_code == 200

    assert client.post("/admin/message-delete", json={"id": msg["id"], "passphrase": PASSPHRASE}).status_code == 403
    assert admin_post(client, "/admin/message-delete", id="nope").status_code == 404
    system_id = next(m.get("id") for m in client.get("/messages").get_json() if m.get("system"))
    assert admin_post(client, "/admin/message-delete", id=system_id).status_code == 404

    assert admin_post(client, "/admin/message-delete", id=msg["id"]).status_code == 200
    texts = [m["text"] for m in client.get("/messages").get_json()]
    assert "けしてね" not in texts and "のこしてね" in texts
    # 跡形なく消す: 削除のお知らせは流さない
    assert not any("削除" in t for t in system_texts(client))
    assert client.get(f"/message-image/{msg['image']}.webp").status_code == 404


@pytest.mark.parametrize("path", ["/messages", "/board", "/status", "/world"])
def test_poll_skips_unchanged_body(client, path):
    res = client.get(path)
    etag = res.headers.get("ETag")
    assert res.status_code == 200 and etag and res.headers["Cache-Control"] == "no-cache"
    res = client.get(path, headers={"If-None-Match": etag})
    assert res.status_code == 304 and res.data == b""


def test_poll_sends_body_after_change(client):
    etag = client.get("/messages").headers["ETag"]
    res = join(client)
    assert "ETag" not in res.headers
    res = client.get("/messages", headers={"If-None-Match": etag})
    assert res.status_code == 200 and any("入室" in m["text"] for m in res.get_json())


def test_poll_sends_body_after_delete(client):
    seat = join_seat(client)
    msg = post_message(client, seat=seat, text="けしてね").get_json()
    etag = client.get("/messages").headers["ETag"]
    admin_post(client, "/admin/message-delete", id=msg["id"])
    res = client.get("/messages", headers={"If-None-Match": etag})
    assert res.status_code == 200 and all(m["text"] != "けしてね" for m in res.get_json())


def test_admin_label_uses_actor_name(client):
    join(client)
    admin_post(client, "/admin/area", action="add", kind="clock", name="時計A", actorId="u1")
    assert any("たろう（管理者）" in t for t in system_texts(client))


def test_kick_requires_admin(client):
    join(client)
    assert client.post("/board/kick", json={"id": "u1", "passphrase": PASSPHRASE}).status_code == 403
    assert admin_post(client, "/board/kick", id="u1").status_code == 200
    assert client.get("/board").get_json() == []


# --- ズームイン! ---

def zoom_id(client):
    return client.get("/status").get_json()["zoomId"]


def test_zoom_requires_admin(client):
    join(client)
    assert client.post("/admin/zoom", json={"action": "in", "id": "u1", "passphrase": PASSPHRASE}).status_code == 403
    assert zoom_id(client) is None


def test_zoom_in_and_out(client):
    join(client)
    join(client, cid="u2", name="はなこ")
    assert admin_post(client, "/admin/zoom", action="in", id="u2", actorId="u1").status_code == 200
    assert zoom_id(client) == "u2"
    assert "🔍 たろう（管理者）が はなこ にズームイン！しました" in system_texts(client)
    # 別の人に切り替えられる
    admin_post(client, "/admin/zoom", action="in", id="u1", actorId="u1")
    assert zoom_id(client) == "u1"
    assert admin_post(client, "/admin/zoom", action="out", actorId="u1").status_code == 200
    assert zoom_id(client) is None
    assert "🔍 たろう（管理者）が ズームイン！を解除しました" in system_texts(client)
    # 解除中に解除しても何も起きない
    before = len(system_texts(client))
    admin_post(client, "/admin/zoom", action="out")
    assert len(system_texts(client)) == before


def test_zoom_rejects_missing_npc_and_bad_action(client):
    assert admin_post(client, "/admin/zoom", action="in", id="nobody").status_code == 404
    admin_post(client, "/admin/npc", action="add", kind="basic", name="NPC", task="見守り")
    npc_id = next(e["id"] for e in client.get("/board").get_json() if e.get("npc"))
    assert admin_post(client, "/admin/zoom", action="in", id=npc_id).status_code == 404
    assert admin_post(client, "/admin/zoom", action="zoom").status_code == 400
    assert zoom_id(client) is None


@pytest.mark.parametrize("how", ["leave", "kick"])
def test_zoom_clears_when_target_leaves(client, how):
    seat = join_seat(client)
    admin_post(client, "/admin/zoom", action="in", id="u1")
    if how == "leave":
        leave(client, seat=seat)
    else:
        admin_post(client, "/board/kick", id="u1")
    assert zoom_id(client) is None
    assert not any("解除" in t for t in system_texts(client))


# --- エリア(ワールドマップ) ---

AREA_CASES = [
    ({"kind": "clock", "name": "時計A"}, {"name": "時計A"}),
    ({"kind": "calendar", "name": ""}, {"name": "カレンダー"}),
    ({"kind": "youtube", "url": "https://youtu.be/dQw4w9WgXcQ", "name": ""},
     {"name": "テスト動画", "videoId": "dQw4w9WgXcQ", "hasImage": True}),
    ({"kind": "browser", "url": "https://example.com/page?q=1", "name": ""},
     {"name": "example.com", "url": "https://example.com/page?q=1"}),
    ({"kind": "peer", "url": "https://peer.example.com", "name": "となり"},
     {"name": "となり", "ok": None, "board": []}),
]


@pytest.mark.parametrize("body,expected", AREA_CASES, ids=[c[0]["kind"] for c in AREA_CASES])
def test_area_add_and_remove(client, body, expected):
    res = admin_post(client, "/admin/area", action="add", **body)
    assert res.status_code == 200, res.get_json()
    area_id = res.get_json()["area"]["id"]

    areas = client.get("/world").get_json()["areas"]
    assert len(areas) == 1
    assert areas[0]["kind"] == body["kind"] and areas[0]["id"] == area_id
    for key, value in expected.items():
        assert areas[0][key] == value, key
    # 相手ルームのURLは未認証の/worldには出さない
    if body["kind"] == "peer":
        assert "url" not in areas[0]

    listed = admin_post(client, "/admin/areas").get_json()["areas"]
    assert [a["id"] for a in listed] == [area_id]

    assert admin_post(client, "/admin/area", action="remove", id=area_id).status_code == 200
    assert client.get("/world").get_json()["areas"] == []
    assert len(system_texts(client)) == 2  # 設置と撤去


def test_area_requires_admin(client):
    res = client.post("/admin/area", json={"passphrase": PASSPHRASE, "action": "add", "kind": "clock"})
    assert res.status_code == 403


def test_area_invalid_input(client):
    assert admin_post(client, "/admin/area", action="add", kind="peer", url="https://x.example.com/path").status_code == 400
    assert admin_post(client, "/admin/area", action="add", kind="browser", url="ftp://x").status_code == 400
    assert admin_post(client, "/admin/area", action="add", kind="youtube", url="not a video").status_code == 400
    assert admin_post(client, "/admin/area", action="bogus").status_code == 400


def test_area_unknown_kind(client):
    # 以前はpeerとして黙って受け付けていたが、登録簿に無い種別は弾く
    assert admin_post(client, "/admin/area", action="add", kind="nope", url="https://x.example.com").status_code == 400
    # NPC専用の種別はエリアには置けない
    assert admin_post(client, "/admin/area", action="add", kind="basic", name="a", task="b").status_code == 400


def test_poll_refetches_lost_thumbnail(client):
    # 再起動でメモリ上のサムネが消えた状態を再現し、巡回で取り直されることを確かめる
    area_id = admin_post(client, "/admin/area", action="add", kind="youtube",
                         url="https://youtu.be/dQw4w9WgXcQ").get_json()["area"]["id"]
    state.area_images.clear()
    assert client.get(f"/area-image/{area_id}").status_code == 404
    peers.poll_peers_once()
    res = client.get(f"/area-image/{area_id}")
    assert res.status_code == 200 and res.mimetype == "image/jpeg"


def test_area_peer_duplicate(client):
    admin_post(client, "/admin/area", action="add", kind="peer", url="https://peer.example.com")
    res = admin_post(client, "/admin/area", action="add", kind="peer", url="https://peer.example.com")
    assert res.status_code == 400


def test_area_limit(client):
    for i in range(MAX_AREAS):
        assert admin_post(client, "/admin/area", action="add", kind="clock", name=f"c{i}").status_code == 200
    slots = {a["slot"] for a in client.get("/world").get_json()["areas"]}
    assert slots == set(range(MAX_AREAS))
    assert admin_post(client, "/admin/area", action="add", kind="clock").status_code == 400


def test_youtube_area_update(client):
    area_id = admin_post(client, "/admin/area", action="add", kind="youtube",
                         url="https://youtu.be/dQw4w9WgXcQ").get_json()["area"]["id"]
    res = admin_post(client, "/admin/area", action="update", id=area_id,
                     url="https://www.youtube.com/watch?v=aaaaaaaaaaa", name="別の動画")
    assert res.status_code == 200
    area = client.get("/world").get_json()["areas"][0]
    assert area["videoId"] == "aaaaaaaaaaa" and area["name"] == "別の動画"


# --- 部屋NPC ---

NPC_CASES = [
    {"kind": "basic", "name": "ロボ", "task": "見守り"},
    {"kind": "calendar", "name": ""},
    {"kind": "clock", "name": "壁時計"},
    {"kind": "youtube", "url": "https://youtu.be/dQw4w9WgXcQ"},
]


@pytest.mark.parametrize("body", NPC_CASES, ids=[c["kind"] for c in NPC_CASES])
def test_npc_add_and_remove(client, body):
    res = admin_post(client, "/admin/npc", action="add", **body)
    assert res.status_code == 201, res.get_json()
    npc = res.get_json()["npc"]
    assert npc["npc"] is True and npc["kind"] == body["kind"]
    assert [e["id"] for e in client.get("/board").get_json()] == [npc["id"]]
    if body["kind"] == "youtube":
        assert npc["videoId"] == "dQw4w9WgXcQ"
        assert client.get(f"/npc-image/{npc['id']}").status_code == 200

    assert admin_post(client, "/admin/npc", action="remove", id=npc["id"]).status_code == 200
    assert client.get("/board").get_json() == []
    assert npc["id"] not in state.npc_images


def test_npc_invalid(client):
    assert admin_post(client, "/admin/npc", action="add", kind="nope").status_code == 400
    assert admin_post(client, "/admin/npc", action="add", kind="basic", name="名前だけ").status_code == 400
    join(client)
    assert admin_post(client, "/admin/npc", action="remove", id="u1").status_code == 404


# --- ルーム状態・状態取得 ---

def test_room_state(client):
    assert admin_post(client, "/admin/room-state", state="closed").status_code == 200
    assert client.get("/status").get_json()["roomState"] == "closed"
    assert admin_post(client, "/admin/room-state", state="weird").status_code == 400
    admin_post(client, "/admin/room-state", state="normal")


def test_room_title(client):
    assert client.get("/status").get_json()["title"] == "もくもく会"
    assert admin_post(client, "/admin/room-title", title="  夜のもくもく  ").status_code == 200
    assert client.get("/status").get_json()["title"] == "夜のもくもく"
    assert admin_post(client, "/admin/room-title", title="   ").status_code == 400
    assert admin_post(client, "/admin/room-title", title="あ" * 41).status_code == 400
    from mokumoku import settings
    settings.update_settings(lambda s: s["appearance"].pop("title"))


def test_room_favicon(client):
    assert client.get("/status").get_json()["favicon"] == "🏠"
    assert admin_post(client, "/admin/room-favicon", favicon=" 🐱 ").status_code == 200
    assert client.get("/status").get_json()["favicon"] == "🐱"
    assert admin_post(client, "/admin/room-favicon", favicon="   ").status_code == 400
    assert admin_post(client, "/admin/room-favicon", favicon="🐱 🐶").status_code == 400
    assert admin_post(client, "/admin/room-favicon", favicon="🐱" * 17).status_code == 400
    from mokumoku import settings
    settings.update_settings(lambda s: s["appearance"].pop("favicon"))


def test_closing_at(client):
    from mokumoku.settings import CLOSING_AT_FILE
    assert client.get("/status").get_json()["closingAt"] is None
    future = int(time.time()) + 3600
    try:
        for content, expected in ((f"{future}\n", future), (str(int(time.time()) - 60), None), ("8h", None)):
            with open(CLOSING_AT_FILE, "w", encoding="utf-8") as f:
                f.write(content)
            assert client.get("/status").get_json()["closingAt"] == expected
    finally:
        os.remove(CLOSING_AT_FILE)


def test_room_passphrase(client):
    res = admin_post(client, "/admin/room-images")
    assert res.get_json()["passphrase"] == PASSPHRASE
    # 今の参加者合言葉を返すのは管理者にだけ。参加者合言葉や合言葉なしでは取れない
    for body in ({}, {"passphrase": PASSPHRASE}):
        res = client.post("/admin/room-images", json=body)
        assert res.status_code == 403 and PASSPHRASE not in res.get_data(as_text=True)
    seat = join_seat(client, cid="before")
    try:
        assert admin_post(client, "/admin/room-passphrase", value="  あたらしい  ").status_code == 200
        # 変更前から入室中の人は入室証で本人確認されるので、聞き直されずに続けられる
        assert post_message(client, cid="before", seat=seat).status_code == 201
        assert join(client, cid="before", seat=seat, passphrase=PASSPHRASE).status_code == 201
        assert leave(client, cid="before", seat=seat).status_code == 200
        assert join(client, cid="before", passphrase=PASSPHRASE).status_code == 401
        assert admin_post(client, "/admin/room-images").get_json()["passphrase"] == "あたらしい"
        assert join(client, passphrase=PASSPHRASE).status_code == 401
        assert join(client, passphrase="あたらしい").status_code == 201
        texts = system_texts(client)
        assert any("参加者合言葉を変更" in t for t in texts) and not any("あたらしい" in t for t in texts)
        assert admin_post(client, "/admin/room-passphrase", value="   ").status_code == 400
        assert admin_post(client, "/admin/room-passphrase", value="あ" * 65).status_code == 400
        assert admin_post(client, "/admin/room-passphrase", value=ADMIN_PASSPHRASE).status_code == 400
        assert client.post("/admin/room-passphrase", json={"passphrase": "あたらしい", "value": "x"}).status_code == 403
    finally:
        admin_post(client, "/admin/room-passphrase", value=PASSPHRASE)


def test_index_served(client, server, monkeypatch):
    # server.pyはindex.htmlを作業ディレクトリから配信するため、テストでは一時的にリポジトリを指す。
    # 設定まで手元の本物(config/settings.json)を読むとタイトルが環境依存になるので、テスト用の設定に固定する
    import os
    from conftest import REPO_ROOT
    from mokumoku import settings
    monkeypatch.setattr(settings, "SETTINGS_FILE", os.path.abspath(settings.SETTINGS_FILE))
    cwd = os.getcwd()
    os.chdir(REPO_ROOT)
    try:
        res = client.get("/")
        assert res.status_code == 200 and b"<script" in res.data
        assert "<title>もくもく会</title>" in res.get_data(as_text=True)
    finally:
        os.chdir(cwd)


# 形のおかしいリクエスト(JSONでない・オブジェクトでない・文字列のはずが別の型)でも500にしない
@pytest.mark.parametrize("endpoint", [
    "/board/join", "/board/leave", "/board/kick", "/messages", "/admin/status", "/admin/zoom",
    "/admin/message-delete", "/admin/room-images", "/admin/room-image", "/admin/room-state",
    "/admin/room-title", "/admin/room-favicon", "/admin/room-passphrase", "/admin/areas",
    "/admin/area", "/admin/npc",
])
@pytest.mark.parametrize("payload", [
    None, [], "x", 1,
    {"id": 1, "seat": [], "name": {}, "task": 2, "text": 3, "passphrase": ["a"], "actorId": 4, "action": 5},
])
def test_malformed_requests_are_not_500(client, endpoint, payload):
    assert client.post(endpoint, json=payload).status_code < 500
    assert client.post(endpoint, data="not json", content_type="text/plain").status_code < 500


def test_malformed_fields_with_admin_are_not_500(client):
    for endpoint, body in [
        ("/admin/area", {"action": "add", "kind": "peer", "url": 1, "name": 2}),
        ("/admin/area", {"action": "add", "kind": "browser", "url": [], "name": {}}),
        ("/admin/area", {"action": "add", "kind": "youtube", "url": 1}),
        ("/admin/area", {"action": "add", "kind": ["x"]}),
        ("/admin/npc", {"action": "add", "kind": "basic", "name": 1, "task": 2, "image": 3}),
        ("/admin/npc", {"action": "add", "kind": 1}),
        ("/admin/zoom", {"action": "in", "id": 1}),
        ("/admin/room-title", {"title": 1}),
    ]:
        assert admin_post(client, endpoint, **body).status_code < 500, (endpoint, body)


def test_join_and_message_length_limits(client):
    res = join(client, name="な" * 100 + "\nまえ", task="や" * 200)
    entry = res.get_json()
    assert len(entry["name"]) == 40 and len(entry["task"]) == 80
    seat = entry["seatToken"]
    assert post_message(client, seat=seat, text="あ" * 2000).status_code == 201
    res = post_message(client, seat=seat, text="あ" * 2001)
    assert res.status_code == 400 and res.get_json()["error"] == "text too long"
    # 開始・終了時刻は HH:MM 以外を受け付けない(開始は今の時刻、終了は未定になる)
    res = client.post("/board/join", json={"id": "u2", "name": "じろう", "task": "作業", "passphrase": PASSPHRASE,
                                           "start": "x" * 1000, "end": "<b>"})
    entry = res.get_json()
    assert len(entry["start"]) == 5 and entry["end"] == ""


def move(client, cid="u1", seat=None, **body):
    return client.post("/board/move", json={"id": cid, "seat": seat, **body})


def board_pos(client, cid="u1"):
    return next(e for e in client.get("/board").get_json() if e["id"] == cid).get("pos")


def test_move_requires_own_seat(client):
    seat_a = join_seat(client, cid="a", name="Aさん")
    seat_b = join_seat(client, cid="b", name="Bさん")
    for seat in (None, "", seat_b):
        assert move(client, cid="a", seat=seat, x=10).status_code == 403
    assert move(client, cid="nobody", seat=seat_a, x=10).get_json() == {"error": "not joined"}
    assert board_pos(client, "a") is None


def test_move_absolute_and_clamp(client):
    seat = join_seat(client)
    res = move(client, seat=seat, x=20, y=80)
    assert res.status_code == 200
    assert res.get_json() == {"pos": {"x": 20, "y": 80}}
    assert board_pos(client) == {"x": 20, "y": 80}
    assert move(client, seat=seat, x=-5, y=500).get_json()["pos"] == {"x": 0, "y": 100}
    # 片方の軸だけ送れば、もう片方はそのまま
    assert move(client, seat=seat, x=33.6).get_json()["pos"] == {"x": 34, "y": 100}


def test_move_relative(client):
    seat = join_seat(client)
    assert move(client, seat=seat, dx=10).get_json()["pos"] == {"x": 60, "y": 50}
    assert move(client, seat=seat, dx=-5, dy=-20).get_json()["pos"] == {"x": 55, "y": 30}
    assert move(client, seat=seat, dy=-100).get_json()["pos"] == {"x": 55, "y": 0}
    # 同じ軸に両方あれば絶対指定が勝つ
    assert move(client, seat=seat, x=5, dx=50).get_json()["pos"] == {"x": 5, "y": 0}


def test_move_rejects_non_numbers(client):
    seat = join_seat(client)
    for body in ({}, {"x": "10"}, {"x": True}, {"dx": [1]}, {"y": None}):
        res = move(client, seat=seat, **body)
        assert res.status_code == 400, body
    assert board_pos(client) is None
    # 形のおかしいリクエストでも500にならない
    assert client.post("/board/move", data="not json").status_code == 403


def test_move_kept_on_edit_and_reset_on_leave(client):
    seat = join_seat(client)
    move(client, seat=seat, x=10, y=20)
    assert join(client, name="じろう", seat=seat).status_code == 201
    assert board_pos(client) == {"x": 10, "y": 20}
    leave(client, seat=seat)
    join_seat(client)
    assert board_pos(client) is None


def coffee(client, cid="u1", seat=None):
    return client.post("/board/coffee", json={"id": cid, "seat": seat})


def board_coffee(client, cid="u1"):
    return next(e for e in client.get("/board").get_json() if e["id"] == cid).get("coffee", False)


def test_coffee_requires_own_seat(client):
    seat_a = join_seat(client, cid="a", name="Aさん")
    seat_b = join_seat(client, cid="b", name="Bさん")
    for seat in (None, "", seat_b):
        assert coffee(client, cid="a", seat=seat).status_code == 403
    assert coffee(client, cid="nobody", seat=seat_a).get_json() == {"error": "not joined"}
    assert client.post("/board/coffee", data="not json").status_code == 403
    assert board_coffee(client, "a") is False


def test_coffee_toggles_with_system_message(client):
    seat = join_seat(client)
    res = coffee(client, seat=seat)
    assert res.status_code == 200 and res.get_json() == {"coffee": True}
    assert board_coffee(client) is True
    last = client.get("/messages").get_json()[-1]
    assert last["system"] and "コーヒーブレイク中" in last["text"]
    assert coffee(client, seat=seat).get_json() == {"coffee": False}
    assert board_coffee(client) is False
    last = client.get("/messages").get_json()[-1]
    assert last["system"] and "コーヒーブレイクから戻りました" in last["text"]


def test_coffee_kept_on_edit_and_reset_on_leave(client):
    seat = join_seat(client)
    coffee(client, seat=seat)
    assert join(client, name="じろう", seat=seat).status_code == 201
    assert board_coffee(client) is True
    leave(client, seat=seat)
    join_seat(client)
    assert board_coffee(client) is False


def move_cup(client, cid="u1", seat=None, **body):
    return client.post("/board/coffee/move", json={"id": cid, "seat": seat, **body})


def board_cup_pos(client, cid="u1"):
    return next(e for e in client.get("/board").get_json() if e["id"] == cid).get("coffeePos")


def test_coffee_move_requires_own_seat_and_break(client):
    seat_a = join_seat(client, cid="a", name="Aさん")
    seat_b = join_seat(client, cid="b", name="Bさん")
    coffee(client, cid="a", seat=seat_a)
    for seat in (None, "", seat_b):
        assert move_cup(client, cid="a", seat=seat, x=10, y=10).status_code == 403
    # コーヒーブレイク中でなければ動かせない
    res = move_cup(client, cid="b", seat=seat_b, x=10, y=10)
    assert res.status_code == 400 and res.get_json()["error"] == "not on coffee break"
    assert board_cup_pos(client, "a") is None


def test_coffee_move_clamps_to_around_chara(client):
    seat = join_seat(client)
    coffee(client, seat=seat)
    res = move_cup(client, seat=seat, x=10.4, y=30)
    assert res.status_code == 200 and res.get_json() == {"coffeePos": {"x": 10, "y": 30}}
    assert board_cup_pos(client) == {"x": 10, "y": 30}
    # キャラの周りより外へは出ない
    assert move_cup(client, seat=seat, x=-500, y=-500).get_json()["coffeePos"] == {"x": -42, "y": 0}
    assert move_cup(client, seat=seat, x=500, y=500).get_json()["coffeePos"] == {"x": 100, "y": 70}
    for body in ({}, {"x": 10}, {"x": "10", "y": 10}, {"x": True, "y": 1}):
        assert move_cup(client, seat=seat, **body).status_code == 400, body


def test_coffee_pos_kept_on_edit_and_reset_on_leave(client):
    seat = join_seat(client)
    coffee(client, seat=seat)
    move_cup(client, seat=seat, x=-20, y=50)
    assert join(client, name="じろう", seat=seat).status_code == 201
    assert board_cup_pos(client) == {"x": -20, "y": 50}
    leave(client, seat=seat)
    join_seat(client)
    assert board_cup_pos(client) is None
