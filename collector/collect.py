#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI daily brief collector.

Runs the deterministic parts of the daily AI brief: Trendshift snapshot,
Git Stars newcomers ranking, GitHub verification, new-repo search, and
candidate news/concept discovery via Exa (`/search`) and RSS feeds. It writes a compact JSON
data file and a Chinese Markdown draft, so the LLM only needs to read the
draft and lightly polish it.

Only `exa-py` is needed for the native Exa provider; every other source uses
the Python standard library.
"""

from __future__ import annotations

import argparse
import html as html_mod
from html.parser import HTMLParser
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

TZ = timezone(timedelta(hours=8))
BASE = Path(__file__).resolve().parent

# Windows consoles default to a legacy codepage; never crash on printing
# unencodable characters from fetched content (keep the codepage, replace).
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass
DATA_DIR = BASE / "data"
SEEN_FILE = BASE / "seen.json"

TRENDSHIFT_URL = "https://trendshift.io/"
GITHUB_API = "https://api.github.com"

# Git Stars newcomers ranking (https://git-stars.org) — a third-party site,
# not GitHub official. Its robots.txt allows "/" but disallows "/api/", so
# only the public HTML ranking page is fetched and parsed here.
GITSTARS_BASE = "https://git-stars.org/en/ranking/newcomers"
GITSTARS_CARD_ATTR = (
    "bg-white border border-gray-200 rounded-xl p-5 hover:shadow-md transition-shadow"
)
GITSTARS_WINDOWS_ALLOWED = (7, 15, 30, 60)
_gitstars_windows_raw = os.environ.get("AI_DAILY_GITSTARS_WINDOWS", "7,30")
GITSTARS_WINDOWS = [
    int(x) for x in re.split(r"[,\s]+", _gitstars_windows_raw.strip())
    if x.strip().isdigit()
] or [7, 30]
try:
    GITSTARS_VERIFY_LIMIT = max(0, min(20, int(os.environ.get("AI_DAILY_GITSTARS_VERIFY", "8"))))
except ValueError:
    GITSTARS_VERIFY_LIMIT = 8
try:
    GITSTARS_SHOW_LIMIT = max(1, min(40, int(os.environ.get("AI_DAILY_GITSTARS_SHOW", "15"))))
except ValueError:
    GITSTARS_SHOW_LIMIT = 15

# Search providers are independent and fail soft. Configure through env vars
# so the scheduled run never needs a particular provider to be installed.
DEFAULT_SEARCH_PROVIDERS = os.environ.get(
    "AI_DAILY_SEARCH_PROVIDERS", "feeds,exa"
)
LOCAL_SEARCH_URL = os.environ.get("AI_DAILY_SEARCH_URL", "")
LOCAL_SEARCH_MODE = os.environ.get("AI_DAILY_SEARCH_MODE", "searcharvester")
try:
    LOCAL_SEARCH_TIMEOUT = max(1, min(60, int(os.environ.get("AI_DAILY_SEARCH_TIMEOUT", "10"))))
except ValueError:
    LOCAL_SEARCH_TIMEOUT = 10
EXA_ENABLED = os.environ.get("AI_DAILY_EXA_ENABLED", "1") == "1"
EXTRACT_ENABLED = os.environ.get("AI_DAILY_EXTRACT_ENABLED", "1") == "1"
READING_ENABLED = os.environ.get("AI_DAILY_READING_ENABLED", "1") == "1"
try:
    READING_TIMEOUT = max(3, min(20, int(os.environ.get("AI_DAILY_READING_TIMEOUT", "10"))))
except ValueError:
    READING_TIMEOUT = 10
try:
    READING_MAX_CHARS = max(300, min(3000, int(os.environ.get("AI_DAILY_READING_CHARS", "1200"))))
except ValueError:
    READING_MAX_CHARS = 1200
READING_WORKERS = 3

# Previously recommended in this session. Used only to avoid repeating
# recommendations; already-reported items still appear in the snapshot.
SEED_SEEN_REPOS = {
    "ofintech/ofintech-dask", "getbusbar/busbar", "maximhq/bifrost",
    "erkamyaman/rust-anything", "sybil-solutions/inference-optimisation-skill",
    "haziqahmedqasmi/peakcut", "agentic-intelligence-lab/cleanrua",
    "immortal-protocols/lastbook", "nexu-io/openmotion",
    "elementalsouls/claude-bughunter", "ink-q/agy-fast",
    "bookwjitchieni1986/blender-ai-mcp-addon", "iamajmeena/neonclipping",
    "rustrak/rustrak", "pingdotgg/t3code", "el4cteo/fast-anything",
    "sybil-solutions/skill-distill", "w01fb0ss/pibot", "baidu/unlimited-ocr",
    "pierridotite/mobile-agent-testers", "erkamyaman/safe-anything",
    "albert-weasker/niubigeo", "jaredfreellm/freellm_install",
    "xerj-org/xerj", "bojieli/ai-agent-book", "danielwh2/sprite-stacking",
    "threatdefence/agentic-attack-detections", "mattpocock/skills",
    "contentskills", "ephyra", "mouse-mcp", "mroffice",
    "shirudo-dev/shirudo", "anthropics/formal-math",
    "deterministic-machines/deslop-please", "developing-gamer/agent-sim",
    "google-gemini/gemini-api-cli", "grape-dev/grape",
    "atomicbot-ai/atomic-engine", "xikhar/papercraft", "hkuds/cli-anything",
    "alesha-pro/llm.asm", "erkamyaman/rea-games", "moh4696/inkworks-skill",
    "opensetlabs/openset-llm", "magnitudedev/magnitude",
    "folkbench/folkbench", "csjianyang/industrial-coder",
}

AI_KEYWORDS = [
    "ai", "agent", "llm", "model", "gpt", "inference", "mcp", "skill",
    "rag", "multimodal", "diffusion", "transformer", "embedding", "ocr",
    "prompt", "claude", "coding", "robot", "video editing", "voice",
    "world model", "search engine", "knowledge base", "workflow",
]
NON_AI_HINTS = [
    "gta", "xbox", "emulator", "cheat", "crack", "mod trainer", "portwatch",
    "game port", "recompiler", "fortnite", "valorant", "apexleg", "overlays",
    "item duplication", "fps booster", "switch nsp", "ps5", "piracy",
]

try:
    EXA_LIMIT = max(1, min(30, int(os.environ.get("AI_DAILY_EXA_LIMIT", "20"))))
except ValueError:
    EXA_LIMIT = 20
try:
    FEED_PER_QUERY_LIMIT = max(1, min(20, int(os.environ.get("AI_DAILY_FEED_LIMIT", "8"))))
except ValueError:
    FEED_PER_QUERY_LIMIT = 8
try:
    TOP_N = max(1, min(20, int(os.environ.get("AI_DAILY_TOP_N", "10"))))
except ValueError:
    TOP_N = 10
# Per-tier caps for the news section of the draft: named model launches are
# never pushed out of the window by a burst of arXiv preprints or blog posts.
NEWS_TIER_LIMITS = {"model": 6, "official": 8, "media": 8}
MODEL_CALENDAR_FEEDS = [
    x.strip() for x in os.environ.get("AI_DAILY_MODEL_CALENDAR_FEEDS", "").split(",")
    if x.strip()
]
EXTRA_FEEDS_DEFAULT = [
    ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml"),
    ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("arXiv cs.LG", "https://export.arxiv.org/api/query?search_query=cat:cs.LG&sortBy=submittedDate&sortOrder=descending&max_results=8"),
]
EXTRA_FEEDS_ENV = []
for _entry in os.environ.get("AI_DAILY_EXTRA_FEEDS", "").split(","):
    if not _entry.strip():
        continue
    if "=" in _entry:
        _label, _url = _entry.split("=", 1)
        EXTRA_FEEDS_ENV.append((_label.strip() or "Extra Feed", _url.strip()))
    else:
        EXTRA_FEEDS_ENV.append(("Extra Feed", _entry.strip()))
HN_ALGOLIA_ENABLED = os.environ.get("AI_DAILY_HN_ENABLED", "1") != "0"

TOP_CATEGORY_QUOTAS = {"model": 3, "tech": 3, "product": 2, "industry": 2}
AI_RELEVANCE_RE = re.compile(
    r"\b(ai|artificial intelligence|llm|large language model|gpt|chatgpt|claude|gemini|"
    r"deepseek|qwen|llama|mistral|grok|model|agent|generative|diffusion|transformer|"
    r"machine learning|neural|inference|training|benchmark|openai|anthropic|huggingface|"
    r"nvidia|gpu|robot|autonomous)\b|"
    r"人工智能|大模型|模型|智能体|算力|芯片|机器人|生成式|训练|推理|开源模型",
    re.I,
)
TECH_BREAKTHROUGH_RE = re.compile(
    r"\b(state of the art|sota|breakthrough|outperform|beats?|record|first to|"
    r"novel architecture|new architecture|verifiable|formal verification|"
    r"inference speed|training efficiency|open[- ]weights|open[- ]source model|"
    r"benchmark|arxiv)\b|刷新|突破|开源权重|首次|领先|基准",
    re.I,
)
INDUSTRY_IMPACT_RE = re.compile(
    r"\b(raises?|funding|series [a-e]|valuation|acqui(?:re|sition)|merger|"
    r"regulation|policy|executive order|eu ai act|lawsuit|copyright|"
    r"partnership|deploys?|adopts?|enterprise|government)\b|"
    r"融资|估值|收购|并购|监管|政策|法案|诉讼|版权|合作|部署|中标",
    re.I,
)
PRODUCT_RELEASE_RE = re.compile(
    r"\b(open[- ]source|releases?|launches?|introduces?|tool|agent|framework|"
    r"sdk|api|cli|github|extension|plugin|app)\b|开源|发布|推出|工具|框架|智能体|插件",
    re.I,
)
STORY_STOPWORDS = set(
    "the a an of and or to in on for with at by from is are as it its this that new ai "
    "model models release releases launch launches announcing announced december 2026 "
    "says said after says how why what your our their".split()
)
TECH_THEMES = [
    ("架构与推理效率", r"MoE|mixture[- ]of[- ]experts|quantiz|speculative|distill|attention|KV cache|inference|sparse|推理加速|量化|蒸馏|稀疏"),
    ("Agent 与工具使用", r"agent|tool[- ]use|MCP|workflow|computer use|coding agent|智能体|工具调用"),
    ("训练与对齐", r"RLHF|RLVR|reinforcement|post[- ]training|alignment|对齐|强化学习|后训练"),
    ("多模态与世界模型", r"multimodal|video|world model|vision|3D|speech|多模态|视频生成|世界模型|语音"),
    ("评测与可验证性", r"benchmark|SWE-bench|verif|evaluation|评测|基准|可验证"),
    ("长上下文与记忆", r"long[- ]context|memory|context window|长上下文|记忆"),
    ("端侧与本地部署", r"on[- ]device|local|edge|CPU|端侧|本地部署|离线"),
]

MODEL_LAUNCH_RE = re.compile(
    r"\b(introduc(?:e|es|ing|ed)|unveil(?:s|ed|ing)?|announc(?:e|es|ed|ing)|"
    r"launch(?:es|ed|ing)?|releas(?:e|es|ed|ing)|debut(?:s|ed|ing)?|"
    r"first model|new frontier model|now available|open[- ]source(?:s|ed|ing)?|"
    r"powered by|upgraded to|gets smarter with)\b|"
    r"发布|推出|上线|开源|亮相|首次开放",
    re.I,
)
MODEL_FAMILY_RE = re.compile(
    r"\b(GPT(?:-[A-Za-z0-9.]+)?|o[134](?:-[A-Za-z0-9.]+)?|"
    r"Claude(?: (?:Opus|Sonnet|Haiku|[0-9][A-Za-z0-9.-]*))?|"
    r"Gemini(?: [0-9][A-Za-z0-9.-]*)?|"
    r"Gemma(?: ?[0-9.]+(?:-[A-Za-z0-9.]+)?)?|"
    r"Llama(?: ?[0-9.]+(?:-[A-Za-z0-9.]+)?)?|"
    r"Qwen(?:[0-9.]+(?:-[A-Za-z0-9.]+)?)?|"
    r"DeepSeek(?:-[A-Za-z0-9.]+)?|Mistral(?: [0-9][A-Za-z0-9.-]*)?|"
    r"Grok(?: ?[0-9.]+)?|Nemotron(?:-[A-Za-z0-9.]+)?|"
    r"Olmo(?:-[A-Za-z0-9.]+)?|SenseNova(?:-[A-Za-z0-9.]+)?|"
    r"FineRich(?:-[0-9]+B)?|Sora(?: ?[0-9.]+)?|Whisper)\b",
    re.I,
)
GENERIC_MODEL_RE = re.compile(r"\b([A-Z][A-Za-z0-9]{1,18}(?:-[A-Za-z0-9.]+){1,3})\b")
LIMITED_ACCESS_RE = re.compile(
    r"\b(invitation[- ]only|early access|select(?:ed)? (?:firms|customers|users|partners)|"
    r"enterprise[- ]gated|limited (?:release|access|preview)|Voyager|waitlist)\b|"
    r"邀请制|限量|仅向|部分企业|研究机构开放|提前体验",
    re.I,
)
MODEL_NON_NAME_SUFFIXES = ("blog", "news", "report", "update", "release", "day", "tool", "guide", "world", "software")
COMPARISON_RE = re.compile(
    r"(反超|超越|对标|比肩|不及|落后|vs\.?|versus|beats?|outperform|than|compared to|rival)",
    re.I,
)
MODEL_BAD_TAIL_WORDS = {"ai", "labs", "model", "models", "research", "inc", "llc", "platform", "series"}
BARE_MODEL_FAMILIES = {"gpt", "claude", "gemini", "gemma", "llama", "qwen",
                       "deepseek", "mistral", "grok", "nemotron", "olmo",
                       "sensenova", "sora", "whisper", "finelich"}
CALENDAR_SOURCE_HINTS = ("calendar", "tracker", "timeline", "llmlineage")
PRIMARY_VENDOR_DOMAINS = (
    "openai.com", "anthropic.com", "claude.com", "deepmind.google",
    "research.google", "blog.google", "deepseek.com", "x.ai", "mistral.ai",
    "alibabacloud.com", "qwenlm.github.io", "moonshot.cn", "zhipuai.cn",
)
VENDOR_BY_DOMAIN = (
    ("openai.com", "OpenAI"), ("anthropic.com", "Anthropic"), ("claude.com", "Anthropic"),
    ("deepmind.google", "Google DeepMind"), ("research.google", "Google Research"),
    ("blog.google", "Google"), ("x.ai", "xAI"), ("mistral.ai", "Mistral AI"),
    ("meta.com", "Meta"), ("ai.meta.com", "Meta"), ("deepseek.com", "DeepSeek"),
    ("qwenlm.github.io", "阿里巴巴"), ("alibabacloud.com", "阿里巴巴"),
    ("moonshot.cn", "月之暗面"), ("zhipuai.cn", "智谱"), ("baichuan-ai.com", "百川"),
    ("volcengine.com", "字节跳动"), ("bytedance.com", "字节跳动"),
    ("nvidia.com", "NVIDIA"), ("microsoft.com", "Microsoft"), ("sensetime.com", "商汤"),
)
VENDOR_BY_MODEL_FAMILY = (
    ("gpt", "OpenAI"), ("claude", "Anthropic"), ("gemini", "Google"), ("gemma", "Google"),
    ("llama", "Meta"), ("qwen", "阿里巴巴"), ("deepseek", "DeepSeek"),
    ("mistral", "Mistral AI"), ("grok", "xAI"), ("nemotron", "NVIDIA"),
    ("olmo", "Ai2"), ("sensenova", "商汤"), ("finelich", "蚂蚁百灵"),
    ("sora", "OpenAI"), ("whisper", "OpenAI"),
)

def now_bj() -> datetime:
    return datetime.now(TZ)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def http_get(url: str, timeout: int = 25, accept: str | None = None) -> str | bytes:
    headers = {
        "User-Agent": "dsh-ai-daily-collector/1.0",
        "Accept": accept or "*/*",
    }
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def decode_js_string(raw: str) -> str:
    """Decode a JS-string-escaped fragment such as `foo\\u0026bar`."""
    try:
        return json.loads('"' + raw + '"')
    except Exception:
        return html_mod.unescape(raw.replace("\\\"", '"'))


def split_objects(raw_html: str) -> list[str]:
    return re.split(r'\\"id\\":\d+,', raw_html)


def field(text: str, key: str, numeric: bool = False) -> str | None:
    if numeric:
        m = re.search(r'\\"' + re.escape(key) + r'\\":(\d+)', text)
    else:
        m = re.search(r'\\"' + re.escape(key) + r'\\":\\"((?:[^"\\]|\\.)*?)\\"', text)
    if not m:
        return None
    return m.group(1) if numeric else decode_js_string(m.group(1))


def fetch_trendshift() -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False, "error": None, "page_date": None, "items": [],
        "source": TRENDSHIFT_URL,
    }
    try:
        raw = http_get(TRENDSHIFT_URL, timeout=30).decode("utf-8", "replace")
    except Exception as exc:
        result["error"] = repr(exc)
        return result

    # Page date from the embedded flight payload.
    dm = re.search(r'\\"date\\":\\"([^"]+)\\"', raw)
    if dm:
        result["page_date"] = dm.group(1)

    for part in split_objects(raw):
        name = field(part, "full_name")
        if not name:
            continue
        rank = field(part, "rank", numeric=True)
        stars = field(part, "repository_stars", numeric=True)
        gained = field(part, "repository_stars_gained", numeric=True)
        created = field(part, "repository_created_at")
        desc = field(part, "repository_description")
        lang = field(part, "language") or field(part, "repository_language")
        tags = re.findall(r'\\"display_name\\":\\"((?:[^"\\]|\\.)*)\\"', part)
        result["items"].append({
            "rank": int(rank) if rank else None,
            "full_name": name,
            "description": desc,
            "language": lang,
            "tags": [decode_js_string(t) for t in tags[:4]],
            "stars_on_page": int(stars) if stars else None,
            "stars_gained_on_page": int(gained) if gained else None,
            "created_at_page": created,
        })
    result["items"].sort(key=lambda x: (x["rank"] is None, x["rank"] or 999))
    result["ok"] = bool(result["items"])
    if not result["ok"]:
        result["error"] = "no ListItem-like records parsed"
    return result


def _clean_text(raw: str | None) -> str | None:
    """Strip tags/entities and collapse whitespace from an HTML fragment."""
    if not raw:
        return None
    text = html_mod.unescape(re.sub(r"<[^>]+>", " ", raw))
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def fetch_gitstars(window_days: int) -> dict[str, Any]:
    """Parse the git-stars.org newcomers ranking for repos created recently.

    The site ranks repositories created inside a 7/15/30/60-day window by the
    star totals returned by GitHub search. Page stars and update dates are the
    site's last-captured values (it caches GitHub search data for about four
    hours), so they are NOT independently verified — GitHub API verification
    happens separately in main(). Cards carry no created date, only an
    "updated" date, which is why created_at must come from the API.
    """
    days = window_days if window_days in GITSTARS_WINDOWS_ALLOWED else 30
    url = f"{GITSTARS_BASE}?days={days}"
    result: dict[str, Any] = {
        "ok": False, "error": None, "url": url, "window_days": days,
        "created_after": None, "count_on_page": 0, "items": [],
        "source": "git-stars.org",
    }
    try:
        body = http_get(url, timeout=25).decode("utf-8", "replace")
    except Exception as exc:
        result["error"] = repr(exc)
        return result

    created = re.search(
        r"(?:Created after|创建于)\s*(\d{4}-\d{2}-\d{2})", body, re.I
    ) or re.search(r"📅[^0-9]*(\d{4}-\d{2}-\d{2})", body)
    if created:
        result["created_after"] = created.group(1)

    seen_keys: set[str] = set()
    for chunk in re.split(r'(?=<div class="' + re.escape(GITSTARS_CARD_ATTR) + r'")', body)[1:]:
        # 2026-12-16: the site replaced <a href> repo links with
        # <span role="link" data-js-href="...">, so accept either form.
        link = re.search(
            r'(?:href|data-js-href)="https://github\.com/([^"/]+/[^"/]+)"'
            r'[^>]*font-semibold',
            chunk,
        )
        if not link:
            continue
        name = link.group(1).rstrip("/")
        if name.endswith(".git"):
            name = name[:-4]
        key = dedup_key(name)
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        rank = re.search(r"bg-blue-600[^>]*>\s*(\d+)\s*<", chunk)
        stars = re.search(r"⭐\s*([\d,]+)", chunk)
        desc = re.search(r'<p class="text-sm text-gray-600[^"]*">(.*?)</p>', chunk, re.S)
        lang = re.search(r'/repositories/lang/([^"]+)"', chunk)
        updated = re.search(r"🕐[^0-9]*(\d{4}-\d{2}-\d{2})", chunk)
        description = _clean_text(desc.group(1)) if desc else None
        language = urllib.parse.unquote(lang.group(1)) if lang else None
        haystack = " ".join(
            [name, description or "", language or ""]
        )
        result["items"].append({
            "rank": int(rank.group(1)) if rank else None,
            "full_name": name,
            "html_url": "https://github.com/" + name,
            "description": description,
            "stars_on_page": (
                int(stars.group(1).replace(",", "")) if stars else None
            ),
            "language": language,
            "updated_on_page": updated.group(1) if updated else None,
            "is_ai": looks_ai(haystack),
        })

    result["count_on_page"] = len(result["items"])
    result["ok"] = result["count_on_page"] > 0
    if not result["ok"]:
        result["error"] = "no repository cards parsed (page layout may have changed)"
    return result


def github_headers() -> dict[str, str]:
    return {
        "User-Agent": "dsh-ai-daily-collector/1.0",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def github_get(path_or_url: str, timeout: int = 20) -> Any:
    url = path_or_url if path_or_url.startswith("http") else GITHUB_API + path_or_url
    data = http_get(url, timeout=timeout, accept="application/vnd.github+json")
    return json.loads(data.decode("utf-8"))


def license_of(repo: dict[str, Any]) -> str:
    lic = repo.get("license")
    if not lic:
        return "NONE"
    return lic.get("spdx_id") or "NOASSERTION"


def slim_repo(repo: dict[str, Any]) -> dict[str, Any]:
    return {
        "full_name": repo.get("full_name"),
        "html_url": repo.get("html_url"),
        "description": repo.get("description"),
        "stars": repo.get("stargazers_count"),
        "forks": repo.get("forks_count"),
        "created_at": repo.get("created_at"),
        "pushed_at": repo.get("pushed_at"),
        "license": license_of(repo),
        "language": repo.get("language"),
        "topics": (repo.get("topics") or [])[:6],
    }


def verify_repos(names: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in names:
        try:
            out.append(slim_repo(github_get("/repos/" + name)))
        except Exception as exc:
            out.append({"full_name": name, "error": repr(exc)})
        time.sleep(0.15)
    return out


def search_new_repos(since: str, min_stars: int = 100, per_page: int = 30) -> dict[str, Any]:
    q = f"created:>{since} stars:>{min_stars}"
    url = (
        "/search/repositories?q=" + urllib.parse.quote(q)
        + f"&sort=stars&order=desc&per_page={per_page}"
    )
    try:
        data = github_get(url, timeout=25)
    except Exception as exc:
        return {"ok": False, "error": repr(exc), "query": q, "items": []}
    return {
        "ok": True,
        "query": q,
        "total_count": data.get("total_count"),
        "items": [slim_repo(x) for x in data.get("items", [])],
    }


def looks_ai(text: str | None) -> bool:
    if not text:
        return False
    low = text.lower()
    if any(h in low for h in NON_AI_HINTS):
        return False
    return any(k in low for k in AI_KEYWORDS)


def agent_reach_search(query: str, limit: int = 8) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["agent-reach", "web", "search", query, "--limit", str(limit)],
            capture_output=True, text=True, timeout=75,
            encoding='utf-8', errors='replace',
        )
    except Exception as exc:
        return {"ok": False, "query": query, "error": repr(exc), "items": []}
    if proc.returncode != 0:
        # agent-reach exits non-zero on a structured failure (e.g. RATE_LIMITED),
        # so prefer its JSON error over a raw dump.
        try:
            payload = json.loads(proc.stdout)
            err = payload.get("error") or {}
            if err.get("code"):
                hint = f" ({err['hint']})" if err.get("hint") else ""
                return {"ok": False, "query": query, "items": [],
                        "error": f"agent-reach {err['code']}: {err.get('message')}{hint}"}
        except Exception:
            pass
        return {"ok": False, "query": query, "error": (proc.stderr or proc.stdout)[:600], "items": []}
    try:
        payload = json.loads(proc.stdout)
    except Exception as exc:
        return {"ok": False, "query": query, "error": f"bad JSON: {exc}", "items": []}
    if not payload.get("ok", True):
        err = payload.get("error") or {}
        code = err.get("code") or "unknown"
        hint = f" ({err['hint']})" if err.get("hint") else ""
        return {"ok": False, "query": query, "items": [],
                "error": f"agent-reach {code}: {err.get('message')}{hint}"}
    items = []
    for it in payload.get("items", []):
        items.append({
            "title": it.get("title"),
            "url": it.get("url"),
            "published_at": it.get("published_at"),
            "source": (it.get("raw") or {}).get("author") or it.get("author"),
            "snippet": (it.get("text") or "")[:700],
        })
    return {"ok": bool(items), "query": query, "items": items,
            "error": None if items else "no results"}


def exa_api_key() -> str | None:
    """Read EXA_API_KEY from env, falling back to agent-reach's private config."""
    key = (os.environ.get("EXA_API_KEY") or "").strip()
    if key:
        return key
    cfg = Path.home() / ".agent-reach" / "config.yaml"
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^exa_api_key:\s*['\"]?([^'\"\s#]+)", line)
            if match:
                return match.group(1)
    except OSError:
        pass
    return None


