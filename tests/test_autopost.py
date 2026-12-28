import json
import subprocess

import pytest
import requests
from PIL import Image

from autopost import main, media as M, services as S


def page(title="File:Grand Seiko SBGA211.jpg", lic="CC BY 4.0", cats="", w=2000, mime="image/jpeg"):
    return {"title": title, "imageinfo": [{"mime": mime, "width": w, "height": w, "url": "u",
            "thumburl": "t", "descriptionurl": "d", "extmetadata": {
                "LicenseShortName": {"value": lic}, "Artist": {"value": "<a>Lan</a>"},
                "Categories": {"value": cats}}}]}


@pytest.mark.parametrize("lic,ok", [("CC0", 1), ("Public domain", 1), ("CC BY 4.0", 1), ("CC BY-SA 3.0", 1),
    ("CC BY-NC 4.0", 0), ("CC BY-ND 2.0", 0), ("CC BY-NC-SA 4.0", 0), ("Fair use", 0), ("GFDL", 0), ("", 0)])
def test_license(lic, ok):
    assert M.license_ok(lic) == bool(ok)


def test_commons_filters():
    parse = lambda **k: M.parse_commons({"query": {"pages": [page(**k)]}})
    assert parse()[0]["credit"] == "Ảnh: Lan / Wikimedia Commons (CC BY 4.0)"
    assert not parse(cats="AI-generated images")
    assert not parse(title="File:Breitling Logo.png")
    assert not parse(w=400)
    assert not parse(mime="image/svg+xml")


def test_library_requires_permission(tmp_path):
    (tmp_path / "iwc").mkdir()
    for n in ("a.jpg", "b.jpg"):
        (tmp_path / "iwc" / n).write_bytes(b"x")
    (tmp_path / "credits.yaml").write_text(
        "iwc/a.jpg: {description: d, credit: c, permission: own}\niwc/b.jpg: {description: d, credit: c}\n")
    assert [m["id"] for m in M.library_media(tmp_path, "iwc")] == ["library:iwc/a.jpg"]


def test_compose_keeps_credit():
    out = main.compose("chữ " * 400, 500, ["Ảnh: Lan"], "https://x.y/z")
    assert len(out) <= 500 and "Ảnh: Lan" in out and out.endswith("https://x.y/z")


