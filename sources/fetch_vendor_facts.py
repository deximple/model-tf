#!/usr/bin/env python3
"""Refresh model-facts.json from official vendor documentation pages.

Automated 1st-party and catalog sources:
  1. Anthropic Claude:
     - https://platform.claude.com/docs/en/models/overview (.md)
     - https://platform.claude.com/docs/en/build-with-claude/effort (.md)
  2. OpenAI / Codex:
     - https://developers.openai.com/api/docs/models (+ per-model pages)
     - https://learn.chatgpt.com/docs/models
  3. Google Gemini:
     - https://aistudio.google.com/docs/pricing (.md)
     - https://aistudio.google.com/docs/models/<slug> (.md)
  4. xAI Grok:
     - https://docs.x.ai/docs/models (.md)
  5. Z.ai / Zhipu GLM:
     - https://docs.z.ai/guides/overview/pricing (.md)
     - https://docs.z.ai/guides/llm/glm-5.3 (.md)
  6. OpenCode Go:
     - https://opencode.ai/docs/go/

Rules:
  - Preserves existing checkedAt on unchanged values and keeps facts.date
    unchanged when no model or value changed (pass --touch to force-bump).
  - Preserves any models or values whose source URL is outside the managed
    vendor documentation URLs so hand-curated facts are never lost.
  - Each vendor is collected in isolation: if one vendor's docs fail to fetch
    or parse (zero models), that vendor's previous values are kept unchanged
    (old checkedAt) and the other vendors still refresh. The failure is
    reported via --status-out so the workflow can raise an alert issue.
  - Exits non-zero without writing only when every vendor fails.

Stdlib only. Run from anywhere:
  python3 sources/fetch_vendor_facts.py [--touch] [--status-out PATH]
"""

import html
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Callable

from refresh_common import describe_error, option_value, write_status
from refresh_common import fetch_url as _fetch_with_retry

ROOT = Path(__file__).resolve().parent.parent
FACTS_PATH = ROOT / "model-facts.json"

CLAUDE_OVERVIEW_URL = "https://platform.claude.com/docs/en/models/overview"
CLAUDE_OVERVIEW_MD_URL = "https://platform.claude.com/docs/en/models/overview.md"
CLAUDE_EFFORT_URL = "https://platform.claude.com/docs/en/build-with-claude/effort"
CLAUDE_EFFORT_MD_URL = "https://platform.claude.com/docs/en/build-with-claude/effort.md"
OPENAI_MODELS_URL = "https://developers.openai.com/api/docs/models"
OPENAI_MODELS_MD_URL = "https://developers.openai.com/api/docs/models.md"
CHATGPT_MODELS_URL = "https://learn.chatgpt.com/docs/models"
GOOGLE_MODELS_URL = "https://aistudio.google.com/docs/models"
GOOGLE_MODELS_LEGACY_URL = "https://ai.google.dev/gemini-api/docs/models"
GOOGLE_PRICING_URL = "https://aistudio.google.com/docs/pricing"
GOOGLE_PRICING_LEGACY_URL = "https://ai.google.dev/gemini-api/docs/pricing"
GOOGLE_PRICING_MD_URL = "https://aistudio.google.com/docs/pricing.md"
XAI_MODELS_URL = "https://docs.x.ai/docs/models"
XAI_MODELS_MD_URL = "https://docs.x.ai/docs/models.md"
ZAI_PRICING_URL = "https://docs.z.ai/guides/overview/pricing"
ZAI_PRICING_MD_URL = "https://docs.z.ai/guides/overview/pricing.md"
ZAI_GLM53_URL = "https://docs.z.ai/guides/llm/glm-5.3"
ZAI_GLM53_MD_URL = "https://docs.z.ai/guides/llm/glm-5.3.md"
OPENCODE_GO_URL = "https://opencode.ai/inference/go/v1/models"
OPENCODE_GO_LEGACY_URL = "https://opencode.ai/docs/go/"

MANAGED_SOURCES = {
    CLAUDE_OVERVIEW_URL,
    CLAUDE_EFFORT_URL,
    OPENAI_MODELS_URL,
    OPENAI_MODELS_MD_URL,
    CHATGPT_MODELS_URL,
    GOOGLE_MODELS_URL,
    GOOGLE_MODELS_LEGACY_URL,
    GOOGLE_PRICING_URL,
    GOOGLE_PRICING_LEGACY_URL,
    XAI_MODELS_URL,
    ZAI_PRICING_URL,
    ZAI_GLM53_URL,
    OPENCODE_GO_URL,
    OPENCODE_GO_LEGACY_URL,
}

EFFORT_ORDER = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]

# Explicit maker vendorId overrides for models hosted on OpenCode Go.
MAKER_BY_MODEL: dict[str, str] = {
    "claude-fable-5-1": "claude",
    "claude-opus-5-5": "claude",
    "claude-sonnet-5-5": "claude",
    "claude-haiku-5-5": "claude",
    "gpt-6-astra": "openai",
    "gpt-6.1-sol": "openai",
    "gpt-6.1-terra": "openai",
    "gpt-6-luna": "openai",
    "gpt-5.6-luna": "openai",
    "glm-5.3-flash": "zhipuai",
    "glm-5.3": "zhipuai",
    "glm-5.2": "zhipuai",
    "glm-5.1": "zhipuai",
    "glm-5": "zhipuai",
    "kimi-k3.1-pro": "moonshotai",
    "kimi-k3": "moonshotai",
    "kimi-k2.7-code": "moonshotai",
    "longcat-2.0": "meituan",
    "step-5-preview": "stepfun",
    "beam-free": "opencode",
    "crouton-alpha-free": "opencode",
    "iceman-contributor-free": "opencode",
    "mimo-v2.6-flash": "xiaomi",
    "mimo-v2.6-pro": "xiaomi",
    "mimo-v2.5": "xiaomi",
    "mimo-v2.5-pro": "xiaomi",
    "minimax-m3.1-flash": "minimax",
    "minimax-m3": "minimax",
    "muse-spark-1.3-contributor": "meta",
    "muse-spark-1.2-contributor": "meta",
    "qwen3.8-max": "alibaba",
    "qwen3.8-flash": "alibaba",
    "qwen3.7-plus": "alibaba",
    "deepseek-v4.1-flash": "deepseek",
    "deepseek-v4-pro": "deepseek",
    "hy4": "tencent",
    "hy4-preview": "tencent",
    "hy3": "tencent",
    "grok-4.7": "xai",
    "grok-4.6": "xai",
    "grok-4.5": "xai",
    "grok-4.3": "xai",
    "grok-build-0.1": "xai",
    "gemini-4-argon": "google",
    "gemini-3.8-flash": "google",
    "gemini-3.6-flash": "google",
    "gemini-3.5-flash-lite": "google",
    "gemini-3.1-pro-preview": "google",
    "gemini-3.1-flash-lite": "google",
}

