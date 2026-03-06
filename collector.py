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


@dataclass
class CollectorConfig:
    urls_file: Path
    search_url: str
    search_pages: int
    browser_executable: str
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


def auto_scroll(page, steps: int, pause_sec: float) -> None:
    for _ in range(steps):
        page.evaluate("window.scrollBy(0, document.body.scrollHeight)")
        time.sleep(pause_sec)
    page.evaluate("window.scrollTo(0, 0)")


def save_page_assets(page, base_dir: Path, slug: str) -> None:
    html_dir = base_dir / "html"
    txt_dir = base_dir / "txt"
    img_dir = base_dir / "screenshots"
    html_dir.mkdir(parents=True, exist_ok=True)
    txt_dir.mkdir(parents=True, exist_ok=True)
    img_dir.mkdir(parents=True, exist_ok=True)

    (html_dir / f"{slug}.html").write_text(page.content(), encoding="utf-8")
    (txt_dir / f"{slug}.txt").write_text(page.inner_text("body"), encoding="utf-8")
    page.screenshot(path=str(img_dir / f"{slug}.png"), full_page=True)


def collect_search_pages(context, config: CollectorConfig) -> List[str]:
    urls = build_search_urls(config)
    if not urls:
        print("No search URLs provided. Skipping search stage.")
        return []

    page = context.new_page()
    results = []
    all_profile_links: List[str] = []

    for i, url in enumerate(urls, start=1):
        slug = sanitize_filename(url, i)
        status = {"url": url, "slug": slug, "ok": False, "error": None}
        print(f"[search {i}/{len(urls)}] {url}")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=config.wait_ms)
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
        time.sleep(random.uniform(config.min_delay, config.max_delay))

    logs_dir = config.output_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "collect_report.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    unique_profile_links = sorted(set(all_profile_links))
    (logs_dir / "found_profile_urls.txt").write_text("\n".join(unique_profile_links), encoding="utf-8")
    page.close()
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


def first_text(page, selectors: List[str]) -> Optional[str]:
    for selector in selectors:
        try:
            text = page.locator(selector).first.inner_text(timeout=1200).strip()
            if text:
                return re.sub(r"\s+", " ", text)
        except Exception:  # noqa: BLE001
            continue
    return None


def split_city_country(location: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    if not location:
        return None, None
    parts = [part.strip() for part in location.split(",") if part.strip()]
    if not parts:
        return None, None
    if len(parts) == 1:
        return parts[0], None
    return parts[0], parts[-1]


def normalize_phone(raw: str) -> str:
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw


def extract_contact_fields(text: str) -> Tuple[Optional[str], Optional[str]]:
    email = None
    phone = None

    email_match = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text)
    if email_match:
        email = email_match.group(0)

    phone_match = re.search(r"(?:\+?\d[\d\s().\-]{7,}\d)", text)
    if phone_match:
        phone = normalize_phone(phone_match.group(0))

    return email, phone


def extract_profile_fields(page, profile_url: str) -> Dict[str, Optional[str]]:
    name = first_text(
        page,
        [
            "h1",
            ".text-heading-xlarge",
        ],
    )
    location = first_text(
        page,
        [
            ".pv-text-details__left-panel .text-body-small",
            ".text-body-small.inline.t-black--light.break-words",
            ".pv-top-card--list-bullet li",
        ],
    )
    city, country = split_city_country(location)
    return {
        "name": name,
        "linkedin_url": profile_url,
        "location": location,
        "city": city,
        "country": country,
        "email": None,
        "phone": None,
    }


