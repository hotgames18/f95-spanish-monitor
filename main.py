import requests
import os
import json
import sys
import re
import time
from datetime import datetime
from urllib.robotparser import RobotFileParser
from bs4 import BeautifulSoup

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
MEMORY_FILE = "memoria.json"
MAX_MEMORY = 2000
MAX_FETCH_PER_RUN = 30
MIN_DELAY = 1.2

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
    'Accept-Language': 'es-ES,es;q=0.9,en;q=0.8',
    'Cache-Control': 'no-cache'
}

HOME_URL = "https://f95zone.to/"
MIRROR_URL = "https://f95zone.to.it/"
SPANISH_KW = ("spanish", "español", "espanol", "castellano")
NON_GAME_TITLE = re.compile(
    r'\b(index|indexes|indices|translation|translations|translator|translators|'
    r'mod|mods|cheat|cheats|collection|collections|request|requests|guide|guides|'
    r'tutorial|tutorials|rules|tool|tools|patch|patches|fix|fixes|save|saves|walkthrough)\b',
    re.I
)
STOP_LABELS = (
    r'(?:OS|Language|Version|Thread Updated|Release Date|Developer|Censored|Genre|'
    r'Translations|Extras|DOWNLOAD|Installation|Changelog|Developer Notes|'
    r'Voices?|Stores?|VNDB|Length|Other Games|Prequel|Sequel|Development Thread|'
    r'Steam|DLsite|Fanza|Itch|Patreon|Updated|Release|Links?|Website)'
)

_last_req = 0.0
_robots = {}
_blocked = set()


def norm_ver(s):
    """Normaliza versión extrayendo solo el patrón numérico significativo."""
    if not s:
        return ""
    m = re.search(r'(\d+(?:\.\d+)+)', s)
    if m:
        return re.sub(r'\D', '', m.group(1))
    digits = re.sub(r'\D', '', s)
    return digits if digits else re.sub(r'[^a-z0-9]', '', s.lower())


def load_mem():
    """Carga memoria y migra valores antiguos al formato actual."""
    try:
        with open(MEMORY_FILE, "r") as f:
            data = json.load(f)
        if isinstance(data, dict):
            mem = {}
            migrated = 0
            for k, v in data.items():
                nv = norm_ver(str(v))
                if nv:
                    mem[k] = nv
                    if nv != str(v):
                        migrated += 1
            if migrated:
                print(f"🔄 Memoria migrada: {migrated} valores re-normalizados")
            return mem
        if isinstance(data, list):
            return {pid: "" for pid in data}
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {}


def save_mem(mem):
    mem = dict(list(mem.items())[-MAX_MEMORY:])
    with open(MEMORY_FILE, "w") as f:
        json.dump(mem, f)


memory = load_mem()


def send_message(text):
    try:
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code == 200:
            print("✅ Enviado a Telegram")
            time.sleep(2.5)
            return True
        print(f"❌ Error Telegram: {r.status_code}")
        return False
    except Exception as e:
        print(f"❌ Excepción enviando mensaje: {e}")
        return False


def route_key(url):
    m = re.match(r'(https?://[^/]+)(/.*)?', url)
    if not m:
        return url
    host, path = m.group(1), (m.group(2) or "/")
    if "/threads/" in path:
        return host + "/threads/"
    if "/forums/" in path:
        return host + "/forums/"
    return host + "/"


def robots_allow(url):
    m = re.match(r'(https?://[^/]+)', url)
    if not m:
        return True
    host = m.group(1)
    if host not in _robots:
        rp = RobotFileParser()
        try:
            r = requests.get(host + "/robots.txt", headers=HEADERS, timeout=15)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except Exception:
            rp.parse([])
        _robots[host] = rp
    try:
        return _robots[host].can_fetch("*", url)
    except Exception:
        return True