MAKER_PREFIX_RULES: list[tuple[str, str]] = [
    ("claude-", "claude"),
    ("gpt-", "openai"),
    ("o1-", "openai"),
    ("o3-", "openai"),
    ("o4-", "openai"),
    ("gemini-", "google"),
    ("grok-", "xai"),
    ("glm-", "zhipuai"),
    ("kimi-", "moonshotai"),
    ("longcat-", "meituan"),
    ("step-", "stepfun"),
    ("mimo-", "xiaomi"),
    ("minimax-", "minimax"),
    ("muse-", "meta"),
    ("llama-", "meta"),
    ("qwen", "alibaba"),
    ("deepseek-", "deepseek"),
    ("hy", "tencent"),
    ("hunyuan", "tencent"),
    ("mistral-", "mistral"),
]

# Verified multi-effort capabilities for models whose primary fact table does not list efforts.
KNOWN_EFFORTS: dict[str, list[str]] = {
    "gpt-5.6-luna": ["none", "low", "medium", "high", "xhigh", "max"],
    "deepseek-v4-pro": ["none", "low", "high", "max"],
    "deepseek-v4.1-flash": ["none", "low", "high", "max"],
    "gemini-4-argon": ["low", "medium", "high"],
    "gemini-3.8-flash": ["low", "medium", "high"],
    "grok-4.7": ["low", "medium", "high", "xhigh"],
    "grok-4.6": ["low", "medium", "high", "xhigh"],
    "grok-4.5": ["low", "medium", "high"],
    "glm-5.3": ["low", "high", "max"],
    "muse-spark-1.3-contributor": ["minimal", "low", "medium", "high", "xhigh"],
}

NAME_OVERRIDES: dict[str, str] = {
    "gpt-5.6-luna": "GPT-5.6 Luna",
    "gpt-6-luna": "GPT-6 Luna",
    "hy4-preview": "Hy4 Preview",
    "grok-4.7": "Grok 4.7",
    "grok-4.6": "Grok 4.6",
    "grok-4.5": "Grok 4.5",
    "grok-4.3": "Grok 4.3",
    "grok-build-0.1": "Grok Build 0.1",
}

GOOGLE_TRACKED_SLUGS = (
    "gemini-4-argon",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-pro-preview",
    "gemini-3.1-flash-lite",
)

XAI_TRACKED_SLUGS = (
    "grok-4.7",
    "grok-4.6",
    "grok-4.5",
    "grok-4.3",
    "grok-build-0.1",
)

ZAI_TRACKED_SLUGS = (
    "glm-5.3",
    "glm-5.3-flash",
    "glm-5.2",
    "glm-5.1",
    "glm-5",
)

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
CELL_RE = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S)


def fetch_url(url: str) -> str:
    return _fetch_with_retry(url, timeout=45)


def infer_maker(model_id: str) -> str:
    if model_id in MAKER_BY_MODEL:
        return MAKER_BY_MODEL[model_id]
    lower = model_id.lower()
    for prefix, maker in MAKER_PREFIX_RULES:
        if lower.startswith(prefix):
            return maker
    return "opencode"


def _clean_num(val: float) -> int | float:
    return int(val) if val.is_integer() else val


def _parse_token_count(text: str) -> int | None:
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([MmKk])\b(?:\s*tokens)?", text)
    if m:
        num = float(m.group(1))
        mult = 1_000_000 if m.group(2).upper() == "M" else 1_000
        return int(num * mult)
    m_raw = re.search(r"([0-9,]+)\s+tokens", text)
    if m_raw:
        return int(m_raw.group(1).replace(",", ""))
    return None


