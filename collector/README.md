# AI daily brief collector

Daily offline-first collector. The model reads only `data/draft-YYYYMMDD.md`; it should not repeat the full collection in every scheduled run.

## Project ranking sources

Two independent ranking sources are collected, then cross-checked against the GitHub API:

- **Trendshift** (`https://trendshift.io/`): daily rising-star board. Page star totals and daily gains are the site's own claims, not verified. Draft section 2.1.
- **Git Stars** (`https://git-stars.org/en/ranking/newcomers?days=N`): third-party ranking of repositories **created inside** a 7/15/30/60-day window, ordered by the total stars the site read from GitHub Search. The site states it lists at most 100 repositories and caches GitHub Search data for about four hours; its page stars and "updated" dates are its last capture, and the cards carry **no created date** — so creation time and license must come from the GitHub API check. `robots.txt` allows `/` but disallows `/api/`, therefore only the public HTML page is parsed. Draft section 2.3.

AI-looking candidates from both boards share one bounded GitHub API verification pass (draft section 2.4), and every verified entry records which board(s) listed it (`上榜：…`). A `[已报]` flag only means the repository already appeared in an earlier draft or brief; it is a de-duplication hint, not a recommendation.

Git Stars configuration:

```powershell
$env:AI_DAILY_GITSTARS_WINDOWS='7,30'   # windows to fetch: 7, 15, 30 or 60 days
$env:AI_DAILY_GITSTARS_VERIFY='8'       # extra GitHub API checks for Git Stars candidates (0-20)
$env:AI_DAILY_GITSTARS_SHOW='15'        # items per window kept in the draft
```

Or per run: `--gitstars-days 7,30`. Windows outside 7/15/30/60 are ignored with a warning. If this source fails, the draft says so in section 四 and Trendshift remains the primary board.

## Search providers

Providers are independent. A failed, unavailable or unconfigured provider never blocks the others.

Order is controlled by `AI_DAILY_SEARCH_PROVIDERS` (default `feeds,exa`; the others are optional fallbacks you can add explicitly):

- `feeds`: official/RSS, arXiv, Google News RSS, Hacker News Algolia, plus verified extra feeds (Hugging Face Blog, TechCrunch AI, arXiv cs.LG by default). Uses only Python stdlib; `AI_DAILY_EXTRA_FEEDS='Label=URL,https://...'` adds more, `AI_DAILY_HN_ENABLED=0` disables HN.
- `exa`: native Exa `/search` through `exa-py` (installed in the scheduled Python environment; `exa-py 2.31.0` here). Reads `EXA_API_KEY` from the environment, falling back to the private `~/.agent-reach/config.yaml` key. Each query sends `type="auto"`, `contents={"highlights": true}` and an explicit `objective` describing what the brief should rank and extract; no boilerplate domain/date filters. Do not add `startPublishedDate`/`endPublishedDate` for "recent": the collector keeps its own bounded window and marks undated results instead of silently dropping them. See `build-with-exa` (`https://github.com/exa-labs/agent-skills`).
- `reach`: optional fallback via the `agent-reach` CLI on PATH (backend is Exa with the same private key). Requires no Python package. Needs `agent-reach` to resolve from PATH and a normal user profile (it fails with `Could not determine home directory` when HOME/USERPROFILE is stripped). Keep query counts low and do not re-run the collector repeatedly in one sitting.
- `ddgs`: DuckDuckGo aggregation through the optional `ddgs` or `duckduckgo_search` package. `news()` is tried first (dated entries), then `text()`. If absent, it is skipped without affecting the other providers.
  Installed here as `ddgs 9.16.1`. On the plain domestic connection every endpoint times out (`os error 10051`), so it needs the external APN route. Even over APN, `text()` frequently hands back redirect tokens such as `/go/v1/<opaque>` instead of real links; those entries are dropped, and the provider reports failure when nothing usable remains.
- `local`: optional self-hosted search API. Set `AI_DAILY_SEARCH_URL` to the full endpoint. Modes via `AI_DAILY_SEARCH_MODE`:
  - `searcharvester` (default): POST JSON `{query, max_results, search_depth}`.
  - `tavily`: same request shape.
  - `searxng`: GET `?q=...&format=json`.
  - `openserp`: GET `?text=...`.
- `AI_DAILY_EXA_ENABLED` defaults to `1`; set it to `0` to disable the native `exa` provider.

