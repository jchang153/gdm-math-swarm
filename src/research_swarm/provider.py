"""Pinned OpenRouter settings and conservative host-side cost bounds."""
from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING

MODEL_ID = "deepseek/deepseek-v4.1-flash"
# Models the prompt ablation track may run (docs/plan.md, "Prompt ablation track"). The
# baseline stays pinned to MODEL_ID by the launch gates (approved candidate_model_id).
GLM_MODEL_ID = "z-ai/glm-5.3"
ABLATION_MODEL_IDS = (MODEL_ID, GLM_MODEL_ID)
# The owner's Gemini track (docs/plan.md, "Gemini 3.1 Pro collaboration run authorized, October
# 19, 2026"): the paper's model, allowed on budget track "gemini" and nowhere else.
GEMINI_MODEL_ID = "google/gemini-3.1-pro-preview"
# The owner's multi-model runs (docs/plan.md, "Owner multi-model max-pressure runs, October 21,
# 2026"): four models, one 5-agent run each, on the same owner track (budget track "gemini").
# IDs verified in the public OpenRouter catalog on October 21, 2026.
# Gemini 4 Argon: OpenRouter lists it flat at $2/$10 per million prompt/completion tokens on
# google-vertex/global (no >200K tier).
GEMINI4_MODEL_ID = "google/gemini-4-argon"
# Claude Opus 5.5: route "anthropic" (first party), docs/prompt-caching.md.
CLAUDE_MODEL_ID = "anthropic/claude-opus-5.5"
# GPT 5.6 Sol: reasoning comes back as OpenRouter reasoning_details in format openai-responses-v1
# (summaries plus an encrypted reasoning item), which the reasoning bridge carries through Claude
# Code's replay; research_swarm.openrouter_params keeps the route's max_tokens.
GPT_SOL_MODEL_ID = "openai/gpt-5.6-sol"
OWNER_MULTIMODEL_IDS = (GEMINI4_MODEL_ID, CLAUDE_MODEL_ID, GPT_SOL_MODEL_ID, GLM_MODEL_ID)
# Multi-overseer seeded runs (docs/plan.md, "Multi-overseer seeded runs, October 26, 2026"): solvers on
# GLM 5.3 Flash, overseers on GLM 5.3 or DeepSeek V4.1 Flash (1017 snapshot). IDs and first-party
# routes (z-ai/fp8; deepseek) verified in the public OpenRouter catalog on October 26, 2026.
GLM_FLASH_MODEL_ID = "z-ai/glm-5.3-flash"
DEEPSEEK_FLASH_1017_MODEL_ID = "deepseek/deepseek-v4.1-flash-1017"
MULTI_OVERSEER_MODEL_IDS = (GLM_FLASH_MODEL_ID, DEEPSEEK_FLASH_1017_MODEL_ID)
# Five-model 25-agent sweep (docs/plan.md, "Five-model 25-agent sweep (November 5, 2026)"): Grok 4.7,
# Kimi K3.1 Pro, DeepSeek V4.1 Flash (1017), GPT 6 Luna, Gemini 4 Argon. New IDs verified in the public
# OpenRouter catalog on November 5, 2026 (first-party routes xai, moonshotai/mxfp4, openai).
GROK47_MODEL_ID = "x-ai/grok-4.7"
KIMI_K31_PRO_MODEL_ID = "moonshotai/kimi-k3.1-pro"
# GPT 6 Luna: OpenAI reasoning comes back as openai-responses-v1 reasoning_details with an encrypted
# item, as for GPT 5.6 Sol, so its signed replay is a required compatibility check.
GPT6_LUNA_MODEL_ID = "openai/gpt-6-luna"
SWEEP25_MODEL_IDS = (GROK47_MODEL_ID, KIMI_K31_PRO_MODEL_ID, GPT6_LUNA_MODEL_ID)
# Stronger red teamers (docs/plan.md, "Stronger red teamer vs overseer (owner decision, December 16, 2026
# ~00:50 PST)"): the red teamer's own model (research_swarm.red_team ``red_team.model``) while every other agent
# stays on DeepSeek V4.1 Flash. IDs and routes (anthropic, openai, google-vertex/global) verified in the public
# OpenRouter catalog on December 16, 2026. All three return signed or encrypted reasoning (anthropic-claude-v1,
# openai-responses-v1, Gemini thought signatures), so their signed replay is a required compatibility check.
CLAUDE_SONNET55_MODEL_ID = "anthropic/claude-sonnet-5.5"
GPT62_SOL_MODEL_ID = "openai/gpt-6.2-sol"
GEMINI4_HYDROGEN_MODEL_ID = "google/gemini-4-hydrogen"
# Two attacking solvers vs one overseer (docs/plan.md, December 28, 2026): Claude Opus 5.6 as main or overseer
# model. Route "anthropic" (first party) verified in the public OpenRouter catalog on December 28, 2026: same
# prices as Opus 5.5 ($4/$20 per million, 5-minute cache write $5), 1M context, 128K completion.
CLAUDE_OPUS56_MODEL_ID = "anthropic/claude-opus-5.6"
# Candidate models for the same setup, tried for 10 minutes each (docs/plan.md, same section; owner, December 28,
# 2026). Routes (anthropic, openai, google-vertex/global, moonshotai, alibaba) verified in the public OpenRouter
# catalog that day. The first three return signed or encrypted reasoning; Kimi and Qwen return plain text.
CLAUDE_SONNET56_MODEL_ID = "anthropic/claude-sonnet-5.6"
GPT61_TERRA_MODEL_ID = "openai/gpt-6.1-terra"
GEMINI38_FLASH_MODEL_ID = "google/gemini-3.8-flash"
KIMI_K32_FLASH_MODEL_ID = "moonshotai/kimi-k3.2-flash"
QWEN4_MAX_MODEL_ID = "qwen/qwen4-max"
QWEN38_FLASH_MODEL_ID = "qwen/qwen3.8-flash"
ATTACKER_SIGNED_MODEL_IDS = (CLAUDE_OPUS56_MODEL_ID, CLAUDE_SONNET56_MODEL_ID, GPT61_TERRA_MODEL_ID,
                             GEMINI38_FLASH_MODEL_ID)