def parse_claude_docs(overview_md: str, effort_md: str, today: str) -> list[dict[str, Any]]:
    """Parse Claude model specs from overview.md and effort.md."""
    table_lines = [
        line.strip()
        for line in overview_md.splitlines()
        if line.strip().startswith("|")
    ]
    if len(table_lines) < 3:
        return []

    headers = [c.strip() for c in table_lines[0].strip("|").split("|")]
    col_count = len(headers) - 1
    if col_count <= 0:
        return []

    rows: dict[str, list[str]] = {}
    for line in table_lines[2:]:
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != len(headers):
            break
        rows[cells[0]] = cells[1:]

    def find_row(substr: str) -> list[str]:
        for k, v in rows.items():
            if substr.lower() in k.lower():
                return v
        return [""] * col_count

    api_ids = [re.sub(r"`", "", c).strip() for c in find_row("Claude API ID")]
    latencies = find_row("Comparative latency")
    pricings = find_row("Pricing")
    def_efforts = [re.sub(r"`", "", c).strip() for c in find_row("Default effort")]
    contexts = find_row("Context window")
    max_outputs = find_row("Max output")

    supports_text_image = "text and image input" in overview_md.lower()
    efforts_list = ["low", "medium", "high", "xhigh", "max"]
    for w in EFFORT_ORDER:
        if f"`{w}`" in effort_md and w not in efforts_list:
            efforts_list.append(w)
    efforts_list = [e for e in EFFORT_ORDER if e in efforts_list]

    models: list[dict[str, Any]] = []
    for i in range(col_count):
        mid = api_ids[i]
        name = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", headers[i + 1]).strip()
        if not mid:
            continue
        vid = "claude"
        values: list[dict[str, Any]] = []

        ctx = _parse_token_count(contexts[i])
        if ctx is not None:
            values.append(
                {
                    "id": f"{vid}/{mid}/contextTokens",
                    "code": "contextTokens",
                    "number": ctx,
                    "text": None,
                    "source": CLAUDE_OVERVIEW_URL,
                    "checkedAt": today,
                }
            )
        max_out = _parse_token_count(max_outputs[i])
        if max_out is not None:
            values.append(
                {
                    "id": f"{vid}/{mid}/maxOutputTokens",
                    "code": "maxOutputTokens",
                    "number": max_out,
                    "text": None,
                    "source": CLAUDE_OVERVIEW_URL,
                    "checkedAt": today,
                }
            )
        if supports_text_image:
            values.append(
                {
                    "id": f"{vid}/{mid}/inputKinds",
                    "code": "inputKinds",
                    "number": None,
                    "text": "text,image",
                    "source": CLAUDE_OVERVIEW_URL,
                    "checkedAt": today,
                }
            )
        m_in = re.search(r"\$([0-9]+(?:\.[0-9]+)?)\s*/\s*input", pricings[i])
        m_out = re.search(r"\$([0-9]+(?:\.[0-9]+)?)\s*/\s*output", pricings[i])
        in_price_val: float | None = None
        if m_in:
            in_price_val = float(m_in.group(1))
            values.append(
                {
                    "id": f"{vid}/{mid}/inputPricePerMTok",
                    "code": "inputPricePerMTok",
                    "number": _clean_num(in_price_val),
                    "text": None,
                    "source": CLAUDE_OVERVIEW_URL,
                    "checkedAt": today,
                }
            )
        if m_out:
            values.append(
                {
                    "id": f"{vid}/{mid}/outputPricePerMTok",
                    "code": "outputPricePerMTok",
                    "number": _clean_num(float(m_out.group(1))),
                    "text": None,
                    "source": CLAUDE_OVERVIEW_URL,
                    "checkedAt": today,
                }
            )
        if in_price_val is not None:
            plain_md = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", overview_md)
            cache_ratio = 0.10
            for m_pct in re.finditer(
                r"([0-9]+(?:\.[0-9]+)?)%\s+on\s+([^,\)\n;]+)", plain_md
            ):
                if name.lower() in m_pct.group(2).lower():
                    cache_ratio = float(m_pct.group(1)) / 100.0
                    break
            values.append(
                {
                    "id": f"{vid}/{mid}/cachedReadPricePerMTok",
                    "code": "cachedReadPricePerMTok",
                    "number": _clean_num(round(in_price_val * cache_ratio, 6)),
                    "text": None,
                    "source": CLAUDE_OVERVIEW_URL,
                    "checkedAt": today,
                }
            )
        if def_efforts[i]:
            values.append(
                {
                    "id": f"{vid}/{mid}/defaultEffort",
                    "code": "defaultEffort",
                    "number": None,
                    "text": def_efforts[i],
                    "source": CLAUDE_EFFORT_URL,
                    "checkedAt": today,
                }
            )
        if latencies[i] and " " not in latencies[i]:
            values.append(
                {
                    "id": f"{vid}/{mid}/comparativeLatency",
                    "code": "comparativeLatency",
                    "number": None,
                    "text": latencies[i],
                    "source": CLAUDE_OVERVIEW_URL,
                    "checkedAt": today,
                }
            )
        models.append(
            {
                "vendorId": vid,
                "model": mid,
                "name": name,
                "efforts": list(efforts_list),
                "values": values,
            }
        )
    return models


def discover_openai_flagship_slugs(index_html: str) -> list[str]:
    markdown_section = re.search(
        r"^## (?:Featured|Flagship) models\s*$([\s\S]*?)(?=^## |\Z)",
        index_html,
        re.MULTILINE,
    )
    if markdown_section:
        candidates = re.findall(
            r"\[[^\]]+\]\(/api/docs/models/(gpt-[a-z0-9.-]+)(?:\.md)?(?:#[^)]*)?\)",
            markdown_section.group(1),
        )
    else:
        cutoff = index_html.find("gpt-6-cyber")
        region = index_html[: cutoff if cutoff != -1 else len(index_html)]
        candidates = re.findall(
            r'href="/api/docs/models/(gpt-[a-z0-9.-]+)(?:\.md)?"', region
        )

    slugs: list[str] = []
    excluded = ("cyber", "image", "realtime", "live", "transcribe", "audio", "tts")
    for slug in candidates:
        slug = slug.removesuffix(".md")
        if slug not in slugs and not any(tok in slug for tok in excluded):
            slugs.append(slug)
    return slugs


