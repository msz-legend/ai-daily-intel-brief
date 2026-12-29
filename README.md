# AI Daily Intel Brief

A Codex skill for concise, verified AI news briefs. It combines international reporting with Chinese public sources, distinguishes reporting from interpretation, and supports a separate 30-day community-context mode when explicitly requested. When briefs were skipped, it covers the gap as a declared catch-up window with per-item dates instead of pretending the gap was one day.

## What this repository provides

- **Agent skill** (`SKILL.md`): the verification rules and workflow for an agent that researches and writes the brief itself.
- **Deterministic collector** (`collector/collect.py`): one Python script that does the daily collection, GitHub-API verification, de-duplication, named-model detection, Top-10 impact scoring and close-reading extraction itself, then writes a Markdown draft. The agent only polishes that draft instead of re-searching the web — this is what makes daily scheduled runs cheap. Full configuration reference: [collector/README.md](collector/README.md).

## Collector quickstart (works with no API key)

```powershell
git clone https://github.com/msz-legend/ai-daily-intel-brief.git
cd ai-daily-intel-brief\collector
python collect.py --days 3 --min-stars 100
```

- Python 3.10+, standard library only. Outputs `data/draft-YYYYMMDD.md` (structured draft), `data/reading-YYYYMMDD.md` (close-reading version) and `data/brief-YYYYMMDD.json`; `seen.json` (committed here) is the cross-day de-dup ledger the run updates.
- No key is required: the default providers are `feeds,exa`, `feeds` (official RSS, arXiv, Google News, Hacker News Algolia) needs nothing, and a missing Exa setup is recorded as unavailable without blocking anything.
- Best news recall comes from the Exa provider: `pip install exa-py` and set `EXA_API_KEY` (get one at [exa.ai](https://exa.ai)). Optional, weakly depended.
- Add `--scratch` when testing so the ledger is not modified.

## Install

Clone the repository into the Codex skills directory:

```powershell
git clone https://github.com/msz-legend/ai-daily-intel-brief.git "$HOME/.codex/skills/ai-daily-intel-brief"
```

Restart Codex or start a new chat after installation. Invoke it with a request such as:

```text
$ai-daily-intel-brief Give me the latest China and global AI news.
```

## Requirements

- Skill mode: Codex (or another agent host that supports `SKILL.md` skills) plus the [`agent-reach`](https://github.com/Panniantong/Agent-Reach) skill, used for web research and public-page verification.
- Collector mode: Python 3.10+; `exa-py` optional and only enables the Exa search provider. Runs fine on `feeds` alone.
- `last30days` is optional and is used only when a user specifically requests a 30-day trend or community-reaction view.

The skill never asks for social-media credentials or browser cookies merely to improve coverage.

## Verification Rules

- Prefer primary announcements, regulators, research institutions, and established reporting.
- Verify publication date and distinguish it from the event date; check first-publication date so resurfaced older stories are excluded.
- Use aggregators for discovery only; two aggregators repeating each other are one source, not two.
- Do not treat a search-result snippet as proof of a claim.
- Attribute company plans, forecasts, and community sentiment; tag vendor and self-reported numbers.
- Read release limitations (license, hardware or model support, missing components) before implying a complete production stack.
- Label drafts, leaks, and paywalled reports as unconfirmed.
- If community coverage is partial, state what succeeded and what failed; do not infer silence.

## License

[MIT](LICENSE)
