import argparse
import json
import os
import platform
import random
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

NETWORK_RETRY_ATTEMPTS = 3
NETWORK_RECOVERY_PROMPTS = 2

PROFILE_SKIP_LINES = {
    "главная",
    "сеть",
    "вакансии",
    "сообщения",
    "уведомления",
    "профиль",
    "для бизнеса",
    "отправить сообщение",
    "действия",
    "контактные сведения",
    "контактные данные",
    "контакты",
    "show all",
    "опыт работы",
    "перейти к основному контенту",
    "ресурсы",
    "интересует",
    "добавить раздел профиля",
    "аналитика",
    "рекомендуем для вас",
    "доступно только вам",
    "статус: в сети",
    "установить контакт",
    "еще",
    "показать все",
    "общие сведения",
    "основные сведения",
}

LOCATION_KEYWORDS = {
    "россия",
    "москва",
    "санкт-петербург",
    "санкт петербург",
    "казахстан",
    "узбекистан",
    "турция",
    "азербайджан",
    "израиль",
    "индия",
    "польша",
    "эстония",
    "черногория",
    "дубай",
    "оаэ",
    "варшава",
    "ташкент",
    "баку",
    "астана",
    "алматы",
}

COUNTRY_NAMES = {
    "россия",
    "казахстан",
    "узбекистан",
    "турция",
    "азербайджан",
    "израиль",
    "индия",
    "польша",
    "эстония",
    "черногория",
    "оаэ",
}

FINAL_BAD_COMPANIES = {
    "более 500 контактов",
    "отслеживать",
    "установить контакт",
    "показать все",
    "общие сведения",
    "основные сведения",
    "рекомендовано",
    "контакты",
    "см. мой блог",
    "см. мои услуги",
    "еще",
}

FINAL_BAD_NAME_PHRASES = {
    "люди, которых вы можете знать",
    "частичная занятость",
    "коммуникационный специалист",
    "interested in job",
}

FINAL_BAD_LOCATION_PHRASES = {
    "здесь будут отображаться",
    "люди, которых вы можете знать",
}

ROLE_TOKENS = {
    "manager",
    "director",
    "founder",
    "owner",
    "product",
    "fitness",
    "lead",
    "head",
    "ceo",
    "cpo",
    "coo",
    "cto",
    "cmo",
    "general manager",
    "product manager",
    "hr",
    "talent",
    "recruitment",
    "marketing",
    "sales",
    "consultant",
    "analyst",
    "руковод",
    "директор",
    "менеджер",
    "управляющий",
    "маркетинг",
    "аналитик",
    "продукт",
}
DEFAULT_ROLE_PATTERNS = [
    "chief product officer",
    "chief executive officer",
    "chief operating officer",
    "general manager",
    "managing director",
    "product manager",
    "head of product",
    "product owner",
    "founder",
    "co-founder",
    "ceo",
    "cpo",
    "coo",
    "director",
    "manager",
    "директор",
    "руководитель",
    "управляющий",
    "менеджер",
]


@dataclass
class CollectorConfig:
    urls_file: Path
    search_url: str
    search_pages: int
    browser_executable: str
    user_data_dir: Path
    output_dir: Path
    wait_ms: int
    min_delay: float
    max_delay: float
    headless: bool
    scroll_steps: int
    scroll_pause: float
    collect_profiles: bool
    profile_urls_file: Path
    profiles_limit: int
    collect_contact_info: bool
    skip_login_prompt: bool
    role_patterns: List[str]


def parse_command_executable(command: str) -> Optional[str]:
    if not command:
        return None
    command = command.strip()
    if not command:
        return None
    quoted = re.match(r'^"([^"]+)"', command)
    if quoted:
        return quoted.group(1)
    raw = command.split(maxsplit=1)[0]
    return raw.strip('"')


def infer_browser_family(value: str) -> str:
    text = (value or "").lower()
    if any(item in text for item in ["firefox", "waterfox"]):
        return "firefox"
    if any(item in text for item in ["safari", "webkit"]):
        return "webkit"
    return "chromium"


def detect_default_browser_windows() -> Tuple[Optional[str], Optional[str], Optional[str]]:
    try:
        import winreg
    except Exception:  # noqa: BLE001
        return None, None, None

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice",
        ) as key:
            prog_id, _ = winreg.QueryValueEx(key, "ProgId")
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, fr"{prog_id}\shell\open\command") as key:
            command, _ = winreg.QueryValueEx(key, None)
        executable = parse_command_executable(command)
        family = infer_browser_family((prog_id or "") + " " + (executable or ""))
        return executable, family, prog_id
    except Exception:  # noqa: BLE001
        return None, None, None


