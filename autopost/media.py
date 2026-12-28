"""Tìm ảnh/video THẬT có quyền dùng lại, và chuẩn bị file để đăng."""
import html
import io
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import requests
import yaml
from PIL import Image, ImageOps

API = "https://commons.wikimedia.org/w/api.php"
# Wikimedia muốn biết bot là của ai: trên GitHub Actions thì dùng địa chỉ repo, không dùng email
REPO = os.environ.get("GITHUB_REPOSITORY")
UA = {"User-Agent": f"watch-autopost/1.0 ({'https://github.com/' + REPO if REPO else 'python-requests'})"}
VIDEO_EXT = {".mp4", ".mov"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp"}
PERMISSIONS = {"own", "written", "press"}
# Các chuỗi cho thấy file không phải ảnh chụp thật
NOT_PHOTO = re.compile(
    r"\bai[- ]generated|generated (by|with|using)|midjourney|dall[-·. ]?e|stable diffusion|"
    r"\blogos?\b|\bdrawings?\b|\bdiagrams?\b|\brenderings?\b|\bicons?\b", re.I)


def clean(text):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def license_ok(name):
    """Chỉ nhận CC0, phạm vi công cộng, CC BY, CC BY-SA. Loại NC và ND."""
    n = (name or "").lower().replace("-", " ").strip()
    if re.search(r"\b(nc|nd)\b", n):
        return False
    return bool(re.match(r"(cc0|public domain|pd\b|cc by( sa)?\b)", n))


def allows_video(license_name):
    """Ghép ảnh BY-SA thành video buộc video cũng phải BY-SA, nên không dùng."""
    return not re.search(r"\bsa\b", license_name.lower().replace("-", " "))


def parse_commons(payload):
    out = []
    for page in payload.get("query", {}).get("pages", []):
        info = (page.get("imageinfo") or [{}])[0]
        meta = {k: clean(str(v.get("value", ""))) for k, v in info.get("extmetadata", {}).items()}
        lic = meta.get("LicenseShortName", "")
        title = page["title"].removeprefix("File:").rsplit(".", 1)[0].replace("_", " ")
        text = " ".join([title, meta.get("ImageDescription", ""), meta.get("Categories", "")])
        if info.get("mime") not in ("image/jpeg", "image/png"):
            continue
        if not license_ok(lic) or NOT_PHOTO.search(text):
            continue
        if min(info.get("width", 0), info.get("height", 0)) < 800:
            continue
        author = meta.get("Artist")
        if not author and lic.lower().startswith("cc by"):
            continue  # CC BY bắt buộc ghi tác giả
        author = author or "không rõ tác giả"
        out.append({
            "id": "commons:" + page["title"], "kind": "photo",
            "url": info.get("thumburl") or info["url"],
            "description": f"{title}. {meta.get('ImageDescription', '')}"[:400],
            "credit": f"Ảnh: {author[:80]} / Wikimedia Commons ({lic})",
            "source": info.get("descriptionurl", ""), "license": lic,
        })
    return out


def polite_get(url, **kw):
    """Gặp 429 thì chờ đúng thời gian máy chủ yêu cầu rồi thử lại, tối đa 3 lần."""
    for attempt in range(4):
        r = requests.get(url, headers=UA, **kw)
        wait = r.headers.get("Retry-After", "10")
        if r.status_code != 429 or attempt == 3 or not wait.isdigit() or int(wait) > 60:
            break
        time.sleep(int(wait) + 1)
    r.raise_for_status()
    return r


def commons_category(name):
    r = polite_get(API, timeout=30, params={
        "action": "query", "format": "json", "formatversion": 2,
        "generator": "categorymembers", "gcmtitle": f"Category:{name}",
        "gcmtype": "file", "gcmlimit": 50, "gcmsort": "timestamp", "gcmdir": "desc", "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1920})
    data = r.json()
    if "error" in data:
        raise RuntimeError(f"Wikimedia: {data['error'].get('info')}")
    return parse_commons(data)


def library_media(root, brand_id):
    credits = yaml.safe_load((root / "credits.yaml").read_text("utf-8")) or {}
    out = []
    for path in sorted((root / brand_id).glob("*")):
        ext = path.suffix.lower()
        if ext not in PHOTO_EXT | VIDEO_EXT:
            continue
        key = f"{brand_id}/{path.name}"
        c = credits.get(key) or {}
        if c.get("permission") not in PERMISSIONS or not c.get("credit") or not c.get("description"):
            print(f"BỎ QUA {key}: thiếu description, credit hoặc permission trong credits.yaml")
            continue
        out.append({"id": "library:" + key, "kind": "video" if ext in VIDEO_EXT else "photo",
                    "path": str(path), "description": c["description"], "credit": c["credit"],
                    "source": c.get("source", ""), "license": c["permission"]})
    return out


def find_media(cfg_brand, library, used):
    """Ưu tiên thư viện riêng, sau đó mới đến Wikimedia. Mỗi file chỉ dùng một lần."""
    items = library_media(library, cfg_brand["id"])
    for name in cfg_brand["commons"]:
        try:
            for m in commons_category(name):
                m["description"] = f"[Danh mục: {name}] " + m["description"]
                items.append(m)
        except (requests.RequestException, RuntimeError) as e:
            print(f"Wikimedia lỗi với '{name}': {e}")
    seen, out = set(used), []
    for m in items:
        if m["id"] not in seen:
            seen.add(m["id"])
            out.append(m)
    return out[:20]


def official_page(url):
    """Chỉ đọc tiêu đề và mô tả của trang để viết bài; không tải ảnh."""
    r = requests.get(url, headers=UA, timeout=30)
    r.raise_for_status()
    tags = {}
    for tag in re.findall(r"<meta\b[^>]*>", r.text, re.I):
        attrs = {k.lower(): v for k, _, v in re.findall(r'([\w:-]+)\s*=\s*(["\'])(.*?)\2', tag, re.S)}
        name = (attrs.get("property") or attrs.get("name") or "").lower()
        tags.setdefault(name, clean(attrs.get("content", "")))
    title = tags.get("og:title") or clean("".join(re.findall(r"<title[^>]*>(.*?)</title>", r.text, re.I | re.S)[:1]))
    if not title:
        raise RuntimeError("trang không có tiêu đề")
    return {"id": "link:" + url, "kind": "link", "url": url, "credit": "", "license": "", "source": url,
            "description": f"{title}. {tags.get('og:description') or tags.get('description', '')}"[:1000]}


def find_link(urls, used):
    for url in urls:
        if "link:" + url in used:
            continue
        try:
            return [official_page(url)]
        except (requests.RequestException, RuntimeError) as e:
            print(f"Không đọc được {url}: {e}")
    return []


def save_photo(item, dest):
    if "path" in item:
        raw = Path(item["path"]).read_bytes()
    else:
        raw = polite_get(item["url"], timeout=60).content
    # Chỉ thu nhỏ và đổi sang JPEG, không cắt hay chỉnh nội dung ảnh
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    img.thumbnail((1080, 1350))
    img.save(dest, "JPEG", quality=90)


def make_slideshow(photos, dest, seconds):
    """Ghép ảnh thật thành video dọc 1080x1920, H.264, có track âm thanh im lặng."""
    with tempfile.TemporaryDirectory() as tmp:
        for i, p in enumerate(photos):
            canvas = Image.new("RGB", (1080, 1920), (12, 12, 14))
            img = ImageOps.contain(Image.open(p), (1080, 1920))
            canvas.paste(img, ((1080 - img.width) // 2, (1920 - img.height) // 2))
            canvas.save(f"{tmp}/{i:03d}.png")
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error", "-framerate", f"1/{seconds}",
            "-i", f"{tmp}/%03d.png", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", str(seconds * len(photos)), "-r", "30", "-c:v", "libx264",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(dest)], check=True)