def exa_search(query: str, objective: str | None = None, limit: int = 8) -> dict[str, Any]:
    """Canonical Exa /search via exa-py: query + objective + bare highlights."""
    key = exa_api_key()
    if not key:
        return {"ok": False, "query": query, "items": [], "error": "EXA_API_KEY not set"}
    try:
        from exa_py import Exa
    except ImportError as exc:
        return {"ok": False, "query": query, "items": [], "error": f"exa-py unavailable: {exc}"}
    try:
        response = Exa(api_key=key).search(
            query,
            type="auto",
            objective=objective,
            contents={"highlights": True},
            num_results=limit,
            timeout=30,
        )
        items: list[dict[str, Any]] = []
        for res in response.results:
            highlights = [h for h in (res.highlights or []) if h]
            snippet = "\n".join(highlights) if highlights else (res.text or "")
            items.append({
                "title": res.title,
                "url": res.url,
                "published_at": res.published_date,
                "source": res.author,
                "snippet": snippet[:700],
            })
        return {"ok": True, "query": query, "items": items}
    except Exception as exc:
        return {"ok": False, "query": query, "items": [], "error": repr(exc)}


def search_ddgs(query: str, limit: int = 8) -> dict[str, Any]:
    """Run optional DDGS in a child process with a hard timeout.

    `news` is tried first because it returns dated entries; `text` is the
    fallback. Results whose URL is not absolute are dropped: some DDGS
    backends hand back redirect tokens like ``/go/v1/<opaque>`` which cannot
    be cited or opened, so keeping them would poison the draft.
    """
    code = '''import json, sys
try:
    from ddgs import DDGS
except ImportError:
    from duckduckgo_search import DDGS
rows = []
with DDGS() as client:
    for method in ("news", "text"):
        try:
            rows = list(getattr(client, method)(sys.argv[1], max_results=int(sys.argv[2])))
        except Exception:
            rows = []
        if rows:
            break
print(json.dumps(rows))
'''
    try:
        proc = subprocess.run([sys.executable, '-c', code, query, str(limit)],
                              capture_output=True, text=True, timeout=45, encoding='utf-8',
                              errors='replace')
        if proc.returncode:
            return {"ok": False, "query": query, "items": [], "error": (proc.stderr or proc.stdout)[-500:]}
        raw = json.loads(proc.stdout)
        items, dropped = [], 0
        for x in raw:
            url = x.get("url") or x.get("href") or ""
            if not url.startswith(('http://', 'https://')):
                dropped += 1
                continue
            items.append({"title": x.get("title"), "url": url,
                          "published_at": x.get("date"), "source": "DDGS",
                          "snippet": (x.get("body") or "")[:700]})
        if not items:
            note = "all results had non-absolute URLs" if dropped else "no results"
            return {"ok": False, "query": query, "items": [], "error": note}
        if dropped:
            items[0]["snippet"] = f"[{dropped} unreadable redirect link(s) dropped] " + (items[0]["snippet"] or "")
        return {"ok": True, "query": query, "items": items, "error": None}
    except Exception as exc:
        return {"ok": False, "query": query, "items": [], "error": repr(exc)}