def fetch(session, url, tries=2):
    global _last_req
    key = route_key(url)
    if key in _blocked:
        return None
    if not robots_allow(url):
        print(f"🚫 robots.txt disallow: {url}")
        _blocked.add(key)
        return None
    for i in range(tries):
        wait = MIN_DELAY - (time.time() - _last_req)
        if wait > 0:
            time.sleep(wait)
        _last_req = time.time()
        try:
            r = session.get(url, headers=HEADERS, timeout=25)
            head = r.text[:2000].lower()
            if r.status_code == 403 or "just a moment" in head or "cf-chl" in head:
                print(f"🛡️ Cloudflare bloquea {key} → cortacircuitos activado")
                _blocked.add(key)
                return None
            if r.status_code in (429, 503):
                print(f"⏳ HTTP {r.status_code}, esperando 8s...")
                time.sleep(8)
                continue
            return r
        except Exception as e:
            print(f"⚠️ Fallo de red ({e}), reintento {i + 1}/{tries}")
            time.sleep(5)
    return None


def abs_url(href):
    return "https://f95zone.to" + href if href.startswith("/") else href


def norm_thread_url(href):
    m = re.search(r'(/threads/[^/]+?\.\d+)', href)
    return "https://f95zone.to" + m.group(1) + "/" if m else None


def extract_threads_html(soup):
    found = {}
    for a in soup.find_all('a', href=True):
        m = re.search(r'/threads/[^/]+?\.(\d+)', a['href'])
        if not m:
            continue
        pid = m.group(1)
        title = a.get_text(strip=True)
        if not title or len(title) < 3 or pid in found:
            continue
        link = norm_thread_url(a['href'])
        if link:
            found[pid] = (title, link)
    return found


def field_block(text, name):
    m = re.search(r'(?is)\b' + name + r'\s*:\s*(.*?)(?=\s*' + STOP_LABELS + r'\s*:|\Z)', text)
    if not m:
        return ""
    return re.sub(r'\s+', ' ', m.group(1)).strip()


def mirror_language_html(html):
    soup = BeautifulSoup(html, 'html.parser')
    lab = None
    for s in soup.find_all(string=re.compile(r'^\s*Language\s*:', re.I)):
        lab = s
        break
    if lab is None:
        return ""
    node = lab.parent
    for _ in range(2):
        if node is None:
            break
        txt = ' '.join(node.stripped_strings)
        m = re.search(r'(?is)Language\s*:\s*(.*?)(?=\s*' + STOP_LABELS + r'\s*:|\Z)', txt)
        if m and m.group(1).strip():
            return re.sub(r'\s+', ' ', m.group(1)).strip()
        node = node.parent
    return ""


def hidden_spanish(html):
    vals = re.findall(r'(?:title|aria-label|data-[a-z-]+)\s*=\s*"([^"]+)"', html, re.I)
    joined = ' '.join(vals).lower()
    return any(k in joined for k in SPANISH_KW)


def title_version(title):
    for br in re.findall(r'\[([^\]]+)\]', title):
        if re.search(r'\d', br):
            return br.strip()
    return ""


def game_gate(title, text):
    if NON_GAME_TITLE.search(title or ""):
        return False, "título de no-juego (índice/traducción/mod/etc.)"
    has_os = bool(re.search(r'(?im)^\s*OS\s*:', text))
    has_lang = bool(re.search(r'(?im)^\s*Language\s*:', text))
    has_meta = bool(re.search(r'(?im)^\s*(Version|Thread Updated|Release Date)\s*:', text))
    if not (has_os and has_lang and has_meta):
        return False, "sin plantilla de juego (faltan OS/Language/Version)"
    return True, ""


def discover_forums(session):
    r = fetch(session, HOME_URL)
    if r is None or r.status_code != 200:
        return None, None, {}
    soup = BeautifulSoup(r.text, 'html.parser')
    latest = games = None
    for a in soup.find_all('a', href=True):
        t = a.get_text(strip=True)
        if t == "Latest Games & Updates" and "/forums/" in a['href']:
            latest = abs_url(a['href'])
        elif t == "Games" and "/forums/" in a['href']:
            games = abs_url(a['href'])
    return latest, games, extract_threads_html(soup)


