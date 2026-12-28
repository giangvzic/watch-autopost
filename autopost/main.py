"""python -m autopost.main prepare | publish | check"""
import json
import os
import sys
import time
import uuid
from pathlib import Path

import requests
import yaml

from . import media as M
from . import services as S

ROOT = Path(__file__).resolve().parent.parent
SERVICES = ("facebook", "threads", "tiktok")
LIMITS = {"facebook": 5000, "threads": 500, "tiktok": 2000}


def load_state():
    return json.loads((ROOT / "data/state.json").read_text("utf-8"))


def save_state(state):
    tmp = ROOT / "data/state.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(ROOT / "data/state.json")


def env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Thiếu biến {name}")
    return value


def telegram():
    return S.Telegram(env("TELEGRAM_TOKEN"), env("TELEGRAM_CHAT_ID"))


def compose(text, limit, credits, source):
    """Gắn ghi công ảnh và nguồn; nếu quá dài thì cắt phần chữ, không cắt ghi công."""
    lines = list(dict.fromkeys(c for c in credits if c)) + ([f"Nguồn: {source}"] if source else [])
    tail = "\n\n" + "\n".join(lines) if lines else ""
    room = limit - len(tail)
    if room < 80:
        raise ValueError("Phần ghi công quá dài so với giới hạn của nền tảng")
    text = text.strip()
    if len(text) > room:
        text = text[:room - 1].rsplit(" ", 1)[0] + "…"
    return text + tail


def select(result, media, max_photos):
    """Kiểm tra lựa chọn của AI, không tin chỉ số nó trả về."""
    chosen = [media[i] for i in dict.fromkeys(result["media_indexes"]) if 0 <= i < len(media)]
    if not chosen:
        raise ValueError("AI không chọn được ảnh hợp lệ")
    if chosen[0]["kind"] in ("video", "link"):
        return chosen[:1]
    return [m for m in chosen if m["kind"] == "photo"][:max_photos]


def build_draft(cfg, result, news, media, public):
    draft_id = uuid.uuid4().hex[:10]
    chosen = select(result, media, cfg["photos_per_post"])
    folder = public / draft_id
    folder.mkdir(parents=True)
    if chosen[0]["kind"] == "link":
        # TikTok bắt buộc có ảnh/video nên bài link chỉ lên Facebook và Threads
        every = {s: [{"url": chosen[0]["url"], "kind": "link"}] for s in ("facebook", "threads")}
        used = {s: chosen for s in every}
    elif chosen[0]["kind"] == "video":
        ext = Path(chosen[0]["path"]).suffix.lower()
        (folder / f"video{ext}").write_bytes(Path(chosen[0]["path"]).read_bytes())
        every = {s: [{"file": f"{draft_id}/video{ext}", "kind": "video"}] for s in SERVICES}
        used = {s: chosen for s in SERVICES}
    else:
        for i, m in enumerate(chosen):
            M.save_photo(m, folder / f"{i}.jpg")
        photos = [{"file": f"{draft_id}/{i}.jpg", "kind": "photo"} for i in range(len(chosen))]
        every = {s: photos for s in SERVICES}
        # Threads giới hạn 500 ký tự: chỉ 1 ảnh để còn chỗ ghi công
        every["threads"] = photos[:1]
        used = {"facebook": chosen, "threads": chosen[:1], "tiktok": chosen}
        ok = [i for i, m in enumerate(chosen) if M.allows_video(m["license"])]
        if cfg["make_video"] and len(ok) >= 3:
            M.make_slideshow([folder / f"{i}.jpg" for i in ok], folder / "video.mp4",
                             cfg["seconds_per_photo"])
            every["tiktok"] = [{"file": f"{draft_id}/video.mp4", "kind": "video"}]
            used["tiktok"] = [chosen[i] for i in ok]
    idx = result["news_index"]
    source = news[idx]["link"] if 0 <= idx < len(news) else ""
    if chosen[0]["kind"] == "link":
        source = chosen[0]["url"]
    texts = {s: compose(result[s], LIMITS[s], [m["credit"] for m in used[s]], source)
             for s in every}
    return draft_id, {"status": "pending", "created": int(time.time()), "texts": texts,
                      "title": result["tiktok_title"][:80], "media": every, "source": source,
                      "media_ids": [m["id"] for m in chosen],
                      "media_pages": [m["source"] for m in chosen if m["source"]], "posted": {}}