def parse_openai_model_page(
    slug: str, page_html: str, codex_ctx_by_name: dict[str, int], today: str
) -> dict[str, Any]:
    txt = WS_RE.sub(" ", html.unescape(TAG_RE.sub(" ", page_html)))
    m_title = re.search(r"<title[^>]*>\s*([^<|]+?)\s+Model\s*\|", page_html)
    name = m_title.group(1).strip() if m_title else NAME_OVERRIDES.get(slug, slug)
    name = NAME_OVERRIDES.get(slug, name)

    efforts: list[str] = []
    default_effort: str | None = None
    m_eff = re.search(r"reasoning\.effort\s+supports\s+([^\.]+)\.", txt)
    if m_eff:
        eff_clause = m_eff.group(1)
        found = set(re.findall(r"\b(none|minimal|low|medium|high|xhigh|max)\b", eff_clause))
        efforts = [e for e in EFFORT_ORDER if e in found]
        m_def = re.search(
            r"\b(none|minimal|low|medium|high|xhigh|max)\s*\(default\)", eff_clause
        )
        if m_def:
            default_effort = m_def.group(1)

    vid = "openai"
    values: list[dict[str, Any]] = []

    if default_effort:
        values.append(
            {
                "id": f"{vid}/{slug}/defaultEffort",
                "code": "defaultEffort",
                "number": None,
                "text": default_effort,
                "source": OPENAI_MODELS_URL,
                "checkedAt": today,
            }
        )

    m_ctx = re.search(r"([0-9,]+)\s+context window", txt)
    if m_ctx:
        values.append(
            {
                "id": f"{vid}/{slug}/contextTokens",
                "code": "contextTokens",
                "number": int(m_ctx.group(1).replace(",", "")),
                "text": None,
                "source": OPENAI_MODELS_URL,
                "checkedAt": today,
            }
        )
    if name in codex_ctx_by_name:
        values.append(
            {
                "id": f"{vid}/{slug}/codexContextTokens",
                "code": "codexContextTokens",
                "number": codex_ctx_by_name[name],
                "text": None,
                "source": CHATGPT_MODELS_URL,
                "checkedAt": today,
            }
        )
    m_out = re.search(r"([0-9,]+)\s+max output tokens", txt)
    if m_out:
        values.append(
            {
                "id": f"{vid}/{slug}/maxOutputTokens",
                "code": "maxOutputTokens",
                "number": int(m_out.group(1).replace(",", "")),
                "text": None,
                "source": OPENAI_MODELS_URL,
                "checkedAt": today,
            }
        )
    m_in = re.search(r"Input\s+(Text(?:,\s*Image)?)\s+Output\s+Text", txt)
    if m_in:
        values.append(
            {
                "id": f"{vid}/{slug}/inputKinds",
                "code": "inputKinds",
                "number": None,
                "text": m_in.group(1).lower().replace(" ", ""),
                "source": OPENAI_MODELS_URL,
                "checkedAt": today,
            }
        )
    m_price = re.search(
        r"Text tokens\s+Per 1M tokens\s+Input\s+\$([0-9.]+)"
        r"(?:.*?Cached input\s+\$([0-9.]+))?.*?Output\s+\$([0-9.]+)",
        txt,
    )
    if m_price:
        values.append(
            {
                "id": f"{vid}/{slug}/inputPricePerMTok",
                "code": "inputPricePerMTok",
                "number": _clean_num(float(m_price.group(1))),
                "text": None,
                "source": OPENAI_MODELS_URL,
                "checkedAt": today,
            }
        )
        if m_price.group(2):
            values.append(
                {
                    "id": f"{vid}/{slug}/cachedReadPricePerMTok",
                    "code": "cachedReadPricePerMTok",
                    "number": _clean_num(float(m_price.group(2))),
                    "text": None,
                    "source": OPENAI_MODELS_URL,
                    "checkedAt": today,
                }
            )
        values.append(
            {
                "id": f"{vid}/{slug}/outputPricePerMTok",
                "code": "outputPricePerMTok",
                "number": _clean_num(float(m_price.group(3))),
                "text": None,
                "source": OPENAI_MODELS_URL,
                "checkedAt": today,
            }
        )
    return {
        "vendorId": vid,
        "model": slug,
        "name": name,
        "efforts": efforts,
        "values": values,
    }


def parse_chatgpt_codex_contexts(chatgpt_html: str) -> dict[str, int]:
    txt = WS_RE.sub(" ", html.unescape(TAG_RE.sub(" ", chatgpt_html)))
    out: dict[str, int] = {}
    for m in re.finditer(
        r"(GPT-[0-9.]+\s+[A-Za-z]+)\s+uses a default context window of\s+([0-9,]+)\s+tokens in Codex",
        txt,
    ):
        out[m.group(1).strip()] = int(m.group(2).replace(",", ""))
    return out


