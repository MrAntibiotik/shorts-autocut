"""Список боїв з wotlytics.com (сервер EU) і скачування одного реплею — ЛИШЕ на ваше натискання в боті.

Як і з wot-record: одна сторінка списку — коли натиснули «📋 Бої» / «➡ Далі», один реплей — коли натиснули «⬇».
robots.txt сайту дозволяє сторінки /replays/ і забороняє /api/ — тому список береться зі сторінки
(дані боїв сайт вкладає в неї), а файл — за прямим посиланням зі сторінки бою (file_url), без /api/.

Фільтри сайту в адресі: server, tier, type, version (x.y.z), sort, page. Нації, майстерність і кілька
рівнів/типів одразу сайт не вміє — їх відсіюємо самі на отриманій сторінці.
"""

from __future__ import annotations

import json
import re
import urllib.parse

from autocut.eu.replay_site import SiteError, _get

SITE = "https://wotlytics.com"
LIST_PATH = "/ru/replays/"
SORTS = [("recent", "Нові"), ("damage", "Шкода"), ("assist", "Засвіт"), ("frags", "Фраги"), ("xp", "Досвід"),
         ("wn8", "WN8")]
TYPE_SLUG = {"1": "light-tank", "2": "medium-tank", "3": "heavy-tank", "4": "tank-destroyer", "5": "spg"}
NATION_SLUG = {"0": "ussr", "1": "germany", "2": "usa", "3": "china", "4": "france", "5": "uk", "6": "japan",
               "7": "czech", "8": "sweden", "9": "poland", "10": "italy"}
PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')
FILE_RE = re.compile(r'"file_url"\s*:\s*"(https://[^"]+?\.wotreplay)"')


def list_url(sel: dict, sort: str = "recent", version: str = "", server: str = "EU") -> str:
    """Адреса підбірки. Один рівень / один тип — фільтром сайту; кілька — відсіюємо самі (filter_items)."""
    q = {"server": server}
    tiers, types = sel.get("tier") or [], sel.get("type") or []
    if len(tiers) == 1:
        q["tier"] = tiers[0]
    if len(types) == 1 and types[0] in TYPE_SLUG:
        q["type"] = TYPE_SLUG[types[0]]
    m = re.match(r"\d+\.\d+\.\d+", version or "")
    if m:
        q["version"] = m.group(0)
    if sort and sort != "recent" and sort in dict(SORTS):
        q["sort"] = sort
    return f"{SITE}{LIST_PATH}?{urllib.parse.urlencode(q)}"


def page_url(url: str, page: int) -> str:
    return url if page <= 1 else url + ("&" if "?" in url else "?") + f"page={page}"


def _rsc(html: str) -> str:
    out = []
    for m in PUSH_RE.finditer(html or ""):
        try:
            out.append(json.loads(m.group(1)))
        except ValueError:
            continue
    return "".join(out)


def _item(r: dict) -> dict:
    tank = r.get("tank") or {}
    return {
        "id": f"wl{r.get('id')}", "slug": r.get("slug") or "",
        "tank": tank.get("name") or "", "map": r.get("map_name") or "",
        "title": r.get("title") or "", "player": r.get("player_name") or "",
        "tier": int(r.get("tier") or tank.get("tier") or 0),
        "type": tank.get("type") or "", "nation": tank.get("nation") or "",
        "mastery": int(r.get("mark_of_mastery") or 0),
        "kills": int(r.get("frags") or 0), "damage": int(r.get("damage") or 0),
        "assist": int(r.get("assist") or 0), "blocked": int(r.get("blocked_damage") or 0),
        "xp": int(r.get("xp") or 0), "views": int(r.get("views") or 0), "downloads": int(r.get("downloads") or 0),
        "version": r.get("client_version") or "", "server": r.get("server") or "",
    }


def parse_list(html: str) -> list[dict]:
    """Бої зі сторінки списку (дані, які сайт вкладає в сторінку: "initialData": {"results": […]})."""
    text = _rsc(html)
    i = text.find('"initialData":')
    if i < 0:
        raise SiteError("wotlytics змінив вигляд сторінки — список не розібрати; відкрийте підбірку в браузері")
    try:
        data = json.JSONDecoder().raw_decode(text, i + len('"initialData":'))[0]
    except ValueError as e:
        raise SiteError("wotlytics: не вдалося прочитати список боїв") from e
    return [_item(r) for r in data.get("results") or [] if r.get("id")]


def filter_items(items: list[dict], sel: dict) -> list[dict]:
    """Те, чого сайт не фільтрує сам: кілька рівнів/типів, нації, майстерність."""
    tiers = {int(t) for t in sel.get("tier") or [] if str(t).isdigit()}
    types = {TYPE_SLUG[t] for t in sel.get("type") or [] if t in TYPE_SLUG}
    nations = {NATION_SLUG[n] for n in sel.get("nation") or [] if n in NATION_SLUG}
    mastery = {int(m) for m in sel.get("mastery") or [] if str(m).isdigit()}
    return [it for it in items
            if (not tiers or it["tier"] in tiers) and (not types or it["type"] in types)
            and (not nations or it["nation"] in nations) and (not mastery or it["mastery"] in mastery)]


def fetch_list(url: str, page: int = 1, getter=_get) -> list[dict]:
    """Одна сторінка списку (один запит)."""
    return parse_list(getter(page_url(url, page)).decode("utf-8", errors="replace"))


def download(slug: str, getter=_get) -> bytes:
    """Один реплей: сторінка бою (дозволена robots.txt) → пряме посилання на файл → файл. Два запити."""
    if not re.fullmatch(r"[\w-]+", slug or ""):
        raise SiteError("невідомий бій")
    page_ = f"{SITE}{LIST_PATH}{slug}/"
    html = getter(page_).decode("utf-8", errors="replace")
    m = FILE_RE.search(_rsc(html)) or FILE_RE.search(html.replace('\\"', '"'))
    if not m:
        raise SiteError("на сторінці бою немає файлу реплею (можливо, його видалили) — скачайте в браузері")
    data = getter(m.group(1), page_)
    if len(data) < 16 or data[:4] != b"\x12\x32\x34\x11":
        raise SiteError("сайт віддав не реплей")
    return data


__all__ = ["SITE", "SORTS", "download", "fetch_list", "filter_items", "list_url", "parse_list"]
