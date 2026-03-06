# LinkedIn Collector + Parser

This project collects LinkedIn pages and parses contacts.

Collector saves:
- HTML
- plain text (`body.innerText`)
- full-page screenshots

Parser reads collected files and builds JSON contacts.

## 1) Setup

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium firefox webkit
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium firefox webkit
```

## 2) Prepare URLs

### macOS / Linux

```bash
cp urls.example.txt urls.txt
```

### Windows (PowerShell)

```powershell
Copy-Item urls.example.txt urls.txt
```

Put one URL per line in `urls.txt`.

## 3) Run Collector

By default, `collector.py` auto-detects your system default browser and uses it when possible.
If it cannot detect an executable, it falls back to a Playwright bundled browser.

### Option A: collect from LinkedIn search URL

```bash
python collector.py \
  --search-url "https://www.linkedin.com/search/results/people/?keywords=Founder%20fitness%20club" \
  --search-pages 10 \
  --collect-profiles \
  --collect-contact-info \
  --profiles-limit 100 \
  --output-dir samples
```

### Option B: collect from `urls.txt`

```bash
python collector.py \
  --urls-file urls.txt \
  --collect-profiles \
  --collect-contact-info \
  --output-dir samples
```

Notes:
- Browser opens in non-headless mode by default.
- Log in to LinkedIn manually, then return to terminal and press Enter.
- In `--search-url` mode, pages are generated automatically as `page=1..N`.

## 4) Run Parser

```bash
python parser.py \
  --segment "fitness centers Russia" \
  --profile-html-dir samples/profiles/html \
  --contact-txt-dir samples/profiles/contact/txt \
  --contact-html-dir samples/profiles/contact/html \
  --max-contacts 50 \
  --score-threshold 40 \
  --output contacts.json
```

Parser prints JSON to console and writes to `contacts.json` when `--output` is provided.

## 5) Full Pipeline (copy/paste)

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium firefox webkit
cp urls.example.txt urls.txt
python collector.py --urls-file urls.txt --collect-profiles --collect-contact-info --output-dir samples
python parser.py --segment "fitness centers Russia" --profile-html-dir samples/profiles/html --contact-txt-dir samples/profiles/contact/txt --contact-html-dir samples/profiles/contact/html --max-contacts 50 --score-threshold 40 --output contacts.json
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium firefox webkit
Copy-Item urls.example.txt urls.txt
python collector.py --urls-file urls.txt --collect-profiles --collect-contact-info --output-dir samples
python parser.py --segment "fitness centers Russia" --profile-html-dir samples/profiles/html --contact-txt-dir samples/profiles/contact/txt --contact-html-dir samples/profiles/contact/html --max-contacts 50 --score-threshold 40 --output contacts.json
```

## 6) Output Structure

```text
samples/
  html/
  txt/
  screenshots/
  logs/
    collect_report.json
    found_profile_urls.txt
  profiles/
    html/
    txt/
    screenshots/
    contact/
      html/
      txt/
      screenshots/
    logs/
      profiles_collect_report.json
      contacts_collected.json
```

## 7) Output JSON Fields

- `name`
- `title`
- `company`
- `location`
- `linkedin_url`
- `email` (`null` if not found)
- `phone` (`null` if not found)
- `degree`
- `segment_match`

## Notes

- Use moderate delays to reduce risk of temporary blocks.
- Do not attempt to bypass captchas or platform protections.
- Collect and process data according to local laws and platform terms.