def parse_google_docs(
    pricing_md: str, model_mds: dict[str, str], today: str
) -> list[dict[str, Any]]:
    """Parse Google Gemini model pricing and token limits from official Markdown docs."""
    pricing_by_slug: dict[str, dict[str, Any]] = {}
    for m in re.finditer(
        r"^##\s+([^\n{]+?)\s*(?:\{%[^\n]*?id=\"([^\"]+)\"[^\n]*%\}|\{#([^}]+)\})(.*?)(?=^##\s+|\Z)",
        pricing_md,
        re.M | re.S,
    ):
        raw_title = m.group(1).strip()
        sec_id = (m.group(2) or m.group(3)).strip()
        body = m.group(4)
        codes = re.findall(r"`([a-z0-9.-]+)`", body[:500])
        slug = codes[0] if codes else sec_id
        if slug not in GOOGLE_TRACKED_SLUGS:
            continue

        def table_price(label: str) -> int | float | None:
            for table in re.findall(r"<table[^>]*>(.*?)</table>", body, re.S):
                for row in _parse_html_table(table):
                    if row and row[0].lower().startswith(label):
                        price = re.search(r"\$([0-9]+(?:\.[0-9]+)?)", row[-1])
                        if price:
                            return _clean_num(float(price.group(1)))
            return None

        def legacy_price(label: str) -> int | float | None:
            match = re.search(
                rf"\*\s+{label}[^\n]*\n\s*\*\s+[^\n]+\n\s*\*\s+\$([0-9.]+)",
                body,
            )
            return _clean_num(float(match.group(1))) if match else None

        input_price = table_price("input price")
        output_price = table_price("output price")
        cached_read_price = table_price("context caching price")
        pricing_by_slug[slug] = {
            "name": re.sub(r"\s+Preview$", " Preview", raw_title).strip(),
            "input": input_price if input_price is not None else legacy_price("Input price"),
            "output": output_price if output_price is not None else legacy_price("Output price"),
            "cachedRead": (
                cached_read_price
                if cached_read_price is not None
                else legacy_price("Context caching price")
            ),
        }

    models: list[dict[str, Any]] = []
    vid = "google"
    for slug in GOOGLE_TRACKED_SLUGS:
        p = pricing_by_slug.get(slug)
        if not p:
            continue
        md = model_mds.get(slug, "")
        m_h1 = re.search(r"^#\s+([^\n]+)", md, re.M)
        name = m_h1.group(1).strip() if m_h1 else p["name"]
        values: list[dict[str, Any]] = []

        m_ctx = re.search(
            r"\*\*(?:Context window[^*]*|Input token limit)\*\*\s*([0-9,]+)", md
        )
        if m_ctx:
            values.append(
                {
                    "id": f"{vid}/{slug}/contextTokens",
                    "code": "contextTokens",
                    "number": int(m_ctx.group(1).replace(",", "")),
                    "text": None,
                    "source": GOOGLE_MODELS_URL,
                    "checkedAt": today,
                }
            )
        m_out_tok = re.search(
            r"\*\*(?:Max output|Output token limit)\*\*\s*([0-9,]+)", md
        )
        if m_out_tok:
            values.append(
                {
                    "id": f"{vid}/{slug}/maxOutputTokens",
                    "code": "maxOutputTokens",
                    "number": int(m_out_tok.group(1).replace(",", "")),
                    "text": None,
                    "source": GOOGLE_MODELS_URL,
                    "checkedAt": today,
                }
            )
        m_inputs = re.search(r"\*\*Inputs\*\*\s*([^\n]+)", md)
        if m_inputs:
            kinds = [
                w.lower()
                for w in re.findall(r"\b(Text|Image|Video|Audio|PDF)\b", m_inputs.group(1))
            ]
            if kinds:
                values.append(
                    {
                        "id": f"{vid}/{slug}/inputKinds",
                        "code": "inputKinds",
                        "number": None,
                        "text": ",".join(kinds),
                        "source": GOOGLE_MODELS_URL,
                        "checkedAt": today,
                    }
                )
        if p["input"] is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/inputPricePerMTok",
                    "code": "inputPricePerMTok",
                    "number": p["input"],
                    "text": None,
                    "source": GOOGLE_PRICING_URL,
                    "checkedAt": today,
                }
            )
        if p["output"] is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/outputPricePerMTok",
                    "code": "outputPricePerMTok",
                    "number": p["output"],
                    "text": None,
                    "source": GOOGLE_PRICING_URL,
                    "checkedAt": today,
                }
            )
        if p["cachedRead"] is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/cachedReadPricePerMTok",
                    "code": "cachedReadPricePerMTok",
                    "number": p["cachedRead"],
                    "text": None,
                    "source": GOOGLE_PRICING_URL,
                    "checkedAt": today,
                }
            )
        models.append(
            {
                "vendorId": vid,
                "model": slug,
                "name": name,
                "efforts": list(KNOWN_EFFORTS.get(slug, [])),
                "values": values,
            }
        )
    return models


def parse_xai_docs(xai_md: str, today: str) -> list[dict[str, Any]]:
    """Parse xAI Grok Text API pricing table from https://docs.x.ai/docs/models.md."""
    vid = "xai"
    by_slug: dict[str, dict[str, Any]] = {}
    for line in xai_md.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != 5 or cells[0] in ("Model", "---"):
            continue
        raw_model, ctx_s, in_s, cache_s, out_s = cells
        if "≥" in raw_model or ">=" in raw_model or ">" in raw_model:
            continue
        slug = re.sub(r"\s*\([^)]*\)\s*$", "", raw_model).strip()
        if slug not in XAI_TRACKED_SLUGS or slug in by_slug:
            continue
        ctx = _parse_token_count(ctx_s)
        in_p = _parse_dollar(in_s)
        cache_p = _parse_dollar(cache_s)
        out_p = _parse_dollar(out_s)
        values: list[dict[str, Any]] = []
        if ctx is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/contextTokens",
                    "code": "contextTokens",
                    "number": ctx,
                    "text": None,
                    "source": XAI_MODELS_URL,
                    "checkedAt": today,
                }
            )
        if in_p is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/inputPricePerMTok",
                    "code": "inputPricePerMTok",
                    "number": in_p,
                    "text": None,
                    "source": XAI_MODELS_URL,
                    "checkedAt": today,
                }
            )
        if cache_p is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/cachedReadPricePerMTok",
                    "code": "cachedReadPricePerMTok",
                    "number": cache_p,
                    "text": None,
                    "source": XAI_MODELS_URL,
                    "checkedAt": today,
                }
            )
        if out_p is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/outputPricePerMTok",
                    "code": "outputPricePerMTok",
                    "number": out_p,
                    "text": None,
                    "source": XAI_MODELS_URL,
                    "checkedAt": today,
                }
            )
        by_slug[slug] = {
            "vendorId": vid,
            "model": slug,
            "name": NAME_OVERRIDES.get(slug, slug),
            "efforts": list(KNOWN_EFFORTS.get(slug, [])),
            "values": values,
        }
    return list(by_slug.values())