def test_select_ignores_bad_indexes():
    media = [{"kind": "photo", "id": i} for i in range(3)]
    assert [m["id"] for m in main.select({"media_indexes": [9, 1, 1, -1, 2]}, media, 4)] == [1, 2]
    with pytest.raises(ValueError):
        main.select({"media_indexes": [9]}, media, 4)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Dựng thư mục tạm, giả lập các dịch vụ ngoài."""
    monkeypatch.setattr(main, "ROOT", tmp_path)
    for d in ("data", "public", "library/iwc"):
        (tmp_path / d).mkdir(parents=True)
    credits = ""
    for i in range(3):
        Image.new("RGB", (1600, 1200), (60 * i, 90, 120)).save(tmp_path / f"library/iwc/{i}.jpg")
        credits += f"iwc/{i}.jpg: {{description: IWC {i}, credit: 'Ảnh: Lan', permission: own}}\n"
    (tmp_path / "library/credits.yaml").write_text(credits)
    (tmp_path / "config.yaml").write_text(
        "audience: a\nvoice: v\ngemini_model: m\nphotos_per_post: 4\nmake_video: true\nseconds_per_photo: 1\n"
        "feeds: []\nbrands: [{id: iwc, name: IWC, keywords: [iwc], commons: []}]\n")
    main.save_state({"offset": 0, "brand_index": 0, "seen_news": [], "used_media": [], "drafts": {}})
    for k in ("GEMINI_API_KEY", "TELEGRAM_TOKEN", "BUFFER_API_KEY"):
        monkeypatch.setenv(k, "k")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("MEDIA_BASE_URL", "https://h/public")
    w = type("W", (), {"sent": [], "updates": [], "created": [], "fail": {}})()
    monkeypatch.setattr(S, "write_posts", lambda *a: {
        "news_index": -1, "media_indexes": [0, 1, 2], "facebook": "fb", "threads": "th",
        "tiktok": "tt", "tiktok_title": "t"})
    monkeypatch.setattr(S.Telegram, "call", lambda self, m, **k: w.updates if m == "getUpdates"
                        else w.sent.append((m, k)))
    monkeypatch.setattr(main, "reachable", lambda u: True)
    monkeypatch.setattr(S.Buffer, "channels", lambda self: {"facebook": "F", "threads": "T", "tiktok": "K"})

    def create(self, cid, service, text, media, title=""):
        w.created.append((service, media))
        if service in w.fail:
            raise w.fail[service]
        return "p1"
    monkeypatch.setattr(S.Buffer, "create", create)
    return w


def press(w, draft_id, action="ok", chat=42):
    w.updates = [{"update_id": 7, "callback_query": {"data": f"{action}:{draft_id}",
                                                       "message": {"chat": {"id": chat}}}}]


def test_full_flow_no_double_post(world, tmp_path):
    main.prepare()
    draft_id, = main.load_state()["drafts"]
    main.publish()
    assert world.created == []                       # chưa duyệt thì không đăng
    press(world, draft_id, chat=99)
    main.publish()
    assert world.created == []                       # người lạ không duyệt được
    press(world, draft_id)
    main.publish()
    assert [s for s, _ in world.created] == ["facebook", "threads", "tiktok"]
    assert world.created[2][1][0]["url"] == f"https://h/public/{draft_id}/video.mp4"
    main.publish()
    assert len(world.created) == 3                   # chạy lại không đăng trùng
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height,duration",
                            "-of", "json", str(tmp_path / f"public/{draft_id}/video.mp4")],
                           capture_output=True, text=True, check=True)
    v, a = json.loads(probe.stdout)["streams"]
    assert (v["codec_name"], v["width"], v["height"], a["codec_name"]) == ("h264", 1080, 1920, "aac")
    assert abs(float(v["duration"]) - 3) < 0.2


def test_uncertain_is_not_retried(world):
    main.prepare()
    draft_id, = main.load_state()["drafts"]
    world.fail = {"facebook": S.Uncertain("timeout"), "threads": ValueError("sai")}
    press(world, draft_id)
    main.publish()
    main.publish()
    posted = main.load_state()["drafts"][draft_id]["posted"]
    assert len(world.created) == 3
    assert posted["facebook"].startswith("KHÔNG RÕ") and posted["threads"].startswith("LỖI")
    assert posted["tiktok"] == "OK p1"


def test_token_not_leaked(monkeypatch):
    def boom(*a, **k):
        raise requests.ConnectionError("https://api.telegram.org/botSECRET/x")
    monkeypatch.setattr(requests, "request", boom)
    with pytest.raises(RuntimeError) as e:
        S.Telegram("SECRET", 1).text("x")
    assert "SECRET" not in str(e.value)


def test_official_link_when_no_photos(world, tmp_path, monkeypatch):
    (tmp_path / "library/credits.yaml").write_text("{}")
    with open(tmp_path / "config.yaml", "a") as f:
        f.write("official_links: {iwc: ['https://brand.example/p']}\n")
    page = type("R", (), {"text": "<meta property='og:title' content='IWC Pilot'>", "raise_for_status": lambda s: None})
    monkeypatch.setattr(M.requests, "get", lambda *a, **k: page())
    main.prepare()
    draft_id, = main.load_state()["drafts"]
    press(world, draft_id)
    main.publish()
    assert [s for s, _ in world.created] == ["facebook", "threads"]
    assert world.created[0][1] == [{"url": "https://brand.example/p", "kind": "link"}]
    main.prepare()
    assert len(main.load_state()["drafts"]) == 1     # mỗi link chỉ dùng một lần


def test_buffer_payloads(monkeypatch):
    sent = []
    monkeypatch.setattr(S.Buffer, "gql", lambda self, q, v=None: sent.append(v["input"]) or {
        "createPost": {"__typename": "PostActionSuccess", "post": {"id": "1"}}})
    b = S.Buffer("k")
    b.create("c", "threads", "x", [{"kind": "link", "url": "L"}])
    b.create("c", "tiktok", "x", [{"kind": "photo", "url": "P"}], "tt")
    b.create("c", "tiktok", "x", [{"kind": "video", "url": "V"}], "tt")
    assert "assets" not in sent[0] and sent[0]["metadata"]["threads"]["linkAttachment"] == {"url": "L"}
    assert sent[1]["assets"] == [{"image": {"url": "P"}}]
    assert sent[2]["assets"] == [{"video": {"url": "V"}}] and "metadata" not in sent[2]


def test_polite_get_honours_retry_after(monkeypatch):
    slept, codes = [], [429, 200]

    def get(*a, **k):
        r = requests.Response()
        r.status_code = codes.pop(0)
        r.headers["Retry-After"] = "8"
        return r
    monkeypatch.setattr(M.requests, "get", get)
    monkeypatch.setattr(M.time, "sleep", slept.append)
    assert M.polite_get("u").status_code == 200 and slept == [9]


def test_cc_by_without_author_rejected():
    p = page()
    del p["imageinfo"][0]["extmetadata"]["Artist"]
    assert M.parse_commons({"query": {"pages": [p]}}) == []


def test_manual_channel_sends_text_and_skips_buffer(world, tmp_path):
    with open(tmp_path / "config.yaml", "a") as f:
        f.write("manual: [facebook]\n")
    main.prepare()
    draft_id, = main.load_state()["drafts"]
    world.sent.clear()
    press(world, draft_id)
    main.publish()
    main.publish()
    assert [s for s, _ in world.created] == ["threads", "tiktok"]
    text = main.load_state()["drafts"][draft_id]["texts"]["facebook"]
    assert [k["json"]["text"] for _, k in world.sent].count(text) == 1
    assert "LỖI" not in str(world.sent)
