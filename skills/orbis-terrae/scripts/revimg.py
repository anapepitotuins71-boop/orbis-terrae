#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["playwright", "pillow", "pillow-heif"]
# ///
"""Reverse image search + Chinese keyword search: headless Chrome or Chromium opens the search engines, saves result screenshots, extracts guess text and links.

  revimg.py <image> [<image> ...] --out-dir rev/ [--engines baidu,yandex]      reverse image search
  revimg.py --query "<keywords>" [--query ...] --out-dir q/ [--text-engines bing,baiduimg,sogouimg,bingintl,yandeximg,bingimg]   keyword search

Reverse image search:
- baidu: the main engine for China. Best coverage of Chinese web pages, Weibo, Baijiahao, e-commerce and scenic-area content; gives a one-line "图中可能是…" ("the image may show…").
  The "相似图片" (similar images) cards are not links; they are captured from the pcsimi requests the page sends (it scrolls a few times to get more pages), deduplicated by contsign and written to `similar` in the JSON;
  the first --similar-sheet of them are downloaded into a numbered contact sheet `<name>_baidu_similar.jpg` (first cell is the query image): near-duplicate photos of the same object/scene are the fastest path to a location, always open it.
- yandex: supplement for buildings, street scenes and foreign content; gives "Image appears to contain" tags and source sites.
- Google Lens asks for human verification from a server egress, so the script doesn't do it; when you have a browser-control tool (e.g. Claude in Chrome), search in the user's own browser, see references/search.md.

Keyword search (use when general web search tools often fail on Chinese domestic content):
- bing: Bing China web results (title + link).
- bingintl: international Bing (www.bing.com) web results, for places outside China: Western sites, local news, listings. Use it with
  queries in the local language (Spanish, French, ...); cn.bing.com favours Chinese pages.
- yandeximg: Yandex Images by words, for photos of a described scene outside China. First choice there; the thumbnails are in the screenshot.
- bingimg: Bing Images by words (title, page and address of each photo).
  Bing often answers an automated browser with filler that has nothing to do with the query. When hardly any word of the query appears in the
  results, revimg prints "off topic" and writes `off_topic` in the JSON: that search was not done, it did not "find nothing".
- baiduimg / sogouimg: result-page screenshots from Baidu Images and Sogou Images, for photos of similar scenes.
- Baidu web search pops up a security check, not done.

Each item outputs `<name>_<engine>.png` (result-page screenshot, always open it) and `.json` (guess text + links; Baidu also has `similar` and the similar-images contact sheet).
<name> is the file stem; inputs that share a stem (from different folders, or differing only in case) get their number in front: 02_photo.
An input that can't be read as a photo (camera RAW, a saved error page, a damaged file) is not uploaded: its `.json` records the reason, and revimg exits 2 after the other searches.
Before reverse image search, use `imgprep.py variants` to make tight-crop / flipped / color-cast-removed versions and search each one — no hit on the full image is normal.
Requires Google Chrome or Playwright Chromium. Chrome is tried first, then Chromium.
Run `uvx playwright install chromium` if neither is installed; `doctor.py` checks that the browser can start.

Examples:
  revimg.py photo.jpg --out-dir rev/
  revimg.py v/left_crop.jpg v/left_flip.jpg --out-dir rev/ --engines baidu
  revimg.py photo.jpg --out-dir rev/ --engines yandex
  revimg.py --query "蓝色拱形顶棚 人行天桥" --query "<city> 出租车 颜色" --out-dir q/   (queries in Chinese: blue arched canopy footbridge; <city> taxi color)
"""
from __future__ import annotations

import argparse
from _browser import launch_browser
from _image import ImageReadError, file_stamp, open_image, upright, write_working_copy
from _net import fetch_bytes, PROXY_HELP
import asyncio
import io
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

OWN = {"baidu": ("baidu.com", "bdimg.com", "bdstatic.com"), "yandex": ("yandex.", "ya.ru", "yastatic.net"),
       "bing": ("bing.com", "bing.net", "microsoft.com"), "baiduimg": ("baidu.com", "bdimg.com", "bdstatic.com"),
       "sogouimg": ("sogou.com", "sogoucdn.com"), "bingintl": ("bing.com", "bing.net", "microsoft.com"),
       "bingimg": ("bing.com", "bing.net", "microsoft.com"), "yandeximg": ("yandex.", "ya.ru", "yastatic.net")}
