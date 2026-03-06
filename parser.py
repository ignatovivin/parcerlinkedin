import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from bs4 import BeautifulSoup


ROLE_PATTERNS = [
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
    r"\b(" + "|".join(re.escape(item) for item in sorted(ROLE_PATTERNS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_REGEX = re.compile(r"(?:\+?\d[\d\-\s()]{7,}\d)")
LOCATION_HINT_REGEX = re.compile(
    r"(россия|москва|санкт[- ]петербург|область|russia|moscow|saint petersburg|kazan|казань|екатеринбург)",
    re.IGNORECASE,
)
URL_REGEX = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+", re.IGNORECASE)


@dataclass
class Candidate:
    name: Optional[str]
    title: Optional[str]
    company: Optional[str]
    location: Optional[str]
    linkedin_url: Optional[str]
    email: Optional[str]
    phone: Optional[str]
    degree: Optional[str]
    score: int
    segment_match: str


def normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    clean = url.strip().split("?")[0].split("#")[0].rstrip("/")
    if clean.startswith("/in/"):
        clean = "https://www.linkedin.com" + clean
    if "linkedin.com/in/" not in clean.lower():
        return None
    return clean


def extract_title(text: str) -> Optional[str]:
    m = ROLE_REGEX.search(text or "")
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
        score += 50
        reasons.append("role_match")
    key_hits = sorted({k for k in keywords if k in hay})
    if key_hits:
        score += min(30, 15 * len(key_hits))
        reasons.append("segment_keywords:" + ",".join(key_hits[:3]))
    geo_hits = sorted({g for g in geo if g in hay})
    if geo_hits:
        score += 20
        reasons.append("geo_match:" + ",".join(geo_hits[:2]))
    if linkedin_url:
        score += 10
        reasons.append("linkedin_profile")
    if not reasons:
        reasons.append("weak_match")
    return score, "; ".join(reasons)


def parse_profile_file(path: Path, keywords: List[str], geo: List[str]) -> Optional[Candidate]:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    soup = BeautifulSoup(raw, "html.parser")
    body_text = normalize_whitespace(soup.get_text(" ", strip=True))

    canonical = soup.find("link", rel=lambda x: x and "canonical" in str(x).lower())
    og_url = soup.find("meta", property="og:url")
    url = None
    if canonical and canonical.get("href"):
        url = normalize_url(canonical.get("href"))
    if not url and og_url and og_url.get("content"):
        url = normalize_url(og_url.get("content"))
    if not url:
        m = URL_REGEX.search(raw)
        url = normalize_url(m.group(0)) if m else None

    title_tag = normalize_whitespace(soup.title.get_text(" ", strip=True)) if soup.title else ""
    h1 = soup.find("h1")
    name = normalize_whitespace(h1.get_text(" ", strip=True)) if h1 else None
    if not name and title_tag:
        name = re.split(r"\s+\|\s+LinkedIn", title_tag, maxsplit=1)[0].strip(" -")
        if len(name.split()) > 6:
            name = None

    text_for_extract = " | ".join([title_tag, body_text[:4000]])
    role = extract_title(text_for_extract)
    if not role:
        return None

    company = extract_company(text_for_extract, role)
    location = None
    for part in re.split(r"[|;,]", text_for_extract):
        p = normalize_whitespace(part)
        if LOCATION_HINT_REGEX.search(p):
            location = p
            break

    score, reason = compute_score(text_for_extract, role, url, keywords, geo)
    return Candidate(
        name=name,
        title=role,
        company=company,
        location=location,
        linkedin_url=url,
        email=None,
        phone=None,
        degree="Unknown",
        score=score,
        segment_match=reason,
    )


def enrich_from_contact_files(candidate_by_stem: Dict[str, Candidate], contact_txt_dir: Path, contact_html_dir: Path) -> None:
    if contact_txt_dir.exists():
        for txt_file in sorted(contact_txt_dir.glob("*.txt")):
            stem = txt_file.stem
            c = candidate_by_stem.get(stem)
            if not c:
                continue
            text = txt_file.read_text(encoding="utf-8", errors="ignore")
            email = EMAIL_REGEX.search(text)
            phone = PHONE_REGEX.search(text)
            if email:
                c.email = email.group(0)
            if phone:
                c.phone = normalize_whitespace(phone.group(0))

    if contact_html_dir.exists():
        for html_file in sorted(contact_html_dir.glob("*.html")):
            stem = html_file.stem
            c = candidate_by_stem.get(stem)
            if not c or (c.email and c.phone):
                continue
            text = html_file.read_text(encoding="utf-8", errors="ignore")
            if not c.email:
                email = EMAIL_REGEX.search(text)
                if email:
                    c.email = email.group(0)
            if not c.phone:
                phone = PHONE_REGEX.search(text)
                if phone:
                    c.phone = normalize_whitespace(phone.group(0))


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


def run_parser(
    segment: str,
    profile_html_dir: Path,
    contact_txt_dir: Path,
    contact_html_dir: Path,
    max_contacts: int,
    score_threshold: int,
) -> List[Dict[str, Optional[str]]]:
    profile_files = sorted(profile_html_dir.glob("*.html"))
    if not profile_files:
        return []

    keywords, geo = segment_tokens(segment)
    by_stem: Dict[str, Candidate] = {}

    for file_path in profile_files:
        try:
            candidate = parse_profile_file(file_path, keywords, geo)
        except Exception as ex:  # noqa: BLE001
            print(f"[warn] skip broken profile file: {file_path.name} ({ex})")
            continue
        if candidate:
            by_stem[file_path.stem] = candidate

    enrich_from_contact_files(by_stem, contact_txt_dir, contact_html_dir)

    candidates = list(by_stem.values())
    filtered = [c for c in candidates if c.score >= score_threshold]
    filtered.sort(key=lambda x: x.score, reverse=True)
    return [to_record(c) for c in filtered[:max_contacts]]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Parse collected LinkedIn profile/contact files into JSON.")
    parser.add_argument("--segment", required=True, help='Segment, e.g. "fitness centers Russia".')
    parser.add_argument("--profile-html-dir", default="samples/profiles/html", help="Directory with collected profile HTML.")
    parser.add_argument("--contact-txt-dir", default="samples/profiles/contact/txt", help="Directory with contact-info TXT.")
    parser.add_argument("--contact-html-dir", default="samples/profiles/contact/html", help="Directory with contact-info HTML.")
    parser.add_argument("--max-contacts", type=int, default=50, help="Maximum contacts in output.")
    parser.add_argument("--score-threshold", type=int, default=40, help="High-match threshold.")
    parser.add_argument("--output", default="", help="Optional output JSON file path.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    records = run_parser(
        segment=args.segment,
        profile_html_dir=Path(args.profile_html_dir),
        contact_txt_dir=Path(args.contact_txt_dir),
        contact_html_dir=Path(args.contact_html_dir),
        max_contacts=args.max_contacts,
        score_threshold=args.score_threshold,
    )
    payload = json.dumps(records, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(payload, encoding="utf-8")
    print(payload)


if __name__ == "__main__":
    main()