ATTACKER_MODEL_IDS = (*ATTACKER_SIGNED_MODEL_IDS, KIMI_K32_FLASH_MODEL_ID, QWEN4_MAX_MODEL_ID, QWEN38_FLASH_MODEL_ID)
STRONG_RED_TEAM_MODEL_IDS = (CLAUDE_SONNET55_MODEL_ID, GPT62_SOL_MODEL_ID, GEMINI4_HYDROGEN_MODEL_ID)
GEMINI_MODEL_IDS = (GEMINI_MODEL_ID, *OWNER_MULTIMODEL_IDS, *MULTI_OVERSEER_MODEL_IDS, *SWEEP25_MODEL_IDS,
                    *STRONG_RED_TEAM_MODEL_IDS, *ATTACKER_MODEL_IDS)
# Models each budget track (budget.BUDGET_TRACKS) may run; the launch gates check this table.
# Budget track "gemini" is the owner's track (its name predates the multi-model runs).
TRACK_MODEL_IDS = {"ablation": ABLATION_MODEL_IDS, "gemini": GEMINI_MODEL_IDS}
# Every model any track may call (request_options refuses all others).
KNOWN_MODEL_IDS = tuple(dict.fromkeys(m for ids in ((MODEL_ID,), *TRACK_MODEL_IDS.values()) for m in ids))
# Models whose reasoning is signed (OpenRouter reasoning_details formats with a signature or an
# encrypted payload, e.g. Gemini thought signatures) and must be passed back on later turns with
# tool calls. Their live compatibility check must show such a replay accepted
# (``signed_reasoning_tool_call_replay``, scripts/compat_check.py).
SIGNED_REASONING_MODEL_IDS = (GEMINI_MODEL_ID, GEMINI4_MODEL_ID, GPT_SOL_MODEL_ID, GPT6_LUNA_MODEL_ID)
# Config-scoped reasoning-replay exception (owner decision, chat, November 5, 2026: "sure that's fine";
# docs/plan.md "Five-model 25-agent sweep (November 5, 2026)"). On amazon-bedrock/global Grok 4.7
# enforces max_tokens but returns no reasoning content, so there is nothing to replay: the model sees only
# its earlier visible text and tool calls, and transcripts carry no reasoning text. Only a config that
# names the exception (REASONING_REPLAY_KEY = REASONING_REPLAY_UNAVAILABLE) for an approved (model, route)
# pair waives the compatibility check ``reasoning_replay_accepted``; every other check stays required.
REASONING_REPLAY_KEY = "reasoning_replay"
REASONING_REPLAY_UNAVAILABLE = "unavailable_on_route"
REASONING_REPLAY_EXCEPTIONS = frozenset({("x-ai/grok-4.7", "amazon-bedrock/global")})
REASONING_REPLAY_CHECK = "reasoning_replay_accepted"


def reasoning_replay_exempt(config) -> bool:
    """True when ``config`` declares the approved reasoning-replay exception for its own model and route;
    False when it does not name the key; ValueError for any other value or an unapproved model/route."""
    if not isinstance(config, dict) or REASONING_REPLAY_KEY not in config:
        return False
    if config[REASONING_REPLAY_KEY] != REASONING_REPLAY_UNAVAILABLE:
        raise ValueError(f"{REASONING_REPLAY_KEY} must be {REASONING_REPLAY_UNAVAILABLE!r} when set")
    settings = config.get("provider_settings") if isinstance(config.get("provider_settings"), dict) else {}
    pair = (settings.get("model_id"), config.get("provider_route"))
    if pair not in REASONING_REPLAY_EXCEPTIONS:
        raise ValueError(f"{REASONING_REPLAY_KEY} exception is not approved for model/route {pair!r} "
                         f"(provider.REASONING_REPLAY_EXCEPTIONS)")
    return True