def detect_default_browser_macos() -> Tuple[Optional[str], Optional[str], Optional[str]]:
    try:
        proc = subprocess.run(
            ["osascript", "-e", 'id of app (path to default application for URL "https://www.linkedin.com")'],
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:  # noqa: BLE001
        return None, None, None

    bundle_id = proc.stdout.strip() if proc.returncode == 0 else ""
    if not bundle_id:
        return None, None, None

    app_proc = subprocess.run(
        ["mdfind", f'kMDItemCFBundleIdentifier=="{bundle_id}" && kMDItemContentType=="com.apple.application-bundle"'],
        capture_output=True,
        text=True,
        check=False,
    )
    app_path = ""
    if app_proc.returncode == 0 and app_proc.stdout.strip():
        app_path = app_proc.stdout.splitlines()[0].strip()

    executable = None
    if app_path:
        plist_path = Path(app_path) / "Contents" / "Info.plist"
        plist_proc = subprocess.run(
            ["/usr/libexec/PlistBuddy", "-c", "Print:CFBundleExecutable", str(plist_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        exec_name = plist_proc.stdout.strip() if plist_proc.returncode == 0 else ""
        if exec_name:
            candidate = Path(app_path) / "Contents" / "MacOS" / exec_name
            if candidate.exists():
                executable = str(candidate)

    family = infer_browser_family(bundle_id + " " + (app_path or ""))
    return executable, family, bundle_id


def detect_default_browser_linux() -> Tuple[Optional[str], Optional[str], Optional[str]]:
    proc = subprocess.run(
        ["xdg-settings", "get", "default-web-browser"],
        capture_output=True,
        text=True,
        check=False,
    )
    desktop_id = proc.stdout.strip() if proc.returncode == 0 else ""
    if not desktop_id:
        return None, None, None

    desktop_files = [
        Path.home() / ".local/share/applications" / desktop_id,
        Path("/usr/local/share/applications") / desktop_id,
        Path("/usr/share/applications") / desktop_id,
    ]
    desktop_path = next((item for item in desktop_files if item.exists()), None)
    if not desktop_path:
        return None, infer_browser_family(desktop_id), desktop_id

    exec_line = ""
    for line in desktop_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("Exec="):
            exec_line = line.split("=", 1)[1].strip()
            break
    if not exec_line:
        return None, infer_browser_family(desktop_id), desktop_id

    tokens = shlex.split(exec_line)
    command_token = ""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "env":
            i += 1
            while i < len(tokens) and "=" in tokens[i] and not tokens[i].startswith("%"):
                i += 1
            continue
        if token.startswith("%"):
            i += 1
            continue
        command_token = token
        break

    if not command_token:
        return None, infer_browser_family(desktop_id), desktop_id

    executable = command_token if os.path.isabs(command_token) else shutil.which(command_token)
    family = infer_browser_family(desktop_id + " " + command_token)
    return executable, family, desktop_id


def detect_system_default_browser() -> Tuple[Optional[str], str, Optional[str]]:
    system_name = platform.system()
    if system_name == "Windows":
        executable, family, label = detect_default_browser_windows()
        return executable, family or "chromium", label

    if system_name == "Darwin":
        executable, family, label = detect_default_browser_macos()
        return executable, family or "chromium", label

    executable, family, label = detect_default_browser_linux()
    return executable, family or "chromium", label


def sanitize_filename(value: str, index: int) -> str:
    value_no_proto = re.sub(r"^https?://", "", value.strip(), flags=re.IGNORECASE)
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", value_no_proto).strip("_")
    if len(safe) > 120:
        safe = safe[:120]
    return f"{index:03d}_{safe or 'page'}"


def load_lines(path: Path) -> List[str]:
    if not path.exists():
        return []
    items: List[str] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        items.append(line)
    return items


def with_page_param(url: str, page_num: int) -> str:
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["page"] = str(page_num)
    updated = parsed._replace(query=urlencode(query, doseq=True))
    return urlunparse(updated)


def build_search_urls(config: CollectorConfig) -> List[str]:
    if config.search_url:
        return [with_page_param(config.search_url, page_num=i) for i in range(1, config.search_pages + 1)]
    return load_lines(config.urls_file)


def extract_search_keywords(config: CollectorConfig) -> List[str]:
    if not config.search_url:
        return []

    parsed = urlparse(config.search_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    raw_values = [(query.get(key) or "").strip() for key in ("keywords", "titleFreeText", "companyHqGeo")]
    tokens: List[str] = []
    for raw in raw_values:
        if not raw:
            continue
        parts = re.split(r"[\s,;/|]+", raw)
        tokens.extend(part.strip().lower() for part in parts if len(part.strip()) >= 3)
    return sorted(set(tokens))


def required_topic_keywords(keywords: List[str]) -> List[str]:
    return [keyword for keyword in keywords if keyword not in role_token_words([])]


def normalize_string_list(value: object) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[\n,;/|]+", value)
        return [part.strip() for part in parts if part.strip()]
    if isinstance(value, list):
        result: List[str] = []
        for item in value:
            if item is None:
                continue
            text = str(item).strip()
            if text:
                result.append(text)
        return result
    return []


def build_role_regex(role_patterns: List[str]) -> re.Pattern[str]:
    patterns = role_patterns or DEFAULT_ROLE_PATTERNS
    return re.compile(r"\b(" + "|".join(re.escape(item) for item in sorted(patterns, key=len, reverse=True)) + r")\b", re.IGNORECASE)


def role_token_words(role_patterns: List[str]) -> set[str]:
    patterns = role_patterns or DEFAULT_ROLE_PATTERNS
    return {
        token
        for value in patterns
        for token in re.split(r"[^a-zA-Zа-яА-Я0-9]+", value.lower())
        if token
    }


def normalize_profile_url(url: str) -> str:
    clean = url.strip().split("?")[0].split("#")[0].rstrip("/")
    if clean.startswith("/in/"):
        clean = "https://www.linkedin.com" + clean
    return clean


def extract_profile_links(html: str) -> List[str]:
    absolute_links = re.findall(
        r'https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+',
        html,
        flags=re.IGNORECASE,
    )
    relative_links = re.findall(r'(?:"|\')(/in/[A-Za-z0-9\-_%]+)(?:"|\')', html, flags=re.IGNORECASE)
    public_identifiers = set()
    for pattern in [
        r'"publicIdentifier"\s*:\s*"([^"]+)"',
        r"&quot;publicIdentifier&quot;\s*:\s*&quot;([^&]+)&quot;",
    ]:
        for value in re.findall(pattern, html, flags=re.IGNORECASE):
            candidate = value.strip()
            if not candidate or candidate.lower() == "string":
                continue
            if any(ch in candidate for ch in ['"', "{", "}", "[", "]", ":", ",", " "]):
                continue
            public_identifiers.add(candidate)

    identifier_links = [f"https://www.linkedin.com/in/{quote(item, safe='-_')}" for item in sorted(public_identifiers)]
    links = absolute_links + [f"https://www.linkedin.com{item}" for item in relative_links] + identifier_links
    return sorted(set(normalize_profile_url(link) for link in links))


def profile_url_from_card(card) -> Optional[str]:
    for selector in ['a[href*="/in/"]', "a[data-test-app-aware-link]", "a.app-aware-link"]:
        try:
            href = card.locator(selector).first.get_attribute("href", timeout=1200)
        except Exception:  # noqa: BLE001
            href = None
        if not href:
            continue
        normalized = normalize_profile_url(href if href.startswith("http") else f"https://www.linkedin.com{href}")
        if "/linkedin.com/in/" in f"/{normalized.lower()}":
            return normalized
    return None


def card_text(card) -> str:
    try:
        return re.sub(r"\s+", " ", card.inner_text(timeout=1500)).strip()
    except Exception:  # noqa: BLE001
        return ""


def card_match_text(card) -> str:
    try:
        raw_lines = card.inner_text(timeout=1500).splitlines()
    except Exception:  # noqa: BLE001
        return ""
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw_lines if re.sub(r"\s+", " ", line).strip()]
    return " | ".join(lines[:6])


def card_matches_keywords(text: str, keywords: List[str]) -> bool:
    if not keywords:
        return True
    haystack = text.lower()
    return any(keyword in haystack for keyword in keywords)


def card_matches_required_topics(text: str, required_keywords: List[str]) -> bool:
    if not required_keywords:
        return True
    haystack = text.lower()
    return any(keyword in haystack for keyword in required_keywords)


def filter_profile_urls(urls: List[str], required_keywords: List[str]) -> List[str]:
    if not required_keywords:
        return urls

    matched = [url for url in urls if any(keyword in url.lower() for keyword in required_keywords)]
    return matched or urls


def auto_scroll(page, steps: int, pause_sec: float) -> None:
    for _ in range(steps):
        page.evaluate("window.scrollBy(0, document.body.scrollHeight)")
        time.sleep(pause_sec)
    page.evaluate("window.scrollTo(0, 0)")


def sleep_between_requests(config: CollectorConfig) -> None:
    time.sleep(random.uniform(config.min_delay, config.max_delay))


def is_retryable_network_error(ex: Exception) -> bool:
    message = str(ex).lower()
    if isinstance(ex, PlaywrightTimeoutError):
        return True
    return any(
        token in message
        for token in [
            "err_network_changed",
            "err_internet_disconnected",
            "err_proxy_connection_failed",
            "err_tunnel_connection_failed",
            "err_name_not_resolved",
            "err_connection_reset",
            "err_connection_closed",
            "err_connection_timed_out",
            "err_timed_out",
            "net::",
            "navigation",
            "execution context was destroyed",
        ]
    )


def goto_with_retries(page, url: str, config: CollectorConfig, label: str) -> None:
    last_error: Optional[Exception] = None
    for recovery_round in range(NETWORK_RECOVERY_PROMPTS):
        for attempt in range(1, NETWORK_RETRY_ATTEMPTS + 1):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=config.wait_ms)
                return
            except Exception as ex:  # noqa: BLE001
                last_error = ex
                if not is_retryable_network_error(ex):
                    raise
                print(f"[retry {attempt}/{NETWORK_RETRY_ATTEMPTS}] {label}: {ex}")
                page.wait_for_timeout(min(15000, 2000 * attempt))

        if recovery_round + 1 < NETWORK_RECOVERY_PROMPTS:
            print("=" * 60)
            print(f"Network/VPN issue while loading: {label}")
            print("Restore network or VPN, keep the browser open, then press Enter to retry.")
            print("=" * 60)
            input()

    if last_error:
        raise last_error


def save_page_assets(page, base_dir: Path, slug: str) -> None:
    html_dir = base_dir / "html"
    txt_dir = base_dir / "txt"
    img_dir = base_dir / "screenshots"
    html_dir.mkdir(parents=True, exist_ok=True)
    txt_dir.mkdir(parents=True, exist_ok=True)
    img_dir.mkdir(parents=True, exist_ok=True)

    (html_dir / f"{slug}.html").write_text(page.content(), encoding="utf-8")
    (txt_dir / f"{slug}.txt").write_text(page.inner_text("body"), encoding="utf-8")
    try:
        page.screenshot(path=str(img_dir / f"{slug}.png"), full_page=True)
    except Exception as ex:  # noqa: BLE001
        print(f"[warn] screenshot skipped for {slug}: {ex}")


def get_or_create_page(context, preferred_page=None):
    if preferred_page is not None and not preferred_page.is_closed():
        return preferred_page
    for existing_page in context.pages:
        if not existing_page.is_closed():
            return existing_page
    return context.new_page()


def reset_page(page) -> None:
    try:
        page.goto("about:blank", wait_until="load", timeout=5000)
    except Exception:  # noqa: BLE001
        pass


def write_search_outputs(output_dir: Path, results: List[Dict[str, object]], profile_links: List[str]) -> List[str]:
    logs_dir = output_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "collect_report.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    unique_profile_links = sorted(set(profile_links))
    (logs_dir / "found_profile_urls.txt").write_text("\n".join(unique_profile_links), encoding="utf-8")
    return unique_profile_links


def collect_search_pages(context, config: CollectorConfig) -> List[str]:
    urls = build_search_urls(config)
    if not urls:
        print("No search URLs provided. Skipping search stage.")
        return []

    page = get_or_create_page(context)
    results = []
    all_profile_links: List[str] = []

    for i, url in enumerate(urls, start=1):
        slug = sanitize_filename(url, i)
        status = {"url": url, "slug": slug, "ok": False, "error": None}
        print(f"[search {i}/{len(urls)}] {url}")
        try:
            goto_with_retries(page, url, config, f"search page {i}")
            page.wait_for_timeout(2000)
            auto_scroll(page, config.scroll_steps, config.scroll_pause)
            page.wait_for_timeout(800)
            save_page_assets(page, config.output_dir, slug)
            profile_links = extract_profile_links(page.content())
            all_profile_links.extend(profile_links)
            status["ok"] = True
            status["profiles_found"] = len(profile_links)
        except PlaywrightTimeoutError as ex:
            status["error"] = f"Timeout: {ex}"
        except Exception as ex:  # noqa: BLE001
            status["error"] = str(ex)
        results.append(status)
        sleep_between_requests(config)

    unique_profile_links = write_search_outputs(config.output_dir, results, all_profile_links)
    reset_page(page)
    return unique_profile_links


def collect_search_and_profiles(context, config: CollectorConfig) -> List[str]:
    urls = build_search_urls(config)
    if not urls:
        print("No search URLs provided. Skipping search stage.")
        return []

    search_page = get_or_create_page(context)
    profile_page = context.new_page() if config.collect_profiles else None
    results = []
    all_profile_links: List[str] = []
    report: List[Dict[str, Optional[str]]] = []
    contacts: List[Dict[str, Optional[str]]] = []
    seen_profiles = set()
    keywords = extract_search_keywords(config)
    required_keywords = required_topic_keywords(keywords)
    if keywords:
        print(f"Search keywords filter: {', '.join(keywords)}")
    if required_keywords:
        print(f"Required topic keywords: {', '.join(required_keywords)}")

    for i, url in enumerate(urls, start=1):
        slug = sanitize_filename(url, i)
        status = {"url": url, "slug": slug, "ok": False, "error": None, "profiles_found": 0, "profiles_matched": 0}
        print(f"[search {i}/{len(urls)}] {url}")
        try:
            goto_with_retries(search_page, url, config, f"search page {i}")
            search_page.wait_for_timeout(2000)
            auto_scroll(search_page, config.scroll_steps, config.scroll_pause)
            search_page.wait_for_timeout(800)
            save_page_assets(search_page, config.output_dir, slug)

            cards = search_page.locator("li:has(a[href*='/in/'])")
            card_count = cards.count()
            page_profile_urls: List[str] = []
            for card_index in range(card_count):
                card = cards.nth(card_index)
                profile_url = profile_url_from_card(card)
                if not profile_url:
                    continue
                page_profile_urls.append(profile_url)
                all_profile_links.append(profile_url)
                status["profiles_found"] += 1

                if profile_url in seen_profiles:
                    continue
                card_body = card_match_text(card) or card_text(card)
                if not card_matches_keywords(card_body, keywords):
                    continue
                if not card_matches_required_topics(card_body, required_keywords):
                    continue

                seen_profiles.add(profile_url)
                status["profiles_matched"] += 1

                if profile_page:
                    profile_page = get_or_create_page(context, profile_page)
                    print(f"[profile {len(seen_profiles)}/{config.profiles_limit}] {profile_url}")
                    row, contact_row = collect_single_profile(profile_page, config, profile_url, len(seen_profiles))
                    report.append(row)
                    contacts.append(contact_row)
                    sleep_between_requests(config)

                if len(seen_profiles) >= config.profiles_limit:
                    break

            if not page_profile_urls:
                fallback_urls = extract_profile_links(search_page.content())
                fallback_urls = filter_profile_urls(fallback_urls, required_keywords)
                for profile_url in fallback_urls:
                    page_profile_urls.append(profile_url)
                    all_profile_links.append(profile_url)
                    status["profiles_found"] += 1
                    if profile_url in seen_profiles:
                        continue
                    seen_profiles.add(profile_url)
                    status["profiles_matched"] += 1

                    if profile_page:
                        profile_page = get_or_create_page(context, profile_page)
                        print(f"[profile {len(seen_profiles)}/{config.profiles_limit}] {profile_url}")
                        row, contact_row = collect_single_profile(profile_page, config, profile_url, len(seen_profiles))
                        report.append(row)
                        contacts.append(contact_row)
                        sleep_between_requests(config)

                    if len(seen_profiles) >= config.profiles_limit:
                        break

            status["ok"] = True
        except PlaywrightTimeoutError as ex:
            status["error"] = f"Timeout: {ex}"
        except Exception as ex:  # noqa: BLE001
            status["error"] = str(ex)

        results.append(status)
        if len(seen_profiles) >= config.profiles_limit:
            break
        sleep_between_requests(config)

    unique_profile_links = write_search_outputs(config.output_dir, results, all_profile_links)

    if config.collect_profiles:
        write_profile_outputs(config, report, contacts)

    reset_page(search_page)
    if profile_page and profile_page is not search_page:
        reset_page(profile_page)
    return unique_profile_links


def read_profile_urls(config: CollectorConfig, collected_urls: List[str]) -> List[str]:
    urls = [normalize_profile_url(u) for u in collected_urls if u]
    if not urls:
        urls = [normalize_profile_url(u) for u in load_lines(config.profile_urls_file)]
    return sorted(set(u for u in urls if "/linkedin.com/in/" in f"/{u.lower()}"))


def profile_slug(url: str) -> str:
    path = urlparse(url).path.strip("/")
    if path.lower().startswith("in/"):
        return path.split("/", 1)[1] if "/" in path else path.replace("in", "", 1)
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", path) or "profile"


def text_lines(text: str) -> List[str]:
    return [normalize_phone(line) for line in text.splitlines() if normalize_phone(line)]


def looks_like_name(line: str) -> bool:
    lowered = line.lower()
    if not line or lowered in PROFILE_SKIP_LINES:
        return False
    if "linkedin" in lowered:
        return False
    if len(line) > 60:
        return False
    words = line.split()
    if len(words) < 2 or len(words) > 5:
        return False
    if re.search(r"\d", line):
        return False
    return all(re.search(r"[A-Za-zА-Яа-я]", word) for word in words)


def looks_like_headline(line: str) -> bool:
    lowered = line.lower()
    if not line or lowered in PROFILE_SKIP_LINES:
        return False
    if len(line) > 140:
        return False
    if is_location_line(line):
        return False
    return any(token in lowered for token in ROLE_TOKENS)


def is_date_range_line(line: str) -> bool:
    lowered = line.lower()
    if re.search(r"\b\d{4}\b", lowered) and ("г." in lowered or "мес" in lowered or "year" in lowered):
        return True
    month_tokens = [
        "янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "сент", "окт", "ноя", "дек",
        "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
    ]
    return any(token in lowered for token in month_tokens) and bool(re.search(r"\b\d{4}\b", lowered))


def is_location_part(part: str) -> bool:
    lowered = part.lower()
    if not re.search(r"[A-Za-zА-Яа-я]", part):
        return False
    if any(token in lowered for token in ROLE_TOKENS):
        return False
    if "@" in part or "|" in part or "·" in part:
        return False
    if len(part.split()) > 4:
        return False
    return True


def is_location_line(line: str) -> bool:
    if not line or len(line) > 80:
        return False
    lowered = line.lower()
    if lowered in PROFILE_SKIP_LINES or "контакт" in lowered:
        return False
    if not re.search(r"[A-Za-zА-Яа-я]", line):
        return False
    if "·" in line or "|" in line or "@" in line:
        return False
    if any(token in lowered for token in ROLE_TOKENS):
        return False
    if is_date_range_line(line):
        return False
    parts = [part.strip() for part in line.split(",")]
    if len(parts) == 1:
        return any(keyword in lowered for keyword in LOCATION_KEYWORDS)
    if len(parts) > 3:
        return False
    return all(is_location_part(part) for part in parts)


def looks_like_company_candidate(line: str) -> bool:
    lowered = line.lower().strip()
    if not line or lowered in PROFILE_SKIP_LINES:
        return False
    if is_date_range_line(line) or is_location_line(line):
        return False
    if re.fullmatch(r"\d+", line):
        return False
    if len(line) > 90:
        return False
    if any(token in lowered for token in {"контакты", "рекомендовано", "общий контакт", "подтверждено", "отслеживающих"}):
        return False
    if lowered.startswith("опыт работы") or lowered.startswith("образование") or lowered.startswith("навыки"):
        return False
    if "|" in line or " ex. " in lowered or lowered.startswith("ex. "):
        return False
    return bool(re.search(r"[A-Za-zА-Яа-я]", line))


def first_company_after(lines: List[str], start_index: int, excluded: set[str]) -> Optional[str]:
    for item in lines[start_index:]:
        lowered = item.lower()
        if lowered in PROFILE_SKIP_LINES:
            continue
        if item in excluded or is_location_line(item) or is_date_range_line(item):
            continue
        if re.fullmatch(r"[·•\-\s]+", item):
            continue
        if re.fullmatch(r"\d+", item):
            continue
        if len(item) > 80:
            continue
        candidate = item.split("·", 1)[0].strip(" -,.")
        if looks_like_company_candidate(candidate):
            return candidate
    return None


def find_profile_anchor(lines: List[str]) -> Optional[Tuple[str, int]]:
    for idx, line in enumerate(lines):
        if not looks_like_name(line):
            continue
        window = lines[idx + 1 : idx + 10]
        repeated_idx = next((idx + 1 + offset for offset, item in enumerate(window) if item == line), None)
        if repeated_idx is not None:
            return line, repeated_idx
        if any(looks_like_headline(item) for item in window):
            return line, idx
    return None


def extract_top_card_fields(text: str) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    lines = text_lines(text)
    anchor = find_profile_anchor(lines)
    if not anchor:
        return None, None, None, None

    name, anchor_index = anchor
    window = lines[anchor_index + 1 : anchor_index + 12]
    headline = next((item for item in window if looks_like_headline(item)), None)
    location = next((item for item in window if is_location_line(item)), None)
    company = None
    if location:
        location_index = window.index(location)
        company = first_company_after(window, location_index + 1, {name, headline or "", location})
    if not company:
        company = first_experience_company(text)
    return name, headline, company, location


def first_experience_company(text: str) -> Optional[str]:
    lines = text_lines(text)
    for idx, line in enumerate(lines):
        if line.lower() in {"опыт работы", "experience"}:
            window = lines[idx + 1 : idx + 25]
            for offset, candidate in enumerate(window):
                candidate = normalize_phone(candidate)
                if not candidate or candidate.lower() in PROFILE_SKIP_LINES:
                    continue
                if "·" in candidate:
                    company = normalize_phone(candidate.split("·", 1)[0]).strip(" -,.")
                    if looks_like_company_candidate(company):
                        return company
                next_line = normalize_phone(window[offset + 1]) if offset + 1 < len(window) else ""
                if looks_like_headline(candidate) and looks_like_company_candidate(next_line):
                    return next_line.split("·", 1)[0].strip(" -,.")
                if looks_like_company_candidate(candidate) and is_date_range_line(next_line):
                    return candidate.split("·", 1)[0].strip(" -,.")
            break
    return None


def extract_location_from_text(text: str) -> Optional[str]:
    _, _, _, location = extract_top_card_fields(text)
    return location


def split_city_country(location: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    if not location:
        return None, None
    parts = [part.strip() for part in location.split(",") if part.strip()]
    if not parts:
        return None, None
    if len(parts) == 1:
        lowered = parts[0].lower()
        if lowered in COUNTRY_NAMES:
            return None, parts[0]
        return parts[0], None
    return parts[0], parts[-1]


def normalize_phone(raw: str) -> str:
    return re.sub(r"\s+", " ", raw).strip()


def normalize_contact_phone(raw: str) -> Optional[str]:
    normalized = normalize_phone(raw)
    digits = re.sub(r"\D", "", normalized)
    if len(digits) < 10 or len(digits) > 15:
        return None
    if re.fullmatch(r"\d{4}\s*[-/.]\s*\d{4}", normalized):
        return None
    if re.fullmatch(r"\d{1,2}\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{2,4}", normalized):
        return None
    if re.fullmatch(r"\d{4}\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,2}", normalized):
        return None
    if re.fullmatch(r"(?:\d\s+){6,}\d", normalized):
        return None
    if normalized.count("-") >= 2 and not normalized.startswith("+"):
        return None
    if len(digits) == 11 and digits[0] in {"7", "8"}:
        return f"+7{digits[1:]}"
    if len(digits) == 10 and digits[0] == "9":
        return f"+7{digits}"
    if normalized.startswith("+"):
        return f"+{digits}"
    return f"+{digits}"


def extract_contact_fields(text: str) -> Tuple[Optional[str], Optional[str]]:
    email = None
    phone = None

    email_match = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text)
    if email_match:
        candidate_email = email_match.group(0)
        if not re.search(r"\.(png|jpg|jpeg|gif|svg)$", candidate_email, re.IGNORECASE):
            email = candidate_email

    for phone_match in re.finditer(r"(?:\+?\d[\d\s().\-]{7,}\d)", text):
        candidate = phone_match.group(0)
        normalized_phone = normalize_contact_phone(candidate)
        if normalized_phone:
            phone = normalized_phone
            break

    return email, phone


def empty_contact_row(profile_url: str) -> Dict[str, Optional[str]]:
    return {
        "name": None,
        "headline": None,
        "company": None,
        "linkedin_url": profile_url,
        "location": None,
        "city": None,
        "country": None,
        "email": None,
        "phone": None,
    }
def load_json_config(path: Path) -> Dict[str, object]:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Config file must contain a JSON object: {path}")
    return data


def resolve_contact_url(page, profile_url: str) -> str:
    for selector in [
        'a[href*="overlay/contact-info"]',
        'a:has-text("Contact info")',
        'a:has-text("Контактные данные")',
    ]:
        try:
            href = page.get_attribute(selector, "href", timeout=1500)
        except Exception:  # noqa: BLE001
            href = None
        if href:
            return href if href.startswith("http") else f"https://www.linkedin.com{href}"
    return f"{profile_url.rstrip('/')}/overlay/contact-info/"


def apply_config_overrides(parser: argparse.ArgumentParser, args: argparse.Namespace) -> argparse.Namespace:
    if not args.config:
        return args

    defaults = vars(parser.parse_args([]))
    config_data = load_json_config(Path(args.config))
    for key, value in config_data.items():
        if hasattr(args, key) and getattr(args, key) == defaults.get(key):
            setattr(args, key, value)
    return args


def extract_profile_fields(profile_text: str, profile_url: str) -> Dict[str, Optional[str]]:
    name, headline, company, location = extract_top_card_fields(profile_text)
    if not location:
        location = extract_location_from_text(profile_text)
    if not company:
        company = first_experience_company(profile_text)
    city, country = split_city_country(location)
    return {
        "name": name,
        "headline": headline,
        "company": company,
        "linkedin_url": profile_url,
        "location": location,
        "city": city,
        "country": country,
        "email": None,
        "phone": None,
    }


def collect_single_profile(page, config: CollectorConfig, url: str, index: int) -> Tuple[Dict[str, Optional[str]], Dict[str, Optional[str]]]:
    base = config.output_dir / "profiles"
    contact_base = base / "contact"
    slug = sanitize_filename(profile_slug(url), index)
    row = {"profile_url": url, "slug": slug, "profile_ok": False, "contact_ok": False, "error": None}
    contact_row = empty_contact_row(url)
    try:
        goto_with_retries(page, url, config, f"profile {url}")
        page.wait_for_timeout(2200)
        auto_scroll(page, steps=max(3, config.scroll_steps // 2), pause_sec=config.scroll_pause)
        save_page_assets(page, base, slug)
        profile_text = (base / "txt" / f"{slug}.txt").read_text(encoding="utf-8", errors="ignore")
        contact_row = extract_profile_fields(profile_text, url)
        row["profile_ok"] = True

        if config.collect_contact_info:
            contact_url = resolve_contact_url(page, url)
            goto_with_retries(page, contact_url, config, f"contact info {url}")
            page.wait_for_timeout(1200)
            save_page_assets(page, contact_base, slug)
            body_text = (contact_base / "txt" / f"{slug}.txt").read_text(encoding="utf-8", errors="ignore")
            email, phone = extract_contact_fields(body_text)
            if email:
                contact_row["email"] = email
            if phone:
                contact_row["phone"] = phone
            row["contact_ok"] = True
    except PlaywrightTimeoutError as ex:
        row["error"] = f"Timeout: {ex}"
    except Exception as ex:  # noqa: BLE001
        row["error"] = str(ex)

    return row, contact_row


def write_profile_outputs(config: CollectorConfig, report: List[Dict[str, Optional[str]]], contacts: List[Dict[str, Optional[str]]]) -> None:
    base = config.output_dir / "profiles"
    (base / "logs").mkdir(parents=True, exist_ok=True)
    (base / "logs" / "profiles_collect_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    # Keep only one row per LinkedIn URL and preserve first occurrence order.
    seen_urls = set()
    unique_contacts = []
    for item in contacts:
        key = item.get("linkedin_url")
        if key in seen_urls:
            continue
        seen_urls.add(key)
        unique_contacts.append(item)
    (base / "logs" / "contacts_collected.json").write_text(
        json.dumps(unique_contacts, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def collect_profiles(context, config: CollectorConfig, profile_urls: List[str]) -> None:
    if not profile_urls:
        print("No profile URLs found. Skipping profile stage.")
        return

    urls = profile_urls[: config.profiles_limit]
    page = get_or_create_page(context)
    report = []
    contacts = []

    for i, url in enumerate(urls, start=1):
        print(f"[profile {i}/{len(urls)}] {url}")
        page = get_or_create_page(context, page)
        row, contact_row = collect_single_profile(page, config, url, i)
        report.append(row)
        contacts.append(contact_row)
        sleep_between_requests(config)

    write_profile_outputs(config, report, contacts)
    reset_page(page)


def collect(config: CollectorConfig) -> None:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    config.user_data_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        launch_kwargs = {
            "headless": config.headless,
            "slow_mo": 50,
            "viewport": {"width": 1440, "height": 2200},
            "locale": "ru-RU",
        }
        explicit_browser = config.browser_executable.strip()
        browser_executable = explicit_browser or None
        browser_family = "chromium"

        if not browser_executable:
            detected_executable, detected_family, detected_label = detect_system_default_browser()
            browser_executable = detected_executable
            browser_family = detected_family
            if detected_label:
                print(f"Detected default browser: {detected_label} ({browser_family})")

        if browser_executable and browser_family in {"chromium", "firefox"}:
            launch_kwargs["executable_path"] = browser_executable
            print(f"Using browser executable: {browser_executable}")
        elif browser_family == "webkit":
            print("Default browser family is Safari/WebKit. Using Playwright WebKit engine.")
        else:
            print("Default browser executable was not detected. Using Playwright bundled browser.")

        if browser_family == "firefox":
            context = p.firefox.launch_persistent_context(str(config.user_data_dir), **launch_kwargs)
        elif browser_family == "webkit":
            context = p.webkit.launch_persistent_context(str(config.user_data_dir), **launch_kwargs)
        else:
            context = p.chromium.launch_persistent_context(str(config.user_data_dir), **launch_kwargs)
        context.set_default_navigation_timeout(config.wait_ms)
        context.set_default_timeout(config.wait_ms)

        if not config.skip_login_prompt:
            login_page = get_or_create_page(context)
            try:
                goto_with_retries(login_page, "https://www.linkedin.com/", config, "linkedin home")
            except Exception:  # noqa: BLE001
                # Keep flow resilient: even if initial nav fails, user can still log in manually.
                pass
            print("=" * 60)
            print("Open LinkedIn login manually if needed in the browser window.")
            print("After login is ready, return here and press Enter to start.")
            print("=" * 60)
            input()
            reset_page(login_page)

        if config.search_url:
            found_profile_urls = collect_search_and_profiles(context, config)
        else:
            found_profile_urls = collect_search_pages(context, config)
            if config.collect_profiles:
                profile_urls = read_profile_urls(config, found_profile_urls)
                collect_profiles(context, config, profile_urls)

        context.close()

    print("=" * 60)
    print("Done.")
    print(f"Search report: {config.output_dir / 'logs' / 'collect_report.json'}")
    print(f"Profiles list: {config.output_dir / 'logs' / 'found_profile_urls.txt'}")
    print(f"Profiles report: {config.output_dir / 'profiles' / 'logs' / 'profiles_collect_report.json'}")
    print(f"Raw contacts: {config.output_dir / 'profiles' / 'logs' / 'contacts_collected.json'}")
    print("=" * 60)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LinkedIn search + profile + contact-info collector.")
    parser.add_argument("--config", default="", help="Optional path to JSON config file.")
    parser.add_argument("--urls-file", default="config/urls.txt", help="Path to file with one URL per line.")
    parser.add_argument("--search-url", default="", help="Single LinkedIn search URL to paginate automatically.")
    parser.add_argument("--search-pages", type=int, default=10, help="How many search pages to collect.")
    parser.add_argument(
        "--browser-executable",
        default="",
        help="Full path to browser executable. Empty value auto-detects system default browser.",
    )
    parser.add_argument("--user-data-dir", default="browser-profile", help="Persistent browser profile directory.")
    parser.add_argument("--output-dir", default="samples", help="Output directory.")
    parser.add_argument("--wait-ms", type=int, default=45000, help="Navigation timeout per URL.")
    parser.add_argument("--min-delay", type=float, default=3.0, help="Minimum random delay between requests.")
    parser.add_argument("--max-delay", type=float, default=8.0, help="Maximum random delay between requests.")
    parser.add_argument("--headless", action="store_true", help="Run browser in headless mode.")
    parser.add_argument("--scroll-steps", type=int, default=6, help="Number of auto-scroll steps.")
    parser.add_argument("--scroll-pause", type=float, default=0.8, help="Pause between scroll steps.")
    parser.add_argument("--collect-profiles", action="store_true", default=True, help="Always enabled.")
    parser.add_argument(
        "--profile-urls-file",
        default="samples/logs/found_profile_urls.txt",
        help="Profile URLs source file if search stage did not return links.",
    )
    parser.add_argument("--profiles-limit", type=int, default=100, help="Maximum profiles to collect.")
    parser.add_argument("--collect-contact-info", action="store_true", default=True, help="Always enabled.")
    parser.add_argument("--skip-login-prompt", action="store_true", help="Do not wait for Enter before start.")
    parser.add_argument("--role-patterns", default="", help="Comma-separated role patterns override.")
    return parser


def main() -> None:
    parser = build_parser()
    args = apply_config_overrides(parser, parser.parse_args())
    args.collect_profiles = True
    args.collect_contact_info = True
    collect(
        CollectorConfig(
            urls_file=Path(args.urls_file),
            search_url=args.search_url.strip(),
            search_pages=max(1, args.search_pages),
            browser_executable=args.browser_executable.strip(),
            user_data_dir=Path(args.user_data_dir),
            output_dir=Path(args.output_dir),
            wait_ms=args.wait_ms,
            min_delay=args.min_delay,
            max_delay=args.max_delay,
            headless=args.headless,
            scroll_steps=args.scroll_steps,
            scroll_pause=args.scroll_pause,
            collect_profiles=args.collect_profiles,
            profile_urls_file=Path(args.profile_urls_file),
            profiles_limit=max(1, args.profiles_limit),
            collect_contact_info=args.collect_contact_info,
            skip_login_prompt=args.skip_login_prompt,
            role_patterns=normalize_string_list(args.role_patterns),
        )
    )


if __name__ == "__main__":
    main()
