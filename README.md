# LinkedIn Collector + Parser

This project collects LinkedIn pages and parses contacts.

Collector saves:
- HTML
- plain text (`body.innerText`)
- full-page screenshots

Parser reads collected files and builds JSON contacts.

## Structure

- `src/` - Python scripts
- `config/` - search config and input URLs
- `samples/` - collected artifacts
- `run_collector.bat` - one-click Windows collector start
- `run_collector.sh` - one-click macOS / Linux collector start
- `run_pipeline.bat` - one-click Windows collector + parser
- `run_pipeline.sh` - one-click macOS / Linux collector + parser
- `run.command` - macOS double-click full pipeline start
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
cp config/urls.example.txt config/urls.txt
```

### Windows (PowerShell)

```powershell
Copy-Item config\urls.example.txt config\urls.txt
```

Put one URL per line in `config/urls.txt`.

## 3) Run Collector

By default, `collector.py` auto-detects your system default browser and uses it when possible.
If it cannot detect an executable, it falls back to a Playwright bundled browser.

### Option A: collect from LinkedIn search URL

```bash
python src/collector.py \
python src/collector.py \
  --search-url "https://www.linkedin.com/search/results/people/?keywords=Founder%20fitness%20club" \
  --search-pages 10 \
  --collect-profiles \
  --collect-contact-info \
  --profiles-limit 100 \
  --output-dir samples
```

### Option A1: one-click Windows collector start

Edit `config/collector_config.json` and `config/parser_config.json`, then run:

```bat
run_collector.bat
```

### Option A2: one-click macOS / Linux collector start

Edit `config/collector_config.json` and `config/parser_config.json`, then run:

```bash
chmod +x run_collector.sh
./run_collector.sh
```

### Option A3: one-click Windows full pipeline

```bat
run_pipeline.bat
```

### Option A4: one-click macOS / Linux full pipeline

```bash
chmod +x run_pipeline.sh
./run_pipeline.sh
```

### Option A5: macOS Finder double-click start

```bash
chmod +x run.command
```

Then run `run.command` from Finder.

Main fields in `config/collector_config.json`:
- `search_url`
- `search_pages`
- `role_patterns`
- `user_data_dir`
- `profiles_limit`
- `output_dir`

Main fields in `config/parser_config.json`:
- `segment`
- `role_patterns`
- `max_contacts`
- `score_threshold`
- `output`
- `text_output`

### Option B: collect from `urls.txt`

```bash
python src/collector.py \
  --urls-file config/urls.txt \
  --collect-profiles \
  --collect-contact-info \
  --output-dir samples
```

Notes:
- Browser opens in non-headless mode by default.
- Browser now uses a persistent profile directory, so the LinkedIn session can be reused between runs.
- Log in to LinkedIn manually on the first run, then return to terminal and press Enter.
- In `--search-url` mode, pages are generated automatically as `page=1..N`.
- Profile collection and contact-info collection are always enabled.

## 4) Run Parser

```bash
python src/parser.py \
python src/parser.py \
  --segment "fitness centers Russia" \
  --profile-html-dir samples/profiles/html \
  --contact-txt-dir samples/profiles/contact/txt \
  --contact-html-dir samples/profiles/contact/html \
  --max-contacts 50 \
  --score-threshold 40 \
  --output contacts.json
```

Parser prints JSON to console and writes to `contacts.json` when `--output` is provided.
Use `run_collector.bat` / `run_collector.sh` for collector-only start.
Use `run_pipeline.bat` / `run_pipeline.sh` for collector + parser in one command.

## 5) Full Pipeline (copy/paste)

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium firefox webkit
cp config/urls.example.txt config/urls.txt
python src/collector.py --urls-file config/urls.txt --collect-profiles --collect-contact-info --output-dir samples
python src/parser.py --segment "fitness centers Russia" --profile-html-dir samples/profiles/html --contact-txt-dir samples/profiles/contact/txt --contact-html-dir samples/profiles/contact/html --max-contacts 50 --score-threshold 40 --output contacts.json
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium firefox webkit
Copy-Item config\urls.example.txt config\urls.txt
python src/collector.py --urls-file config/urls.txt --collect-profiles --collect-contact-info --output-dir samples
python src/parser.py --segment "fitness centers Russia" --profile-html-dir samples/profiles/html --contact-txt-dir samples/profiles/contact/txt --contact-html-dir samples/profiles/contact/html --max-contacts 50 --score-threshold 40 --output contacts.json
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