def collect_profiles(context, config: CollectorConfig, profile_urls: List[str]) -> None:
    if not profile_urls:
        print("No profile URLs found. Skipping profile stage.")
        return

    urls = profile_urls[: config.profiles_limit]
    base = config.output_dir / "profiles"
    contact_base = base / "contact"
    (base / "logs").mkdir(parents=True, exist_ok=True)
    page = context.new_page()
    report = []
    contacts = []

    for i, url in enumerate(urls, start=1):
        slug = sanitize_filename(profile_slug(url), i)
        row = {"profile_url": url, "slug": slug, "profile_ok": False, "contact_ok": False, "error": None}
        contact_row = {
            "name": None,
            "linkedin_url": url,
            "location": None,
            "city": None,
            "country": None,
            "email": None,
            "phone": None,
        }
        print(f"[profile {i}/{len(urls)}] {url}")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=config.wait_ms)
            page.wait_for_timeout(2200)
            auto_scroll(page, steps=max(3, config.scroll_steps // 2), pause_sec=config.scroll_pause)
            save_page_assets(page, base, slug)
            contact_row = extract_profile_fields(page, url)
            row["profile_ok"] = True

            if config.collect_contact_info:
                contact_url = None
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
                        contact_url = href if href.startswith("http") else f"https://www.linkedin.com{href}"
                        break
                if not contact_url:
                    contact_url = f"{url.rstrip('/')}/overlay/contact-info/"

                page.goto(contact_url, wait_until="domcontentloaded", timeout=config.wait_ms)
                page.wait_for_timeout(1200)
                save_page_assets(page, contact_base, slug)
                body_text = page.inner_text("body")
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

        contacts.append(contact_row)
        report.append(row)
        time.sleep(random.uniform(config.min_delay, config.max_delay))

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
    page.close()


def collect(config: CollectorConfig) -> None:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        launch_kwargs = {"headless": config.headless, "slow_mo": 50}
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
            browser = p.firefox.launch(**launch_kwargs)
        elif browser_family == "webkit":
            browser = p.webkit.launch(**launch_kwargs)
        else:
            browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            viewport={"width": 1440, "height": 2200},
            locale="ru-RU",
        )

        if not config.skip_login_prompt:
            login_page = context.new_page()
            try:
                login_page.goto("https://www.linkedin.com/", wait_until="domcontentloaded", timeout=config.wait_ms)
            except Exception:  # noqa: BLE001
                # Keep flow resilient: even if initial nav fails, user can still log in manually.
                pass
            print("=" * 60)
            print("Open LinkedIn login manually if needed in the browser window.")
            print("After login is ready, return here and press Enter to start.")
            print("=" * 60)
            input()
            login_page.close()

        found_profile_urls = collect_search_pages(context, config)
        if config.collect_profiles:
            profile_urls = read_profile_urls(config, found_profile_urls)
            collect_profiles(context, config, profile_urls)

        context.close()
        browser.close()

    print("=" * 60)
    print("Done.")
    print(f"Search report: {config.output_dir / 'logs' / 'collect_report.json'}")
    print(f"Profiles list: {config.output_dir / 'logs' / 'found_profile_urls.txt'}")
    print(f"Profiles report: {config.output_dir / 'profiles' / 'logs' / 'profiles_collect_report.json'}")
    print("=" * 60)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LinkedIn search + profile + contact-info collector.")
    parser.add_argument("--urls-file", default="urls.txt", help="Path to file with one URL per line.")
    parser.add_argument("--search-url", default="", help="Single LinkedIn search URL to paginate automatically.")
    parser.add_argument("--search-pages", type=int, default=10, help="How many search pages to collect.")
    parser.add_argument(
        "--browser-executable",
        default="",
        help="Full path to browser executable. Empty value auto-detects system default browser.",
    )
    parser.add_argument("--output-dir", default="samples", help="Output directory.")
    parser.add_argument("--wait-ms", type=int, default=45000, help="Navigation timeout per URL.")
    parser.add_argument("--min-delay", type=float, default=3.0, help="Minimum random delay between requests.")
    parser.add_argument("--max-delay", type=float, default=8.0, help="Maximum random delay between requests.")
    parser.add_argument("--headless", action="store_true", help="Run browser in headless mode.")
    parser.add_argument("--scroll-steps", type=int, default=6, help="Number of auto-scroll steps.")
    parser.add_argument("--scroll-pause", type=float, default=0.8, help="Pause between scroll steps.")
    parser.add_argument("--collect-profiles", action="store_true", help="Collect profile pages after search stage.")
    parser.add_argument(
        "--profile-urls-file",
        default="samples/logs/found_profile_urls.txt",
        help="Profile URLs source file if search stage did not return links.",
    )
    parser.add_argument("--profiles-limit", type=int, default=100, help="Maximum profiles to collect.")
    parser.add_argument("--collect-contact-info", action="store_true", help="Collect /overlay/contact-info/ pages.")
    parser.add_argument("--skip-login-prompt", action="store_true", help="Do not wait for Enter before start.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    collect(
        CollectorConfig(
            urls_file=Path(args.urls_file),
            search_url=args.search_url.strip(),
            search_pages=max(1, args.search_pages),
            browser_executable=args.browser_executable.strip(),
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
        )
    )


if __name__ == "__main__":
    main()