def get_first_post(session, thread_url):
    r = fetch(session, thread_url)
    if r is None or r.status_code != 200 or "login" in r.url.lower():
        return None
    soup = BeautifulSoup(r.text, 'html.parser')
    posts = soup.select('article.message--post')
    node = posts[0] if posts else soup.select_one('div.bbWrapper')
    if node is None:
        return None
    for junk in node.select('.message-signature, blockquote.bbCodeBlock--quote, .bbCodeBlock--quote, .message-lastEdit'):
        junk.decompose()
    return node


def evaluate(text, title, allow_extras=False, lang_override=""):
    ok, reason = game_gate(title, text)
    if not ok:
        return None, reason
    os_line = field_block(text, "OS")
    lang_line = lang_override or field_block(text, "Language")
    ver = field_block(text, "Version") or title_version(title) or "Desconocida"
    has_android = "android" in os_line.lower()
    has_spanish = any(k in lang_line.lower() for k in SPANISH_KW)
    if not has_spanish and allow_extras:
        trans = field_block(text, "Translations").lower()
        extras = field_block(text, "Extras").lower()
        has_spanish = any(k in trans for k in SPANISH_KW) or any(k in extras for k in SPANISH_KW)
    return (has_spanish, has_android, ver, os_line, lang_line), ""


def remember(key, tver):
    if tver:
        memory[key] = norm_ver(tver)


def try_f95(session):
    latest, games, home_threads = discover_forums(session)
    listing = {}
    for url in (latest, games):
        if not url:
            continue
        r = fetch(session, url)
        if r is not None and r.status_code == 200:
            listing = extract_threads_html(BeautifulSoup(r.text, 'html.parser'))
            if listing:
                print(f"📋 Listado F95: {url} ({len(listing)} hilos)")
                break
    if not listing:
        listing = home_threads
        if listing:
            print(f"📋 Listado F95: portada ({len(listing)} hilos)")
    if not listing:
        return [], 0

    candidates, analyzed, fetched, skipped = [], 0, 0, 0
    for pid, (title, link) in listing.items():
        if fetched >= MAX_FETCH_PER_RUN:
            print(f"⏸️ Límite de {MAX_FETCH_PER_RUN} juegos por run; el resto entra en el siguiente (lo analizado ya se recuerda).")
            break
        if NON_GAME_TITLE.search(title):
            continue
        tver = title_version(title)
        if tver and memory.get(pid) == norm_ver(tver):
            skipped += 1
            continue
        node = get_first_post(session, link)
        if node is None:
            continue
        fetched += 1
        analyzed += 1
        text = node.get_text("\n", strip=True)
        res, reason = evaluate(text, title, allow_extras=True)
        if res is None:
            print(f"⏭️ Omitido ({reason}): {title[:60]}")
            remember(pid, tver)
            continue
        es, android, ver, os_line, lang_line = res
        is_new = memory.get(pid) != norm_ver(tver)
        remember(pid, tver)
        print(f"🔍 {title[:60]} | OS: {os_line or '—'} | Lang: {lang_line or '—'} | ES={es} AND={android}")
        if es and android:
            if not is_new:
                print(f"🔁 Ya analizado en versión {tver}: {title[:60]}")
            else:
                candidates.append((pid, title, ver, os_line, lang_line, link, "F95 público"))
    if skipped:
        print(f"🔁 {skipped} hilos sin cambios de versión (no se re-descargan).")
    return candidates, analyzed


def collect_mirror(session, pages=3):
    out, seen_urls = [], set()
    for p in range(1, pages + 1):
        url = MIRROR_URL if p == 1 else MIRROR_URL + "page/" + str(p) + "/"
        r = fetch(session, url)
        if r is None or r.status_code != 200:
            break
        soup = BeautifulSoup(r.text, 'html.parser')
        for a in soup.find_all('a', href=True):
            h, t = a['href'], a.get_text(strip=True)
            if re.match(r'https://f95zone\.to\.it/[a-z0-9][a-z0-9-]+/$', h) and "[" in t and h not in seen_urls:
                seen_urls.add(h)
                out.append((h, t))
    return out