WESTERN = ("bingintl", "bingimg", "yandeximg")          # keyword engines asked in English, not in Chinese
BAIDU_REFUSED = ("功能优化中", "建议您重新上传其他图片")
TEXT_URL = {"bing": "https://cn.bing.com/search?q={q}", "baiduimg": "https://image.baidu.com/search/index?tn=baiduimage&word={q}",
            "sogouimg": "https://pic.sogou.com/pics?query={q}",
            "bingintl": "https://www.bing.com/search?q={q}&setlang=en&cc=us",
            "bingimg": "https://www.bing.com/images/search?q={q}&setlang=en&cc=us", "yandeximg": "https://yandex.com/images/search?text={q}"}
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"


def _watch_navigation(page) -> list[int]:
    """The upload can navigate to an error document even after HTTP 200 on the landing page."""
    errors = []

    def record(response):
        if (response.status >= 400 and response.request.is_navigation_request()
                and response.frame == page.main_frame):
            errors.append(response.status)

    page.on("response", record)
    return errors


def _checked(result: dict, errors: list[int]) -> dict:
    if errors:
        return {"error": f"HTTP {errors[-1]} on search page. Check the screenshot and try a different engine."}
    if result.get("error"):
        return result
    if "安全验证" in result.get("text_head", "") or "captcha" in result.get("url", "").lower():
        return {"error": "Human verification required. Switch engines."}
    if not any(result.get(key) for key in ("guess", "links", "similar")):
        return {"error": "No usable search results extracted. Inspect the screenshot for a block, changed layout or empty search."}
    return result


async def _collect(page, engine: str) -> dict:
    text = await page.evaluate("document.body ? document.body.innerText : ''")
    links = await page.evaluate("""() => [...document.querySelectorAll('a[href^="http"]')]
        .map(a => ({t: (a.innerText || a.title || '').trim().replace(/\\s+/g, ' ').slice(0, 120), h: a.href}))
        .filter(x => x.t.length >= 4)""")
    seen, out = set(), []
    for ln in links:
        host = urlparse(ln["h"]).netloc
        if any(o in host for o in OWN[engine]) or ln["h"] in seen:
            continue
        seen.add(ln["h"])
        out.append({"title": ln["t"], "url": ln["h"], "site": host})
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    guess = [s for s in lines if s.startswith("图中可能是") or "appears to contain" in s.lower()]
    if engine == "yandex" and guess:            # the tags are the few lines right after "appears to contain"
        i = lines.index(guess[0])
        guess = [guess[0] + ": " + " / ".join(lines[i + 1:i + 8])]
    return {"url": page.url, "guess": guess, "links": out[:25], "text_head": "\n".join(lines[:60])[:2500]}


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", unquote(text or "")).lower() if not unicodedata.combining(c))