`AI_DAILY_SEARCH_TIMEOUT` controls the local provider timeout (default 10 seconds).

## Named model launch coverage

Generic "AI news" queries missed named model launches such as OpenAI's GPT-Ada (12-21 UTC): it appeared in the raw Exa results, but 8 arXiv items from `feeds` filled the hard `[:12]` news slice before it. The collector now uses eleven query+objective pairs (`NEWS_QUERIES` in `collect.py`): general EN/ZH news, named-model-launch EN/ZH, a release-calendar cross-check, plus dedicated funding/M&A, policy/regulation, open-source releases, benchmark/breakthrough and Chinese industry queries. Exa has `highlights` and an explicit `objective`; `AI_DAILY_EXA_LIMIT` defaults to `20` (was `8`). Google News RSS uses six feed-enabled queries and backs off after repeated HTTP 429 responses.

News is no longer truncated by a single flat `[:12]`: `rank_news_for_draft` assigns every in-window item to a `model` / `official` / `media` tier and applies per-tier quotas (`NEWS_TIER_LIMITS = 6/8/8`). Draft section `〇` extracts distinct named model/version events into a table (`模型 | 厂商 | 日期 | 开放范围 | 去重状态 | 来源 | 链接`), with launch verbs + model-family patterns and a limited-access detector (invitation-only / enterprise-gated / 邀请制). arXiv papers are excluded from launch detection. Model events are deduplicated by `(vendor, model)` in `seen.json:model_events` rather than by URL; `--mark "model:OpenAI/GPT-Ada"` records a model manually, and `[升级补报]` marks a previously seen URL whose model launch was never broken out. Model calendars/trackers and Google News aggregator links are labelled `原文待核实` and ranked below first-party vendor pages.

Optional: `AI_DAILY_MODEL_CALENDAR_FEEDS` accepts comma-separated RSS/Atom URLs for model release calendars; `AI_DAILY_FEED_LIMIT` controls entries per feed (default `8`).

## High-impact Top 10 and key technology developments

Goal: broad recall first, then one ranked Top 10 plus horizontal technology themes.

- `build_impact_clusters` clusters in-window items by `(vendor, model)` event key or title-token Jaccard ≥ 0.55 within 48h; multiple reports of one event become `corroborating_sources` rather than separate slots.
- `score_cluster` produces `impact_score` and `score_breakdown`: first-party official +30, named model launch +25, technical breakthrough +15, distinct-domain corroboration +6/domain (max +18), industry impact +10, recency ≤24h +8 / ≤48h +4; aggregator/calendar/community −20, single unverified media source −10. Capped 0–100. This is a triage aid, not a fact claim: vendor/author numbers still need `--厂商口径/作者口径` labels.
- `select_top_and_themes` applies diversity quotas (`TOP_CATEGORY_QUOTAS = model 3 / tech 3 / product 2 / industry 2`) in score order, then fills remaining slots by score; `AI_DAILY_TOP_N` defaults to `10`. Draft `〇.1` is the ranked Top 10; `〇.2` clusters `TECH_THEMES` (architecture/inference, agents, training/alignment, multimodal, evaluation/verifiability, long context, on-device) into key technology developments; section `四` reports the `raw_seen → url_deduped → in_window → clusters → top` funnel and any score ≥45 entries that missed the cut.
- `developer_impact` adds a rule-based developer lens to each Top 10 item (`dev_impact`: degree 高/中/低, dimensions such as 模型能力 / 工具链/开源 / 成本定价 / 合规政策 / 生态就业 / 前沿研究, a one-line takeaway, and a suggested action). Draft `〇.3` renders this as a quick-read summary with an overall overview line; it is a triage aid generated from category/keywords/score, not a judgement to override official text.
- `collect_reading_bodies` + `build_reading_section` add a close-reading view: for each Top-N item, fetch the original page body (stdlib HTML parser, Hacker News Algolia for HN threads, `r.jina.ai` as a weak fallback), then render `〇.4` with **详情 followed by 主体摘要** (extracted body excerpt, capped by `AI_DAILY_READING_CHARS`, default 1200). A standalone `data/reading-YYYYMMDD.md` is written with the same sections so the user can read it directly when they want to 精读. Body extraction is fully isolated (3 workers, `AI_DAILY_READING_TIMEOUT` default 10s per attempt): Cloudflare/JS challenges, paywalls, and empty shells are reported as `正文不可访问 … 待核实` rather than inventing a summary. Set `AI_DAILY_READING_ENABLED=0` to skip it. This is an extractive aid, not an independent fact check — vendor/author numbers still need 口径 labels.