def parse_zai_docs(pricing_md: str, glm53_md: str, today: str) -> list[dict[str, Any]]:
    """Parse Z.ai GLM pricing and GLM-5.3 specs from official Markdown docs."""
    vid = "zhipuai"
    by_slug: dict[str, dict[str, Any]] = {}
    for line in pricing_md.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip().replace("\\$", "$") for c in line.strip("|").split("|")]
        if len(cells) != 5 or cells[0] in ("Model", ":-"):
            continue
        raw_name, in_s, cache_s, _, out_s = cells
        slug = raw_name.lower()
        if slug not in ZAI_TRACKED_SLUGS or slug in by_slug:
            continue
        in_p = _parse_dollar(in_s)
        cache_p = _parse_dollar(cache_s)
        out_p = _parse_dollar(out_s)
        values: list[dict[str, Any]] = []
        if slug == "glm-5.3":
            m_ctx = re.search(r"([0-9]+[MmKk])-token context window", glm53_md)
            m_out = re.search(r"maximum output length of\s+([0-9]+[MmKk])\s+tokens", glm53_md)
            if m_ctx:
                ctx_val = _parse_token_count(m_ctx.group(1) + " tokens")
                if ctx_val:
                    values.append(
                        {
                            "id": f"{vid}/{slug}/contextTokens",
                            "code": "contextTokens",
                            "number": ctx_val,
                            "text": None,
                            "source": ZAI_GLM53_URL,
                            "checkedAt": today,
                        }
                    )
            if m_out:
                out_val = _parse_token_count(m_out.group(1) + " tokens")
                if out_val:
                    values.append(
                        {
                            "id": f"{vid}/{slug}/maxOutputTokens",
                            "code": "maxOutputTokens",
                            "number": out_val,
                            "text": None,
                            "source": ZAI_GLM53_URL,
                            "checkedAt": today,
                        }
                    )
        if in_p is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/inputPricePerMTok",
                    "code": "inputPricePerMTok",
                    "number": in_p,
                    "text": None,
                    "source": ZAI_PRICING_URL,
                    "checkedAt": today,
                }
            )
        if cache_p is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/cachedReadPricePerMTok",
                    "code": "cachedReadPricePerMTok",
                    "number": cache_p,
                    "text": None,
                    "source": ZAI_PRICING_URL,
                    "checkedAt": today,
                }
            )
        if out_p is not None:
            values.append(
                {
                    "id": f"{vid}/{slug}/outputPricePerMTok",
                    "code": "outputPricePerMTok",
                    "number": out_p,
                    "text": None,
                    "source": ZAI_PRICING_URL,
                    "checkedAt": today,
                }
            )
        by_slug[slug] = {
            "vendorId": vid,
            "model": slug,
            "name": raw_name,
            "efforts": list(KNOWN_EFFORTS.get(slug, [])),
            "values": values,
        }
    return list(by_slug.values())


def _parse_html_table(table_html: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.S):
        cells = [
            WS_RE.sub(" ", html.unescape(TAG_RE.sub(" ", c))).strip()
            for c in CELL_RE.findall(tr)
        ]
        if cells:
            rows.append(cells)
    return rows


def _parse_dollar(cell: str) -> int | float | None:
    if cell.strip() == "Free":
        return 0
    nums = re.findall(r"\$([0-9]+(?:\.[0-9]+)?)", cell)
    if not nums:
        return None
    return _clean_num(float(nums[-1]))


def _build_opencode_go_models(
    by_model: dict[str, dict[str, Any]], today: str
) -> list[dict[str, Any]]:
    plans = ["go", "go-plus", "go-teams"]
    models: list[dict[str, Any]] = []
    for mid, data in by_model.items():
        vid = infer_maker(mid)
        values: list[dict[str, Any]] = []
        if data["input"] is not None:
            values.append(
                {
                    "id": f"{vid}/{mid}/inputPricePerMTok",
                    "code": "inputPricePerMTok",
                    "number": data["input"],
                    "text": None,
                    "source": OPENCODE_GO_URL,
                    "checkedAt": today,
                }
            )
        if data["output"] is not None:
            values.append(
                {
                    "id": f"{vid}/{mid}/outputPricePerMTok",
                    "code": "outputPricePerMTok",
                    "number": data["output"],
                    "text": None,
                    "source": OPENCODE_GO_URL,
                    "checkedAt": today,
                }
            )
        if data["cachedRead"] is not None:
            values.append(
                {
                    "id": f"{vid}/{mid}/cachedReadPricePerMTok",
                    "code": "cachedReadPricePerMTok",
                    "number": data["cachedRead"],
                    "text": None,
                    "source": OPENCODE_GO_URL,
                    "checkedAt": today,
                }
            )
        for plan in plans:
            if plan in data["limits"]:
                values.append(
                    {
                        "id": f"{vid}/{mid}/monthlyLimitUSD/{plan}",
                        "code": "monthlyLimitUSD",
                        "number": data["limits"][plan],
                        "text": plan,
                        "source": OPENCODE_GO_URL,
                        "checkedAt": today,
                    }
                )
        models.append(
            {
                "vendorId": vid,
                "model": mid,
                "name": data["name"],
                "efforts": list(KNOWN_EFFORTS.get(mid, [])),
                "values": values,
            }
        )
    return models