def search_local(query: str, limit: int = 8) -> dict[str, Any]:
    """Call an explicitly configured local API; never auto-discover a server."""
    if not LOCAL_SEARCH_URL:
        return {"ok": False, "query": query, "items": [], "skipped": True,
                "error": "AI_DAILY_SEARCH_URL not configured"}
    try:
        mode = LOCAL_SEARCH_MODE.lower()
        if mode in ("searcharvester", "tavily"):
            body = json.dumps({"query": query, "max_results": limit, "search_depth": "basic"}).encode('utf-8')
            req = urllib.request.Request(LOCAL_SEARCH_URL, data=body, method='POST',
                                         headers={"Content-Type": "application/json", "User-Agent": "dsh-ai-daily-collector/1.0"})
        elif mode in ("searxng", "openserp"):
            params = {"q": query, "format": "json"} if mode == "searxng" else {"text": query}
            separator = '&' if '?' in LOCAL_SEARCH_URL else '?'
            req = urllib.request.Request(LOCAL_SEARCH_URL + separator + urllib.parse.urlencode(params),
                                         headers={"User-Agent": "dsh-ai-daily-collector/1.0"})
        else:
            raise ValueError('unsupported AI_DAILY_SEARCH_MODE: ' + mode)
        with urllib.request.urlopen(req, timeout=LOCAL_SEARCH_TIMEOUT) as response:
            payload = json.load(response)
        rows = payload if isinstance(payload, list) else payload.get('results', payload.get('items', []))
        items = [{"title": x.get('title'), "url": x.get('url') or x.get('link') or x.get('href'),
                  "published_at": x.get('published_at') or x.get('publishedDate') or x.get('date'),
                  "source": 'local:' + mode,
                  "snippet": str(x.get('content') or x.get('snippet') or x.get('description') or '')[:700]}
                 for x in rows if isinstance(x, dict)]
        return {"ok": bool(items), "query": query, "items": items,
                "error": None if items else "no results"}
    except Exception as exc:
        return {"ok": False, "query": query, "items": [], "error": repr(exc)}


def extract_page(url: str) -> dict[str, Any]:
    """Optional best-effort extraction, disabled unless explicitly enabled."""
    errors = []
    try:
        import trafilatura  # type: ignore[import-not-found]
        downloaded = trafilatura.fetch_url(url)
        text = trafilatura.extract(downloaded) if downloaded else None
        if text:
            return {"ok": True, "provider": "trafilatura", "text": text[:1200]}
        errors.append('trafilatura returned no text')
    except Exception as exc:
        errors.append('trafilatura: ' + repr(exc))
    try:
        text = http_get('https://r.jina.ai/' + url, timeout=10).decode('utf-8', 'replace')
        if text.strip():
            return {"ok": True, "provider": "jina", "text": text[:1200]}
    except Exception as exc:
        errors.append('jina: ' + repr(exc))
    return {"ok": False, "error": '; '.join(errors)}


class _BodyHTMLParser(HTMLParser):
    """Strip markup and keep readable text blocks (stdlib only)."""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe"}
    BLOCK_TAGS = {"p", "div", "section", "article", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self._skip_depth = 0
        self.blocks: list[str] = []
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            self._skip = 1 if self._skip_depth == 1 else self._skip
        elif t in self.BLOCK_TAGS and not self._skip:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            if self._skip_depth == 0:
                self._skip = 0
        elif t in self.BLOCK_TAGS and not self._skip:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._buf.append(data)

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf = []
        if len(text) >= 2:
            self.blocks.append(text)

    def text(self) -> str:
        self._flush()
        seen: set[str] = set()
        out: list[str] = []
        for b in self.blocks:
            if b in seen:
                continue
            seen.add(b)
            out.append(b)
        return "\n".join(out)


_BLOCKED_PATTERNS = [
    ("JS 挑战/访问受限", re.compile(
        r"just a moment|checking your browser|attention required|enable javascript and cookies|"
        r"access denied|verify you are human|请稍候|人机验证|we're sorry|automated queries|"
        r"target url returned error 503|service unavailable", re.I)),
    ("付费墙", re.compile(
        r"subscribe to (read|continue reading)|this article is for subscribers|"
        r"already a subscriber|sign in to continue reading|log in to (read|continue)", re.I)),
]
_JINA_META_RE = re.compile(
    r"^(title|url source|final url|published time|markdown content|warning|source):\s*", re.I
)
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\([^)]*\)")


def _clean_body_text(text: str) -> str:
    """Remove Jina/Reader metadata headers and image markdown noise."""
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or _JINA_META_RE.match(s):
            continue
        s = _MD_IMAGE_RE.sub("", s).strip()
        if not s or s == "* * *" or not _MD_LINK_RE.sub("", s).strip():
            continue
        out.append(s)
    cleaned = "\n".join(out)
    # Paywall/nav shells (e.g. Economist via Jina) contain only menu/subscribe
    # chrome plus short promotional captions, with no substantive article paragraph.
    head = cleaned[:READING_MAX_CHARS]
    lines = head.split("\n")
    has_nav_chrome = bool(re.search(r"\bmenu\b|\bskip to content\b|\bsubscribe\b|\blog in\b", cleaned, re.I))
    has_substantive = any(len(p) >= 220 and not p.startswith("#") for p in lines)
    if has_nav_chrome and not has_substantive:
        return "", "付费墙/仅订阅导航"
    return head, "ok"


def html_body_text(raw: str) -> tuple[str, str]:
    """Return (text, status); status is 'ok' or a short reason for missing body."""
    s = raw.strip()
    if not s:
        return "", "空响应"
    for label, pattern in _BLOCKED_PATTERNS:
        if pattern.search(s[:4000]):
            return "", label
    if "<" not in s[:200]:
        # Plain text / Markdown (e.g. raw.githubusercontent.com)
        return _clean_body_text(s)
    parser = _BodyHTMLParser()
    try:
        parser.feed(s)
        text = parser.text()
    except Exception as exc:
        return "", "HTML 解析失败: " + repr(exc)
    if len(text) < 160:
        return "", "JS 渲染/空壳页面"
    return _clean_body_text(text)


def fetch_reading_body(cluster: dict[str, Any]) -> dict[str, Any]:
    """Best-effort main-body extraction for one Top-N item. Never raises."""
    url = str(cluster.get("url") or "")
    out: dict[str, Any] = {"url": url, "ok": False, "provider": None, "status": "无链接", "body": ""}
    if not url.startswith("http"):
        return out

    # Hacker News threads: Algolia exposes the question body and top comment.
    hn = re.search(r"news\.ycombinator\.com/item\?id=(\d+)", url)
    if hn:
        try:
            payload = json.loads(http_get(
                "https://hn.algolia.com/api/v1/items/" + hn.group(1), timeout=READING_TIMEOUT
            ).decode("utf-8", "replace"))
            parts = []
            if payload.get("title"):
                parts.append("标题：" + str(payload["title"]))
            story = payload.get("text") or payload.get("story_text") or payload.get("body") or ""
            if story:
                parts.append("正文：" + html_mod.unescape(
                    html_body_text(story)[0] or re.sub(r"<[^>]+>", " ", story)
                ))
            children = payload.get("children") or []
            if children:
                comments = []
                for c in children[:2]:
                    ct = c.get("text") or c.get("comment_text") or ""
                    if ct:
                        comments.append(
                            f"{c.get('author') or '匿名'}："
                            + html_mod.unescape(re.sub(r"<[^>]+>", " ", str(ct)))[:300]
                        )
                parts.append("回复：" + "；".join(
                    comments))
            body = "\n".join(p.strip() for p in parts if p and p.strip())[:READING_MAX_CHARS]
            if body:
                out.update({"ok": True, "provider": "hn-algolia", "status": "ok", "body": body})
                return out
        except Exception:
            pass

    errors: list[str] = []
    providers = ["direct"]
    # r.jina.ai is only a fallback for pages that block or render via JS.
    for provider in providers:
        target = url if provider == "direct" else "https://r.jina.ai/" + url
        try:
            raw = http_get(
                target, timeout=READING_TIMEOUT,
                accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            )
            text, status = html_body_text(raw.decode("utf-8", "replace"))
            if status == "ok" and text:
                out.update({"ok": True, "provider": provider, "status": "ok", "body": text})
                return out
            errors.append(status)
        except Exception as exc:
            errors.append(type(exc).__name__ + ": " + str(exc)[:80])

    # Last weak fallback: Jina Reader when direct fetch was blocked/thin.
    try:
        raw = http_get("https://r.jina.ai/" + url, timeout=READING_TIMEOUT, accept="text/plain")
        text, status = html_body_text(raw.decode("utf-8", "replace"))
        if status == "ok" and text:
            out.update({"ok": True, "provider": "jina", "status": "ok", "body": text})
            return out
        errors.append("jina: " + status)
    except Exception as exc:
        errors.append("jina: " + type(exc).__name__ + ": " + str(exc)[:80])
    out["status"] = "；".join(dict.fromkeys(errors))[:160] or "正文不可访问"
    return out