def off_topic(query: str, links: list[dict]) -> bool:
    """No result carries at least half of the query's words (two at the least, when it has two). Bing gives an automated browser such filler:
    salmon sharks for "Plaza Mayor Salamanca", hotels in Delhi that only share the word "plaza"."""
    words = {w for w in re.findall(r"\w+", _fold(query)) if len(w) > 3}
    if not words or not links:
        return False
    need = min(len(words), max(2, -(-len(words) // 2)))
    return not any(sum(w in _fold(f"{ln['title']} {ln['url']} {ln.get('image', '')} {ln.get('snippet', '')}") for w in words) >= need for ln in links)


def _site(url: str) -> str:
    host = urlparse(url).netloc.lower().split(":")[0]
    for pre in ("www.", "m.", "wap.", "mobile."):
        if host.startswith(pre) and host.count(".") > 1:
            return host[len(pre):]
    return host


def _font(size: int):
    from PIL import ImageFont

    for p in ("/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc",
              "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:  # noqa: BLE001
            continue
    return ImageFont.load_default()


def _similar_sheet(query: Path, items: list[dict], out: Path, cols: int = 5, tile: int = 300, proxy: str | None = None) -> int:
    """Query image + thumbnails of the first N similar images → numbered contact sheet (number = index in the similar array). Returns how many downloaded successfully."""
    from PIL import Image, ImageDraw

    def fetch(url: str):
        try:
            data = fetch_bytes(url, proxy, 15, {"User-Agent": UA, "Referer": "https://graph.baidu.com/"})
            return Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:  # noqa: BLE001
            return None

    with ThreadPoolExecutor(8) as ex:
        ims = list(ex.map(fetch, [it["thumb"] for it in items]))
    try:
        q = upright(open_image(query)).convert("RGB")
    except ImageReadError:
        q = None
    tiles = [(q, "query", "cyan")] + [
        (im, f"{i:02d} {it['site'] or '?'}", "yellow") for i, (it, im) in enumerate(zip(items, ims))]
    bar = 24
    rows = (len(tiles) + cols - 1) // cols
    S = Image.new("RGB", (cols * tile, rows * (tile + bar)), (40, 40, 40))
    d = ImageDraw.Draw(S)
    f = _font(17)
    for k, (im, label, color) in enumerate(tiles):
        x, y = (k % cols) * tile, (k // cols) * (tile + bar)
        d.rectangle([x, y, x + tile - 1, y + bar - 1], fill="black")
        d.text((x + 4, y + 2), label[:30], fill=color, font=f)
        if im is None:
            d.text((x + 10, y + bar + tile // 2), "download failed", fill="gray", font=f)
            continue
        im.thumbnail((tile - 4, tile - 4))
        S.paste(im, (x + (tile - im.width) // 2, y + bar + (tile - im.height) // 2))
    S.save(out, quality=88)
    return sum(im is not None for im in ims)


async def _baidu(ctx, img: Path, shot: Path, similar_pages: int = 2, sheet_n: int = 24, proxy: str | None = None) -> dict:
    page = await ctx.new_page()
    errors = _watch_navigation(page)
    simi: list = []                                   # "相似图片" (similar images) cards aren't DOM links; they come from ajax/pcsimi responses

    async def grab(resp):
        try:
            data = (await resp.json()).get("data") or {}
            simi.append((int(parse_qs(urlparse(resp.url).query).get("page", ["0"])[0] or 0), data.get("list") or []))
        except Exception:  # noqa: BLE001
            simi.append((0, []))

    pending: list = []
    page.on("response", lambda r: pending.append(asyncio.ensure_future(grab(r))) if "graph.baidu.com/ajax/pcsimi" in r.url else None)
    await page.goto("https://graph.baidu.com/pcpage/index?tpl_from=pc", wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(2000)
    inp = await page.query_selector("input[type=file]")
    if not inp:
        await page.screenshot(path=str(shot))
        return {"error": "upload input not found (page redesigned or blocked); check the screenshot"}
    await inp.set_input_files(str(img))
    for _ in range(60):
        await page.wait_for_timeout(500)
        if "graph.baidu.com/s" in page.url:
            break
    await page.wait_for_timeout(4500)
    await page.screenshot(path=str(shot), full_page=True, clip={"x": 0, "y": 0, "width": 1400, "height": 3200})
    res = await _collect(page, "baidu")
    misses, got = 0, 0                                # scrolling to the bottom triggers the next page; stop after two misses in a row
    while got < similar_pages and misses < 2 and pending:
        n0 = len(pending)
        await page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        for _ in range(16):
            await page.wait_for_timeout(250)
            if len(pending) > n0:
                break
        got, misses = (got + 1, 0) if len(pending) > n0 else (got, misses + 1)
    await asyncio.gather(*pending)
    await page.close()
    seen, similar = set(), []
    for _, lst in sorted(simi, key=lambda t: t[0]):
        for it in lst:
            key = it.get("contsign") or it.get("thumbUrl")
            if not it.get("thumbUrl") or key in seen:
                continue
            seen.add(key)
            similar.append({"thumb": it["thumbUrl"], "from": it.get("fromUrl") or "", "site": _site(it.get("fromUrl") or "")})
    res["similar"] = similar
    if similar and sheet_n > 0:
        sheet = shot.with_name(shot.stem + "_similar.jpg")
        ok = await asyncio.to_thread(_similar_sheet, img, similar[:sheet_n], sheet, proxy=proxy)
        res["similar_sheet"] = str(sheet)
        if ok < min(sheet_n, len(similar)):
            res["similar_sheet_note"] = f"{min(sheet_n, len(similar)) - ok} thumbnails failed to download"
    if not res["guess"] and any(w in res["text_head"] for w in BAIDU_REFUSED):
        res["error"] = "Baidu refused to process this image (the \"功能优化中\" (\"under optimization\") page); this does not count as searched with no result: try another crop, retry later, or use only Yandex"
    return _checked(res, errors)


YANDEX_RESULTS = "https://yandex.com/images/search?rpt=imageview&cbir_id={id}"


async def _yandex(ctx, img: Path, shot: Path) -> dict:
    from urllib.parse import quote

    page = await ctx.new_page()
    errors = _watch_navigation(page)
    await page.goto("https://yandex.com/images/search?rpt=imageview", wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(2500)
    inp = await page.query_selector("input[type=file]")
    if not inp:
        await page.screenshot(path=str(shot))
        return {"error": "upload input not found (possibly asked for verification); check the screenshot"}
    upload = {}

    async def read_id(response):
        if "image-download" in response.url:
            try:
                upload["id"] = (await response.json())["cbir_id"]
            except Exception:  # noqa: BLE001  any other answer: keep waiting for the page itself
                pass
    page.on("response", read_id)
    await inp.set_input_files(str(img))
    since = 0                                           # half seconds since the upload was accepted
    for _ in range(60):
        await page.wait_for_timeout(500)
        if "url=" in page.url or "cbir_id" in page.url:
            break
        since += "id" in upload
        if since > 6:                                   # accepted, but the page often stays on the upload box (blocked yandex.ru scripts): open the results
            await page.goto(YANDEX_RESULTS.format(id=quote(upload["id"], safe="")), wait_until="domcontentloaded", timeout=60000)
            break
    await page.wait_for_timeout(4500)
    for label in ("Allow essential cookies", "Only essential", "Accept essential", "Allow all", "Accept all"):
        try:                                            # the cookie popup covers the bottom right of the screenshot
            btn = page.get_by_role("button", name=label)
            if await btn.count():
                await btn.first.click(timeout=2000)
                await page.wait_for_timeout(800)
                break
        except Exception:  # noqa: BLE001
            continue
    await page.screenshot(path=str(shot), full_page=True, clip={"x": 0, "y": 0, "width": 1400, "height": 3200})
    res = await _collect(page, "yandex")
    await page.close()
    return _checked(res, errors)


async def _text(ctx, engine: str, query: str, shot: Path) -> dict:
    from urllib.parse import quote

    page = await ctx.new_page()
    response = await page.goto(TEXT_URL[engine].format(q=quote(query)), wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(3500)
    head = await page.evaluate("document.body ? document.body.innerText.slice(0, 400) : ''")
    if "安全验证" in head or "captcha" in page.url.lower():
        await page.screenshot(path=str(shot))
        await page.close()
        return {"error": "asked for human verification (don't bypass it); switch to another engine"}
    await page.screenshot(path=str(shot), full_page=True, clip={"x": 0, "y": 0, "width": 1400, "height": 3000})
    if engine in ("bing", "bingintl"):          # same result markup on cn.bing.com and www.bing.com
        rows = await page.evaluate("""() => [...document.querySelectorAll('li.b_algo')].map(li => ({
            t: (li.querySelector('h2') || {}).textContent || '',
            h: (li.querySelector('h2 a') || {}).href || '',
            site: (li.querySelector('cite') || {}).textContent || '',
            s: ((li.querySelector('.b_caption p, .b_lineclamp2, .b_lineclamp3, .b_paractl') || {}).textContent || '').slice(0, 200)}))""")
        links = [{"title": r["t"].strip(), "url": r["h"], "site": r["site"].strip()[:80], "snippet": r["s"].strip()} for r in rows if r["t"]]
        res = {"url": page.url, "guess": [], "links": links[:20], "text_head": ""}
    elif engine == "bingimg":                   # every tile carries its title, page and image address as JSON
        rows = await page.evaluate("() => [...document.querySelectorAll('a.iusc')].map(a => a.getAttribute('m'))")
        items = [json.loads(r) for r in rows if r]
        res = {"url": page.url, "guess": [], "text_head": "", "links": [
            {"title": it.get("t", ""), "url": it.get("purl", ""), "site": _site(it.get("purl", "")), "image": it.get("murl", "")} for it in items[:40]]}
    elif engine == "yandeximg":                 # the tiles carry only the address of the image
        rows = await page.evaluate("() => [...document.querySelectorAll('a[href*=\"img_url=\"]')].map(a => a.href)")
        urls = list(dict.fromkeys(parse_qs(urlparse(r).query).get("img_url", [""])[0] for r in rows))
        res = {"url": page.url, "guess": [], "text_head": "", "links": [
            {"title": unquote(urlparse(u).path.rsplit("/", 1)[-1])[:120], "url": u, "site": _site(u)} for u in urls if u][:40]}
    else:
        res = await _collect(page, engine)
    await page.close()
    res = _checked(res, [response.status] if response and response.status >= 400 else [])
    if engine in ("bing", "bingintl", "bingimg") and off_topic(query, res.get("links") or []):
        res["off_topic"] = True
    return res


def _names(images: list[Path]) -> list[str]:
    """One name per input for its screenshots, result JSON and upload copy. A stem shared with another input (from
    another folder, or differing only in case, which Windows and macOS file systems don't tell apart) gets the
    input's number in front; the result is unique without regard to case."""
    stems = [i.stem.casefold() for i in images]
    names, used = [], set()
    for k, img in enumerate(images):
        name = img.stem if stems.count(img.stem.casefold()) == 1 else f"{k + 1:02d}_{img.stem}"
        while name.casefold() in used:
            name = f"{k + 1:02d}_{name}"
        used.add(name.casefold())
        names.append(name)
    return names


def _upload_path(img: Path, out_dir: Path, name: str | None = None) -> Path:
    """Search engines take JPEG and PNG as stored. A HEIC, WebP, ... or a photo with an EXIF orientation still to
    apply is uploaded as an upright lossless PNG copy, out_dir/upload/<name>.png; everything else as it is.
    Raises ImageReadError for a file the shared loader rejects: it is never uploaded."""
    info = write_working_copy(img, out_dir / "upload" / f"{name or img.stem}.png")
    return Path(info["working"]) if info else img


async def run(images: list[Path], engines: list[str], out_dir: Path, proxy: str | None,
              queries: list[str] | None = None, text_engines: list[str] | None = None,
              similar_pages: int = 2, sheet_n: int = 24) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    names = _names(images)
    uploads: list[Path | None] = []
    for img, name in zip(images, names) if engines else []:
        try:
            uploads.append(_upload_path(img, out_dir, name))
        except ImageReadError as e:             # reported once per engine, the way a failed search is, but nothing is sent
            uploads.append(None)
            for eng in engines:
                res = {"error": f"cannot read image: {e.reason}", "unreadable": e.category, "image": str(img), "engine": eng,
                       "guess": [], "links": []}
                (out_dir / f"{name}_{eng}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
                results.append(res)
    if not queries and not any(uploads):
        return results
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        async def browser():
            result, _ = await launch_browser(p, proxy)
            return result

        if queries:
            b = await browser()
            size = {"width": 1400, "height": 1000}
            chinese, western = await b.new_context(viewport=size, locale="zh-CN"), await b.new_context(viewport=size, locale="en-US")
            for k, q in enumerate(queries):
                for eng in text_engines or []:
                    ctx = western if eng in WESTERN else chinese
                    shot = out_dir / f"q{k + 1:02d}_{eng}.png"
                    previous = file_stamp(shot)
                    try:
                        res = await _text(ctx, eng, q, shot)
                    except Exception as e:  # noqa: BLE001
                        res = {"error": str(e)[:300]}
                    res.update({"query": q, "engine": eng, "screenshot": str(shot) if shot.is_file() and file_stamp(shot) != previous else None, "image": f"q{k + 1:02d}"})
                    (out_dir / f"q{k + 1:02d}_{eng}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
                    results.append(res)
            await b.close()

        for eng in engines if any(uploads) else []:
            b = await browser()
            ctx = await b.new_context(viewport={"width": 1400, "height": 1000},
                                      locale="zh-CN" if eng == "baidu" else "en-US")
            for img, name, up in zip(images, names, uploads):
                if up is None:
                    continue
                shot = out_dir / f"{name}_{eng}.png"
                previous = file_stamp(shot)
                try:
                    res = await (_baidu(ctx, up, shot, similar_pages, sheet_n, proxy) if eng == "baidu" else _yandex(ctx, up, shot))
                except Exception as e:  # noqa: BLE001
                    res = {"error": str(e)[:300]}
                res.update({"image": str(img), "engine": eng, "screenshot": str(shot) if shot.is_file() and file_stamp(shot) != previous else None})
                if up != img:
                    res["uploaded"] = str(up)
                (out_dir / f"{name}_{eng}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
                results.append(res)
            await b.close()
    return results


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("images", nargs="*", type=Path)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--engines", default="baidu,yandex", help="reverse image search engines")
    ap.add_argument("--query", action="append", help="keyword search, repeatable")
    ap.add_argument("--text-engines", default="bing,baiduimg,sogouimg", help="keyword search engines")
    ap.add_argument("--proxy", default=os.environ.get("GEO_PROXY"), help=PROXY_HELP)
    ap.add_argument("--exclude", help="comma-separated exclude words: results whose title contains them are not listed (e.g. to hide the puzzle's source in blind tests)")
    ap.add_argument("--similar-pages", type=int, default=2, help="how many more pages of Baidu similar images to load by scrolling past the first (about 30 per page)")
    ap.add_argument("--similar-sheet", type=int, default=24, help="how many of the top similar images to download into a contact sheet; 0 = no sheet")
    args = ap.parse_args()
    excl = [w for w in (args.exclude or "").split(",") if w]
    if not args.images and not args.query:
        ap.error("give image paths for reverse image search, or use --query for keyword search")
    missing = [str(p) for p in args.images if not p.is_file()]
    if missing:
        ap.error("image not found: " + ", ".join(missing))
    engines = [e for e in args.engines.split(",") if e in ("baidu", "yandex")]
    text_engines = [e for e in args.text_engines.split(",") if e in TEXT_URL]
    results = asyncio.run(run(args.images, engines, args.out_dir, args.proxy, args.query, text_engines,
                              args.similar_pages, args.similar_sheet))
    for r in results:
        head = f"[{r['engine']}] {r['query'] if r.get('query') else Path(r['image']).name}"
        if r.get("error"):
            print(f"{head}  error: {r['error']}" + (f"  screenshot {r['screenshot']}" if r.get("screenshot") else ""))
            continue
        print(f"{head}  screenshot {r['screenshot']}")
        if r.get("off_topic"):
            print("   off topic: hardly any word of the query is in the results (filler for automated browsers). Count this search as NOT done; try yandeximg or a normal browser.")
        for g in r["guess"][:2]:
            print(f"   guess: {g[:160]}")
        links = [ln for ln in r["links"] if not any(w in ln["title"] for w in excl)]
        if excl and (len(links) < len(r["links"]) or any(w in r.get("text_head", "") for w in excl)):
            print(f"   note: exclude words appear in the results; {len(r['links']) - len(links)} hidden; they may still be visible in the screenshot")
        for ln in links[:8]:
            print(f"   - {ln['title'][:60]}  ({ln['site']})")
        if r.get("similar_sheet_note"):
            print(f"Warning: {r['similar_sheet_note']}", file=sys.stderr)
        if r.get("similar"):
            tally = ", ".join(f"{s} {n}" for s, n in Counter(x["site"] for x in r["similar"]).most_common(6))
            print(f"   similar images: {len(r['similar'])} ({tally})" + (f"  contact sheet {r['similar_sheet']} (open it and look for the same object/scene)" if r.get("similar_sheet") else ""))
        elif r["engine"] == "baidu":
            print("   similar images: none captured")
    unreadable = {r["image"]: r["error"].removeprefix("cannot read image: ") for r in results if r.get("unreadable")}
    if unreadable:
        print(f"revimg: {len(unreadable)} of {len(args.images)} images could not be read and were not uploaded: "
              + "; ".join(f"{p} ({why})" for p, why in unreadable.items()), file=sys.stderr)
        sys.exit(2)
    if not results or all("error" in r for r in results):
        sys.exit("No search completed successfully. Check the engines and network.")


if __name__ == "__main__":
    # Chinese-locale Windows writes GBK by default: m², ñ make it crash, and the Chinese the agent reads comes out garbled
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