def prepare():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text("utf-8"))
    key, tg, state = env("GEMINI_API_KEY"), telegram(), load_state()
    skipped = []
    for _ in cfg["brands"]:
        brand = cfg["brands"][state["brand_index"] % len(cfg["brands"])]
        state["brand_index"] += 1
        media = M.find_media(brand, ROOT / "library", state["used_media"])
        if not media:
            media = M.find_link(cfg.get("official_links", {}).get(brand["id"], []), state["used_media"])
        if media:
            break
        skipped.append(brand["name"])
    else:
        save_state(state)
        tg.text("Hết ảnh dùng được cho mọi thương hiệu. Hãy thêm ảnh vào library/ hoặc official_links.")
        return
    news = [] if media[0]["kind"] == "link" else S.fetch_news(
        cfg["feeds"], brand["keywords"], state["seen_news"])
    result = S.write_posts(key, cfg["gemini_model"], S.build_prompt(cfg, brand, news, media))
    draft_id, draft = build_draft(cfg, result, news, media, ROOT / "public")
    state["drafts"][draft_id] = draft
    state["used_media"] += draft["media_ids"]
    if draft["source"]:
        state["seen_news"] = (state["seen_news"] + [draft["source"]])[-500:]
    save_state(state)

    if skipped:
        tg.text("Bỏ qua vì không có ảnh: " + ", ".join(skipped) + ". Hãy thêm ảnh vào library/.")
    for f in dict.fromkeys(m["file"] for ms in draft["media"].values() for m in ms if "file" in m):
        tg.file(ROOT / "public" / f)
    for s in draft["texts"]:
        tg.text(f"[{s.upper()}]\n\n{draft['texts'][s]}")
    pages = "\n".join(draft["media_pages"]) or "thư viện riêng"
    tg.text(f"{brand['name']} · bài {draft_id}\nNguồn tin: {draft['source'] or 'không có'}\n"
            f"Trang gốc của ảnh:\n{pages}\n\nKiểm tra số liệu và ảnh trước khi duyệt.",
            [{"text": "Duyệt", "callback_data": f"ok:{draft_id}"},
             {"text": "Bỏ", "callback_data": f"no:{draft_id}"}])


def read_decisions(tg, state):
    for u in tg.updates(state["offset"]):
        state["offset"] = u["update_id"] + 1
        cb = u.get("callback_query") or {}
        chat = str(((cb.get("message") or {}).get("chat") or {}).get("id"))
        action, _, draft_id = (cb.get("data") or "").partition(":")
        draft = state["drafts"].get(draft_id)
        # Chỉ nhận lệnh từ đúng cuộc chat của chủ kênh
        if chat != tg.chat or not draft or draft["status"] != "pending" or action not in ("ok", "no"):
            continue
        draft["status"] = "approved" if action == "ok" else "rejected"
        tg.text(f"Bài {draft_id}: " + ("đã duyệt, đang đưa vào hàng chờ." if action == "ok" else "đã bỏ."))
    save_state(state)


def reachable(url):
    try:
        return requests.head(url, timeout=20, allow_redirects=True).status_code == 200
    except requests.RequestException:
        return False


def publish():
    tg, state = telegram(), load_state()
    read_decisions(tg, state)
    approved = {k: d for k, d in state["drafts"].items() if d["status"] == "approved"}
    if not approved:
        return
    manual = yaml.safe_load((ROOT / "config.yaml").read_text("utf-8")).get("manual") or []
    base = env("MEDIA_BASE_URL").rstrip("/")
    buf = S.Buffer(env("BUFFER_API_KEY"))
    channels = buf.channels()
    for draft_id, d in approved.items():
        files = {m["file"] for ms in d["media"].values() for m in ms if "file" in m}
        if not all(reachable(f"{base}/{f}") for f in files):
            print(f"{draft_id}: ảnh chưa lên GitHub Pages, thử lại lần sau")
            continue
        for s in d["texts"]:
            if s in d["posted"]:
                continue
            if s in manual:
                tg.text(f"Bài {draft_id} cho {s}: chép tin nhắn ngay dưới đây, dùng ảnh đã gửi ở trên.")
                tg.text(d["texts"][s])
                d["posted"][s] = "chờ bạn đăng tay"
                save_state(state)
                continue
            if s not in channels:
                d["posted"][s] = "LỖI: chưa nối kênh trong Buffer"
                continue
            # Ghi trước khi gửi: nếu máy tắt giữa chừng thì lần sau không đăng trùng
            d["posted"][s] = "KHÔNG RÕ: kiểm tra trong Buffer"
            save_state(state)
            try:
                d["posted"][s] = "OK " + buf.create(
                    channels[s], s, d["texts"][s],
                    [{"url": m.get("url") or f"{base}/{m['file']}", "kind": m["kind"]} for m in d["media"][s]], d["title"])
            except S.Uncertain as e:
                d["posted"][s] = f"KHÔNG RÕ: {e}. Kiểm tra trong Buffer, không tự gửi lại"
            except ValueError as e:
                d["posted"][s] = f"LỖI: {e}"
            save_state(state)
        d["status"] = "done"
        save_state(state)
        tg.text(f"Kết quả bài {draft_id}\n" + "\n".join(f"{s}: {r}" for s, r in d["posted"].items()))


def check():
    """Kiểm tra key và kênh, không đăng gì."""
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text("utf-8"))
    channels = S.Buffer(env("BUFFER_API_KEY")).channels()
    missing = [s for s in SERVICES if s not in channels and s not in (cfg.get("manual") or [])]
    if missing:
        sys.exit("Chưa nối trong Buffer: " + ", ".join(missing))
    print("Kênh Buffer:", ", ".join(channels))
    telegram().text("watch-autopost: kết nối Telegram thành công.")
    print("Telegram: OK")
    url = env("MEDIA_BASE_URL").rstrip("/") + "/test.jpg"
    if not reachable(url):
        sys.exit(f"GitHub Pages chưa hoạt động: không mở được {url}")
    print("GitHub Pages: OK")
    for b in cfg["brands"]:
        print(f"{b['name']}: {len(M.find_media(b, ROOT / 'library', []))} ảnh/video dùng được")


if __name__ == "__main__":
    commands = {"prepare": prepare, "publish": publish, "check": check}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    commands[sys.argv[1]]()
