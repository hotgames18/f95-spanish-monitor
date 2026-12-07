import requests
import os
import json
import sys
import re
import time
from datetime import datetime
from bs4 import BeautifulSoup

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
F95_COOKIE = os.getenv("F95_COOKIE")
MEMORY_FILE = "memoria.json"
MAX_MEMORY = 500

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
    'Accept-Language': 'es-ES,es;q=0.9,en;q=0.8',
    'Cache-Control': 'no-cache'
}

WN_URL = "https://f95zone.to/whats-new/posts/?type=post"
RSS_URL = "https://f95zone.to/forums/-/index.rss"
SPANISH_KW = ("spanish", "español", "espanol", "castellano")


def load_seen():
    try:
        with open(MEMORY_FILE, "r") as f:
            return set(json.load(f))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def save_seen(seen_set):
    with open(MEMORY_FILE, "w") as f:
        json.dump(list(seen_set)[-MAX_MEMORY:], f)


seen_posts = load_seen()


def send_message(text):
    try:
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        response = requests.post(url, json=payload, timeout=10)
        if response.status_code == 200:
            print("✅ Enviado a Telegram")
            time.sleep(2.5)
            return True
        print(f"❌ Error Telegram: {response.status_code}")
        return False
    except Exception as e:
        print(f"❌ Excepción enviando mensaje: {e}")
        return False


def fetch(session, url, tries=3):
    for i in range(tries):
        try:
            r = session.get(url, headers=HEADERS, timeout=25)
            if r.status_code in (429, 503):
                print(f"⏳ HTTP {r.status_code}, esperando 8s...")
                time.sleep(8)
                continue
            return r
        except Exception as e:
            print(f"⚠️ Fallo de red ({e}), reintento {i + 1}/{tries}")
            time.sleep(5)
    return None


def is_login_redirect(r):
    return r is not None and "login" in r.url.lower()


def norm_thread_url(href):
    m = re.search(r'(/threads/[^/]+?\.\d+)', href)
    if not m:
        return None
    return "https://f95zone.to" + m.group(1) + "/"


def extract_threads_html(soup):
    found = {}
    for a in soup.find_all('a', href=True):
        m = re.search(r'/threads/[^/]+?\.(\d+)', a['href'])
        if not m:
            continue
        pid = m.group(1)
        title = a.get_text(strip=True)
        if not title or len(title) < 3:
            continue
        if pid not in found:
            link = norm_thread_url(a['href'])
            if link:
                found[pid] = (title, link)
    return found


def extract_threads_rss(text):
    found = {}
    soup = BeautifulSoup(text, 'html.parser')
    for item in soup.find_all('item'):
        t = item.find('title')
        l = item.find('link')
        if not t or not l:
            continue
        title = t.get_text(strip=True)
        href = l.get_text(strip=True)
        m = re.search(r'/threads/[^/]+?\.(\d+)', href)
        if not m or not title:
            continue
        pid = m.group(1)
        if pid not in found:
            link = norm_thread_url(href)
            if link:
                found[pid] = (title, link)
    return found


def collect_threads(session):
    """Vía autenticada si la cookie sirve; si no, RSS público. Nunca muere por la cookie."""
    if F95_COOKIE:
        session.cookies.set('xf_user', F95_COOKIE)
        session.cookies.set('xf_nojs', '0')
        r = fetch(session, WN_URL)
        if r is not None and r.status_code == 200 and not is_login_redirect(r):
            print("🔐 Modo cookie: whats-new aceptado.")
            return extract_threads_html(BeautifulSoup(r.text, 'html.parser')), "cookie"
        print("⚠️ Cookie rechazada o whats-new privado: cambio a modo invitado (RSS público).")
    else:
        print("ℹ️ Sin F95_COOKIE: modo invitado (RSS público).")

    r = fetch(session, RSS_URL)
    if r is not None and r.status_code == 200:
        threads = extract_threads_rss(r.text)
        if threads:
            print(f"📡 Modo invitado: {len(threads)} hilos desde RSS.")
            return threads, "invitado (RSS)"
    print("❌ No se pudo obtener ningún listado de hilos (red o bloqueo).")
    return {}, "sin fuente"