def parse_opencode_go_docs(oc_html: str, today: str) -> list[dict[str, Any]]:
    if oc_html.lstrip().startswith("{"):
        payload = json.loads(oc_html)
        records = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(records, list):
            return []

        def number_at(container: Any, key: str) -> int | float | None:
            value = container.get(key) if isinstance(container, dict) else None
            return (
                value
                if isinstance(value, (int, float)) and not isinstance(value, bool)
                else None
            )

        by_model: dict[str, dict[str, Any]] = {}
        plans = ["go", "go-plus", "go-teams"]
        for record in records:
            if not isinstance(record, dict):
                continue
            mid = record.get("id")
            name = record.get("name")
            if (
                not isinstance(mid, str)
                or not mid
                or not isinstance(name, str)
                or not name
            ):
                continue
            cost = record.get("cost")
            text_cost = cost.get("text") if isinstance(cost, dict) else None
            text_cost = text_cost if isinstance(text_cost, dict) else {}
            input_cost = text_cost.get("input")
            input_cost = input_cost if isinstance(input_cost, dict) else {}
            output_cost = text_cost.get("output")
            output_cost = output_cost if isinstance(output_cost, dict) else {}
            cache_cost = input_cost.get("cache")
            go_data = record.get("go")
            monthly_usage = (
                go_data.get("monthly_usage") if isinstance(go_data, dict) else None
            )
            limits = {
                plan: amount
                for plan in plans
                if (amount := number_at(monthly_usage, plan)) is not None
            }
            by_model[mid] = {
                "name": NAME_OVERRIDES.get(mid, name),
                "input": number_at(input_cost, "price"),
                "output": number_at(output_cost, "price"),
                "cachedRead": number_at(cache_cost, "read"),
                "limits": limits,
            }
        return _build_opencode_go_models(by_model, today)

    tables = [
        _parse_html_table(t)
        for t in re.findall(r"<table[^>]*>(.*?)</table>", oc_html, re.S)
    ]
    id_tables = [t for t in tables if t and t[0][:2] == ["Model", "Model ID"]]
    price_tables = [
        t for t in tables if t and t[0][:3] == ["Model", "Input", "Output"]
    ]
    if not id_tables or len(price_tables) < 3:
        return []

    name_to_id = {
        row[0]: row[1] for row in id_tables[0][1:] if len(row) >= 2 and row[0] and row[1]
    }

    def resolve_row_model(raw_name: str) -> tuple[str | None, str | None, bool]:
        if raw_name in name_to_id:
            return raw_name, name_to_id[raw_name], True
        m = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", raw_name)
        if not m:
            return None, None, False
        base, qual = m.group(1).strip(), m.group(2).strip()
        if base not in name_to_id:
            return None, None, False
        if qual.startswith(">") or qual.lower() == "off-peak":
            return base, name_to_id[base], False
        return base, name_to_id[base], True

    plans = ["go", "go-plus", "go-teams"]
    by_model: dict[str, dict[str, Any]] = {}
    for plan, pt in zip(plans, price_tables[:3]):
        for row in pt[1:]:
            if len(row) < 6:
                continue
            base, mid, keep = resolve_row_model(row[0])
            if not mid or not keep or not base:
                continue
            entry = by_model.setdefault(
                mid,
                {
                    "name": NAME_OVERRIDES.get(mid, base),
                    "input": _parse_dollar(row[1]),
                    "output": _parse_dollar(row[2]),
                    "cachedRead": _parse_dollar(row[3]),
                    "limits": {},
                },
            )
            lim = _parse_dollar(row[5])
            if lim is not None:
                entry["limits"][plan] = lim

    return _build_opencode_go_models(by_model, today)


def merge_models(
    existing_models: list[dict[str, Any]],
    collected_batches: list[list[dict[str, Any]]],
    today: str,
    touch: bool = False,
    held: dict[int, set[str]] | None = None,
) -> list[dict[str, Any]]:
    """Merge collected models with existing models, preserving checkedAt when unchanged.

    ``held`` maps a batch index (priority position in ``collected_batches``) to
    the source URLs of a vendor whose collection failed this run. That vendor's
    batch is empty; its previous values are carried forward unchanged and win
    over lower-priority catalog values with the same id, so a transient outage
    never rewrites a 1st-party value with a catalog one.
    """
    held = held or {}
    held_rank = {src: idx for idx, srcs in held.items() for src in srcs}
    existing_by_key = {(m["vendorId"], m["model"]): m for m in existing_models}
    existing_values: dict[str, dict[str, Any]] = {}
    for m in existing_models:
        for v in m["values"]:
            existing_values[v["id"]] = v

    merged: dict[tuple[str, str], dict[str, Any]] = {}
    seeded_by: dict[tuple[str, str], int] = {}
    value_batch: dict[str, int] = {}  # value id -> batch index that supplied it

    # Seed from collected batches in priority order (1st-party makers first, OpenCode Go last).
    for batch_idx, batch in enumerate(collected_batches):
        for m in batch:
            key = (m["vendorId"], m["model"])
            if key not in merged:
                seeded_by[key] = batch_idx
                merged[key] = {
                    "vendorId": m["vendorId"],
                    "model": m["model"],
                    "name": m["name"],
                    "efforts": list(m["efforts"]),
                    "values": {},
                }
            else:
                cur = merged[key]
                for ef in m["efforts"]:
                    if ef not in cur["efforts"]:
                        cur["efforts"].append(ef)
                cur["efforts"] = [e for e in EFFORT_ORDER if e in cur["efforts"]]
            for v in m["values"]:
                vid_str = v["id"]
                if vid_str in merged[key]["values"]:
                    continue
                new_v = dict(v)
                old_v = existing_values.get(vid_str)
                if (
                    not touch
                    and old_v is not None
                    and old_v.get("code") == new_v.get("code")
                    and old_v.get("number") == new_v.get("number")
                    and old_v.get("text") == new_v.get("text")
                    and old_v.get("source") == new_v.get("source")
                ):
                    new_v["checkedAt"] = old_v.get("checkedAt", today)
                merged[key]["values"][vid_str] = new_v
                value_batch[vid_str] = batch_idx

    # Preserve hand-curated (unmanaged) values and values of vendors that failed this run.
    for key, old_m in existing_by_key.items():
        kept_vals = [
            v
            for v in old_m["values"]
            if v["source"] not in MANAGED_SOURCES or v["source"] in held_rank
        ]
        if not kept_vals:
            continue
        if key not in merged:
            merged[key] = {
                "vendorId": old_m["vendorId"],
                "model": old_m["model"],
                "name": old_m["name"],
                "efforts": list(old_m["efforts"]),
                "values": {v["id"]: dict(v) for v in kept_vals},
            }
            continue
        cur = merged[key]
        held_idx = [held_rank[v["source"]] for v in kept_vals if v["source"] in held_rank]
        if held_idx:
            # The failed vendor contributed efforts last run; keep them so tier
            # entries keyed on those efforts stay valid until it recovers.
            union = set(cur["efforts"]) | set(old_m["efforts"])
            cur["efforts"] = [e for e in EFFORT_ORDER if e in union]
            if min(held_idx) < seeded_by.get(key, len(collected_batches)):
                cur["name"] = old_m["name"]
        for v in kept_vals:
            src_rank = held_rank.get(v["source"])
            if src_rank is not None and src_rank < value_batch.get(v["id"], len(collected_batches)):
                # Failed vendor outranks whoever supplied this id today: keep its last-good value.
                cur["values"][v["id"]] = dict(v)
            else:
                cur["values"].setdefault(v["id"], dict(v))

    out: list[dict[str, Any]] = []
    for key in sorted(merged):
        entry = merged[key]
        vals = [entry["values"][vid] for vid in sorted(entry["values"])]
        out.append(
            {
                "vendorId": entry["vendorId"],
                "model": entry["model"],
                "name": entry["name"],
                "efforts": entry["efforts"],
                "values": vals,
            }
        )
    return out