def collect_reading_bodies(top10: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Fetch extracted bodies for Top-N items in parallel; isolated failures."""
    if not READING_ENABLED or not top10:
        return {}
    from concurrent.futures import ThreadPoolExecutor, as_completed

    result: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=READING_WORKERS) as pool:
        futs = {pool.submit(fetch_reading_body, c): c for c in top10}
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                result[str(c.get("url") or "")] = fut.result()
            except Exception as exc:
                result[str(c.get("url") or "")] = {
                    "url": c.get("url"), "ok": False, "provider": None,
                    "status": "提取异常: " + repr(exc), "body": "",
                }
    return result


def domain(url: str | None) -> str:
    if not url:
        return ""
    m = re.match(r"https?://([^/]+)", url)
    return m.group(1).lower() if m else ""


def classify_source(url: str | None) -> str:
    d = domain(url)
    if not d:
        return "未标注"
    if "arxiv.org" in d:
        return "论文预印本/作者口径"
    official = [
        "openai.com", "anthropic.com", "claude.com", "blog.google", "research.google",
        "blog.jetbrains.com", "nio.cn", "xpeng.com", "microsoft.com", "deepmind.google",
        "gov.", "ec.europa.eu", "un.org", "nvidia.com", "huggingface.co",
        "sensetime.com", "baidu.com", "tencent.com", "alibabacloud.com", "help.aliyun.com",
    ]
    if any(x in d for x in official):
        return "官方/公司口径"
    return "媒体报道"


NEWS_QUERIES = [
    {
        "query": "AI model release agent news",
        "objective": (
            "Collect verifiable recent AI model, agent and tool announcements; prioritize named "
            "new model or major version launches (even when the headline names a program and the "
            "model name appears only in the body), then first-party vendor or research pages "
            "above aggregators; include exact model name, publication dates and links."
        ),
        "feeds": True,
    },
    {
        "query": "AI policy research funding news",
        "objective": "Collect verifiable recent AI policy, research and funding news; rank official or primary reporting first; include publication dates and links.",
        "feeds": True,
    },
    {
        "query": "人工智能 大模型 发布 新闻",
        "objective": (
            "收集近几日可核验的中文人工智能与大模型发布消息；优先识别明确命名的新模型/大版本发布"
            "（含仅向企业或研究机构开放的模式），其次官方公告和一手报道；保留模型名、发布日期与原文链接。"
        ),
        "feeds": True,
    },
    {
        "query": "New AI model launch introducing unveiling GPT Claude Gemini DeepSeek Qwen Llama Mistral December 2026",
        "objective": (
            "Find announcements introducing a named new foundation model or major version, including "
            "invitation-only or enterprise-gated releases; extract exact model name, release date, "
            "availability, and official link even when the headline names a program instead of the model."
        ),
        "feeds": True,
    },
    {
        "query": "2026年12月 大模型 发布 新模型 GPT-Ada 通义 豆包 文心 智谱 发布 开放",
        "objective": (
            "识别明确命名的新模型或大版本发布，含仅向企业/研究机构开放的模式；给出模型名、厂商、日期与官方链接。"
        ),
        "feeds": True,
    },
    {
        "query": "AI model release calendar December 2026 GPT Claude Gemini DeepSeek Qwen timeline llmlineage",
        "objective": (
            "Cross-check official first-party model-launch pages and model release timelines/calendars; "
            "extract named model, vendor, date, availability and canonical link."
        ),
        "feeds": False,
    },
    {
        "query": "AI startup funding acquisition valuation round December 2026",
        "objective": (
            "Find verifiable AI startup funding rounds, acquisitions and major partnerships; "
            "extract company, amount, investors, date and primary source link."
        ),
        "feeds": False,
    },
    {
        "query": "AI regulation policy executive order EU AI Act copyright lawsuit December 2026",
        "objective": (
            "Find verifiable AI policy, regulation, litigation and government actions; "
            "extract jurisdiction, effective date, scope and official or primary reporting link."
        ),
        "feeds": False,
    },
    {
        "query": "open source AI model agent framework release GitHub Apache MIT December 2026",
        "objective": (
            "Find notable open-source AI model, agent or framework releases with license, "
            "capabilities and GitHub/project link; prefer official repositories and launch posts."
        ),
        "feeds": False,
    },
    {
        "query": "AI benchmark SOTA breakthrough reasoning coding agent new research December 2026",
        "objective": (
            "Find verifiable technical breakthroughs, benchmark records and research results; "
            "extract method, reported metric with caveats, institution, date and paper or blog link."
        ),
        "feeds": False,
    },
    {
        "query": "大模型 融资 政策 监管 开源 智能体 突破 2026年12月",
        "objective": (
            "收集近几日中文AI产业、融资、政策、开源与技术突破消息；优先官方公告与一手报道，"
            "保留主体、金额/指标、日期与链接。"
        ),
        "feeds": True,
    },
]


def canonical_model_name(raw: str | None) -> str:
    if not raw:
        return ""
    name = re.sub(r"[\s]+", " ", raw.strip(" .,-;:!?()[]\"'"))
    if name.lower().split()[-1] in MODEL_BAD_TAIL_WORDS:
        name = " ".join(name.split()[:-1])
    return name


def infer_vendor(d: str, model_name: str) -> str:
    low = model_name.lower()
    for prefix, vendor in VENDOR_BY_MODEL_FAMILY:
        if low.startswith(prefix):
            return vendor
    for needle, vendor in VENDOR_BY_DOMAIN:
        if needle in d:
            return vendor
    root = d.split(".")[-2] if "." in d else (d or "未知")
    return root[:40] or "未知"


def is_calendar_or_tracker(url_or_domain: str) -> bool:
    return any(h in (url_or_domain or "").lower() for h in CALENDAR_SOURCE_HINTS)


def detect_model_event(item: dict[str, Any]) -> dict[str, Any] | None:
    """Recognize a named new model / major version launch from title + snippet.

    Handles the common case where the headline names only a program (e.g.
    "Introducing OpenAI Voyager") while the model name ("GPT-Ada") is in the
    body snippet. arXiv papers are excluded to avoid treating paper titles as
    product launches.
    """
    url = item.get("url") or ""
    d = item.get("domain") or domain(url)
    if "arxiv.org" in d:
        return None
    if d.startswith("docs.") or ".docs." in d:
        return None
    title = item.get("title") or ""
    snippet = item.get("snippet") or ""
    extracted = item.get("extracted_snippet") or ""
    text = " ".join([title, snippet, extracted])
    if not MODEL_LAUNCH_RE.search(text):
        return None
    low_text = text.lower()
    names: list[str] = []

    def add_name(raw: str | None) -> None:
        name = canonical_model_name(raw)
        if (name and name.lower() not in BARE_MODEL_FAMILIES
                and name.lower() not in {n.lower() for n in names}):
            names.append(name)

    for match in MODEL_FAMILY_RE.finditer(text):
        if COMPARISON_RE.search(text[max(0, match.start() - 24):match.start()]):
            continue
        add_name(match.group(1))
    if not names and ("model" in low_text or "模型" in text) and MODEL_LAUNCH_RE.search(title):
        for match in GENERIC_MODEL_RE.finditer(title):
            candidate = canonical_model_name(match.group(1))
            if not candidate:
                continue
            tail = candidate.lower().split("-")[-1]
            if tail in MODEL_NON_NAME_SUFFIXES or candidate.lower().startswith("open-source"):
                continue
            add_name(candidate)
    if not names:
        return None

    primary = names[0]
    vendor = infer_vendor(d, primary)
    limited = bool(LIMITED_ACCESS_RE.search(text))
    source_type = item.get("source_type") or classify_source(url)
    if is_calendar_or_tracker(url) or "news.google.com" in d:
        source_type = "模型日历/聚合（原文待核实）" if is_calendar_or_tracker(url) else "新闻聚合/原文待核实"
    return {
        "model": primary,
        "models": names[:3],
        "vendor": vendor,
        "date": item.get("published_at") or "日期未知",
        "url": url,
        "title": title,
        "availability": "有限开放/邀请制" if limited else "公开/未明确限制",
        "event_key": f"{vendor.lower()}|{primary.lower()}",
        "source_type": source_type,
        "domain": d,
    }


def event_already_reported(event_key: str, seen_events: list[str]) -> bool:
    model_part = event_key.split("|", 1)[-1]
    return event_key in seen_events or f"*|{model_part}" in seen_events


def rank_news_for_draft(
    items: list[dict[str, Any]], seen_urls: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split news into tiered, deduplicated items plus distinct model events."""
    seen_url_set = set(seen_urls)
    by_url: dict[str, dict[str, Any]] = {}
    events: dict[str, dict[str, Any]] = {}
    for item in items:
        if not item.get("in_window"):
            continue
        url = (item.get("url") or "").rstrip("/")
        if not url:
            continue
        event = detect_model_event(item)
        rank = 0 if event else (1 if item.get("source_type") in ("官方/公司口径", "论文预印本/作者口径") else 2)
        prior = by_url.get(url)
        if prior is None or rank < prior.get("_rank", 9):
            enriched = dict(item)
            enriched["_rank"] = rank
            enriched["_model_event"] = event
            enriched["_seen_url"] = url in seen_url_set
            by_url[url] = enriched
        if event:
            key = event["event_key"]
            old = events.get(key)
            candidate = dict(event)
            candidate["_seen_url"] = url in seen_url_set
            candidate["_evidence"] = item.get("snippet") or ""

            def priority(x: dict[str, Any]) -> tuple[int, int, int, int]:
                xd = x.get("url") or x.get("domain") or ""
                src = x.get("source_type") or ""
                official = 0 if "官方" in src else (1 if "预印本" in src else 2)
                aggregator = 1 if ("news.google.com" in xd or is_calendar_or_tracker(xd)) else 0
                primary_vendor = 0 if any(v in xd for v in PRIMARY_VENDOR_DOMAINS) else 1
                return (aggregator, official, primary_vendor, 1 if x.get("_seen_url") else 0,
                        -len(x.get("_evidence") or ""))

            if old is None or priority(candidate) < priority(old):
                ev = dict(event)
                ev["_seen_url"] = candidate["_seen_url"]
                ev["_evidence"] = candidate["_evidence"]
                events[key] = ev

    def sort_key(x: dict[str, Any]) -> tuple[int, int, str]:
        date = parse_feed_date(x.get("published_at")) or datetime.min.replace(tzinfo=TZ)
        return (x.get("_rank", 9), 0 if not x.get("_seen_url") else 1, -int(date.timestamp()))

    ranked = sorted(by_url.values(), key=sort_key)
    buckets = {"model": [], "official": [], "media": []}
    for item in ranked:
        tier = "model" if item.get("_model_event") else ("official" if item.get("_rank") == 1 else "media")
        if len(buckets[tier]) < NEWS_TIER_LIMITS[tier]:
            buckets[tier].append(item)
    selected = buckets["model"] + buckets["official"] + buckets["media"]
    def event_sort_key(e: dict[str, Any]) -> tuple[int, int]:
        dt = parse_feed_date(e.get("date")) or datetime.min.replace(tzinfo=TZ)
        src = e.get("source_type") or ""
        official = 0 if "官方" in src else (1 if "预印本" in src else 2)
        u = e.get("url") or ""
        agg = 1 if ("news.google.com" in u or is_calendar_or_tracker(u)) else 0
        return (agg, official, 1 if e.get("_seen_url") else 0, -int(dt.timestamp()))

    event_list = sorted(events.values(), key=event_sort_key)
    return selected, event_list


def story_tokens(item: dict[str, Any]) -> list[str]:
    raw = re.findall(r"[a-z0-9\u4e00-\u9fff]{2,}", (item.get("title") or "").lower())
    return [t for t in raw if t not in STORY_STOPWORDS]


def classify_category(item: dict[str, Any], event: dict[str, Any] | None) -> str:
    if event:
        return "model"
    text = " ".join([item.get("title") or "", item.get("snippet") or ""])
    d = item.get("domain") or ""
    src = item.get("source_type") or ""
    if src == "论文预印本/作者口径" or "arxiv.org" in d or "research.google" in d:
        return "tech"
    if INDUSTRY_IMPACT_RE.search(text):
        return "industry"
    if PRODUCT_RELEASE_RE.search(text):
        return "product"
    if TECH_BREAKTHROUGH_RE.search(text):
        return "tech"
    return "other"


def item_priority(x: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
    xd = x.get("url") or x.get("domain") or ""
    src = x.get("source_type") or ""
    official = 0 if "官方" in src else (1 if "预印本" in src else 2)
    aggregator = 1 if ("news.google.com" in xd or is_calendar_or_tracker(xd)
                       or "社区讨论" in src) else 0
    primary_vendor = 0 if any(v in xd for v in PRIMARY_VENDOR_DOMAINS) else 1
    dt = parse_feed_date(x.get("published_at")) or datetime.min.replace(tzinfo=TZ)
    no_title = 1 if not (x.get("title") or "").strip() else 0
    return (no_title, aggregator, official, primary_vendor,
            0 if x.get("_seen_url") else 1, -int(dt.timestamp()))


def score_cluster(cluster: dict[str, Any], now: datetime) -> dict[str, Any]:
    best = cluster["best_item"]
    src = best.get("source_type") or ""
    d = best.get("domain") or ""
    url = best.get("url") or ""
    text = " ".join([(m.get("title") or "") + " " + (m.get("snippet") or "") for m in cluster["members"]])
    breakdown: dict[str, int] = {}
    breakdown["一手官方"] = 30 if "官方" in src else 0
    breakdown["命名模型发布"] = 25 if cluster["event"] else 0
    breakdown["技术突破"] = 15 if TECH_BREAKTHROUGH_RE.search(text) else 0
    corrob = len(cluster.get("distinct_domains") or cluster.get("domains") or [])
    breakdown["多源印证"] = min(18, 6 * max(0, corrob - 1))
    breakdown["产业影响"] = 10 if INDUSTRY_IMPACT_RE.search(text) else 0
    dt = parse_feed_date(best.get("published_at"))
    hours = (now - dt).total_seconds() / 3600 if dt else 999
    breakdown["时效性"] = 8 if hours <= 24 else (4 if hours <= 48 else 0)
    penalty = 0
    if is_calendar_or_tracker(url) or "新闻聚合" in src or "社区讨论" in src:
        penalty -= 20
        breakdown["聚合/日历扣分"] = -20
    if src == "媒体报道" and corrob == 1 and not cluster["event"]:
        penalty -= 10
        breakdown["单点媒体扣减"] = -10
    score = max(0, min(100, sum(breakdown.values())))
    return {"score": score, "score_breakdown": breakdown, "corroboration": corrob}


def build_impact_clusters(
    items: list[dict[str, Any]], seen_urls: list[str], now: datetime
) -> list[dict[str, Any]]:
    """Cluster in-window items by event/story, then score for impact."""
    seen_url_set = set(seen_urls)
    candidates: list[dict[str, Any]] = []
    for item in items:
        if not item.get("in_window") or not item.get("url"):
            continue
        if not AI_RELEVANCE_RE.search((item.get("title") or "") + " " + (item.get("snippet") or "")):
            continue
        enriched = dict(item)
        enriched["_seen_url"] = item["url"] in seen_url_set
        enriched["_event"] = detect_model_event(item)
        enriched["_tokens"] = set(story_tokens(item))
        dt = parse_feed_date(item.get("published_at"))
        candidates.append((dt or datetime.min.replace(tzinfo=TZ), enriched))
    candidates.sort(key=lambda pair: -int(pair[0].timestamp()))

    clusters: list[dict[str, Any]] = []
    for _dt, item in candidates:
        event = item["_event"]
        tokens = item["_tokens"]
        matched: dict[str, Any] | None = None
        if event:
            for c in clusters:
                if c["event"] and c["event"]["event_key"] == event["event_key"]:
                    matched = c
                    break
        if matched is None and len(tokens) >= 3:
            best_jaccard = 0.0
            for c in clusters:
                if c["event"] or not c["tokens"]:
                    continue
                if abs(int((c["date_dt"] - _dt).total_seconds())) > 48 * 3600:
                    continue
                union = tokens | c["tokens"]
                jac = len(tokens & c["tokens"]) / len(union) if union else 0.0
                if jac >= 0.55 and jac > best_jaccard:
                    best_jaccard = jac
                    matched = c
        if matched is None:
            matched = {
                "cluster_id": f"c{len(clusters) + 1:03d}",
                "members": [],
                "domains": set(),
                "tokens": set(),
                "event": event,
                "best_item": item,
                "date_dt": _dt,
            }
            clusters.append(matched)
        matched["members"].append(item)
        matched["tokens"] |= tokens
        if item.get("domain"):
            matched["domains"].add(item["domain"])
        better = item_priority(item) < item_priority(matched["best_item"])
        if better:
            matched["best_item"] = item
        if event and (better or not matched["event"]):
            matched["event"] = event

    out: list[dict[str, Any]] = []
    for c in clusters:
        best = c["best_item"]
        cat = classify_category(best, c["event"])
        ev = c["event"]
        if ev:
            ev = dict(ev)
            ev["_seen_url"] = best.get("_seen_url", False)
        c_out = {
            "cluster_id": c["cluster_id"],
            "category": cat,
            "event": ev,
            "title": best.get("title") or "",
            "date": best.get("published_at") or "日期未知",
            "date_dt": iso(c["date_dt"]),
            "url": best.get("url") or "",
            "domain": best.get("domain") or "",
            "source_type": best.get("source_type") or "未标注",
            "snippet": best.get("snippet") or "",
            "distinct_domains": sorted(c["domains"]),
            "corroborating_sources": [
                {"title": m.get("title"), "url": m.get("url"), "domain": m.get("domain")}
                for m in c["members"][:5]
            ],
            "member_count": len(c["members"]),
            "best_item": {k: v for k, v in best.items() if not k.startswith("_")},
            "tokens": sorted(c["tokens"]),
        }
        c_out.update(score_cluster(c, now))
        out.append(c_out)
    out.sort(key=lambda c: (-c["score"],
                            -int((parse_feed_date(c["date"]) or datetime.min.replace(tzinfo=TZ)).timestamp())))
    return out


DEV_DIMENSIONS = [
    ("模型能力", re.compile(r"gpt|claude|gemini|qwen|deepseek|mistral|llama|模型|model|reasoning|agent|智能体", re.I)),
    ("工具链/开源", re.compile(r"sdk|api|cli|ide|copilot|framework|open[- ]?source|开源|github|工具|框架|库|agent|智能体|mcp", re.I)),
    ("成本/定价", re.compile(r"price|pricing|free|免费|降价|涨价|订阅|subscription|cost|定价|billing", re.I)),
    ("合规/政策", re.compile(r"regulation|policy|备案|监管|法案|实施意见|合规|privacy|license|数据|治理|安全评估", re.I)),
    ("生态/就业", re.compile(r"funding|acquisition|投资|并购|融资|招聘|jobs|adoption|生态|平台", re.I)),
    ("前沿研究", re.compile(r"paper|arxiv|benchmark|论文|预印本|sota|评测|研究", re.I)),
]

DEV_TAKEAWAYS = {
    "model": (
        "若你用该厂商 API、Copilot 类工具或相关开源替代，关注能力边界与可用范围；未开放或仅私有预览时，短期不改变日常开发。",
        "阅读官方 changelog/定价页，检查现有 prompt、集成与评测集是否需要更新。",
    ),
    "product": (
        "与你现有工具链重叠时可试点替代或补充，重点看许可证、依赖健康与实际收益。",
        "看 README 与许可证，跑最小示例，再决定是否引入。",
    ),
    "industry": (
        "对个人开发影响有限；若涉及你所在地区/行业的合规、备案或采购要求，会改变上线与选型流程。",
        "确认自己是否在适用范围内；有则更新合规/上线清单。",
    ),
    "research": (
        "多为长期信号，短期通常不改变你的日常开发。",
        "收藏来源；等出现代码、复现或工具落地再评估是否采用。",
    ),
    "other": (
        "更多是行业/官方动态，对日常开发影响有限。",
        "了解即可；与你负责的产品直接相关时再深入。",
    ),
}


def developer_impact(cluster: dict[str, Any]) -> dict[str, Any]:
    text = " ".join([cluster.get("title") or "", cluster.get("snippet") or ""])
    text += " " + " ".join((s.get("title") or "") for s in cluster.get("corroborating_sources", [])[:3])
    dims = [name for name, rx in DEV_DIMENSIONS if rx.search(text)]
    cat = cluster.get("category") or "other"
    if cat == "model":
        takeaway, action = DEV_TAKEAWAYS["model"]
        degree = "高" if cluster["score"] >= 50 else ("中" if cluster["score"] >= 35 else "低")
    elif cat == "product":
        takeaway, action = DEV_TAKEAWAYS["product"]
        degree = ("高" if cluster["score"] >= 45 and "工具链/开源" in dims
                  else "中" if cluster["score"] >= 25 else "低")
    elif cat == "industry":
        takeaway, action = DEV_TAKEAWAYS["industry"]
        degree = "中" if cluster["score"] >= 40 else "低"
    elif cat == "tech":
        takeaway, action = DEV_TAKEAWAYS["research"]
        degree = "低"
    else:
        takeaway, action = DEV_TAKEAWAYS["other"]
        degree = "中" if cluster["score"] >= 40 else "低"
    return {
        "degree": degree,
        "dimensions": dims,
        "takeaway": takeaway,
        "action": action,
    }


def dev_overview(top10: list[dict[str, Any]]) -> str:
    def label(c: dict[str, Any]) -> str:
        return f"{c['title'][:24]}"
    high = [c for c in top10 if (c.get("dev_impact") or {}).get("degree") == "高"]
    mid = [c for c in top10 if (c.get("dev_impact") or {}).get("degree") == "中"]
    low_n = len(top10) - len(high) - len(mid)
    parts: list[str] = []
    if high:
        parts.append("高影响：" + "；".join(label(c) for c in high))
    if mid:
        parts.append("中等影响：" + "；".join(label(c) for c in mid))
    if low_n > 0:
        parts.append(f"其余 {low_n} 条为低影响研究/官方动态")
    return "；".join(parts) or "本轮暂无明显开发者侧影响。"


def select_top_and_themes(clusters: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    selected: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    quota_used = {k: 0 for k in TOP_CATEGORY_QUOTAS}
    for c in clusters:
        cat = c["category"]
        quota = TOP_CATEGORY_QUOTAS.get(cat, TOP_N)
        if len(selected) < TOP_N and quota_used.get(cat, 0) < quota:
            selected.append(c)
            quota_used[cat] = quota_used.get(cat, 0) + 1
        else:
            deferred.append(c)
    for c in deferred:
        if len(selected) >= TOP_N:
            break
        selected.append(c)
    selected.sort(key=lambda c: (-c["score"],
                                 -int((parse_feed_date(c["date"]) or datetime.min.replace(tzinfo=TZ)).timestamp())))
    for c in selected:
        c["dev_impact"] = developer_impact(c)
    selected_ids = {c["cluster_id"] for c in selected}
    dropped = [
        {"title": c["title"], "date": c["date"], "score": c["score"], "category": c["category"],
         "url": c["url"], "reason": "类别配额已满/排名靠后"}
        for c in clusters if c["score"] >= 45 and c["cluster_id"] not in selected_ids
    ][:8]
    themes: list[dict[str, Any]] = []
    for theme_name, pattern in TECH_THEMES:
        rx = re.compile(pattern, re.I)
        hits = [c for c in clusters if rx.search(c["title"])]
        if not hits:
            continue
        hits.sort(key=lambda c: -c["score"])
        themes.append({
            "theme": theme_name,
            "cluster_count": len(hits),
            "top_score": hits[0]["score"],
            "signals": [
                {"title": c["title"], "date": c["date"], "url": c["url"],
                 "score": c["score"], "source_type": c["source_type"]}
                for c in hits[:2]
            ],
        })
    themes.sort(key=lambda t: (-t["top_score"], -t["cluster_count"]))
    return selected, dropped, themes[:5]


FALLBACK_FEEDS = [
    ("arXiv cs.AI", "https://export.arxiv.org/api/query?search_query=cat:cs.AI&sortBy=submittedDate&sortOrder=descending&max_results=10"),
    ("JetBrains AI Blog", "https://blog.jetbrains.com/ai/feed/"),
    ("Google Research Blog", "https://research.google/blog/rss/"),
    ("OpenAI News", "https://openai.com/news/rss.xml"),
    ("GOV.UK AI", "https://www.gov.uk/search/news-and-communications.atom?keywords=AI"),
]


def tag_text(elem: ET.Element, names: tuple[str, ...]) -> str | None:
    for child in elem.iter():
        local = child.tag.split("}")[-1].lower()
        if local in names and child.text and child.text.strip():
            return child.text.strip()
    return None


def feed_link(elem: ET.Element) -> str | None:
    for child in elem.iter():
        local = child.tag.split("}")[-1].lower()
        if local == "link":
            href = child.attrib.get("href")
            if href:
                return href
            if child.text and child.text.strip():
                return child.text.strip()
    return None


def parse_feed_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception:
        pass
    try:
        return parsedate_to_datetime(raw)
    except Exception:
        return None


def fetch_fallback_feeds(now: datetime, days: int = 3, extra_feeds: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    """Deterministic RSS/Atom fallback when Exa is rate-limited or empty."""
    cutoff = now - timedelta(days=days)
    searches: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    google_429 = 0
    for label, url in (FALLBACK_FEEDS + EXTRA_FEEDS_DEFAULT + EXTRA_FEEDS_ENV
                       + MODEL_CALENDAR_FEEDS + (extra_feeds or [])):
        is_google_news = "news.google.com" in url
        if is_google_news and google_429 >= 2:
            searches.append({"ok": False, "query": label, "error": "skipped after repeated HTTP 429", "count": 0, "skipped": True})
            continue
        try:
            raw = http_get(url, timeout=25, accept="application/rss+xml,application/atom+xml,application/xml,text/xml,*/*")
            root = ET.fromstring(raw)
        except Exception as exc:
            err = repr(exc)
            if is_google_news and "429" in err:
                google_429 += 1
                time.sleep(min(6, 2 * google_429))
            searches.append({"ok": False, "query": label, "error": err, "count": 0})
            continue
        count = 0
        for elem in root.iter():
            local = elem.tag.split("}")[-1].lower()
            if local not in ("item", "entry"):
                continue
            title = tag_text(elem, ("title",))
            link = feed_link(elem)
            date_raw = tag_text(elem, ("published", "updated", "pubdate", "date"))
            summary = tag_text(elem, ("summary", "description", "content"))
            dt = parse_feed_date(date_raw) or datetime.now(TZ)
            if dt and dt.tzinfo is None:
                dt = dt.replace(tzinfo=TZ)
            if not link or not title:
                continue
            if dt and not (cutoff <= dt <= now + timedelta(hours=2)):
                continue
            items.append({
                "title": title[:220],
                "url": link,
                "published_at": iso(dt) if dt else date_raw,
                "source": label,
                "snippet": re.sub(r"<[^>]+>", " ", summary or "")[:700],
                "in_window": True,
                "source_type": "新闻聚合/原文待核实" if "news.google.com" in link else classify_source(link),
                "domain": domain(link),
            })
            count += 1
            if count >= FEED_PER_QUERY_LIMIT:
                break
        searches.append({"ok": count > 0, "query": label, "error": None if count else "no in-window entries", "count": count})
    return {"searches": searches, "items": items}


def fetch_hn_algolia(now: datetime, days: int = 3) -> dict[str, Any]:
    """Broad community recall from Hacker News Algolia (JSON, stdlib only)."""
    cutoff = now - timedelta(days=days)
    url = ("https://hn.algolia.com/api/v1/search_by_date?tags=story&query=AI"
           f"&hitsPerPage={FEED_PER_QUERY_LIMIT * 2}")
    try:
        payload = json.loads(http_get(url, timeout=20).decode("utf-8", "replace"))
    except Exception as exc:
        return {"searches": [{"ok": False, "query": "HN Algolia AI", "error": repr(exc), "count": 0}],
                "items": []}
    items: list[dict[str, Any]] = []
    for hit in payload.get("hits", []):
        title = hit.get("title") or ""
        story_url = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
        dt = parse_feed_date(hit.get("created_at"))
        if not title or not dt or not (cutoff <= dt <= now + timedelta(hours=2)):
            continue
        items.append({
            "title": title[:220],
            "url": story_url,
            "published_at": iso(dt),
            "source": "HN Algolia",
            "snippet": f"Hacker News points={hit.get('points')}, comments={hit.get('num_comments')}",
            "in_window": True,
            "source_type": "社区讨论/原文待核实",
            "domain": domain(story_url),
        })
    return {"searches": [{"ok": bool(items), "query": "HN Algolia AI", "error": None if items else "no in-window entries",
                          "count": len(items)}], "items": items}


def collect_news(now: datetime, days: int = 3, providers: str | None = None) -> dict[str, Any]:
    """Collect independently; a failed provider never prevents the others."""
    cutoff = now - timedelta(days=days)
    selected = [x.strip().lower() for x in (providers or DEFAULT_SEARCH_PROVIDERS).split(',') if x.strip()]
    searches, merged, seen_urls = [], [], set()
    stats = {"raw_seen": 0, "duplicate_url": 0}

    def add(items: list[dict[str, Any]]) -> None:
        for item in items:
            stats["raw_seen"] += 1
            url = item.get('url') or ''
            if not url or not (item.get('title') or '').strip() or url in seen_urls:
                stats["duplicate_url"] += 1
                continue
            seen_urls.add(url)
            dt = parse_feed_date(item.get('published_at'))
            if dt and dt.tzinfo is None:
                dt = dt.replace(tzinfo=TZ)
            item['in_window'] = cutoff <= dt <= now + timedelta(hours=2) if dt else False
            item['date_unverified'] = dt is None
            item['source_type'] = item.get('source_type') or classify_source(url)
            item['domain'] = domain(url)
            merged.append(item)

    for provider in selected:
        consecutive_failures = 0
        try:
            if provider == 'feeds':
                feeds = []
                for entry in NEWS_QUERIES:
                    if not entry.get("feeds", True):
                        continue
                    query = entry["query"]
                    chinese = any('\u4e00' <= c <= '\u9fff' for c in query)
                    locale = '&hl=zh-CN&gl=CN&ceid=CN:zh-Hans' if chinese else '&hl=en-US&gl=US&ceid=US:en'
                    feeds.append(('Google News: ' + query, 'https://news.google.com/rss/search?q=' + urllib.parse.quote(query) + locale))
                result = fetch_fallback_feeds(now, days, feeds)
                searches.extend({**s, 'provider': 'feeds'} for s in result['searches'])
                add(result['items'])
                if HN_ALGOLIA_ENABLED:
                    hn = fetch_hn_algolia(now, days)
                    searches.extend({**s, 'provider': 'feeds'} for s in hn['searches'])
                    add(hn['items'])
            elif provider in ('ddgs', 'local', 'exa', 'reach'):
                if provider == 'local' and not LOCAL_SEARCH_URL:
                    searches.append({'provider': provider, 'query': '', 'ok': False, 'skipped': True, 'error': 'not configured', 'count': 0})
                    continue
                if provider == 'exa' and not EXA_ENABLED:
                    searches.append({'provider': provider, 'query': '', 'ok': False, 'skipped': True, 'error': 'disabled', 'count': 0})
                    continue
                for entry in NEWS_QUERIES:
                    query, objective = entry["query"], entry["objective"]
                    if provider == 'exa':
                        result = exa_search(query, objective=objective, limit=EXA_LIMIT)
                    elif provider == 'reach':
                        result = agent_reach_search(query, limit=8)
                    else:
                        fn = {'ddgs': search_ddgs, 'local': search_local}[provider]
                        result = fn(query, limit=8)
                    searches.append({'provider': provider, 'query': query, 'ok': result['ok'], 'error': result.get('error'), 'count': len(result['items'])})
                    add(result['items'])
                    if not result['ok']:
                        consecutive_failures += 1
                        limit = 2 if provider in ('exa', 'reach') else 1
                        if consecutive_failures >= limit:
                            break  # avoid repeating rate limits or missing dependencies
                    else:
                        consecutive_failures = 0
            else:
                searches.append({'provider': provider, 'query': '', 'ok': False, 'error': 'unknown provider', 'count': 0})
        except Exception as exc:
            searches.append({'provider': provider, 'query': '', 'ok': False, 'error': repr(exc), 'count': 0})
        consecutive_failures = 0

    extraction = []
    if EXTRACT_ENABLED:
        for item in merged[:3]:
            try:
                result = extract_page(item['url'])
            except Exception as exc:
                result = {'ok': False, 'error': repr(exc)}
            extraction.append({'url': item['url'], **{k: v for k, v in result.items() if k != 'text'}})
            if result.get('ok'):
                item['extracted_snippet'] = result['text']
    return {'providers': selected, 'searches': searches, 'items': merged, 'extraction': extraction,
            'window_start': iso(cutoff), 'window_end': iso(now),
            'stats': {**stats, "url_deduped": len(merged)}}

def load_seen() -> dict[str, Any]:
    if SEEN_FILE.exists():
        try:
            data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
            data.setdefault("repos", [])
            data.setdefault("urls", [])
            data.setdefault("model_events", [])
            return data
        except Exception:
            pass
    return {"repos": sorted(SEED_SEEN_REPOS), "urls": [], "model_events": []}


def save_seen(seen: dict[str, Any]) -> None:
    seen["repos"] = sorted(set(seen["repos"]))
    seen["urls"] = sorted(set(seen["urls"]))
    seen["model_events"] = sorted(set(seen.get("model_events", [])))
    SEEN_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")


def dedup_key(name: str | None) -> str:
    return (name or "").lower()


def markdown_escape(s: str | None) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")[:220]


def build_reading_section(data: dict[str, Any]) -> list[str]:
    """Render 〇.4: each Top-N detail followed by its extracted main-body summary."""
    cat_names = {"model": "模型发布", "tech": "技术/研究", "product": "产品/开源",
                 "industry": "产业/政策", "other": "其他"}
    top10 = (data.get("news") or {}).get("top10") or []
    reading = (data.get("news") or {}).get("reading") or {}
    ok_count = sum(1 for c in top10 if (reading.get(str(c.get("url") or "")) or {}).get("ok"))
    lines = [
        "## 〇.4 精读版：Top 10 详情 + 主体摘要（规则提取，供模型润色）",
        f"> 正文可得性：{ok_count}/{len(top10)} 条抓到原文。「主体摘要」是脚本对原始页面正文的规则提取（截断至 {READING_MAX_CHARS} 字），"
        "不是独立事实核验；厂商/作者/媒体数字须标口径。抓不到正文的条目标「正文不可访问，仅据标题/检索摘要，待核实」，不得脑补正文。",
    ]
    for rank, c in enumerate(top10, 1):
        url = str(c.get("url") or "")
        di = c.get("dev_impact") or developer_impact(c)
        dims = "、".join(di["dimensions"]) or "未明确"
        r = reading.get(url) or {"ok": False, "status": "未提取", "provider": None, "body": ""}
        lines.append(
            f"### {rank}. {markdown_escape(c['title'][:100])}"
            f"（{c['score']} 分｜{cat_names.get(c['category'], c['category'])}｜"
            f"{markdown_escape(c['source_type'])}｜{markdown_escape(c['date'])}｜"
            f"影响程度：{di['degree']}）"
        )
        lines.append(
            f"- 详情：{c['score']} 分｜{cat_names.get(c['category'], c['category'])}｜"
            f"{markdown_escape(c['date'])}｜{markdown_escape(c['source_type'])}｜"
            f"印证源 {c['corroboration']}｜关联维度：{dims}｜"
            f"一句话解读：{di['takeaway']}｜你可以做的：{di['action']}｜链接：{url}"
        )
        if r.get("ok") and r.get("body"):
            lines.append(
                f"- 正文可得性：已抓到原文（{r.get('provider') or 'direct'}）；"
                "以下为原文主体摘录，事实/数字仍以原文为准。"
            )
            lines.append(f"- 主体摘要：{re.sub(r'[ \t]+', ' ', r['body']).strip()}")
        else:
            lines.append(f"- 正文可得性：正文不可访问（{r.get('status') or '未知原因'}），仅据标题/检索摘要，待核实。")
            lines.append(
                f"- 主体摘要：正文不可访问，仅据标题与检索摘要，待核实。"
                f"标题级信息：{markdown_escape(c['title'][:140])}；"
                f"检索摘要：{markdown_escape((c.get('best_item') or {}).get('snippet')) or '无'}。"
            )
        lines.append("")
    return lines


def build_draft(data: dict[str, Any]) -> str:
    ts = data["generated_at"]
    trend = data["trendshift"]
    new_search = data["new_repos"]
    news = data["news"]
    gitstars = data.get("gitstars") or {}
    git_windows = sorted(gitstars, key=lambda k: int(k))
    reported = {dedup_key(x) for x in (data.get("seen") or {}).get("repos", [])}
    lines: list[str] = []
    lines.append(f"# AI 情报日报草稿｜{ts}")
    lines.append("")
    lines.append(f"- 数据快照： Trendshift {data['collection_times']['trendshift']}；Git Stars {data['collection_times'].get('gitstars', '未采集')}；GitHub {data['collection_times']['github']}；新闻 {data['collection_times']['news']}")
    git_state = "；".join(
        f"近{k}天 {'OK' if gitstars[k].get('ok') else 'FAIL'}({gitstars[k].get('count_on_page', 0)}条)"
        for k in git_windows
    ) or "未采集"
    lines.append(f"- 采集状态： Trendshift {'OK' if trend['ok'] else 'FAIL'}；Git Stars {git_state}；GitHub 搜索 {'OK' if new_search['ok'] else 'FAIL'}；新闻检索 {sum(1 for s in news['searches'] if s['ok'])}/{len(news['searches'])} 成功；来源：{', '.join(news.get('providers', []))}")
    if trend.get("error"):
        lines.append(f"- Trendshift 错误：{trend['error']}")
    lines.append("")
    lines.append("> 本草稿由脚本生成。模型只需做中文润色、口径标注和少量删改；不要重新全网检索，除非下方明确报告采集失败。")
    lines.append("")

    seen_model_events = (data.get("seen") or {}).get("model_events", [])
    model_events = news.get("model_events") or []
    lines.append("## 〇、近 1–3 天新模型 / 版本发布（结构化抽取；优先于新闻流截断）")
    if not model_events:
        lines.append("- 本轮未检出明确命名的新模型/大版本发布；若厂商采用邀请制或正文才提模型名，请核对下方新闻候选。")
    else:
        lines.append("| 模型 | 厂商 | 日期 | 开放范围 | 去重状态 | 来源 | 链接 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        flags = []
        for ev in model_events:
            if event_already_reported(ev["event_key"], seen_model_events):
                flag = "[已报]"
            elif ev.get("_seen_url"):
                flag = "[升级补报：此前仅见相关报道，未单列模型发布]"
            else:
                flag = "[新]"
            if "日历" in ev.get("source_type", ""):
                flag += " [日历/追踪站，需核实]"
            flags.append((flag, ev))
        def flag_rank(pair: tuple[str, dict[str, Any]]) -> int:
            f, ev = pair
            if "日历" in ev.get("source_type", ""):
                return 3
            if f == "[新]":
                return 0
            if f.startswith("[升级补报"):
                return 1
            return 2
        flags.sort(key=flag_rank)
        for flag, ev in flags[:8]:
            lines.append(
                f"| **{markdown_escape(ev['model'])}** | {markdown_escape(ev['vendor'])} | "
                f"{markdown_escape(ev['date'])} | {ev['availability']} | {flag} | "
                f"{ev['source_type']} | {ev['url']} |"
            )
    lines.append("")

    cat_names = {"model": "模型发布", "tech": "技术/研究", "product": "产品/开源",
                 "industry": "产业/政策", "other": "其他"}
    top10 = news.get("top10") or []
    lines.append("## 〇.1 Top 10 高影响新闻/资讯（事件聚类 + 影响力评分，按分排序）")
    if not top10:
        lines.append("- 本轮未产出高影响候选。")
    else:
        lines.append("| 排名 | 类别 | 标题 | 日期 | 来源/口径 | 印证源 | 分数 | 影响理由 | 链接 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for rank, c in enumerate(top10, 1):
            reasons = "、".join(f"{k}{v:+d}" for k, v in c["score_breakdown"].items() if v)
            lines.append(
                f"| {rank} | {cat_names.get(c['category'], c['category'])} | "
                f"{markdown_escape(c['title'][:90])} | {markdown_escape(c['date'])} | "
                f"{markdown_escape(c['source_type'])} | {c['corroboration']} | "
                f"**{c['score']}** | {markdown_escape(reasons)} | {c['url']} |"
            )
    lines.append("")
    lines.append("> 评分仅作排序辅助：一手官方+30、命名模型发布+25、技术突破+15、多源印证每家+6(上限18)、产业影响+10、时效≤24h+8/≤48h+4；聚合/日历/单点媒体扣分。厂商/作者数字仍须标注口径，不可写成独立验证。")
    lines.append("")

    lines.append("## 〇.3 普通开发者影响快读（Top 10；规则生成，供模型润色，不要改判影响程度）")
    lines.append(f"- 总览：{dev_overview(top10)}")
    for rank, c in enumerate(top10, 1):
        di = c.get("dev_impact") or developer_impact(c)
        dims = "、".join(di["dimensions"]) or "未明确"
        lines.append(f"### {rank}. {markdown_escape(c['title'][:80])}（影响程度：{di['degree']}｜关联维度：{dims}）")
        lines.append(f"- 一句话解读：{di['takeaway']}")
        lines.append(f"- 你可以做的：{di['action']}")
    lines.append("")

    lines.extend(build_reading_section(data))

    lines.append("## 〇.2 关键技术发展（跨事件主题聚类，供第一段提炼）")
    themes = news.get("tech_themes") or []
    if not themes:
        lines.append("- 本轮未检出成规模的技术主题。")
    for t in themes:
        lines.append(f"### {t['theme']}（命中 {t['cluster_count']} 条，最高分 {t['top_score']}）")
        for sig in t["signals"]:
            lines.append(f"- **{markdown_escape(sig['title'][:110])}**｜{markdown_escape(sig['date'])}｜{sig['source_type']}｜影响分 {sig['score']}｜{sig['url']}")
    lines.append("")

    lines.append("## 一、概念/技术候选（来自搜索摘要，需模型核实首发日期与厂商口径）")
    concept_items = [x for x in news["items"] if x.get("in_window") and (
        "arxiv.org" in x.get("domain", "") or "research.google" in x.get("domain", "")
        or "blog." in x.get("domain", "") or "openai.com" in x.get("domain", "")
        or "anthropic.com" in x.get("domain", "") or "claude.com" in x.get("domain", "")
    )][:8]
    if not concept_items:
        lines.append("- 本轮未抓到明确概念/技术候选，需模型按官方博客或 arXiv 补查。")
    for it in concept_items:
        lines.append(f"- **{markdown_escape(it.get('title'))}**｜{it.get('published_at') or '日期未知'}｜{it.get('source_type')}")
        lines.append(f"  - 链接：{it.get('url')}")
        lines.append(f"  - 摘要：{markdown_escape(it.get('snippet'))}")
    lines.append("")

    lines.append("## 二、开源项目")
    lines.append("### 2.1 Trendshift 日榜快照（页面声称的涨星数，未独立核验）")
    if not trend.get("ok"):
        lines.append("- Trendshift 采集失败。")
    for it in trend.get("items", [])[:25]:
        flag = " [已报]" if dedup_key(it["full_name"]) in set(data["seen"]["repos"]) else ""
        gained = it.get("stars_gained_on_page")
        lines.append(
            f"- #{it.get('rank')} **{it.get('full_name')}**{flag}｜页面星 {it.get('stars_on_page')}｜页面日增 {gained}｜创建 {it.get('created_at_page') or '未知'}｜{markdown_escape(it.get('description'))}"
        )
    lines.append("")
    lines.append("### 2.2 近几日新仓库（GitHub 搜索；已过滤疑似垃圾/非 AI，并去重）")
    new_items = [x for x in new_search.get("items", []) if x.get("is_ai") and not x.get("already_seen")]
    if not new_items:
        lines.append("- 未找到符合条件的新 AI 仓库。")
    for r in new_items[:8]:
        lines.append(
            f"- **{r['full_name']}**｜{r.get('stars')}★/{r.get('forks')} fork｜许可证 **{r.get('license')}**｜创建 {r.get('created_at')}｜推送 {r.get('pushed_at')}"
        )
        lines.append(f"  - 链接：{r.get('html_url')}")
        lines.append(f"  - 用途：{markdown_escape(r.get('description'))}")
    lines.append("")
    lines.append("### 2.3 Git Stars 新晋仓库（git-stars.org：窗口内新建仓库，按站点抓到的 GitHub 星标总数排序）")
    lines.append(
        "- 口径：第三方站点，非 GitHub 官方；自称最多列 100 条、GitHub 搜索数据缓存约 4 小时。"
        "页面星标与“已更新”日期为站点上次采集值，未独立核验；卡片不含创建日期，"
        "创建时间与许可证以下方 2.4 的 GitHub API 核验为准。已按 AI 关键词过滤，非 AI 条目不列出；"
        "[已报] 指此前草稿或日报里出现过，仅作去重提示，不代表已推荐给用户。"
    )
    if not git_windows:
        lines.append("- 本轮未采集 Git Stars（AI_DAILY_GITSTARS_WINDOWS 为空）。")
    listed_names: set[str] = set()
    for k in git_windows:
        gs = gitstars[k]
        if not gs.get("ok"):
            lines.append(f"- 近 {k} 天窗口：采集失败 {gs.get('error')}")
            continue
        ai_items = [x for x in gs.get("items", []) if x.get("is_ai")]
        fresh_items = [x for x in ai_items if x["full_name"] not in listed_names]
        dup_count = len(ai_items) - len(fresh_items)
        listed_names.update(x["full_name"] for x in ai_items)
        lines.append(
            f"- 近 {k} 天窗口（创建于 {gs.get('created_after') or '未知'} 之后，"
            f"页面 {gs.get('count_on_page')} 条，疑似 AI {len(ai_items)} 条"
            + (f"，其中 {dup_count} 条与前序窗口重复已省略" if dup_count else "") + "）："
        )
        if not ai_items:
            lines.append("  - 该窗口内没有命中 AI 关键词的新仓库。")
            continue
        if not fresh_items:
            lines.append("  - 该窗口没有超出前序窗口的新 AI 仓库。")
            continue
        for it in fresh_items[:GITSTARS_SHOW_LIMIT]:
            flag = " [已报]" if dedup_key(it["full_name"]) in reported else ""
            lines.append(
                f"  - #{it.get('rank')} **{it['full_name']}**{flag}｜页面星 {it.get('stars_on_page')}｜{it.get('language') or '语言未标'}｜页面更新 {it.get('updated_on_page') or '未知'}｜{markdown_escape(it.get('description'))}"
            )
            lines.append(f"    - 链接：{it.get('html_url')}")
    lines.append("")
    lines.append("### 2.4 榜单候选的 GitHub 独立核验")
    verified = data.get("verified", [])
    if not verified:
        lines.append("- 无核验结果。")
    for r in verified[:12]:
        if r.get("error"):
            lines.append(f"- **{r['full_name']}**：核验失败 {r['error']}")
            continue
        flag = " [已报]" if dedup_key(r["full_name"]) in reported else ""
        srcs = "、".join(r.get("listed_on") or []) or "来源未标"
        lic = r.get("license")
        warn = "（未核实，不推荐）" if lic in ("NOASSERTION", "NONE", None) else ""
        lines.append(
            f"- **{r['full_name']}**{flag}｜上榜：{srcs}｜{r.get('stars')}★/{r.get('forks')} fork｜许可证 **{lic}**{warn}｜创建 {r.get('created_at')}｜推送 {r.get('pushed_at')}"
        )
        lines.append(f"  - 链接：{r.get('html_url')}｜描述：{markdown_escape(r.get('description'))}")
    lines.append("")

    lines.append("## 三、新闻候选（来自多源检索，需核实原始页与首发日期）")
    news_items = news.get("ranked_items") or rank_news_for_draft(news["items"], (data.get("seen") or {}).get("urls", []))[0]
    if not news_items:
        lines.append("- 窗口内没有可用新闻候选。")
    for it in news_items:
        tag = "【新模型发布，见〇表】" if it.get("_model_event") else ""
        lines.append(f"- **{markdown_escape(it.get('title'))}**{tag}｜{it.get('published_at') or '日期未知'}｜{it.get('source_type')}｜{it.get('domain')}")
        lines.append(f"  - 链接：{it.get('url')}")
        lines.append(f"  - 摘要：{markdown_escape(it.get('snippet'))}")
    lines.append("")
    lines.append("## 四、采集失败/降级说明")
    funnel = news.get("recall_funnel") or {}
    if funnel:
        lines.append(
            f"- 召回漏斗：原始 {funnel.get('raw_seen', 0)} 条 → URL去重 {funnel.get('url_deduped', 0)} 条"
            f"（重复 {funnel.get('duplicate_url', 0)}）→ 窗口内 {funnel.get('in_window', 0)} 条"
            f" → 事件聚类 {funnel.get('clusters', 0)} 个 → Top {funnel.get('top', 0)} 条。"
        )
    dropped = news.get("dropped_high_impact") or []
    if dropped:
        lines.append("- 落选高影响条目（分数≥45但未进 Top10，用于复盘漏报与配额权衡）：")
        for d in dropped:
            lines.append(f"  - [{d['score']}分/{cat_names.get(d['category'], d['category'])}] {markdown_escape(d['title'][:90])}｜{d['date']}｜{d['url']}｜{d['reason']}")
    for s in news["searches"]:
        if not s["ok"]:
            lines.append(f"- 查询失败：{s['query']}｜{s.get('error')}")
    if new_search.get("error"):
        lines.append(f"- GitHub 搜索失败：{new_search['error']}")
    if not trend.get("ok"):
        lines.append("- Trendshift 未采到榜单，日报中须明确说明替代口径。")
    for k in git_windows:
        if not gitstars[k].get("ok"):
            lines.append(
                f"- Git Stars 近 {k} 天窗口未采到数据：{gitstars[k].get('error')}"
                "；该来源为补充渠道，失败不影响 Trendshift 口径。"
            )
    lines.append("")
    lines.append("## 五、模型交付要求")
    lines.append("- 输出中文三段式日报：概念/技术、开源项目、资讯新闻。")
    lines.append("- 资讯新闻以〇.1 Top 10 为主干、按分数顺序呈现并简述影响理由；参考〇.2 把分散事件提炼为关键技术的发展，不要凑满 10 条低影响条目。")
    lines.append("- 〇.3 是脚本规则生成的「普通开发者影响快读」：润色时保留影响程度、关联维度与「你可以做的」，不要自行改判；若与官方原文冲突，以原文为准并说明。")
    lines.append("- 〇.4 是脚本规则生成的「精读版（每条详情后附主体摘要）」：主体摘要为原文正文摘录，润色时保留原文实质信息与口径标注，不得把摘录写成独立验证；正文不可访问的条目必须标「待核实」，不得脑补正文。")
    lines.append("- 核对〇表命名模型发布与四、召回漏斗/落选高影响条目；若高影响模型发布未进 Top10，须在日报说明原因。")
    lines.append("- 资讯新闻须先核对〇表：明确命名的新模型/大版本发布（包括仅向企业/研究机构开放、标题只写计划名而正文写模型名的情形）不可漏报；[升级补报] 表示此前仅见相关报道、未单列模型发布，应补入日报。")
    lines.append("- 每条附原始链接、日期与统计时间；厂商数字标注“厂商口径/作者口径”，不要写成独立验证。")
    lines.append("- 许可证 NOASSERTION/NONE 明说“未核实，不推荐”；避免与 [已报] 条目重复。")
    lines.append("- 若脚本报告某来源失败，明确说明并交代替代口径。")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3, help="news window in days")
    ap.add_argument("--min-stars", type=int, default=100, help="new repo star threshold")
    ap.add_argument(
        "--gitstars-days", default=None,
        help="Git Stars newcomer windows (7/15/30/60), e.g. '7,30'. Default: AI_DAILY_GITSTARS_WINDOWS or 7,30",
    )
    ap.add_argument(
        "--scratch", action="store_true",
        help="Write scratch-draft/scratch-brief files and leave seen.json untouched. "
             "Use for verification runs so they cannot pollute the dedup ledger.",
    )
    ap.add_argument(
        "--mark", default=None, metavar="ITEMS",
        help="Record items in seen.json (dedup ledger) and exit without collecting. "
             "Comma/space separated; `owner/repo` goes to repos, `http(s)://...` to urls, "
             "`model:Vendor/ModelName` (or `model:ModelName`) to model_events. "
             "Use for anything the daily report mentioned that the script did not verify itself.",
    )
    args = ap.parse_args()

    now = now_bj()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    seen = load_seen()

    if args.mark:
        added_repos: list[str] = []
        added_urls: list[str] = []
        added_models: list[str] = []
        for tok in re.split(r"[,\s]+", str(args.mark).strip()):
            if not tok:
                continue
            if tok.lower().startswith("model:"):
                body = tok[6:]
                if "/" in body:
                    vendor, name = body.split("/", 1)
                    key = f"{vendor.lower()}|{name.lower()}"
                else:
                    key = f"*|{body.lower()}"
                seen.setdefault("model_events", [])
                if key not in seen["model_events"]:
                    seen["model_events"].append(key)
                    added_models.append(key)
            elif tok.startswith("http://") or tok.startswith("https://"):
                if tok not in seen["urls"]:
                    seen["urls"].append(tok)
                    added_urls.append(tok)
            elif "/" in tok:
                key = dedup_key(tok)
                if key not in {dedup_key(x) for x in seen["repos"]}:
                    seen["repos"].append(key)
                    added_repos.append(key)
            else:
                print(f"[warn] ignoring --mark token (needs owner/repo or URL): {tok}",
                      file=sys.stderr)
        save_seen(seen)
        print(json.dumps({"marked_repos": added_repos, "marked_urls": added_urls,
                          "marked_models": added_models, "seen_total": len(seen["repos"])}, ensure_ascii=False))
        return 0

    seen_set = {dedup_key(x) for x in seen["repos"]}

    t0 = iso(now)
    trend = fetch_trendshift()
    t1 = iso(now_bj())

    # Extra project source: git-stars.org newcomers ranking (created-in-window
    # repos). HTML only; page numbers stay labelled as site-claimed values.
    if args.gitstars_days is None:
        git_windows = GITSTARS_WINDOWS
    else:
        git_windows = [
            int(x) for x in re.split(r"[,\s]+", str(args.gitstars_days).strip())
            if x.strip().isdigit()
        ]
    gitstars: dict[str, Any] = {}
    for w in git_windows:
        if w not in GITSTARS_WINDOWS_ALLOWED:
            print(f"[warn] ignoring Git Stars window {w}; allowed: {GITSTARS_WINDOWS_ALLOWED}",
                  file=sys.stderr)
            continue
        if str(w) not in gitstars:
            gitstars[str(w)] = fetch_gitstars(w)
            time.sleep(0.3)
    t1b = iso(now_bj())

    # Verify AI-looking candidates from both ranking sources, bounded API use.
    candidates: list[str] = []
    listed_on: dict[str, list[str]] = {}

    def add_candidate(name: str | None, src: str) -> None:
        if not name:
            return
        srcs = listed_on.setdefault(name, [])
        if src not in srcs:
            srcs.append(src)
        if name not in candidates:
            candidates.append(name)

    for it in trend.get("items", []):
        text = " ".join([it["full_name"] or "", it.get("description") or "", " ".join(it.get("tags") or [])])
        if looks_ai(text):
            add_candidate(it["full_name"], "Trendshift")
    trend_names = list(candidates)
    for w in sorted(gitstars, key=lambda k: int(k)):
        for it in gitstars[w].get("items", []):
            if it.get("is_ai"):
                add_candidate(it["full_name"], f"Git Stars 近{w}天")
    git_names = [n for n in candidates if n not in trend_names]
    verified = verify_repos(trend_names[:10] + git_names[:GITSTARS_VERIFY_LIMIT])
    for r in verified:
        r["listed_on"] = listed_on.get(r.get("full_name"), [])
    t2 = iso(now_bj())

    since = (now - timedelta(days=args.days)).strftime("%Y-%m-%d")
    new_search = search_new_repos(since, args.min_stars)
    for r in new_search.get("items", []):
        r["is_ai"] = looks_ai(r.get("description")) or looks_ai(" ".join(r.get("topics") or []))
        r["already_seen"] = dedup_key(r.get("full_name")) in seen_set
    t3 = iso(now_bj())

    news = collect_news(now, days=args.days)
    t4 = iso(now_bj())
    clusters = build_impact_clusters(news["items"], seen["urls"], now)
    top10, dropped_high_impact, tech_themes = select_top_and_themes(clusters)
    model_events = [c["event"] for c in clusters if c["event"]]
    ranked_news, _ranked_events = rank_news_for_draft(news["items"], seen["urls"])
    news["ranked_items"] = ranked_news[:12]
    news["clusters"] = clusters
    news["top10"] = top10
    news["dropped_high_impact"] = dropped_high_impact
    news["tech_themes"] = tech_themes
    news["recall_funnel"] = {
        "raw_seen": news["stats"]["raw_seen"],
        "duplicate_url": news["stats"]["duplicate_url"],
        "url_deduped": news["stats"]["url_deduped"],
        "in_window": sum(1 for x in news["items"] if x.get("in_window")),
        "clusters": len(clusters),
        "top": len(top10),
    }
    news["model_events"] = model_events
    try:
        news["reading"] = collect_reading_bodies(top10)
    except Exception as exc:
        news["reading"] = {}
        print("[warn] reading body extraction failed: " + repr(exc), file=sys.stderr)

    data = {
        "generated_at": iso(now_bj()),
        "collection_times": {
            "trendshift": f"{t0} → {t1}",
            "gitstars": f"{t1} → {t1b}",
            "github": f"{t1b} → {t3}",
            "news": f"{t3} → {t4}",
        },
        "window": {"start": iso(now - timedelta(days=args.days)), "end": iso(now)},
        "trendshift": trend,
        "gitstars": gitstars,
        "verified": verified,
        "new_repos": new_search,
        "news": news,
        "model_events": model_events,
        "seen": seen,
    }

    stamp = now.strftime("%Y%m%d")
    prefix = "scratch-" if args.scratch else ""
    json_path = DATA_DIR / f"{prefix}brief-{stamp}.json"
    draft_path = DATA_DIR / f"{prefix}draft-{stamp}.md"
    reading_path = DATA_DIR / f"{prefix}reading-{stamp}.md"
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    draft_md = build_draft(data)
    draft_path.write_text(draft_md, encoding="utf-8")
    reading_md = "\n".join([
        f"# AI 资讯精读版｜{iso(now_bj())}", "",
        "> 脚本规则生成：每条「详情」后附「主体摘要」（原文正文摘录，非独立事实核验）。"
        "厂商/作者/媒体数字须标口径；正文不可访问处标「待核实」。", "",
    ] + build_reading_section(data))
    reading_path.write_text(reading_md, encoding="utf-8")

    # Update seen list with repos surfaced today, so tomorrow avoids repeats.
    if not args.scratch:
        for r in verified:
            if r.get("full_name"):
                seen["repos"].append(dedup_key(r["full_name"]))
        for r in new_search.get("items", []):
            if r.get("is_ai") and r.get("full_name"):
                seen["repos"].append(dedup_key(r["full_name"]))
        for it in news.get("items", []):
            if it.get("url"):
                seen["urls"].append(it["url"])
        seen.setdefault("model_events", [])
        for ev in model_events:
            if ev["event_key"] not in seen["model_events"]:
                seen["model_events"].append(ev["event_key"])
        save_seen(seen)

    print(json.dumps({
        "json": str(json_path),
        "draft": str(draft_path),
        "reading": str(reading_path),
        "trendshift_ok": trend["ok"],
        "trendshift_items": len(trend.get("items", [])),
        "gitstars_ok": all(g.get("ok") for g in gitstars.values()) if gitstars else None,
        "gitstars_items": sum(len(g.get("items", [])) for g in gitstars.values()),
        "gitstars_ai": sum(
            1 for g in gitstars.values() for x in g.get("items", []) if x.get("is_ai")
        ),
        "verified": len(verified),
        "new_ai_repos": sum(1 for r in new_search.get("items", []) if r.get("is_ai") and not r.get("already_seen")),
        "news_items": sum(1 for x in news["items"] if x.get("in_window")),
        "model_events": len(model_events),
        "clusters": len(clusters),
        "top10": len(top10),
        "reading_ok": sum(1 for x in (news.get("reading") or {}).values() if x.get("ok")),
        "recall_funnel": news["recall_funnel"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