def get_first_post(session, thread_url):
    r = fetch(session, thread_url)
    if r is None or r.status_code != 200:
        print(f"❌ No accesible: {thread_url}")
        return None
    if is_login_redirect(r):
        print(f"⚠️ Hilo privado, se omite: {thread_url}")
        return None
    soup = BeautifulSoup(r.text, 'html.parser')
    posts = soup.select('article.message--post')
    node = posts[0] if posts else soup.select_one('div.bbWrapper')
    if node is None:
        return None
    for junk in node.select('.message-signature, blockquote.bbCodeBlock--quote, .bbCodeBlock--quote, .message-lastEdit'):
        junk.decompose()
    return node


def field(op_text, name):
    m = re.search(r'(?im)^\s*' + name + r'\s*:\s*(.+)$', op_text)
    return m.group(1).strip() if m else ""


def analyze(node):
    op_text = node.get_text("\n", strip=True)
    op_lower = op_text.lower()
    op_html = str(node).lower()

    os_line = field(op_text, "OS")
    lang_line = field(op_text, "Language")
    ver_line = field(op_text, "Version")

    if os_line:
        has_android = "android" in os_line.lower()
    else:
        has_android = bool(re.search(r'\bandroid\b', op_lower)) or ".apk" in op_html

    if lang_line:
        has_spanish = any(k in lang_line.lower() for k in SPANISH_KW)
    else:
        has_spanish = False
    if not has_spanish:
        has_spanish = any(k in op_lower for k in SPANISH_KW)

    version = ver_line if ver_line else ""
    if not version:
        mv = re.search(r'v?\d+\.\d+(?:\.\d+)*', op_lower)
        version = mv.group(0) if mv else "Desconocida"

    return has_spanish, has_android, version, os_line, lang_line


def check_updates():
    session = requests.Session()
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 🔄 Revisando F95Zone...")
    threads, mode = collect_threads(session)
    if not threads:
        print("✅ Nada que revisar esta vez.")
        save_seen(seen_posts)
        return

    print(f"🔍 {len(threads)} hilos recientes ({mode}).")
    count = 0
    for pid, (title, link) in threads.items():
        if pid in seen_posts:
            continue
        print(f"🔍 Analizando (primer post): {title[:60]}...")
        node = get_first_post(session, link)
        if node is None:
            continue
        has_spanish, has_android, version, os_line, lang_line = analyze(node)
        print(f"   OS oficial: {os_line or '—'} | Language oficial: {lang_line or '—'} | ES={has_spanish} AND={has_android}")

        if has_spanish and has_android:
            print(f"🎯 ¡ESPAÑOL + ANDROID DETECTADO!: {title}")
            msg = (f"<b>📱 Nuevo/Actualizado en Español (Android)</b>\n\n"
                   f"<b>{title}</b>\n"
                   f"📌 Versión: {version}\n"
                   f"📱 SO (F95): {os_line or '—'}\n"
                   f"🌐 Idioma (F95): {lang_line or '—'}\n"
                   f"🔎 Fuente: {mode}\n\n"
                   f"🔗 <a href='{link}'>Ver hilo en F95Zone</a>")
            if send_message(msg):
                seen_posts.add(pid)
                count += 1
        time.sleep(1.0)

    print(f"✅ Revisión terminada. Encontrados {count} juegos nuevos.")
    save_seen(seen_posts)
    print(f"💾 Memoria guardada ({len(seen_posts)} IDs).")


if __name__ == "__main__":
    print("🚀 Monitor F95 Español + Android - v3 (cookie opcional + campos oficiales)")
    if not TOKEN or not CHAT_ID:
        print("❌ Faltan TELEGRAM_TOKEN o CHAT_ID")
        sys.exit(1)
    check_updates()
