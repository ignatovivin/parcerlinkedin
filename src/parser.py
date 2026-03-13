import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from bs4 import BeautifulSoup


DEFAULT_ROLE_PATTERNS = [
    "chief financial officer",
    "financial director",
    "finance director",
    "vp finance",
    "vice president finance",
    "head of finance",
    "head of fp&a",
    "head of fpa",
    "finance manager",
    "ceo",
    "chief executive officer",
    "founder",
    "co-founder",
    "managing director",
    "general director",
    "general manager",
    "product manager",
    "senior product manager",
    "product director",
    "head of product",
    "chief product officer",
    "cpo",
    "директор",
    "руководитель",
]

ROLE_REGEX = re.compile(
    r"\b(" + "|".join(re.escape(item) for item in sorted(DEFAULT_ROLE_PATTERNS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_REGEX = re.compile(r"(?:\+?\d[\d\-\s()]{7,}\d)")
LOCATION_HINT_REGEX = re.compile(
    r"(россия|москва|санкт[- ]петербург|область|russia|moscow|saint petersburg|kazan|казань|екатеринбург)",
    re.IGNORECASE,
)
URL_REGEX = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+", re.IGNORECASE)
PROFILE_STOP_MARKERS = {
    "контактные сведения",
    "контактные данные",
    "опыт работы",
    "experience",
}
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
    "показать все",
    "перейти к основному контенту",
    "ресурсы",
    "интересует",
    "добавить раздел профиля",
    "аналитика",
    "рекомендуем для вас",
    "доступно только вам",
    "статус: в сети",
}
RAW_CONTACTS_SKIP_COMPANY = {
    "более 500 контактов",
    "отслеживать",
    "установить контакт",
    "общие сведения",
    "основные сведения",
    "показать все",
}
BAD_NAME_PHRASES = {
    "люди, которых вы можете знать",
    "коммуникационный специалист",
    "частичная занятость",
    "interested in job",
}
BAD_LOCATION_PHRASES = {
    "здесь будут отображаться",
    "люди, которых вы можете знать",
    "«я не знаю, с чего начать»",
}
BAD_COMPANY_PHRASES = RAW_CONTACTS_SKIP_COMPANY | {
    "см. мой блог",
    "см. мои услуги",
    "еще",
    "… развернуть",
}
NON_LOCATION_TOKENS = {
    "university",
    "school",
    "academy",
    "college",
    "институт",
    "университет",
    "школа",
    "компания",
    "company",
    "ltd",
    "llc",
    "inc",
    "corp",
    "group",
    "media",
    "department",
    "marketing",
    "sales",
    "product",
    "fitnessmania",
    "head of",
}
EDUCATION_TOKENS = {
    "university",
    "school",
    "academy",
    "college",
    "институт",
    "университет",
    "школа",
    "факультет",
    "degree",
}
COMPANY_STOP_TOKENS = {
    "contact info",
    "контактные сведения",
    "контактные данные",
    "show all",
    "показать все",
    "опыт работы",
    "experience",
    "образование",
    "education",
}
LOCATION_EXTRA_HINTS = {
    "dubai",
    "uae",
    "almaty",
    "astana",
    "warsaw",
    "poland",
    "turkey",
    "israel",
    "kazakhstan",
    "uzbekistan",
    "azerbaijan",
}


@dataclass
class Candidate:
    name: Optional[str]
    headline: Optional[str]
    title: Optional[str]
    company: Optional[str]
    current_context: Optional[str]
    location: Optional[str]
    linkedin_url: Optional[str]
    email: Optional[str]
    phone: Optional[str]
    degree: Optional[str]
    score: int
    segment_match: str


def normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_phone(raw: str) -> str:
    return normalize_whitespace(raw)


def normalize_contact_phone(raw: str) -> Optional[str]:
    normalized = normalize_phone(raw)
    digits = re.sub(r"\D", "", normalized)
    if len(digits) < 10 or len(digits) > 15:
        return None
    if not normalized.startswith("+") and len(digits) not in {10, 11}:
        return None
    if len(digits) > 12 and not normalized.startswith("+"):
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
    if len(digits) not in {10, 11}:
        return None
    return f"+{digits}"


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
        for pattern in patterns
        for token in re.split(r"[^a-zA-Zа-яА-Я0-9]+", pattern.lower())
        if token
    }


def text_lines(text: str) -> List[str]:
    return [normalize_whitespace(line) for line in text.splitlines() if normalize_whitespace(line)]


def is_location_line(line: str) -> bool:
    if not line or len(line) > 80:
        return False
    lowered = line.lower()
    if "контакт" in lowered or "http" in lowered or "www." in lowered or "@" in lowered:
        return False
    if any(token in lowered for token in NON_LOCATION_TOKENS):
        return False
    if re.search(r"\b\d{4}\b", line):
        return False
    if not re.search(r"[A-Za-zА-Яа-я]", line):
        return False
    words = line.split()
    if len(words) > 7:
        return False
    parts = [part.strip() for part in line.split(",")]
    if len(parts) == 1:
        return bool(LOCATION_HINT_REGEX.search(line) or any(token in lowered for token in LOCATION_EXTRA_HINTS))
    if len(parts) > 3:
        return False
    if not all(re.search(r"[A-Za-zА-Яа-я]", part) for part in parts):
        return False
    return bool(LOCATION_HINT_REGEX.search(line) or any(token in lowered for token in LOCATION_EXTRA_HINTS))


def header_lines(lines: List[str]) -> List[str]:
    name = extract_name_from_text("\n".join(lines))
    if not name:
        return []
    try:
        start = lines.index(name)
    except ValueError:
        return []

    header: List[str] = []
    for line in lines[start : start + 12]:
        lowered = line.lower()
        if lowered in PROFILE_STOP_MARKERS:
            break
        if line == name or lowered not in PROFILE_SKIP_LINES:
            header.append(line)
    return header


def looks_like_name(line: str) -> bool:
    if not line:
        return False
    lowered = line.lower()
    if lowered in PROFILE_SKIP_LINES or lowered in PROFILE_STOP_MARKERS:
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
    if not all(re.search(r"[A-Za-zА-Яа-я]", word) for word in words):
        return False
    return True


def looks_like_headline(line: str, role_regex: re.Pattern[str] = ROLE_REGEX) -> bool:
    if not line:
        return False
    lowered = line.lower()
    if lowered in PROFILE_SKIP_LINES or lowered in PROFILE_STOP_MARKERS:
        return False
    if len(line) > 160:
        return False
    if is_location_line(line):
        return False
    return bool(extract_title(line, role_regex) or any(token in lowered for token in ["manager", "director", "founder", "owner", "product", "fitness", "lead", "head", "ceo", "cpo", "руковод", "директор"]))


def extract_top_card_fields(lines: List[str], role_regex: re.Pattern[str] = ROLE_REGEX) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    for idx, line in enumerate(lines):
        if not looks_like_name(line):
            continue
        window = lines[idx + 1 : idx + 8]
        headline = next((item for item in window if looks_like_headline(item, role_regex)), None)
        if not headline:
            continue
        location = next((item for item in window if is_location_line(item)), None)
        company = None
        if headline in window:
            headline_idx = window.index(headline)
            tail = window[headline_idx + 1 :]
        else:
            tail = window
        for item in tail:
            lowered = item.lower()
            if item == line or item == headline or not item:
                continue
            if is_location_line(item):
                continue
            if lowered in PROFILE_SKIP_LINES or lowered in PROFILE_STOP_MARKERS:
                continue
            if len(item) > 80:
                continue
            company = item.split("·", 1)[0].strip(" -,.")
            break
        return line, headline, company, location
    return None, None, None, None


def first_experience_company(lines: List[str]) -> Optional[str]:
    for idx, line in enumerate(lines):
        if line.lower() in {"опыт работы", "experience"}:
            window = lines[idx + 1 : idx + 8]
            for candidate in window:
                if "·" in candidate:
                    company = normalize_whitespace(candidate.split("·", 1)[0]).strip(" -,.")
                    if 2 <= len(company) <= 70:
                        return company
            break
    return None


def first_experience_context(lines: List[str]) -> Optional[str]:
    for idx, line in enumerate(lines):
        if line.lower() in {"опыт работы", "experience"}:
            window = lines[idx + 1 : idx + 10]
            context: List[str] = []
            for candidate in window:
                lowered = candidate.lower()
                if lowered in PROFILE_SKIP_LINES or lowered in PROFILE_STOP_MARKERS:
                    continue
                if len(candidate) > 160:
                    continue
                context.append(candidate)
                if len(context) >= 4:
                    break
            if context:
                return " | ".join(context)
            break
    return None


def extract_header_fields(body_text: str, role_regex: re.Pattern[str] = ROLE_REGEX) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    lines = text_lines(body_text)
    top_name, top_headline, top_company, top_location = extract_top_card_fields(lines, role_regex)
    if top_name:
        return top_name, top_headline, top_company, top_location

    header = header_lines(lines)
    name = extract_name_from_text("\n".join(header or lines))
    headline = None
    location = None

    if header:
        for line in header:
            if line == name or line.lower() in PROFILE_SKIP_LINES:
                continue
            if "linkedin" in line.lower() or re.search(r"\bуведомлен", line.lower()):
                continue
            if is_location_line(line):
                location = line
                break
            if not headline and 3 <= len(line) <= 140 and not re.fullmatch(r"[·•\-\s]+", line):
                headline = line
    if not location:
        location = extract_location_from_text("\n".join(header or lines))

    company = extract_company(headline or "", extract_title(headline or ""))
    if not company:
        company = first_experience_company(lines)

    return name, headline, company, location


def extract_name_from_text(text: str) -> Optional[str]:
    lines = [normalize_whitespace(line) for line in text.splitlines() if normalize_whitespace(line)]
    best_match: Optional[str] = None
    best_score = -1
    for idx, raw_line in enumerate(lines):
        line = re.split(r"\s+\|\s+LinkedIn", raw_line, maxsplit=1)[0].strip(" -")
        lowered = line.lower()
        if not line or lowered in PROFILE_SKIP_LINES or lowered in PROFILE_STOP_MARKERS:
            continue
        if "linkedin" in lowered:
            continue
        if len(line) > 80 or len(line.split()) > 6:
            continue
        if not re.search(r"[A-Za-zА-Яа-я]", line):
            continue
        if re.search(r"\d", line):
            continue
        next_lines = lines[idx + 1 : idx + 5]
        score = 0
        if any(extract_title(next_line) for next_line in next_lines):
            score += 3
        if any(is_location_line(next_line) for next_line in next_lines):
            score += 2
        if any(line == re.split(r"\s+\|\s+LinkedIn", next_line, maxsplit=1)[0].strip(" -") for next_line in next_lines):
            score += 1
        if score > best_score:
            best_score = score
            best_match = line
    return best_match


def extract_location_from_text(text: str) -> Optional[str]:
    for raw_line in text.splitlines():
        line = normalize_whitespace(raw_line).strip(" .")
        if not line:
            continue
        if is_location_line(line):
            return line
    return None


def normalize_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    clean = url.strip().split("?")[0].split("#")[0].rstrip("/")
    if clean.startswith("/in/"):
        clean = "https://www.linkedin.com" + clean
    if "linkedin.com/in/" not in clean.lower():
        return None
    return clean


def profile_identifier(url: Optional[str]) -> str:
    normalized = normalize_url(url)
    if not normalized:
        return ""
    return normalized.rsplit("/in/", 1)[-1].lower()


def stem_identifier(stem: str) -> str:
    tail = re.sub(r"^\d+_", "", stem or "")
    return tail.lower()


def extract_title(text: str, role_regex: re.Pattern[str] = ROLE_REGEX) -> Optional[str]:
    m = role_regex.search(text or "")
    return m.group(0) if m else None


def extract_company(text: str, title: Optional[str]) -> Optional[str]:
    if not text:
        return None
    m = re.search(r"(?:\bat\b|@| в )\s*([A-ZА-Я0-9][A-Za-zА-Яа-я0-9&.,'()\- ]{1,70})", text, re.IGNORECASE)
    if m:
        value = normalize_whitespace(m.group(1))
        value = re.split(r"[|;]", value)[0].strip(" -,.")
        return value if len(value) >= 2 else None
    if title:
        pos = text.lower().find(title.lower())
        if pos >= 0:
            tail = text[pos : pos + 140]
            chunks = re.split(r"[-|,]", tail)
            if len(chunks) > 1:
                value = normalize_whitespace(chunks[1]).strip(" -,.")
                return value if 2 <= len(value) <= 70 else None
    return None


def unique_text_lines(lines: List[str], limit: int = 400) -> List[str]:
    result: List[str] = []
    seen: set[str] = set()
    for line in lines:
        normalized = normalize_whitespace(line)
        if not normalized:
            continue
        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
        if len(result) >= limit:
            break
    return result


def html_text_lines(soup: BeautifulSoup) -> List[str]:
    return unique_text_lines(
        [text for text in soup.stripped_strings if 1 < len(normalize_whitespace(text)) <= 160]
    )


def extract_urls_from_html(raw: str) -> List[str]:
    candidates = [
        normalize_url(url)
        for url in URL_REGEX.findall(raw)
    ]
    return [url for url in dict.fromkeys(candidates) if url]


def choose_profile_url(
    explicit_url: Optional[str],
    html_urls: List[str],
    file_stem: str,
) -> Optional[str]:
    normalized_explicit = normalize_url(explicit_url)
    candidates = [url for url in [normalized_explicit, *html_urls] if url]
    if not candidates:
        return None

    stem_id = stem_identifier(file_stem)
    for candidate in candidates:
        if profile_identifier(candidate) == stem_id:
            return candidate
    return candidates[0]


def is_probable_company(value: Optional[str]) -> bool:
    company = normalize_whitespace(value or "")
    if not company:
        return False
    lowered = company.lower()
    if lowered in BAD_COMPANY_PHRASES or lowered in COMPANY_STOP_TOKENS:
        return False
    if is_location_line(company):
        return False
    if any(token in lowered for token in EDUCATION_TOKENS):
        return False
    if "linkedin" in lowered or "подписчик" in lowered:
        return False
    if len(company.split()) > 10:
        return False
    return bool(re.search(r"[A-Za-zА-Яа-я]", company))


def extract_company_from_experience_html(soup: BeautifulSoup) -> Optional[str]:
    headings = {"experience", "опыт работы"}
    for header in soup.find_all(["h2", "span", "p"]):
        header_text = normalize_whitespace(header.get_text(" ", strip=True)).lower()
        if header_text not in headings:
            continue
        section = header.find_parent("section")
        scope = section or header.parent
        if scope is None:
            continue
        for text in unique_text_lines([node.get_text(" ", strip=True) for node in scope.find_all(["p", "span", "a"])], limit=80):
            if "·" not in text:
                continue
            candidate = text.split("·", 1)[0].strip(" -,.")
            if is_probable_company(candidate):
                return candidate
    return None


def extract_contact_details_from_html(raw: str) -> Tuple[Optional[str], Optional[str]]:
    email_match = re.search(r"mailto:([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", raw, re.IGNORECASE)
    phone_match = re.search(r"tel:([^\"'>\s]+)", raw, re.IGNORECASE)
    email = clean_email(email_match.group(1) if email_match else None)
    phone = normalize_contact_phone(phone_match.group(1) if phone_match else "")
    return email, phone


def clean_company(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    company = normalize_whitespace(value).split("·", 1)[0].strip(" -,.")
    lowered = company.lower()
    if not company or lowered in BAD_COMPANY_PHRASES:
        return None
    if lowered.startswith("более ") and "контакт" in lowered:
        return None
    if lowered.startswith("отслеживать"):
        return None
    if any(token in lowered for token in EDUCATION_TOKENS):
        return None
    if is_location_line(company):
        return None
    if len(company.split()) > 10:
        return None
    return company


def clean_email(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    email = normalize_whitespace(value)
    if not EMAIL_REGEX.fullmatch(email):
        return None
    if re.search(r"\.(png|jpg|jpeg|gif|svg)$", email, re.IGNORECASE):
        return None
    return email


def clean_location(value: Optional[str]) -> Optional[str]:
    location = normalize_whitespace(value or "")
    if not location:
        return None
    if len(location) > 80:
        return None
    lowered = location.lower()
    if any(phrase in lowered for phrase in BAD_LOCATION_PHRASES):
        return None
    if not is_location_line(location):
        return None
    return location


def clean_name(value: Optional[str]) -> Optional[str]:
    name = normalize_whitespace(value or "").strip(" -,.")
    if not name:
        return None
    lowered = name.lower()
    if lowered in BAD_NAME_PHRASES:
        return None
    if "поделился" in lowered or "linkedin" in lowered:
        return None
    if len(name) > 70:
        return None
    if len(name.split()) > 5:
        return None
    if not re.search(r"[A-Za-zА-Яа-я]", name):
        return None
    if any(token in lowered for token in ["university", "company", "школа", "университет"]):
        return None
    return name


def title_from_raw_fields(headline: Optional[str], company: Optional[str], role_regex: re.Pattern[str] = ROLE_REGEX) -> Optional[str]:
    return extract_title(headline or "", role_regex) or extract_title(company or "", role_regex)


def segment_tokens(segment: str) -> Tuple[List[str], List[str]]:
    stop = {"and", "the", "of", "in", "for", "on", "по", "и", "в", "на"}
    geo_words = {
        "russia",
        "russian",
        "россия",
        "moscow",
        "москва",
        "spb",
        "saint",
        "petersburg",
        "санкт",
        "казань",
        "kazan",
        "екатеринбург",
    }
    tokens = [t for t in re.split(r"[^a-zA-Zа-яА-Я0-9]+", segment.lower()) if t and t not in stop]
    geo = [t for t in tokens if t in geo_words]
    keywords = [t for t in tokens if t not in geo]
    return keywords, geo


def segment_required_keywords(keywords: List[str], role_patterns: List[str]) -> List[str]:
    return [keyword for keyword in keywords if keyword not in role_token_words(role_patterns)]


def compute_score(
    text: str,
    title: Optional[str],
    linkedin_url: Optional[str],
    keywords: List[str],
    geo: List[str],
) -> Tuple[int, str]:
    hay = (text or "").lower()
    score = 0
    reasons = []
    if title:
        score += 30
        reasons.append("role_match")
    key_hits = sorted({k for k in keywords if k in hay})
    if key_hits:
        score += min(45, 20 * len(key_hits))
        reasons.append("segment_keywords:" + ",".join(key_hits[:3]))
    geo_hits = sorted({g for g in geo if g in hay})
    if geo_hits:
        score += 15
        reasons.append("geo_match:" + ",".join(geo_hits[:2]))
    if linkedin_url:
        score += 5
        reasons.append("linkedin_profile")
    if not reasons:
        reasons.append("weak_match")
    return score, "; ".join(reasons)


def build_keyword_text(
    title: Optional[str],
    headline: Optional[str],
    company: Optional[str],
    current_context: Optional[str],
) -> str:
    return " | ".join(part for part in [title, headline, company, current_context] if part)


def build_geo_text(
    location: Optional[str],
    company: Optional[str],
    current_context: Optional[str],
) -> str:
    return " | ".join(part for part in [location, company, current_context] if part)


def find_contact_details(text: str) -> Tuple[Optional[str], Optional[str]]:
    email = EMAIL_REGEX.search(text)
    phone_value = None
    for phone_match in PHONE_REGEX.finditer(text):
        candidate = phone_match.group(0)
        normalized_phone = normalize_contact_phone(candidate)
        if normalized_phone:
            phone_value = normalized_phone
            break
    return (
        clean_email(email.group(0) if email else None),
        phone_value,
    )


def load_json_config(path: Path) -> Dict[str, object]:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Config file must contain a JSON object: {path}")
    return data


def apply_config_overrides(parser: argparse.ArgumentParser, args: argparse.Namespace) -> argparse.Namespace:
    config_path = getattr(args, "config", "")
    if not config_path:
        return args

    defaults = vars(parser.parse_args([]))
    config_data = load_json_config(Path(config_path))
    for key, value in config_data.items():
        if hasattr(args, key) and getattr(args, key) == defaults.get(key):
            setattr(args, key, value)
    return args


def load_raw_contacts(path: Path, role_regex: re.Pattern[str]) -> Dict[str, Candidate]:
    if not path.exists():
        return {}

    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        return {}

    by_stem: Dict[str, Candidate] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        linkedin_url = normalize_url(item.get("linkedin_url"))
        if not linkedin_url:
            continue
        headline = normalize_whitespace(item.get("headline") or "") or None
        company = clean_company(item.get("company"))
        location = clean_location(item.get("location"))
        title = title_from_raw_fields(headline, company, role_regex)
        if not title:
            continue
        candidate = Candidate(
            name=clean_name(item.get("name")),
            headline=headline,
            title=title,
            company=company,
            current_context=" | ".join(part for part in [headline, company] if part) or None,
            location=location,
            linkedin_url=linkedin_url,
            email=clean_email(item.get("email")),
            phone=normalize_contact_phone(item.get("phone") or ""),
            degree="Unknown",
            score=0,
            segment_match="raw_contact",
        )
        by_stem[linkedin_url] = candidate
    return by_stem


def parse_profile_file(path: Path, keywords: List[str], geo: List[str], role_regex: re.Pattern[str]) -> Optional[Candidate]:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    soup = BeautifulSoup(raw, "html.parser")
    txt_path = path.parent.parent / "txt" / f"{path.stem}.txt"
    body_text_raw = (
        txt_path.read_text(encoding="utf-8", errors="ignore")
        if txt_path.exists()
        else soup.get_text("\n", strip=True)
    )
    html_lines = html_text_lines(soup)
    html_text = "\n".join(html_lines)
    body_lines = text_lines(body_text_raw)
    body_text = normalize_whitespace(body_text_raw)

    canonical = soup.find("link", rel=lambda x: x and "canonical" in str(x).lower())
    og_url = soup.find("meta", property="og:url")
    explicit_url = None
    if canonical and canonical.get("href"):
        explicit_url = normalize_url(canonical.get("href"))
    if not explicit_url and og_url and og_url.get("content"):
        explicit_url = normalize_url(og_url.get("content"))
    url = choose_profile_url(explicit_url, extract_urls_from_html(raw), path.stem)

    title_tag = normalize_whitespace(soup.title.get_text(" ", strip=True)) if soup.title else ""
    name, headline, company, location = extract_header_fields(html_text or body_text_raw, role_regex)
    if not name and title_tag:
        name = re.split(r"\s+\|\s+LinkedIn", title_tag, maxsplit=1)[0].strip(" -")
        if len(name.split()) > 6:
            name = None
    name = clean_name(name)

    text_for_extract = " | ".join([title_tag, headline or "", html_text[:1500], body_text[:1500]])
    role = extract_title(headline or title_tag or html_text[:600] or body_text[:500], role_regex)
    if not role:
        return None
    if not company:
        company = extract_company(text_for_extract, role)
    if not company:
        company = extract_company_from_experience_html(soup)
    experience_context = first_experience_context(body_lines) or extract_company_from_experience_html(soup)
    if not location:
        location = extract_location_from_text(html_text or body_text_raw)
    location = clean_location(location)

    keyword_text = build_keyword_text(role, headline, company, experience_context)
    geo_text = build_geo_text(location, company, experience_context)
    score, reason = compute_score(f"{keyword_text} | {geo_text}", role, url, keywords, geo)
    return Candidate(
        name=name,
        headline=headline,
        title=role,
        company=clean_company(company),
        current_context=normalize_whitespace(experience_context or "") or None,
        location=location,
        linkedin_url=url,
        email=None,
        phone=None,
        degree="Unknown",
        score=score,
        segment_match=reason,
    )


def merge_candidate(base: Candidate, fallback: Candidate) -> Candidate:
    return Candidate(
        name=base.name or fallback.name,
        headline=base.headline or fallback.headline,
        title=base.title or fallback.title,
        company=base.company or fallback.company,
        current_context=base.current_context or fallback.current_context,
        location=base.location or fallback.location,
        linkedin_url=base.linkedin_url or fallback.linkedin_url,
        email=base.email or fallback.email,
        phone=base.phone or fallback.phone,
        degree=base.degree or fallback.degree,
        score=max(base.score, fallback.score),
        segment_match=base.segment_match if base.segment_match != "raw_contact" else fallback.segment_match,
    )


def candidate_key(candidate: Candidate, fallback_key: str) -> str:
    return candidate.linkedin_url or fallback_key


def build_candidate_aliases(candidate_by_key: Dict[str, Candidate], stem_to_key: Dict[str, str]) -> Dict[str, str]:
    aliases: Dict[str, str] = {}
    for stem, key in stem_to_key.items():
        aliases[stem_identifier(stem)] = key
    for key, candidate in candidate_by_key.items():
        identifier = profile_identifier(candidate.linkedin_url)
        if identifier:
            aliases[identifier] = key
    return aliases


def enrich_from_contact_dir(
    candidate_by_stem: Dict[str, Candidate],
    stem_to_key: Dict[str, str],
    alias_to_key: Dict[str, str],
    directory: Path,
    pattern: str,
) -> None:
    if not directory.exists():
        return

    for file_path in sorted(directory.glob(pattern)):
        key = stem_to_key.get(file_path.stem)
        if not key:
            key = alias_to_key.get(stem_identifier(file_path.stem), file_path.stem)
        candidate = candidate_by_stem.get(key)
        if not candidate or (candidate.email and candidate.phone):
            continue

        text = file_path.read_text(encoding="utf-8", errors="ignore")
        if file_path.suffix.lower() == ".html":
            email, phone = extract_contact_details_from_html(text)
        else:
            email, phone = find_contact_details(text)
        if email and not candidate.email:
            candidate.email = email
        if phone and not candidate.phone:
            candidate.phone = phone


def enrich_from_contact_files(
    candidate_by_stem: Dict[str, Candidate],
    stem_to_key: Dict[str, str],
    contact_txt_dir: Path,
    contact_html_dir: Path,
) -> None:
    alias_to_key = build_candidate_aliases(candidate_by_stem, stem_to_key)
    enrich_from_contact_dir(candidate_by_stem, stem_to_key, alias_to_key, contact_txt_dir, "*.txt")
    enrich_from_contact_dir(candidate_by_stem, stem_to_key, alias_to_key, contact_html_dir, "*.html")


def to_record(c: Candidate) -> Dict[str, Optional[str]]:
    return {
        "name": c.name or "Unknown",
        "title": c.title or "Unknown",
        "company": c.company or "Unknown",
        "location": c.location or "Unknown",
        "linkedin_url": c.linkedin_url,
        "email": c.email,
        "phone": c.phone,
        "degree": c.degree or "Unknown",
        "segment_match": c.segment_match,
    }


def records_to_text(records: List[Dict[str, Optional[str]]]) -> str:
    chunks: List[str] = []
    for index, record in enumerate(records, start=1):
        chunks.append(
            "\n".join(
                [
                    f"{index}. {record.get('name') or 'Unknown'}",
                    f"Title: {record.get('title') or 'Unknown'}",
                    f"Company: {record.get('company') or 'Unknown'}",
                    f"Location: {record.get('location') or 'Unknown'}",
                    f"LinkedIn: {record.get('linkedin_url') or 'Unknown'}",
                    f"Email: {record.get('email') or '-'}",
                    f"Phone: {record.get('phone') or '-'}",
                    f"Degree: {record.get('degree') or 'Unknown'}",
                    f"Segment Match: {record.get('segment_match') or '-'}",
                ]
            )
        )
    return "\n\n".join(chunks)


def candidate_text(candidate: Candidate) -> str:
    return build_keyword_text(
        candidate.title,
        candidate.headline,
        candidate.company,
        candidate.current_context,
    ).lower()


def candidate_geo_text(candidate: Candidate) -> str:
    return build_geo_text(candidate.location, candidate.company, candidate.current_context).lower()


def matches_required_keywords(candidate: Candidate, required_keywords: List[str]) -> bool:
    if not required_keywords:
        return True
    hay = candidate_text(candidate)
    hits = sum(1 for keyword in required_keywords if keyword in hay)
    min_hits = min(2, max(1, math.ceil(len(required_keywords) / 2)))
    return hits >= min_hits


def should_keep_candidate(candidate: Candidate) -> bool:
    if not candidate.title or not candidate.linkedin_url:
        return False
    candidate.name = clean_name(candidate.name)
    candidate.company = clean_company(candidate.company)
    candidate.location = clean_location(candidate.location)
    if not candidate.name:
        return False
    if candidate.company and candidate.location and candidate.company.lower() == candidate.location.lower():
        return False
    if candidate.location is None and candidate.company is None:
        return False
    return True


def run_parser(
    segment: str,
    profile_html_dir: Path,
    contact_txt_dir: Path,
    contact_html_dir: Path,
    max_contacts: int,
    score_threshold: int,
    role_patterns: List[str],
) -> List[Dict[str, Optional[str]]]:
    raw_contacts_path = profile_html_dir.parent / "logs" / "contacts_collected.json"
    keywords, geo = segment_tokens(segment)
    role_regex = build_role_regex(role_patterns)
    required_keywords = segment_required_keywords(keywords, role_patterns)
    by_stem: Dict[str, Candidate] = load_raw_contacts(raw_contacts_path, role_regex)
    stem_to_key: Dict[str, str] = {}

    profile_files = sorted(profile_html_dir.glob("*.html"))
    if not profile_files and not by_stem:
        return []

    for file_path in profile_files:
        try:
            candidate = parse_profile_file(file_path, keywords, geo, role_regex)
        except Exception as ex:  # noqa: BLE001
            print(f"[warn] skip broken profile file: {file_path.name} ({ex})")
            continue
        if candidate:
            key = candidate_key(candidate, file_path.stem)
            existing = by_stem.get(key)
            by_stem[key] = merge_candidate(existing, candidate) if existing else candidate
            stem_to_key[file_path.stem] = key

    for candidate in by_stem.values():
        text_for_score = candidate_text(candidate)
        candidate.score, candidate.segment_match = compute_score(
            f"{text_for_score} | {candidate_geo_text(candidate)}",
            candidate.title,
            candidate.linkedin_url,
            keywords,
            geo,
        )

    enrich_from_contact_files(by_stem, stem_to_key, contact_txt_dir, contact_html_dir)

    candidates = [candidate for candidate in by_stem.values() if should_keep_candidate(candidate)]
    filtered = [c for c in candidates if c.score >= score_threshold and matches_required_keywords(c, required_keywords)]
    filtered.sort(key=lambda x: x.score, reverse=True)
    return [to_record(c) for c in filtered[:max_contacts]]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Parse collected LinkedIn profile/contact files into JSON.")
    parser.add_argument("--config", default="", help="Optional path to JSON config file.")
    parser.add_argument("--segment", default="", help='Segment, e.g. "fitness centers Russia".')
    parser.add_argument("--profile-html-dir", default="samples/profiles/html", help="Directory with collected profile HTML.")
    parser.add_argument("--contact-txt-dir", default="samples/profiles/contact/txt", help="Directory with contact-info TXT.")
    parser.add_argument("--contact-html-dir", default="samples/profiles/contact/html", help="Directory with contact-info HTML.")
    parser.add_argument("--max-contacts", type=int, default=50, help="Maximum contacts in output.")
    parser.add_argument("--score-threshold", type=int, default=40, help="High-match threshold.")
    parser.add_argument("--output", default="", help="Optional output JSON file path.")
    parser.add_argument("--text-output", default="results.txt", help="Optional TXT output file path.")
    parser.add_argument("--role-patterns", default="", help="Comma-separated role patterns override.")
    return parser


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    parser = build_parser()
    args = apply_config_overrides(parser, parser.parse_args())
    if not args.segment:
        parser.error("the following arguments are required: --segment")
    records = run_parser(
        segment=args.segment,
        profile_html_dir=Path(args.profile_html_dir),
        contact_txt_dir=Path(args.contact_txt_dir),
        contact_html_dir=Path(args.contact_html_dir),
        max_contacts=args.max_contacts,
        score_threshold=args.score_threshold,
        role_patterns=normalize_string_list(args.role_patterns),
    )
    payload = json.dumps(records, ensure_ascii=False, indent=2)
    text_payload = records_to_text(records)
    if args.output:
        Path(args.output).write_text(payload, encoding="utf-8")
    if args.text_output:
        Path(args.text_output).write_text(text_payload, encoding="utf-8")
    print(payload)


if __name__ == "__main__":
    main()