## Extraction

`AI_DAILY_EXTRACT_ENABLED` defaults to `1`. Extraction is best-effort and cannot fail collection: it tries `trafilatura` if installed, then `r.jina.ai`. Set it to `0` for a faster, snippet-only run.

## Running

```powershell
# Python 3.10+, standard library only. Runs out of the box on the `feeds`
# provider; `pip install exa-py` + EXA_API_KEY additionally enables `exa`.
python collect.py --days 3 --min-stars 100
```

Without `EXA_API_KEY` (or a key in `~/.agent-reach/config.yaml`) the `exa` provider reports `EXA_API_KEY not set` and the run continues on `feeds` alone — every provider is independent and weakly depended. `seen.json` ships with this repository, so cross-day `[已报]` de-duplication works from the first run.

Add `--scratch` to write `scratch-draft-YYYYMMDD.md` / `scratch-brief-YYYYMMDD.json` and leave [seen.json](seen.json) untouched. Use it whenever you are testing the collector rather than producing the day's brief — a normal run marks everything it surfaces as already reported, which silently suppresses those items from the next real brief.

A run only auto-records what it independently verified through the GitHub API (`2.4`) plus AI-tagged new repos from GitHub search, so anything you mention from `2.1` / `2.3` alone, or from your own follow-up reading, is missing from the ledger and will resurface tomorrow with no `[已报]` hint. After writing the brief, record those yourself:

```powershell
python collect.py --mark "owner/repo, https://example.com/post, model:OpenAI/GPT-Ada"
```

`--mark` appends `owner/repo` entries (lower-cased) to `repos`, URLs to `urls`, and `model:Vendor/ModelName` keys to `model_events`, skips duplicates, and exits without collecting. `[已报]` in a draft means "this appeared in an earlier draft", not "the user was told about it" — decide from your own record of what was actually delivered.

Useful configuration:

```powershell
$env:AI_DAILY_SEARCH_PROVIDERS='feeds,exa'
$env:AI_DAILY_SEARCH_URL='http://127.0.0.1:8000/search'
$env:AI_DAILY_SEARCH_MODE='searcharvester'
$env:AI_DAILY_EXA_ENABLED='0'   # disable native Exa if desired
$env:AI_DAILY_EXTRACT_ENABLED='0'
$env:AI_DAILY_EXA_LIMIT='20'
$env:AI_DAILY_FEED_LIMIT='8'
$env:AI_DAILY_TOP_N='10'
$env:AI_DAILY_EXTRA_FEEDS='My Blog=https://example.com/feed.xml'
$env:AI_DAILY_HN_ENABLED='1'
$env:AI_DAILY_MODEL_CALENDAR_FEEDS='https://example.com/model-releases.rss'
$env:AI_DAILY_READING_ENABLED='1'
$env:AI_DAILY_READING_TIMEOUT='10'
$env:AI_DAILY_READING_CHARS='1200'
$env:AI_DAILY_GITSTARS_WINDOWS='7,30'
```

The draft records which providers actually succeeded and which were skipped/failed. `exa` and `reach` results come from Exa and must be labelled as aggregator/search-derived until the primary source is opened. The private key is stored in the Windows user environment variable `EXA_API_KEY` (and in `~/.agent-reach/config.yaml` for the CLI), never in the project files.

If this project later exposes Exa search as a tool to an LLM, use `exa.openai.web_search()` / `exa.anthropic.web_search()` (or an equivalent tool definition requiring both `query` and `objective`), return `highlights` rather than full `text`, and add this sentence to the agent's system prompt:

```text
Call web_search before answering unless you're certain the answer can't have changed since your training cutoff.
```

## Network notes (China mainland)

On a plain domestic connection these frequently fail: `api.github.com` intermittently (`RemoteDisconnected`), `raw.githubusercontent.com` (`WinError 10054`), `r.jina.ai`, Google News RSS, and all `ddgs` endpoints. `trendshift.io` and the official blogs usually still work. With an external proxy/APN route, all of them respond in 1–3 seconds, so verification of README/license/star counts becomes reliable. The collector degrades instead of failing: every unreachable source is reported in draft section 四.