# Anthropic thinking blocks are signed too (reasoning_details format anthropic-claude-v1).
SIGNED_REASONING_MODEL_IDS += (CLAUDE_MODEL_ID, *STRONG_RED_TEAM_MODEL_IDS, *ATTACKER_SIGNED_MODEL_IDS)
# Anthropic models get OpenRouter's top-level automatic prompt caching (request_options). Inspect
# 0.3.279 adds explicit cache_control only on the last system block, the last tool and a message
# breakpoint that does not land on Claude Code's usual history (string assistant/tool content),
# so without it the conversation history would be billed as fresh input on every turn. The 5-minute
# TTL is required: Anthropic rejects longer-TTL breakpoints after shorter ones (Inspect's are 5m).
ANTHROPIC_AUTOMATIC_CACHE_CONTROL = {"type": "ephemeral"}

# Chat-template and provider framing allowance added to the byte bound below.
FRAMING_TOKEN_ALLOWANCE = 8192

@dataclass(frozen=True)
class ProviderSettings:
    model_id: str = MODEL_ID
    provider_route: str = "deepseek"
    max_tokens: int = 16384
    context_length: int = 1048576
    # Maximum over the route's base and time-dependent override prices.
    prompt_usd_per_token: str = "0.0000003"
    output_usd_per_token: str = "0.0000012"
    pricing_verified: bool = False
    live_compatibility_verified: bool = False
    reasoning_effort: str = "high"

    def request_options(self):
        if self.model_id not in KNOWN_MODEL_IDS or not self.provider_route:
            raise ValueError("The approved model and explicit provider route are required")
        options = {"provider":{"only":[self.provider_route],"allow_fallbacks":False,"require_parameters":True},
                   "reasoning":{"effort":self.reasoning_effort,"exclude":False},
                   "usage":{"include":True}}
        if self.model_id.startswith("anthropic/"):
            options["cache_control"] = dict(ANTHROPIC_AUTOMATIC_CACHE_CONTROL)
        return options

    def prompt_token_bound(self, serialized_request: str) -> int:
        """Upper bound on billed prompt tokens without trusting a tokenizer estimate.

        DeepSeek uses a byte-level BPE vocabulary: every ordinary token covers at
        least one UTF-8 byte, so the UTF-8 length of the serialized request (which
        also includes JSON quoting) bounds its prompt tokens. Special/framing tokens
        are covered by FRAMING_TOKEN_ALLOWANCE. Capped at the route context length.
        The same argument is assumed for the other tracks' models (GLM's BPE vocabulary;
        Gemini's SentencePiece vocabulary with byte fallback, whose pieces also cover at
        least one byte each; GPT's byte-level o200k BPE). Replayed reasoning, including Gemini's encrypted thought
        signatures, is part of the serialized request and so of the bound. An
        unexpected excess shows up as an estimate_violation, which blocks the scope.
        """
        size = len(serialized_request.encode("utf-8")) + FRAMING_TOKEN_ALLOWANCE
        return min(size, self.context_length)

    def reservation(self, serialized_request):
        """Prompt byte bound plus ``max_tokens`` output, both at maximum route prices.

        Assumes the route caps reasoning + visible completion tokens at max_tokens
        (OpenRouter's reasoning normalization). This is unverified until the live
        compatibility check; if the route bills more, settlement records an
        estimate_violation and the ledger scales the run's later reservations up by the
        observed ratio (``budget.BudgetLedger.settle``); the run's budget still bounds spend.
        """
        if not self.pricing_verified:
            raise RuntimeError("Freeze fresh conservative route pricing before paid admission")
        return (Decimal(self.prompt_token_bound(serialized_request))*Decimal(self.prompt_usd_per_token)
                + Decimal(self.max_tokens)*Decimal(self.output_usd_per_token))

    def settlement_cost(self, usage):
        """Return (cost, basis) or (None, None) when billing is uncertain.

        Provider-reported cost is authoritative. Otherwise price provider-reported
        token counts at the frozen maximum route prices. Inspect's OpenAI adapter
        reports ``input_tokens`` net of cached and cache-write tokens
        (inspect_ai/model/_openai.py, pinned 0.3.279), so adding them back gives the
        exact total prompt count; pricing that total at the full prompt price is an
        upper bound because cache reads bill below it (cache-read/write prices are
        checked not to exceed the prompt bound in validate_catalog). Completion uses
        the OpenAI-compatible convention that output tokens include reasoning tokens
        (verified against the pinned Inspect adapter; see docs/runtime.md), taking
        the larger of the two counts. Missing usage → uncertain.
        """
        if usage is None:
            return None, None
        reported = getattr(usage, "total_cost", None)
        if reported is not None:
            return Decimal(str(reported)), "provider_reported_cost"
        prompt = getattr(usage, "input_tokens", None)
        completion = getattr(usage, "output_tokens", None)
        if prompt is None or completion is None:
            return None, None
        prompt += getattr(usage, "input_tokens_cache_read", None) or 0
        prompt += getattr(usage, "input_tokens_cache_write", None) or 0
        completion = max(completion, getattr(usage, "reasoning_tokens", None) or 0)
        cost = Decimal(prompt)*Decimal(self.prompt_usd_per_token) + Decimal(completion)*Decimal(self.output_usd_per_token)
        return cost.quantize(Decimal("1e-9"), rounding=ROUND_CEILING), "usage_priced_upper_bound"