def try_mirror(session):
    candidates, analyzed, fetched, skipped = [], 0, 0, 0
    items = collect_mirror(session)
    if items:
        print(f"📋 Listado mirror: {len(items)} juegos")
    for url, title in items:
        if fetched >= MAX_FETCH_PER_RUN:
            print(f"⏸️ Límite de {MAX_FETCH_PER_RUN} juegos por run; el resto entra en el siguiente (lo analizado ya se recuerda).")
            break
        if NON_GAME_TITLE.search(title):
            continue
        slug = "mirror:" + url.rstrip('/').split('/')[-1]
        tver = title_version(title)
        if tver and memory.get(slug) == norm_ver(tver):
            skipped += 1
            continue
        r = fetch(session, url)
        if r is None or r.status_code != 200:
            continue
        fetched += 1
        analyzed += 1
        text = BeautifulSoup(r.text, 'html.parser').get_text("\n", strip=True)
        lang_html = mirror_language_html(r.text)
        res, reason = evaluate(text, title, allow_extras=False, lang_override=lang_html)
        if res is None:
            print(f"⏭️ Omitido mirror ({reason}): {title[:60]}")
            remember(slug, tver)
            continue
        es, android, ver, os_line, lang_line = res
        if re.search(r'\+\s*\d+', lang_line):
            if android and hidden_spanish(r.text):
                es = True
                print(f"🈺 Idiomas ocultos recuperados de atributos HTML: {title[:60]}")
            else:
                print(f"⚠️ Idiomas colapsados (+N), lista incompleta: {title[:60]}")
        m = re.search(r'https://f95zone\.to/threads/[^"\s<>]+?\.\d+', r.text)
        link = m.group(0) if m else url
        is_new = memory.get(slug) != norm_ver(tver)
        remember(slug, tver)
        print(f"🔍 {title[:60]} | OS: {os_line or '—'} | Lang: {lang_line or '—'} | ES={es} AND={android}")
        if es and android:
            if not is_new:
                print(f"🔁 Ya analizado en versión {tver}: {title[:60]}")
            else:
                candidates.append((slug, title, ver, os_line, lang_line, link, "mirror"))
    if skipped:
        print(f"🔁 {skipped} juegos sin cambios de versión (no se re-descargan).")
    return candidates, analyzed


def check_updates():
    print("🚫 Sin cookies (política de login nuevo dispositivo). Modo 100% público.")
    session = requests.Session()
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 🔄 Revisando fuentes públicas...")

    candidates, analyzed = try_f95(session)
    if analyzed == 0:
        print("⚠️ F95 no analizable desde esta IP (Cloudflare en /threads/). Cambio a mirror.")
        candidates, analyzed = try_mirror(session)

    if analyzed == 0:
        print("⚠️ Sin fuente accesible hoy (bloqueo de red). Se conserva la memoria.")
        save_mem(memory)
        return

    print(f"🎯 Candidatos a aviso: {len(candidates)}")
    count = 0
    for pid, title, ver, os_line, lang_line, link, mode in candidates:
        msg = (f"<b>📱 Nuevo/Actualizado en Español (Android)</b>\n\n"
               f"<b>{title}</b>\n"
               f"📌 Versión: {ver}\n"
               f"📱 SO: {os_line or '—'}\n"
               f"🌐 Idioma: {lang_line or '—'}\n"
               f"🔎 Fuente: {mode}\n\n"
               f"🔗 <a href='{link}'>Ver hilo</a>")
        if send_message(msg):
            count += 1

    print(f"✅ Revisión terminada. {analyzed} juegos analizados, {count} avisos enviados.")
    save_mem(memory)
    print(f"💾 Memoria guardada ({len(memory)} IDs con versión).")


if __name__ == "__main__":
    print("🚀 Monitor F95 Español + Android - v13 (migración de memoria + correcciones)")
    if not TOKEN or not CHAT_ID:
        print("❌ Faltan TELEGRAM_TOKEN o CHAT_ID")
        sys.exit(1)
    check_updates()