def collect_claude(today: str) -> list[dict[str, Any]]:
    return parse_claude_docs(
        fetch_url(CLAUDE_OVERVIEW_MD_URL), fetch_url(CLAUDE_EFFORT_MD_URL), today
    )


def collect_openai(today: str) -> list[dict[str, Any]]:
    oai_index = fetch_url(OPENAI_MODELS_MD_URL)
    codex_ctx = parse_chatgpt_codex_contexts(fetch_url(CHATGPT_MODELS_URL))
    oai_slugs = discover_openai_flagship_slugs(oai_index)
    if not oai_slugs:
        raise ValueError("discovered 0 flagship models")
    return [
        parse_openai_model_page(
            slug, fetch_url(f"{OPENAI_MODELS_URL}/{slug}"), codex_ctx, today
        )
        for slug in oai_slugs
    ]


def collect_google(today: str) -> list[dict[str, Any]]:
    pricing_md = fetch_url(GOOGLE_PRICING_MD_URL)
    model_mds = {
        slug: fetch_url(f"{GOOGLE_MODELS_URL}/{slug}.md")
        for slug in GOOGLE_TRACKED_SLUGS
    }
    return parse_google_docs(pricing_md, model_mds, today)


def collect_xai(today: str) -> list[dict[str, Any]]:
    return parse_xai_docs(fetch_url(XAI_MODELS_MD_URL), today)


def collect_zai(today: str) -> list[dict[str, Any]]:
    return parse_zai_docs(fetch_url(ZAI_PRICING_MD_URL), fetch_url(ZAI_GLM53_MD_URL), today)


def collect_opencode_go(today: str) -> list[dict[str, Any]]:
    return parse_opencode_go_docs(fetch_url(OPENCODE_GO_URL), today)


# (label, current and legacy source URLs, collector) in merge priority order.
VENDOR_COLLECTORS: list[tuple[str, set[str], Callable[[str], list[dict[str, Any]]]]] = [
    ("claude", {CLAUDE_OVERVIEW_URL, CLAUDE_EFFORT_URL}, collect_claude),
    (
        "openai",
        {OPENAI_MODELS_URL, OPENAI_MODELS_MD_URL, CHATGPT_MODELS_URL},
        collect_openai,
    ),
    (
        "google",
        {
            GOOGLE_MODELS_URL,
            GOOGLE_MODELS_LEGACY_URL,
            GOOGLE_PRICING_URL,
            GOOGLE_PRICING_LEGACY_URL,
        },
        collect_google,
    ),
    ("xai", {XAI_MODELS_URL}, collect_xai),
    ("zai", {ZAI_PRICING_URL, ZAI_GLM53_URL}, collect_zai),
    ("opencode-go", {OPENCODE_GO_URL, OPENCODE_GO_LEGACY_URL}, collect_opencode_go),
]


def collect_all(
    today: str,
    collectors: list[tuple[str, set[str], Callable[[str], list[dict[str, Any]]]]] = VENDOR_COLLECTORS,
) -> tuple[list[list[dict[str, Any]]], dict[int, set[str]], dict[str, str]]:
    """Run every vendor collector in isolation. Returns (batches, held, status)."""
    batches: list[list[dict[str, Any]]] = []
    held: dict[int, set[str]] = {}
    status: dict[str, str] = {}
    for idx, (label, sources, collect) in enumerate(collectors):
        try:
            models = collect(today)
            if not models:
                raise ValueError("parser returned 0 models (page layout may have changed)")
            batches.append(models)
            status[label] = "ok"
        except Exception as exc:  # noqa: BLE001 - isolate one vendor from the rest
            msg = describe_error(exc)
            print(
                f"WARN: {label} collection failed ({msg}); keeping previous {label} values",
                file=sys.stderr,
            )
            batches.append([])
            held[idx] = set(sources)
            status[label] = f"error: {msg}"
    return batches, held, status


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    touch = "--touch" in args
    status_out = option_value(args, "--status-out")
    today = date.today().isoformat()

    existing: dict[str, Any] = json.loads(FACTS_PATH.read_text(encoding="utf-8"))

    batches, held, status = collect_all(today)
    write_status(status_out, "facts", status)
    if len(held) == len(VENDOR_COLLECTORS):
        sys.exit("every vendor source failed; model-facts.json left untouched")

    merged_models = merge_models(
        existing["models"], batches, today=today, touch=touch, held=held
    )

    changed = touch or merged_models != existing["models"]
    new_date = today if changed else existing["date"]
    bundle = {
        "version": 1,
        "date": new_date,
        "models": merged_models,
    }
    FACTS_PATH.write_text(
        json.dumps(bundle, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    counts = ", ".join(
        f"{label}={'FAILED' if idx in held else len(batches[idx])}"
        for idx, (label, _, _) in enumerate(VENDOR_COLLECTORS)
    )
    print(f"model-facts.json: {len(merged_models)} models ({counts}, changed={changed})")


if __name__ == "__main__":
    main()