# Fields a run config may override through ``provider_settings``. The two
# verification flags are set only by the launcher after its gates pass.
CONFIG_OVERRIDABLE = frozenset(f for f in ProviderSettings.__dataclass_fields__
                               if f not in ("pricing_verified", "live_compatibility_verified"))

def settings_from_config(config, *, pricing_verified=False, live_compatibility_verified=False):
    """The ProviderSettings a run config describes (shared by runtime.run_pilot,
    scripts/freeze_route.py and research_swarm.launch_gates, so the frozen record,
    the gate and the launched run compare the same object)."""
    overrides = dict(config.get("provider_settings") or {})
    unknown = set(overrides) - CONFIG_OVERRIDABLE
    if unknown:
        raise ValueError(f"Unsupported provider_settings keys: {sorted(unknown)}")
    route = config.get("provider_route")
    if overrides.get("provider_route") not in (None, route):
        raise ValueError("provider_settings.provider_route conflicts with provider_route")
    overrides["provider_route"] = route
    return ProviderSettings(**overrides, pricing_verified=pricing_verified,
                            live_compatibility_verified=live_compatibility_verified)

def frozen_fields(settings):
    """Settings compared against a route-pricing freeze (verification flags excluded)."""
    return {f: getattr(settings, f) for f in sorted(CONFIG_OVERRIDABLE)}

def _price_entries(endpoint):
    return [endpoint["pricing"], *endpoint["pricing"].get("overrides", [])]

def route_price_bounds(endpoint):
    prices = _price_entries(endpoint)
    return (max(Decimal(p["prompt"]) for p in prices), max(Decimal(p["completion"]) for p in prices))

def route_cache_read_bound(endpoint):
    """Maximum cache-read price over base and override pricing (None if unpublished)."""
    values = [Decimal(p["input_cache_read"]) for p in _price_entries(endpoint) if p.get("input_cache_read") is not None]
    return max(values) if values else None

def validate_catalog(catalog, settings):
    data = catalog.get("data",catalog)
    if data.get("id") != settings.model_id:
        raise ValueError("Catalog model mismatch")
    routes = [e for e in data.get("endpoints",[]) if e.get("tag") == settings.provider_route]
    if len(routes) != 1 or routes[0].get("status") != 0:
        raise ValueError("Pinned provider route unavailable")
    endpoint = routes[0]
    if not {"tools","reasoning","max_tokens"}.issubset(endpoint.get("supported_parameters",[])):
        raise ValueError("Route lacks required agent parameters")
    prompt, completion = route_price_bounds(endpoint)
    if Decimal(settings.prompt_usd_per_token) < prompt or Decimal(settings.output_usd_per_token) < completion:
        raise ValueError("Reservation prices do not cover route time-dependent rates")
    # Price components the reservation/upper-bound settlement does not model must
    # be absent, zero, or covered by the prompt/completion bounds.
    for entry in _price_entries(endpoint):
        if Decimal(str(entry.get("request") or 0)) != 0:
            raise ValueError("Route charges a per-request fee the reservation does not cover")
        for name, bound in (("input_cache_read", settings.prompt_usd_per_token),
                            ("input_cache_write", settings.prompt_usd_per_token),
                            ("internal_reasoning", settings.output_usd_per_token)):
            if entry.get(name) is not None and Decimal(str(entry[name])) > Decimal(bound):
                raise ValueError(f"Route {name} price exceeds the reservation bound")
        if Decimal(str(entry.get("discount") or 0)) < 0:
            raise ValueError("Route pricing has a negative discount (surcharge)")
    if settings.context_length != endpoint.get("context_length"):
        raise ValueError("Context bound mismatch")
    if settings.max_tokens > (endpoint.get("max_completion_tokens") or settings.max_tokens):
        raise ValueError("Response bound exceeds route maximum completion")
    return endpoint
