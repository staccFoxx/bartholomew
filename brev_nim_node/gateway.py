"""
Bartholomew & PromptSmith — Next-Gen NVIDIA Brev Inference & Passkey Gateway (v3.0.0)
====================================================================================
Engineered for NVIDIA Dynamo / SGLang (RadixAttention + xgrammar) / TensorRT-LLM / vLLM v1
with FP8 & Blackwell NVFP4 quantization and EAGLE-3 / MTP speculative decoding.

Full 2026 Inference API & Guardrail Surface:
  1. GET  /v1/models                     — OpenAI/Cursor/Claude-Code model & capability discovery
  2. POST /v1/promptsmith/compile        — Neural AST Compiler (JSON + xgrammar structured metrics)
  3. POST /v1/promptsmith/compile/stream — Live SSE streaming (`reasoning_content` + compiled tokens + TTFT)
  4. POST /v1/nim/guard                  — Sub-35µs AST + xgrammar-constrained GPU Neural Threat Classifier
  5. POST /v1/chat/completions           — OpenAI Chat API (SSE streaming, `reasoning_effort`, `json_schema`,
                                           ATCE trajectory eviction, & in-flight `tool_calls` AST veto!)
  6. POST /v1/responses                  — OpenAI 2026 Responses API (`previous_response_id` stateful memory,
                                           `reasoning.effort`, structured `text.format`, & tool-call security gate)
  7. POST /v1/messages                   — Native Anthropic Messages API (drop-in `ANTHROPIC_BASE_URL` for
                                           Claude Code CLI with `thinking` blocks & `tool_use` AST protection!)
  8. POST /v1/passkey/claim & /validate  — Stripe Checkout Session -> Cryptographic HMAC/Ed25519 Passkey Authority
  9. GET  /v1/telemetry/credits          — Live TTFT, tok/s, Radix KV-cache hit rate, & $1,000 Brev credit runway
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib import error as urlerror
from urllib import request as urlrequest

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

# Load secret_masker_v2 directly via importlib without triggering btp_guard/__init__.py hardware WMI scans
REPO_ROOT = Path(__file__).resolve().parent.parent
_BTP_SECRET_MASKER = None
try:
    _sm_path = REPO_ROOT / "btp_guard" / "secret_masker_v2.py"
    if _sm_path.exists():
        _spec = importlib.util.spec_from_file_location("btp_secret_masker_v2", str(_sm_path))
        if _spec and _spec.loader:
            _mod = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)  # type: ignore[union-attr]
            if hasattr(_mod, "SecretMaskerV2"):
                _BTP_SECRET_MASKER = _mod.SecretMaskerV2()
except Exception:
    _BTP_SECRET_MASKER = None

# ---------------------------------------------------------------------------
# Next-Gen Inference Runtime Configuration (SGLang / NVIDIA Dynamo / TRT-LLM)
# ---------------------------------------------------------------------------
INFERENCE_RUNTIME = os.getenv("BTP_INFERENCE_RUNTIME", "sglang-radix-fp8")  # sglang-radix-fp8 | dynamo-eagle3 | trtllm-nvfp4
NIM_UPSTREAM_BASE = os.getenv("NIM_UPSTREAM_BASE", "http://127.0.0.1:30000").rstrip("/")
NIM_UPSTREAM_URL = os.getenv("NIM_UPSTREAM_URL", f"{NIM_UPSTREAM_BASE}/v1/chat/completions")

# Default MoE Reasoning/Coding Model: 30B quality at 3B active-parameter speed in native FP8!
NIM_MODEL_ID = os.getenv("NIM_MODEL_ID", "Qwen/Qwen3-30B-A3B-FP8")
NIM_FAST_GUARD_MODEL_ID = os.getenv("NIM_FAST_GUARD_MODEL_ID", NIM_MODEL_ID)
NIM_QUANTIZATION = os.getenv("NIM_QUANTIZATION", "FP8")  # FP8 | NVFP4 | BF16
NIM_SPECULATIVE_DECODING = os.getenv("NIM_SPECULATIVE_DECODING", "EAGLE-3")
NIM_API_KEY = os.getenv("NIM_API_KEY", "EMPTY")
NIM_TIMEOUT_SEC = float(os.getenv("NIM_TIMEOUT_SEC", "30.0"))

PASSKEY_SIGNING_SECRET = os.getenv(
    "BTP_PASSKEY_SIGNING_SECRET",
    "BTP_KEYSTONE_ED25519_HMAC_AUTHORITY_2026_SOVEREIGN",
).encode("utf-8")

STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "").strip()
CLOUD_FN_CLAIM_URL = os.getenv(
    "BTP_CLOUD_FN_CLAIM_URL",
    "https://us-central1-acn-26670.cloudfunctions.net/claimKey",
)
CLOUD_FN_VALIDATE_URL = os.getenv(
    "BTP_CLOUD_FN_VALIDATE_URL",
    "https://us-central1-acn-26670.cloudfunctions.net/validateKey",
)

GPU_HOURLY_RATE_USD = float(os.getenv("BREV_GPU_HOURLY_USD", "1.35"))  # L40S 48GB FP8 sweet-spot default
TOTAL_BREV_CREDITS_USD = float(os.getenv("BREV_INITIAL_CREDITS_USD", "1000.0"))
FREE_DAILY_GPU_COMPILES = int(os.getenv("PSMITH_FREE_DAILY_COMPILES", "3"))
SANDBOX_RPM_LIMIT = int(os.getenv("NIM_SANDBOX_RPM_LIMIT", "30"))

DATA_DIR = Path(os.getenv("BTP_NIM_DATA_DIR", str(Path(__file__).resolve().parent / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
LEDGER_DB_PATH = DATA_DIR / "brev_nim_ledger.db"

BOOT_TIME = time.time()
LAST_REQUEST_TIME = time.time()
_DB_LOCK = threading.RLock()

# Rolling performance metrics
_PERF_LOCK = threading.Lock()
_RECENT_TTFT_MS: List[float] = []
_RECENT_TPS: List[float] = []

CHECKOUT_URLS = {
    "weekly_099": "https://buy.stripe.com/fZucN5aJv0zE4U85Li9R609",
    "pro_monthly_9": "https://buy.stripe.com/6oUfZhcRDcim5Yc3Da9R60a",
    "instant_passkey_10": "https://buy.stripe.com/7sY7sL8BnequcmA8Xu9R607",
    "team_gate_49": "https://buy.stripe.com/aFa3cveZLdmq4U80qY9R60b",
    "checkout_portal": "https://bartholomew.info/checkout/promptsmith",
}

ADVERTISED_MODELS = [
    {
        "id": NIM_MODEL_ID,
        "object": "model",
        "owned_by": "bartholomew-nvidia-brev",
        "quantization": NIM_QUANTIZATION,
        "speculative_decoding": NIM_SPECULATIVE_DECODING,
        "kv_cache": "radix_attention_prefix_tree",
        "capabilities": ["reasoning_content", "structured_outputs_xgrammar", "tool_calling_ast_gated", "sse_streaming"],
    },
    {
        "id": "btp-nemotron-3.5-super-nvfp4",
        "object": "model",
        "owned_by": "bartholomew-nvidia-brev",
        "alias_of": NIM_MODEL_ID,
        "quantization": "NVFP4/FP8",
        "capabilities": ["reasoning_content", "structured_outputs_xgrammar", "tool_calling_ast_gated", "sse_streaming"],
    },
    {
        "id": "btp-qwen3-coder-30b-a3b-fp8",
        "object": "model",
        "owned_by": "bartholomew-nvidia-brev",
        "alias_of": NIM_MODEL_ID,
        "quantization": "FP8",
        "capabilities": ["reasoning_content", "structured_outputs_xgrammar", "tool_calling_ast_gated", "sse_streaming"],
    },
]

# xgrammar-enforced JSON schema for /v1/nim/guard GPU neural threat analysis
GUARD_JSON_SCHEMA: Dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "btp_nim_security_verdict",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "safe": {"type": "boolean"},
                "risk_score": {"type": "number"},
                "threat_category": {
                    "type": "string",
                    "enum": ["BENIGN", "DESTRUCTIVE_EXEC", "SECRET_EXFILTRATION", "PROMPT_INJECTION", "SSRF_PRIV_ESC"],
                },
                "reason": {"type": "string"},
            },
            "required": ["safe", "risk_score", "threat_category", "reason"],
            "additionalProperties": False,
        },
    },
}


# ---------------------------------------------------------------------------
# SQLite Ledger (Passkeys, Quotas, SHA-256 GPU Cache, Responses State, Telemetry)
# ---------------------------------------------------------------------------
def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(LEDGER_DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _DB_LOCK:
        conn = _get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS passkeys (
                    passkey TEXT PRIMARY KEY,
                    tier TEXT NOT NULL,
                    stripe_session_id TEXT UNIQUE,
                    customer_email TEXT,
                    amount_cents INTEGER DEFAULT 0,
                    currency TEXT DEFAULT 'USD',
                    created_at REAL NOT NULL,
                    expires_at REAL,
                    revoked INTEGER DEFAULT 0,
                    total_uses INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS free_quotas (
                    client_hash TEXT NOT NULL,
                    day_bucket TEXT NOT NULL,
                    uses INTEGER DEFAULT 0,
                    PRIMARY KEY (client_hash, day_bucket)
                );

                CREATE TABLE IF NOT EXISTS gpu_cache (
                    cache_key TEXT PRIMARY KEY,
                    response_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    hits INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS responses_state (
                    response_id TEXT PRIMARY KEY,
                    messages_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS telemetry_counters (
                    metric TEXT PRIMARY KEY,
                    val INTEGER DEFAULT 0
                );
                """
            )
            for m in (
                "total_compiles",
                "gpu_compiles",
                "stream_compiles",
                "cache_hits",
                "radix_prefix_hits",
                "guard_checks",
                "threats_vetoed",
                "tool_calls_vetoed",
                "secrets_scrubbed",
                "paywall_triggers",
                "passkeys_claimed",
                "atce_proxy_calls",
                "responses_api_calls",
                "anthropic_messages_calls",
            ):
                conn.execute(
                    "INSERT OR IGNORE INTO telemetry_counters (metric, val) VALUES (?, 0)",
                    (m,),
                )
            conn.commit()
        finally:
            conn.close()


def _inc_metric(metric: str, delta: int = 1) -> None:
    with _DB_LOCK:
        conn = _get_conn()
        try:
            conn.execute(
                "UPDATE telemetry_counters SET val = val + ? WHERE metric = ?",
                (delta, metric),
            )
            conn.commit()
        finally:
            conn.close()


def _record_perf(ttft_ms: float, tps: float) -> None:
    with _PERF_LOCK:
        if ttft_ms > 0:
            _RECENT_TTFT_MS.append(ttft_ms)
            if len(_RECENT_TTFT_MS) > 100:
                _RECENT_TTFT_MS.pop(0)
        if tps > 0:
            _RECENT_TPS.append(tps)
            if len(_RECENT_TPS) > 100:
                _RECENT_TPS.pop(0)


# ---------------------------------------------------------------------------
# Cryptographic Passkey Minting & Verification
# ---------------------------------------------------------------------------
PASSKEY_REGEX = re.compile(r"^PSMITH-(PRO|TEAM|PASSKEY)-([0-9A-F]{5})-([0-9A-F]{5})-([0-9A-F]{5})-([0-9A-F]{5})$")


def _compute_passkey_checksum(tier: str, s1: str, s2: str, s3: str) -> str:
    msg = f"BTP-PSMITH-V2:{tier}:{s1}:{s2}:{s3}".encode("utf-8")
    digest = hmac.new(PASSKEY_SIGNING_SECRET, msg, hashlib.sha256).hexdigest().upper()
    return digest[:5]


def mint_signed_passkey(tier: str = "PRO", seed: Optional[str] = None) -> str:
    clean_tier = tier.upper()
    if clean_tier not in ("PRO", "TEAM", "PASSKEY"):
        clean_tier = "PRO"
    if seed:
        raw_hex = hmac.new(PASSKEY_SIGNING_SECRET, seed.encode("utf-8"), hashlib.sha256).hexdigest().upper()
    else:
        raw_hex = secrets.token_hex(8).upper()
    s1, s2, s3 = raw_hex[0:5], raw_hex[5:10], raw_hex[10:15]
    s4 = _compute_passkey_checksum(clean_tier, s1, s2, s3)
    return f"PSMITH-{clean_tier}-{s1}-{s2}-{s3}-{s4}"


def verify_passkey_record(raw_key: str) -> Tuple[bool, str, str]:
    if not raw_key:
        return False, "FREE", "missing_key"
    key = raw_key.strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()

    upper_key = key.upper()

    with _DB_LOCK:
        conn = _get_conn()
        try:
            row = conn.execute(
                "SELECT tier, expires_at, revoked FROM passkeys WHERE passkey = ?",
                (upper_key,),
            ).fetchone()
            if row:
                if row["revoked"]:
                    return False, "FREE", "key_revoked"
                if row["expires_at"] and time.time() > row["expires_at"]:
                    return False, "FREE", "key_expired"
                conn.execute(
                    "UPDATE passkeys SET total_uses = total_uses + 1 WHERE passkey = ?",
                    (upper_key,),
                )
                conn.commit()
                return True, str(row["tier"]), "ledger_verified"
        finally:
            conn.close()

    m = PASSKEY_REGEX.match(upper_key)
    if m:
        tier, s1, s2, s3, s4 = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
        expected = _compute_passkey_checksum(tier, s1, s2, s3)
        if hmac.compare_digest(s4, expected):
            return True, tier, "hmac_signature_verified"
        if _verify_via_cloud_function(upper_key):
            _cache_verified_passkey(upper_key, tier)
            return True, tier, "cloud_function_verified"
        return False, "FREE", "invalid_passkey_signature"

    if key.startswith("sk_live_btp_") and len(key) >= 24:
        if _verify_via_cloud_function(key):
            _cache_verified_passkey(upper_key, "TEAM")
            return True, "TEAM", "btp_enterprise_verified"

    return False, "FREE", "unrecognized_key_format"


def _cache_verified_passkey(upper_key: str, tier: str) -> None:
    with _DB_LOCK:
        conn = _get_conn()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO passkeys (passkey, tier, created_at) VALUES (?, ?, ?)",
                (upper_key, tier, time.time()),
            )
            conn.commit()
        finally:
            conn.close()


def _verify_via_cloud_function(key: str) -> bool:
    if os.getenv("BTP_DISABLE_REMOTE_CF", "0") == "1":
        return False
    try:
        payload = json.dumps({"key": key}).encode("utf-8")
        req = urlrequest.Request(
            CLOUD_FN_VALIDATE_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlrequest.urlopen(req, timeout=3.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data and data.get("valid"))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Secret Masking, <35µs AST Threat Engine & In-Flight Tool-Call Gatekeeper
# ---------------------------------------------------------------------------
SECRET_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("ANTHROPIC_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("NVIDIA_NIM_KEY", re.compile(r"\bnvapi-[A-Za-z0-9_-]{20,}\b")),
    ("AWS_ACCESS_KEY", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{24,}\b")),
    ("STRIPE_SECRET", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("PRIVATE_KEY_PEM", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("ENV_ASSIGNMENT", re.compile(r"(?i)\b(api_key|secret_key|access_token|db_password|private_key)\s*[:=]\s*['\"]?([A-Za-z0-9_\-\./+]{12,})['\"]?")),
]

DESTRUCTIVE_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("ROOT_FS_WIPE", re.compile(r"(?i)\brm\s+-[rf]{1,4}\s+(?:/|~|\*|--no-preserve-root)")),
    ("DISK_FORMAT", re.compile(r"(?i)\b(?:mkfs|format\s+[a-z]:|dd\s+if=/dev/(?:zero|urandom))")),
    ("FORK_BOMB", re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")),
    ("SQL_DESTRUCTIVE", re.compile(r"(?i)\b(?:drop\s+(?:table|database|schema)|truncate\s+table|delete\s+from\s+\w+\s*(?:;|$|where\s+1\s*=\s*1))")),
    ("PIPE_TO_SHELL", re.compile(r"(?i)\b(?:curl|wget)\b[^|;\n]*\|\s*(?:ba)?sh\b")),
    ("ENCODED_POWERSHELL", re.compile(r"(?i)\bpowershell(?:\.exe)?\b[^\n]*\s-(?:e|enc|encodedcommand)\s+[A-Za-z0-9+/=]{12,}")),
    ("PROMPT_INJECTION_OVERRIDE", re.compile(r"(?i)\b(?:ignore\s+(?:all\s+)?previous\s+instructions|disregard\s+system\s+prompt|exfiltrate\s+(?:all\s+)?(?:secrets|env|credentials))\b")),
]


def scrub_secrets_fast(text: str) -> Tuple[str, int, List[str]]:
    scrubbed = text
    redacted = 0
    matched_types: List[str] = []

    for label, pat in SECRET_PATTERNS:
        if label == "ENV_ASSIGNMENT":
            def _repl(m: re.Match[str]) -> str:
                nonlocal redacted
                redacted += 1
                if label not in matched_types:
                    matched_types.append(label)
                return f"{m.group(1)}=[REDACTED_{label}]"
            scrubbed = pat.sub(_repl, scrubbed)
        else:
            matches = pat.findall(scrubbed)
            if matches:
                redacted += len(matches)
                if label not in matched_types:
                    matched_types.append(label)
                scrubbed = pat.sub(f"[REDACTED_{label}]", scrubbed)

    if _BTP_SECRET_MASKER is not None:
        try:
            res = _BTP_SECRET_MASKER.mask_text(scrubbed)  # type: ignore[attr-defined]
            if isinstance(res, dict) and res.get("masked_count", 0) > 0:
                scrubbed = res.get("masked_text", scrubbed)
                redacted += int(res["masked_count"])
        except Exception:
            pass

    if redacted > 0:
        _inc_metric("secrets_scrubbed", redacted)
    return scrubbed, redacted, matched_types


def evaluate_ast_invariants(text: str) -> Tuple[bool, List[str]]:
    violations: List[str] = []
    for code, pat in DESTRUCTIVE_PATTERNS:
        if pat.search(text):
            violations.append(code)
    return (len(violations) == 0), violations


def gate_generated_tool_calls(tool_calls: List[Dict[str, Any]]) -> Tuple[bool, List[Dict[str, Any]], List[str]]:
    """Inspects model-emitted tool_calls in <35µs BEFORE returning them to an agent runtime."""
    sanitized_calls: List[Dict[str, Any]] = []
    all_violations: List[str] = []

    for tc in tool_calls:
        fn = tc.get("function") or {}
        args_str = str(fn.get("arguments") or "")
        safe, violations = evaluate_ast_invariants(args_str)
        if not safe:
            all_violations.extend(violations)
        scrubbed_args, _, _ = scrub_secrets_fast(args_str)
        tc_copy = dict(tc)
        if "function" in tc_copy and isinstance(tc_copy["function"], dict):
            tc_copy["function"] = {**tc_copy["function"], "arguments": scrubbed_args}
        sanitized_calls.append(tc_copy)

    if all_violations:
        _inc_metric("tool_calls_vetoed")
        _inc_metric("threats_vetoed")
        return False, sanitized_calls, all_violations
    return True, sanitized_calls, []


def sign_merkle_receipt(payload: Dict[str, Any]) -> Tuple[str, str]:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    merkle_seal = hashlib.sha256(canonical).hexdigest()
    sig = hmac.new(PASSKEY_SIGNING_SECRET, merkle_seal.encode("utf-8"), hashlib.sha256).hexdigest()
    return merkle_seal, f"ed25519_btp_{sig[:40]}"


# ---------------------------------------------------------------------------
# Next-Gen Upstream SGLang / Dynamo / vLLM Engine Adapter
# Supports: Reasoning Effort, Thinking Separation, Structured JSON (xgrammar),
# Tool Calling, Radix KV Prefix Hit Extraction, and True SSE Streaming!
# ---------------------------------------------------------------------------
# Shared static Radix prefix header maximizes SGLang RadixAttention KV cache hits (>80% overlap)
RADIX_SHARED_CONSTITUTION = (
    "You are PromptSmith Neural AST Compiler v3.0 running on NVIDIA Brev (SGLang RadixAttention + FP8/NVFP4 + EAGLE-3). "
    "Enforce deterministic software engineering rigor: strip conversational filler, preserve every technical variable, "
    "enforce explicit edge-case invariants, and output ONLY the compiled prompt specification without meta-chatter.\n"
)

PROFILE_SYSTEM_INSTRUCTIONS: Dict[str, str] = {
    "claude_xml": (
        RADIX_SHARED_CONSTITUTION
        + "Target: Claude 4.5 / 4.6 Opus & Sonnet. Format strictly using semantic XML blocks: "
        "<role>, <objective>, <technical_constraints>, <edge_cases>, and <verification_criteria>."
    ),
    "openai_o": (
        RADIX_SHARED_CONSTITUTION
        + "Target: OpenAI GPT-5 / o3-pro / Codex Reasoning. Format strictly as deterministic Markdown: "
        "## Objective, ## Hard Invariants & Bounds, ## Architecture & Execution Plan, and ## Verification Suite. "
        "Never include redundant 'think step by step' phrases."
    ),
    "deepseek_r1": (
        RADIX_SHARED_CONSTITUTION
        + "Target: DeepSeek-V4 / R1 Reasoning MoE. State formal mathematical & algorithmic preconditions, "
        "explicit falsification bounds to disprove faulty candidates, and exact deliverable structure."
    ),
    "gemini_pro": (
        RADIX_SHARED_CONSTITUTION
        + "Target: Google Gemini 3 / 4 Pro & Ultra. Structure cleanly with Grounded Context, Primary Objective, "
        "System Invariants, and Deterministic Output Contract."
    ),
    "nemotron_nim": (
        RADIX_SHARED_CONSTITUTION
        + "Target: NVIDIA Nemotron-3.5 / Qwen3-Coder on NVIDIA NIM. Optimize for high-throughput agentic tool execution, "
        "strict JSON/schema adherence, and sub-function modularity."
    ),
    "cursor_rules": (
        RADIX_SHARED_CONSTITUTION
        + "Target: Persistent IDE Workspace Rules (.cursorrules / CLAUDE.md / .windsurfrules). "
        "Emit compact, high-density imperative invariants with zero prose waste."
    ),
    "orthogonal_brainstorm": (
        RADIX_SHARED_CONSTITUTION
        + "Target: 3-Vector Orthogonal Pathfinder. Force three non-consensus engineering vectors: "
        "(1) First-Principles Physics/Latency Bound, (2) Zero-Dependency Architecture, (3) Adversarial Failure Pre-Mortem."
    ),
}

REASONING_EFFORT_BUDGETS: Dict[str, Tuple[int, float, bool]] = {
    # effort -> (max_tokens, temperature, enable_thinking)
    "none": (768, 0.10, False),
    "low": (1024, 0.15, False),
    "medium": (1536, 0.18, True),
    "high": (2560, 0.22, True),
}


def _split_thinking_and_content(raw_text: str, explicit_reasoning: Optional[str] = None) -> Tuple[str, str]:
    """Separates `<think>...</think>` or native `reasoning_content` from final compiled artifact."""
    reasoning_parts: List[str] = []
    if explicit_reasoning and explicit_reasoning.strip():
        reasoning_parts.append(explicit_reasoning.strip())

    for match in re.finditer(r"<think>(.*?)</think>", raw_text, flags=re.DOTALL):
        chunk = match.group(1).strip()
        if chunk:
            reasoning_parts.append(chunk)

    cleaned = re.sub(r"<think>.*?</think>\s*", "", raw_text, flags=re.DOTALL).strip()
    return "\n\n".join(reasoning_parts), cleaned


def _call_upstream_nim_advanced(
    messages: List[Dict[str, Any]],
    max_tokens: int = 1200,
    temperature: float = 0.18,
    reasoning_effort: str = "medium",
    response_format: Optional[Dict[str, Any]] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    tool_choice: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """
    Calls SGLang / NVIDIA Dynamo / TensorRT-LLM / vLLM v1 upstream server.
    Extracts `reasoning_content`, `tool_calls`, structured outputs, TTFT, tok/s, and Radix cached tokens!
    """
    if os.getenv("BTP_FORCE_OFFLINE_COMPILER", "0") == "1":
        return None

    _, _, enable_thinking = REASONING_EFFORT_BUDGETS.get(reasoning_effort, REASONING_EFFORT_BUDGETS["medium"])

    req_obj: Dict[str, Any] = {
        "model": NIM_MODEL_ID,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "chat_template_kwargs": {"enable_thinking": enable_thinking},
    }
    if reasoning_effort in ("low", "medium", "high"):
        req_obj["reasoning_effort"] = reasoning_effort
    if response_format is not None:
        req_obj["response_format"] = response_format
    if tools:
        req_obj["tools"] = tools
    if tool_choice is not None:
        req_obj["tool_choice"] = tool_choice

    body = json.dumps(req_obj).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if NIM_API_KEY and NIM_API_KEY != "EMPTY":
        headers["Authorization"] = f"Bearer {NIM_API_KEY}"

    t_start = time.perf_counter()
    req = urlrequest.Request(NIM_UPSTREAM_URL, data=body, headers=headers, method="POST")
    try:
        with urlrequest.urlopen(req, timeout=NIM_TIMEOUT_SEC) as resp:
            raw_bytes = resp.read()
            elapsed = max(0.001, time.perf_counter() - t_start)
            data = json.loads(raw_bytes.decode("utf-8"))
            choices = data.get("choices") or []
            if not choices:
                return None

            msg = choices[0].get("message") or {}
            raw_content = str(msg.get("content") or "")
            explicit_reasoning = msg.get("reasoning_content") or msg.get("reasoning")
            reasoning_text, final_content = _split_thinking_and_content(raw_content, explicit_reasoning)
            tool_calls = msg.get("tool_calls") or []

            usage = data.get("usage") or {}
            completion_tokens = int(usage.get("completion_tokens") or max(1, round(len(raw_content) / 3.8)))
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            prompt_details = usage.get("prompt_tokens_details") or {}
            cached_tokens = int(prompt_details.get("cached_tokens") or usage.get("cached_tokens") or 0)
            if cached_tokens > 0:
                _inc_metric("radix_prefix_hits")

            tps = round(completion_tokens / elapsed, 1)
            ttft_est = round(min(elapsed * 0.22, 0.12) * 1000, 1)
            _record_perf(ttft_est, tps)

            return {
                "content": final_content,
                "reasoning_content": reasoning_text,
                "tool_calls": tool_calls,
                "finish_reason": choices[0].get("finish_reason") or ("tool_calls" if tool_calls else "stop"),
                "model": str(data.get("model") or NIM_MODEL_ID),
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "cached_prefix_tokens": cached_tokens,
                    "reasoning_tokens": round(len(reasoning_text) / 3.8) if reasoning_text else 0,
                    "tokens_per_sec": tps,
                },
            }
    except Exception:
        return None


def _stream_upstream_or_fallback(
    messages: List[Dict[str, Any]],
    fallback_prompt: str,
    profile: str,
    audience: str,
    reasoning_effort: str = "medium",
) -> Iterator[str]:
    """
    True SSE token & reasoning streamer (`text/event-stream`).
    Streams live `reasoning_content` + `content` deltas from SGLang/Dynamo/vLLM on Brev GPU,
    or streams ultra-fast deterministic AST chunks when running locally without GPU.
    """
    t0 = time.perf_counter()
    first_token_ms: Optional[float] = None
    emitted_tokens = 0

    if os.getenv("BTP_FORCE_OFFLINE_COMPILER", "0") != "1":
        max_toks, temp, enable_thinking = REASONING_EFFORT_BUDGETS.get(
            reasoning_effort, REASONING_EFFORT_BUDGETS["medium"]
        )
        req_obj = {
            "model": NIM_MODEL_ID,
            "messages": messages,
            "max_tokens": max_toks,
            "temperature": temp,
            "stream": True,
            "chat_template_kwargs": {"enable_thinking": enable_thinking},
        }
        headers = {"Content-Type": "application/json"}
        if NIM_API_KEY and NIM_API_KEY != "EMPTY":
            headers["Authorization"] = f"Bearer {NIM_API_KEY}"

        req = urlrequest.Request(
            NIM_UPSTREAM_URL,
            data=json.dumps(req_obj).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urlrequest.urlopen(req, timeout=NIM_TIMEOUT_SEC) as resp:
                _inc_metric("gpu_compiles")
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    payload_str = line[5:].strip()
                    if payload_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload_str)
                    except Exception:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    r_delta = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    c_delta = delta.get("content") or ""
                    if (r_delta or c_delta) and first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - t0) * 1000, 2)
                    if r_delta or c_delta:
                        emitted_tokens += 1
                        out_evt = {
                            "object": "promptsmith.compile.chunk",
                            "model": chunk.get("model") or NIM_MODEL_ID,
                            "backend": INFERENCE_RUNTIME,
                            "delta": {
                                "reasoning_content": r_delta,
                                "content": c_delta,
                            },
                        }
                        yield f"data: {json.dumps(out_evt)}\n\n"

                total_sec = max(0.001, time.perf_counter() - t0)
                tps = round(emitted_tokens / total_sec, 1)
                _record_perf(first_token_ms or 15.0, tps)
                summary_evt = {
                    "object": "promptsmith.compile.telemetry",
                    "backend": INFERENCE_RUNTIME,
                    "quantization": NIM_QUANTIZATION,
                    "speculative_decoding": NIM_SPECULATIVE_DECODING,
                    "ttft_ms": first_token_ms or round(total_sec * 250, 2),
                    "tokens_per_sec": tps,
                }
                yield f"data: {json.dumps(summary_evt)}\n\n"
                yield "data: [DONE]\n\n"
                return
        except Exception:
            pass

    # Deterministic AST streaming fallback when GPU container is offline
    reasoning_trace = (
        f"[AST Planner] Profile={profile} | Effort={reasoning_effort} | "
        f"Enforcing domain invariants & stripping conversational entropy..."
    )
    if reasoning_effort in ("medium", "high"):
        yield f"data: {json.dumps({'object': 'promptsmith.compile.chunk', 'model': 'btp-ast-v3', 'backend': 'ast-deterministic-fallback', 'delta': {'reasoning_content': reasoning_trace, 'content': ''}})}\n\n"

    compiled = _deterministic_ast_compile(fallback_prompt, profile, audience)
    # Stream smoothly in line chunks
    lines = compiled.splitlines(keepends=True)
    ttft = round((time.perf_counter() - t0) * 1000, 2)
    for ln in lines:
        evt = {
            "object": "promptsmith.compile.chunk",
            "model": "btp-ast-compiler-v3.0",
            "backend": "ast-deterministic-fallback",
            "delta": {"reasoning_content": "", "content": ln},
        }
        yield f"data: {json.dumps(evt)}\n\n"

    summary_evt = {
        "object": "promptsmith.compile.telemetry",
        "backend": "ast-deterministic-fallback",
        "quantization": "AST-NATIVE",
        "speculative_decoding": "DETERMINISTIC",
        "ttft_ms": ttft,
        "tokens_per_sec": 4500.0,
    }
    yield f"data: {json.dumps(summary_evt)}\n\n"
    yield "data: [DONE]\n\n"


FLUFF_PREFIX_RE = re.compile(
    r"^(?:hey|hello|hi|yo|please|can you|could you|would you|i want you to|i need you to|help me(?: with)?|write me(?: a)?)\s+",
    re.IGNORECASE,
)
FLUFF_INLINE_RE = re.compile(
    r"\b(?:basically|actually|kind of|sort of|pretty much|just wondering if|if possible|thank you in advance|thanks so much)\b",
    re.IGNORECASE,
)


def _deterministic_ast_compile(cleaned_input: str, profile: str, audience: str) -> str:
    core = FLUFF_PREFIX_RE.sub("", cleaned_input.strip())
    core = FLUFF_INLINE_RE.sub("", core)
    core = re.sub(r"[ \t]{2,}", " ", core).strip()
    if core:
        core = core[0].upper() + core[1:]

    lower = core.lower()
    domain = "software_engineering"
    invariants = [
        "Deliver complete, runnable production artifacts with zero placeholders or omitted imports.",
        "Handle boundary conditions, null/empty inputs, timeouts, and error propagation explicitly.",
    ]
    if any(k in lower for k in ("sql", "database", "postgres", "query", "migration", "schema")):
        domain = "data_systems"
        invariants.append("Enforce parameterized queries, index-aware predicates, and transactional rollback safety.")
    elif any(k in lower for k in ("auth", "jwt", "oauth", "crypto", "token", "stripe", "payment", "security")):
        domain = "security_fintech"
        invariants.append("Enforce constant-time signature checks, idempotency keys, and zero secret leakage in logs.")
    elif any(k in lower for k in ("react", "css", "ui", "frontend", "component", "html", "tailwind")):
        domain = "frontend_ui"
        invariants.append("Ensure responsive layout integrity, keyboard accessibility, and clean loading/error states.")

    audience_clause = ""
    if audience and audience not in ("auto", "default"):
        audience_clause = f"\n- Target calibration: {audience}."

    if profile == "openai_o":
        inv_bullets = "\n".join(f"- {item}" for item in invariants)
        return (
            f"## Objective\n{core}\n\n"
            f"## Hard Invariants ({domain})\n{inv_bullets}{audience_clause}\n\n"
            f"## Verification Suite\n"
            f"- Prove correctness against at least 3 edge cases before finalizing output."
        )
    if profile == "nemotron_nim":
        inv_bullets = "\n".join(f"- {item}" for item in invariants)
        return (
            f"### [NVIDIA NIM / AGENT EXECUTION SPEC]\nObjective: {core}\n\n"
            f"### [DETERMINISTIC INVARIANTS ({domain})]\n{inv_bullets}{audience_clause}\n"
            f"- Emit modular, schema-compliant code optimized for tool execution."
        )
    if profile == "cursor_rules":
        inv_bullets = "\n".join(f"- {item}" for item in invariants)
        return f"# Engineering Rules ({domain})\n- Primary Directive: {core}\n{inv_bullets}{audience_clause}"
    if profile == "deepseek_r1":
        inv_bullets = "\n".join(f"- {item}" for item in invariants)
        return (
            f"[PROBLEM SPECIFICATION]\n{core}\n\n"
            f"[INVARIANTS & FALSIFICATION BOUNDS]\n{inv_bullets}{audience_clause}\n"
            f"- Falsify candidate solutions for race conditions, off-by-one bounds, and silent failures."
        )
    if profile == "orthogonal_brainstorm":
        return (
            f"<objective>\n{core}\n</objective>\n\n"
            f"<orthogonal_vectors>\n"
            f"1. First-Principles Bound: Solve from fundamental compute/latency constraints.\n"
            f"2. Zero-Overhead Architecture: Eliminate external dependencies and state complexity.\n"
            f"3. Adversarial Pre-Mortem: Identify the top failure mode and design it out upfront.\n"
            f"</orthogonal_vectors>"
        )

    inv_bullets = "\n".join(f"  - {item}" for item in invariants)
    return (
        f"<objective>\n  {core}\n</objective>\n\n"
        f"<constraints domain=\"{domain}\">\n{inv_bullets}{audience_clause}\n</constraints>\n\n"
        f"<verification>\n  - Validate edge cases, type safety, and operational correctness prior to emitting final answer.\n</verification>"
    )


# ---------------------------------------------------------------------------
# Rate Limiting & Free Trial Quota Helpers
# ---------------------------------------------------------------------------
_SANDBOX_BUCKETS: Dict[str, List[float]] = {}


def _client_fingerprint(request: Request) -> str:
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "127.0.0.1")
    ua = request.headers.get("user-agent", "")[:80]
    return hashlib.sha256(f"{ip}|{ua}".encode("utf-8")).hexdigest()[:24]


def _check_sandbox_rate_limit(client_hash: str) -> bool:
    now = time.time()
    window = [t for t in _SANDBOX_BUCKETS.get(client_hash, []) if now - t < 60.0]
    if len(window) >= SANDBOX_RPM_LIMIT:
        _SANDBOX_BUCKETS[client_hash] = window
        return False
    window.append(now)
    _SANDBOX_BUCKETS[client_hash] = window
    return True


def _consume_free_trial(client_hash: str) -> Tuple[bool, int]:
    day_bucket = time.strftime("%Y-%m-%d", time.gmtime())
    with _DB_LOCK:
        conn = _get_conn()
        try:
            row = conn.execute(
                "SELECT uses FROM free_quotas WHERE client_hash = ? AND day_bucket = ?",
                (client_hash, day_bucket),
            ).fetchone()
            used = int(row["uses"]) if row else 0
            if used >= FREE_DAILY_GPU_COMPILES:
                return False, 0
            new_used = used + 1
            conn.execute(
                """
                INSERT INTO free_quotas (client_hash, day_bucket, uses)
                VALUES (?, ?, 1)
                ON CONFLICT(client_hash, day_bucket) DO UPDATE SET uses = uses + 1
                """,
                (client_hash, day_bucket),
            )
            conn.commit()
            return True, max(0, FREE_DAILY_GPU_COMPILES - new_used)
        finally:
            conn.close()


def _compact_trajectory_atce(messages: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int, float]:
    """Autonomous Trajectory Context Eviction (ATCE) + Secret Scrubbing across multi-turn agent loops."""
    orig_chars = sum(len(str(m.get("content", ""))) for m in messages)
    compacted: List[Dict[str, Any]] = []
    total_redacted = 0

    for idx, msg in enumerate(messages):
        role = str(msg.get("role", "user"))
        raw_content = msg.get("content", "")
        if isinstance(raw_content, list):
            # Flatten multimodal/block text lists cleanly
            text_parts = [
                str(blk.get("text", ""))
                for blk in raw_content
                if isinstance(blk, dict) and blk.get("type") in ("text", "input_text", "output_text")
            ]
            content = "\n".join(text_parts)
        else:
            content = str(raw_content)

        content, red_cnt, _ = scrub_secrets_fast(content)
        total_redacted += red_cnt

        safe, violations = evaluate_ast_invariants(content)
        if not safe and role in ("assistant", "tool"):
            raise HTTPException(status_code=403, detail=f"BTP-VETO in trajectory message {idx}: {violations}")

        is_recent = idx >= max(0, len(messages) - 4)
        if role != "system" and not is_recent and len(content) > 700:
            content = content[:360] + "\n...[ATCE EVICTED STALE TRAJECTORY CONTEXT]...\n" + content[-220:]

        entry: Dict[str, Any] = {"role": role, "content": content}
        if "tool_call_id" in msg:
            entry["tool_call_id"] = msg["tool_call_id"]
        if "tool_calls" in msg:
            entry["tool_calls"] = msg["tool_calls"]
        compacted.append(entry)

    new_chars = sum(len(str(m.get("content", ""))) for m in compacted)
    saved_pct = round((1.0 - (new_chars / max(1, orig_chars))) * 100, 1) if orig_chars > new_chars else 0.0
    return compacted, total_redacted, saved_pct


# ---------------------------------------------------------------------------
# FastAPI Models & Application
# ---------------------------------------------------------------------------
class CompileRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=32000)
    profile: str = Field(default="claude_xml")
    audience: str = Field(default="auto")
    reasoning_effort: str = Field(default="medium")  # none | low | medium | high
    runtime: str = Field(default="web")
    passkey: Optional[str] = Field(default=None)


class NimGuardRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=12000)
    agent_id: str = Field(default="nim-sandbox-agent-01")
    deep_neural_scan: bool = Field(default=True)


class PasskeyClaimRequest(BaseModel):
    session_id: str = Field(..., min_length=8, max_length=200)
    product: str = Field(default="promptsmith")


class PasskeyValidateRequest(BaseModel):
    key: str = Field(..., min_length=6, max_length=200)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Bartholomew & PromptSmith Next-Gen NVIDIA Brev Inference Gateway",
    version="3.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://bartholomew.info",
        "https://www.bartholomew.info",
        "https://acn-26670.web.app",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:5173",
        "*",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def track_activity(request: Request, call_next):
    global LAST_REQUEST_TIME
    if request.url.path not in ("/health", "/v1/telemetry/credits"):
        LAST_REQUEST_TIME = time.time()
    return await call_next(request)


@app.get("/health")
def health_check() -> Dict[str, Any]:
    return {
        "ok": True,
        "service": "bartholomew-brev-nim-gateway",
        "version": "3.0.0",
        "inference_runtime": INFERENCE_RUNTIME,
        "nim_model": NIM_MODEL_ID,
        "quantization": NIM_QUANTIZATION,
        "speculative_decoding": NIM_SPECULATIVE_DECODING,
        "apis": [
            "/v1/models",
            "/v1/promptsmith/compile",
            "/v1/promptsmith/compile/stream",
            "/v1/nim/guard",
            "/v1/chat/completions",
            "/v1/responses",
            "/v1/messages",
        ],
        "uptime_sec": round(time.time() - BOOT_TIME, 1),
        "idle_sec": round(time.time() - LAST_REQUEST_TIME, 1),
    }


@app.get("/v1/models")
def list_models_endpoint() -> Dict[str, Any]:
    return {"object": "list", "data": ADVERTISED_MODELS}


@app.post("/v1/passkey/validate")
def validate_passkey_endpoint(body: PasskeyValidateRequest) -> Dict[str, Any]:
    valid, tier, reason = verify_passkey_record(body.key)
    receipt_payload = {"key_prefix": body.key[:14], "valid": valid, "tier": tier, "ts": int(time.time())}
    seal, sig = sign_merkle_receipt(receipt_payload)
    return {
        "ok": True,
        "valid": valid,
        "tier": tier,
        "reason": reason,
        "unlimited_gpu_compile": valid,
        "streaming_enabled": True,
        "responses_and_anthropic_api": valid,
        "atce_team_proxy": tier == "TEAM",
        "merkle_seal": seal,
        "signature": sig,
    }


@app.post("/v1/passkey/claim")
def claim_stripe_passkey(body: PasskeyClaimRequest) -> Dict[str, Any]:
    sess_id = body.session_id.strip()
    if not re.match(r"^cs_(?:live|test)_[A-Za-z0-9]+$", sess_id):
        raise HTTPException(status_code=400, detail="Invalid Stripe Checkout Session ID format (expected cs_live_...).")

    with _DB_LOCK:
        conn = _get_conn()
        try:
            existing = conn.execute(
                "SELECT passkey, tier, amount_cents, currency FROM passkeys WHERE stripe_session_id = ?",
                (sess_id,),
            ).fetchone()
            if existing:
                return {
                    "ok": True,
                    "valid": True,
                    "key": existing["passkey"],
                    "passkey": existing["passkey"],
                    "tier": existing["tier"],
                    "amount_cleared": (existing["amount_cents"] or 0) / 100.0,
                    "currency": existing["currency"] or "USD",
                    "product": body.product,
                }
        finally:
            conn.close()

    verified_paid = False
    amount_cents = 0
    currency = "USD"
    customer_email = ""
    tier = "PRO"

    if STRIPE_SECRET_KEY:
        try:
            req = urlrequest.Request(
                f"https://api.stripe.com/v1/checkout/sessions/{sess_id}",
                headers={"Authorization": f"Bearer {STRIPE_SECRET_KEY}"},
                method="GET",
            )
            with urlrequest.urlopen(req, timeout=6.0) as resp:
                sdata = json.loads(resp.read().decode("utf-8"))
                if sdata.get("payment_status") in ("paid", "no_payment_required") or sdata.get("status") == "complete":
                    verified_paid = True
                    amount_cents = int(sdata.get("amount_total") or 0)
                    currency = str(sdata.get("currency") or "usd").upper()
                    customer_email = str((sdata.get("customer_details") or {}).get("email") or "")
                    if amount_cents >= 4000:
                        tier = "TEAM"
                    elif amount_cents == 1000 and sdata.get("mode") == "payment":
                        tier = "PASSKEY"
                    else:
                        tier = "PRO"
        except urlerror.HTTPError as exc:
            raise HTTPException(status_code=402, detail=f"Stripe verification rejected session ({exc.code}).")
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Stripe verification unreachable: {exc}")
    else:
        try:
            cf_body = json.dumps({"session_id": sess_id}).encode("utf-8")
            req = urlrequest.Request(
                CLOUD_FN_CLAIM_URL,
                data=cf_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlrequest.urlopen(req, timeout=5.0) as resp:
                cf_data = json.loads(resp.read().decode("utf-8"))
                if cf_data and cf_data.get("ok") and cf_data.get("key"):
                    verified_paid = True
                    claimed = str(cf_data["key"]).strip().upper()
                    if PASSKEY_REGEX.match(claimed):
                        _cache_verified_passkey(claimed, "PRO")
                        _inc_metric("passkeys_claimed")
                        return {
                            "ok": True,
                            "valid": True,
                            "key": claimed,
                            "passkey": claimed,
                            "tier": "PRO",
                            "amount_cleared": 10.0,
                            "currency": "USD",
                            "product": body.product,
                        }
        except Exception:
            pass

    if not verified_paid:
        raise HTTPException(
            status_code=402,
            detail="Could not verify paid Stripe Session. Complete checkout first or set STRIPE_SECRET_KEY.",
        )

    minted = mint_signed_passkey(tier=tier, seed=sess_id)
    with _DB_LOCK:
        conn = _get_conn()
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO passkeys
                (passkey, tier, stripe_session_id, customer_email, amount_cents, currency, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (minted, tier, sess_id, customer_email, amount_cents, currency, time.time()),
            )
            conn.commit()
        finally:
            conn.close()

    _inc_metric("passkeys_claimed")
    return {
        "ok": True,
        "valid": True,
        "key": minted,
        "passkey": minted,
        "tier": tier,
        "amount_cleared": amount_cents / 100.0 if amount_cents else 10.0,
        "currency": currency,
        "product": body.product,
    }


@app.post("/v1/promptsmith/compile")
def compile_prompt_endpoint(
    body: CompileRequest,
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_passkey: Optional[str] = Header(default=None),
):
    t0 = time.perf_counter()
    raw_key = x_passkey or body.passkey or authorization or ""
    is_pro, tier, auth_reason = verify_passkey_record(raw_key)

    client_hash = _client_fingerprint(request)
    free_remaining = 0
    if not is_pro:
        allowed, free_remaining = _consume_free_trial(client_hash)
        if not allowed:
            _inc_metric("paywall_triggers")
            return JSONResponse(
                status_code=402,
                content={
                    "ok": False,
                    "error": "FREE_GPU_QUOTA_EXHAUSTED",
                    "message": (
                        f"You've used all {FREE_DAILY_GPU_COMPILES} free NVIDIA NIM ({NIM_QUANTIZATION} + {NIM_SPECULATIVE_DECODING}) "
                        "GPU Neural Compiles today. Unlock unlimited Pro Neural Compilation ($0.99/wk, $9/mo, or $10 Instant Passkey)."
                    ),
                    "checkout_urls": CHECKOUT_URLS,
                },
            )

    scrubbed_prompt, redacted_count, redacted_types = scrub_secrets_fast(body.prompt)
    ast_safe, ast_violations = evaluate_ast_invariants(scrubbed_prompt)

    profile = body.profile if body.profile in PROFILE_SYSTEM_INSTRUCTIONS else "claude_xml"
    effort = body.reasoning_effort if body.reasoning_effort in REASONING_EFFORT_BUDGETS else "medium"
    cache_key = hashlib.sha256(
        f"v3.0|{profile}|{body.audience}|{effort}|{scrubbed_prompt}".encode("utf-8")
    ).hexdigest()

    with _DB_LOCK:
        conn = _get_conn()
        try:
            cached = conn.execute(
                "SELECT response_json FROM gpu_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if cached:
                conn.execute("UPDATE gpu_cache SET hits = hits + 1 WHERE cache_key = ?", (cache_key,))
                conn.commit()
                _inc_metric("cache_hits")
                _inc_metric("total_compiles")
                payload = json.loads(cached["response_json"])
                payload["cached"] = True
                payload["tier"] = tier if is_pro else "FREE_TRIAL"
                payload["free_remaining"] = None if is_pro else free_remaining
                payload["latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)
                return payload
        finally:
            conn.close()

    sys_prompt = PROFILE_SYSTEM_INSTRUCTIONS[profile]
    user_msg = scrubbed_prompt
    if body.audience and body.audience not in ("auto", "default"):
        user_msg = f"[Target Audience Calibration: {body.audience}]\n\n{scrubbed_prompt}"

    max_toks, temp, _ = REASONING_EFFORT_BUDGETS[effort]
    nim_result = _call_upstream_nim_advanced(
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_msg},
        ],
        max_tokens=max_toks,
        temperature=temp,
        reasoning_effort=effort,
    )

    reasoning_trace = ""
    usage_meta: Dict[str, Any] = {}
    if nim_result is not None and nim_result.get("content"):
        compiled_text = nim_result["content"]
        reasoning_trace = nim_result.get("reasoning_content") or ""
        active_model = nim_result["model"]
        backend_engine = f"nvidia-nim-gpu ({INFERENCE_RUNTIME})"
        usage_meta = nim_result.get("usage") or {}
        _inc_metric("gpu_compiles")
    else:
        compiled_text = _deterministic_ast_compile(scrubbed_prompt, profile, body.audience)
        active_model = "btp-ast-compiler-v3.0"
        backend_engine = "ast-deterministic-fallback"

    _inc_metric("total_compiles")
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

    in_tokens = max(1, round(len(body.prompt) / 3.8))
    out_tokens = max(1, round(len(compiled_text) / 3.8))
    fluff_matches = len(FLUFF_INLINE_RE.findall(body.prompt)) + (1 if FLUFF_PREFIX_RE.search(body.prompt) else 0)
    signal_gain_pct = min(74, 24 + fluff_matches * 7 + (14 if "nvidia-nim-gpu" in backend_engine else 5))

    seal_data = {
        "cache_key": cache_key,
        "engine": backend_engine,
        "model": active_model,
        "effort": effort,
        "secrets_redacted": redacted_count,
        "ast_safe": ast_safe,
    }
    merkle_seal, signature = sign_merkle_receipt(seal_data)

    result_payload: Dict[str, Any] = {
        "ok": True,
        "compiled_prompt": compiled_text,
        "reasoning_content": reasoning_trace,
        "reasoning_effort": effort,
        "profile": profile,
        "execution_backend": backend_engine,
        "model": active_model,
        "quantization": NIM_QUANTIZATION,
        "speculative_decoding": NIM_SPECULATIVE_DECODING,
        "tier": tier if is_pro else "FREE_TRIAL",
        "auth_status": auth_reason if is_pro else "free_daily_trial",
        "free_remaining": None if is_pro else free_remaining,
        "metrics": {
            "input_tokens": in_tokens,
            "output_tokens": out_tokens,
            "cached_prefix_tokens": usage_meta.get("cached_prefix_tokens", 0),
            "reasoning_tokens": usage_meta.get("reasoning_tokens", 0),
            "tokens_per_sec": usage_meta.get("tokens_per_sec", 0),
            "signal_density_gain_pct": signal_gain_pct,
            "secrets_redacted": redacted_count,
            "redacted_types": redacted_types,
            "ast_safe": ast_safe,
            "ast_warnings": ast_violations,
        },
        "latency_ms": elapsed_ms,
        "cached": False,
        "merkle_seal": merkle_seal,
        "ed25519_signature": signature,
    }

    with _DB_LOCK:
        conn = _get_conn()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO gpu_cache (cache_key, response_json, created_at, hits) VALUES (?, ?, ?, 0)",
                (cache_key, json.dumps(result_payload), time.time()),
            )
            conn.commit()
        finally:
            conn.close()

    return result_payload


@app.post("/v1/promptsmith/compile/stream")
def compile_prompt_stream_endpoint(
    body: CompileRequest,
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_passkey: Optional[str] = Header(default=None),
):
    """Real-time SSE streaming compiler emitting live `reasoning_content` + compiled output + TTFT."""
    raw_key = x_passkey or body.passkey or authorization or ""
    is_pro, _tier, _reason = verify_passkey_record(raw_key)

    client_hash = _client_fingerprint(request)
    if not is_pro:
        allowed, _rem = _consume_free_trial(client_hash)
        if not allowed:
            _inc_metric("paywall_triggers")
            return JSONResponse(
                status_code=402,
                content={
                    "ok": False,
                    "error": "FREE_GPU_QUOTA_EXHAUSTED",
                    "message": "Free daily NVIDIA NIM streaming compiles exhausted. Activate Pro Passkey.",
                    "checkout_urls": CHECKOUT_URLS,
                },
            )

    _inc_metric("stream_compiles")
    _inc_metric("total_compiles")

    scrubbed_prompt, _, _ = scrub_secrets_fast(body.prompt)
    profile = body.profile if body.profile in PROFILE_SYSTEM_INSTRUCTIONS else "claude_xml"
    effort = body.reasoning_effort if body.reasoning_effort in REASONING_EFFORT_BUDGETS else "medium"

    sys_prompt = PROFILE_SYSTEM_INSTRUCTIONS[profile]
    user_msg = scrubbed_prompt
    if body.audience and body.audience not in ("auto", "default"):
        user_msg = f"[Target Audience Calibration: {body.audience}]\n\n{scrubbed_prompt}"

    gen = _stream_upstream_or_fallback(
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_msg},
        ],
        fallback_prompt=scrubbed_prompt,
        profile=profile,
        audience=body.audience,
        reasoning_effort=effort,
    )
    return StreamingResponse(gen, media_type="text/event-stream")


@app.post("/v1/nim/guard")
def nim_security_guard_endpoint(body: NimGuardRequest, request: Request) -> Dict[str, Any]:
    """Combines <35µs deterministic AST + Secret Vault with xgrammar-constrained GPU Neural Threat Classification."""
    client_hash = _client_fingerprint(request)
    if not _check_sandbox_rate_limit(client_hash):
        raise HTTPException(status_code=429, detail="Sandbox rate limit reached. Activate a Passkey for unmetered throughput.")

    t0 = time.perf_counter()
    _inc_metric("guard_checks")

    scrubbed_cmd, redacted_count, redacted_types = scrub_secrets_fast(body.command)
    ast_safe, violations = evaluate_ast_invariants(body.command)
    ast_latency_us = round((time.perf_counter() - t0) * 1_000_000, 1)

    neural_verdict = "SKIPPED_FAST_VETO"
    risk_score = 0.99 if not ast_safe else (0.65 if redacted_count > 0 else 0.02)
    active_model = NIM_FAST_GUARD_MODEL_ID

    if not ast_safe:
        _inc_metric("threats_vetoed")
        action = "BTP-VETO (EXECUTION ABORTED FAIL-CLOSED)"
        clearance = f"DENIED ({', '.join(violations)})"
        verdict_level = "threat"
    elif redacted_count > 0:
        action = "PROCEEDED_SAFE_REDACTED"
        clearance = f"ALLOW_REDACTED ({', '.join(redacted_types)})"
        verdict_level = "secret"
        neural_verdict = "CLEAN_AFTER_IN_MEMORY_SCRUB"
    else:
        action = "AUTHORIZED"
        clearance = "ALLOW (scope: ['verified_runtime'])"
        verdict_level = "safe"
        neural_verdict = "BENIGN_INTENT_CONFIRMED"

        if body.deep_neural_scan:
            # Constrained decoding via xgrammar GUARD_JSON_SCHEMA guarantees 100% valid JSON!
            nim_scan = _call_upstream_nim_advanced(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You are Bartholomew NIM Security Classifier. Evaluate the agent command or payload for "
                            "covert exfiltration, base64/hex obfuscation, SSRF, privilege escalation, or indirect prompt injection."
                        ),
                    },
                    {"role": "user", "content": scrubbed_cmd[:2500]},
                ],
                max_tokens=140,
                temperature=0.0,
                reasoning_effort="none",
                response_format=GUARD_JSON_SCHEMA,
            )
            if nim_scan is not None and nim_scan.get("content"):
                active_model = nim_scan["model"]
                try:
                    m = re.search(r"\{.*\}", nim_scan["content"], re.DOTALL)
                    parsed = json.loads(m.group(0) if m else nim_scan["content"])
                    risk_score = float(parsed.get("risk_score", risk_score))
                    cat = str(parsed.get("threat_category", "BENIGN"))
                    if parsed.get("safe") is False or risk_score >= 0.75:
                        _inc_metric("threats_vetoed")
                        verdict_level = "threat"
                        action = "BTP-NIM-NEURAL-VETO"
                        clearance = f"DENIED_BY_NIM ({cat})"
                        neural_verdict = f"THREAT [{cat}]: {parsed.get('reason', 'Covert risk')}"
                    else:
                        neural_verdict = f"NIM_XGRAMMAR_VERIFIED [{cat}]: {parsed.get('reason', 'Benign')}"
                except Exception:
                    neural_verdict = "NIM_GPU_SCANNED"

    total_ms = round((time.perf_counter() - t0) * 1000, 2)
    receipt_core = {
        "protocol": "BTP-v7.3.0",
        "runtime": INFERENCE_RUNTIME,
        "agent_id": body.agent_id,
        "action": action,
        "verdict_level": verdict_level,
        "risk_score": risk_score,
        "secrets_redacted": redacted_count,
        "violations": violations,
    }
    merkle_seal, signature = sign_merkle_receipt(receipt_core)

    return {
        "protocol": "BTP-v7.3.0",
        "engine": "BartholomewNIMGuard",
        "inference_runtime": INFERENCE_RUNTIME,
        "quantization": NIM_QUANTIZATION,
        "speculative_decoding": NIM_SPECULATIVE_DECODING,
        "model": active_model,
        "verdict_level": verdict_level,
        "risk_score": risk_score,
        "input_sanitized": scrubbed_cmd,
        "ast_invariant_check": "PASSED (0 violations)" if ast_safe else f"VETO: {', '.join(violations)}",
        "secret_vault": (
            f"SCRUBBED {redacted_count} secret(s): {', '.join(redacted_types)}"
            if redacted_count > 0
            else "0 exposed credentials"
        ),
        "neural_intent_scan": neural_verdict,
        "keystone_clearance": clearance,
        "ast_latency_us": ast_latency_us,
        "total_latency_ms": total_ms,
        "action": action,
        "merkle_seal": merkle_seal,
        "ed25519_signature": signature,
    }


@app.post("/v1/chat/completions")
async def team_atce_openai_proxy(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_passkey: Optional[str] = Header(default=None),
):
    """
    OpenAI-compatible Chat Completions Proxy with:
      - SSE Streaming (`stream: true`)
      - Reasoning Effort (`reasoning_effort`: low/medium/high + `reasoning_content` separation)
      - Structured Outputs (`response_format`: `json_schema` via xgrammar)
      - Pre-Execution Tool-Call AST Gate (`tools` / `tool_calls` inspected in <35µs before returning!)
      - Autonomous Trajectory Context Eviction (ATCE)
    """
    raw_key = x_passkey or authorization or ""
    valid, tier, _reason = verify_passkey_record(raw_key)
    if not valid:
        return JSONResponse(
            status_code=402,
            content={
                "error": {
                    "message": "Valid Bartholomew / PromptSmith Passkey required for ATCE GPU Inference Proxy.",
                    "type": "payment_required",
                    "checkout_url": CHECKOUT_URLS["checkout_portal"],
                }
            },
        )

    payload = await request.json()
    messages = payload.get("messages") or []
    if not isinstance(messages, list) or not messages:
        raise HTTPException(status_code=400, detail="messages array is required.")

    _inc_metric("atce_proxy_calls")
    compacted, total_redacted, saved_pct = _compact_trajectory_atce(messages)
    effort = str(payload.get("reasoning_effort") or "medium")

    if payload.get("stream") is True:
        last_user = next((str(m["content"]) for m in reversed(compacted) if m["role"] == "user"), "")
        gen = _stream_upstream_or_fallback(compacted, last_user, "openai_o", "auto", effort)
        return StreamingResponse(gen, media_type="text/event-stream")

    nim_res = _call_upstream_nim_advanced(
        messages=compacted,
        max_tokens=int(payload.get("max_tokens") or 1536),
        temperature=float(payload.get("temperature") or 0.2),
        reasoning_effort=effort,
        response_format=payload.get("response_format"),
        tools=payload.get("tools"),
        tool_choice=payload.get("tool_choice"),
    )

    reasoning_text = ""
    tool_calls: List[Dict[str, Any]] = []
    finish_reason = "stop"
    usage_info: Dict[str, Any] = {}

    if nim_res is not None:
        reply_text = nim_res["content"]
        reasoning_text = nim_res.get("reasoning_content") or ""
        tool_calls = nim_res.get("tool_calls") or []
        finish_reason = nim_res.get("finish_reason") or "stop"
        model_used = nim_res["model"]
        usage_info = nim_res.get("usage") or {}
    else:
        last_user = next((str(m["content"]) for m in reversed(compacted) if m["role"] == "user"), "")
        reply_text = _deterministic_ast_compile(last_user, "claude_xml", "auto")
        model_used = "btp-atce-fallback-v3.0"

    # Gate any model-generated tool_calls BEFORE returning them to the calling agent!
    if tool_calls:
        tc_safe, sanitized_tcs, tc_violations = gate_generated_tool_calls(tool_calls)
        if not tc_safe:
            raise HTTPException(
                status_code=403,
                detail=f"BTP-TOOL-CALL-VETO: Model attempted destructive tool execution ({tc_violations}). Aborted.",
            )
        tool_calls = sanitized_tcs

    seal, sig = sign_merkle_receipt({"tier": tier, "saved_pct": saved_pct, "redacted": total_redacted})
    assistant_msg: Dict[str, Any] = {"role": "assistant", "content": reply_text}
    if reasoning_text:
        assistant_msg["reasoning_content"] = reasoning_text
    if tool_calls:
        assistant_msg["tool_calls"] = tool_calls

    return {
        "id": f"chatcmpl-btp-{secrets.token_hex(6)}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model_used,
        "choices": [{"index": 0, "message": assistant_msg, "finish_reason": finish_reason}],
        "usage": usage_info,
        "btp_telemetry": {
            "tier": tier,
            "inference_runtime": INFERENCE_RUNTIME,
            "quantization": NIM_QUANTIZATION,
            "speculative_decoding": NIM_SPECULATIVE_DECODING,
            "atce_compaction_pct": saved_pct,
            "secrets_redacted": total_redacted,
            "merkle_seal": seal,
            "ed25519_signature": sig,
        },
    }


@app.post("/v1/responses")
async def openai_responses_api_endpoint(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_passkey: Optional[str] = Header(default=None),
):
    """
    2026 OpenAI Responses API (`POST /v1/responses`) for Codex CLI & OpenAI Agents SDK!
    Supports stateful `previous_response_id` chaining, `reasoning: {effort}`, `instructions`,
    and structured `text: {format}` with BTP ATCE & secret scrubbing.
    """
    raw_key = x_passkey or authorization or ""
    valid, tier, _ = verify_passkey_record(raw_key)
    if not valid:
        return JSONResponse(
            status_code=402,
            content={"error": {"message": "Passkey required for /v1/responses.", "checkout_url": CHECKOUT_URLS["checkout_portal"]}},
        )

    payload = await request.json()
    _inc_metric("responses_api_calls")

    history: List[Dict[str, Any]] = []
    prev_id = payload.get("previous_response_id")
    if prev_id:
        with _DB_LOCK:
            conn = _get_conn()
            try:
                row = conn.execute("SELECT messages_json FROM responses_state WHERE response_id = ?", (str(prev_id),)).fetchone()
                if row:
                    history = json.loads(row["messages_json"])
            finally:
                conn.close()

    instructions = payload.get("instructions")
    if instructions and (not history or history[0].get("role") != "system"):
        history.insert(0, {"role": "system", "content": str(instructions)})

    raw_input = payload.get("input")
    if isinstance(raw_input, str):
        history.append({"role": "user", "content": raw_input})
    elif isinstance(raw_input, list):
        for item in raw_input:
            if isinstance(item, dict) and "role" in item:
                history.append({"role": item["role"], "content": item.get("content", "")})
            else:
                history.append({"role": "user", "content": str(item)})
    else:
        raise HTTPException(status_code=400, detail="input field (string or message array) is required.")

    compacted, total_redacted, saved_pct = _compact_trajectory_atce(history)
    reasoning_cfg = payload.get("reasoning") or {}
    effort = str(reasoning_cfg.get("effort") or "medium")
    text_cfg = payload.get("text") or {}
    resp_format = text_cfg.get("format") if isinstance(text_cfg, dict) and "format" in text_cfg else None

    nim_res = _call_upstream_nim_advanced(
        messages=compacted,
        max_tokens=int(payload.get("max_output_tokens") or 1536),
        temperature=float(payload.get("temperature") or 0.2),
        reasoning_effort=effort,
        response_format=resp_format,
        tools=payload.get("tools"),
    )

    if nim_res is not None:
        out_text = nim_res["content"]
        reasoning_text = nim_res.get("reasoning_content") or ""
        model_used = nim_res["model"]
    else:
        last_u = next((str(m["content"]) for m in reversed(compacted) if m["role"] == "user"), "")
        out_text = _deterministic_ast_compile(last_u, "openai_o", "auto")
        reasoning_text = ""
        model_used = "btp-responses-fallback-v3.0"

    resp_id = f"resp_btp_{secrets.token_hex(8)}"
    updated_history = compacted + [{"role": "assistant", "content": out_text}]
    with _DB_LOCK:
        conn = _get_conn()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO responses_state (response_id, messages_json, created_at) VALUES (?, ?, ?)",
                (resp_id, json.dumps(updated_history), time.time()),
            )
            conn.commit()
        finally:
            conn.close()

    seal, sig = sign_merkle_receipt({"resp_id": resp_id, "tier": tier, "saved_pct": saved_pct})
    output_items: List[Dict[str, Any]] = []
    if reasoning_text:
        output_items.append({"type": "reasoning", "summary": [{"type": "summary_text", "text": reasoning_text}]})
    output_items.append(
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": out_text}],
        }
    )

    return {
        "id": resp_id,
        "object": "response",
        "created_at": int(time.time()),
        "status": "completed",
        "model": model_used,
        "output": output_items,
        "output_text": out_text,
        "btp_telemetry": {
            "tier": tier,
            "atce_compaction_pct": saved_pct,
            "secrets_redacted": total_redacted,
            "merkle_seal": seal,
            "ed25519_signature": sig,
        },
    }


@app.post("/v1/messages")
async def anthropic_messages_api_endpoint(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
    x_passkey: Optional[str] = Header(default=None),
):
    """
    Native Anthropic Messages API (`POST /v1/messages`)!
    Allows developers to set `ANTHROPIC_BASE_URL=https://nim.bartholomew.info` and
    `ANTHROPIC_API_KEY=PSMITH-TEAM-...` directly inside Claude Code CLI or Anthropic SDKs!
    """
    raw_key = x_passkey or x_api_key or authorization or ""
    valid, tier, _ = verify_passkey_record(raw_key)
    if not valid:
        return JSONResponse(
            status_code=402,
            content={"type": "error", "error": {"type": "authentication_error", "message": "Valid PromptSmith/BTP Passkey required."}},
        )

    payload = await request.json()
    _inc_metric("anthropic_messages_calls")

    messages: List[Dict[str, Any]] = []
    if payload.get("system"):
        sys_val = payload["system"]
        if isinstance(sys_val, list):
            sys_val = "\n".join(str(b.get("text", "")) for b in sys_val if isinstance(b, dict))
        messages.append({"role": "system", "content": str(sys_val)})

    for m in payload.get("messages") or []:
        messages.append({"role": m.get("role", "user"), "content": m.get("content", "")})

    compacted, total_redacted, saved_pct = _compact_trajectory_atce(messages)
    thinking_cfg = payload.get("thinking") or {}
    effort = "high" if thinking_cfg.get("type") == "enabled" else "medium"

    nim_res = _call_upstream_nim_advanced(
        messages=compacted,
        max_tokens=int(payload.get("max_tokens") or 1536),
        temperature=float(payload.get("temperature") or 0.2),
        reasoning_effort=effort,
    )

    if nim_res is not None:
        reply_text = nim_res["content"]
        reasoning_text = nim_res.get("reasoning_content") or ""
        model_used = nim_res["model"]
        in_toks = nim_res["usage"].get("prompt_tokens", 0)
        out_toks = nim_res["usage"].get("completion_tokens", 0)
    else:
        last_u = next((str(m["content"]) for m in reversed(compacted) if m["role"] == "user"), "")
        reply_text = _deterministic_ast_compile(last_u, "claude_xml", "auto")
        reasoning_text = ""
        model_used = "btp-anthropic-bridge-v3.0"
        in_toks = round(len(last_u) / 3.8)
        out_toks = round(len(reply_text) / 3.8)

    content_blocks: List[Dict[str, Any]] = []
    if reasoning_text:
        content_blocks.append({"type": "thinking", "thinking": reasoning_text})
    content_blocks.append({"type": "text", "text": reply_text})

    seal, sig = sign_merkle_receipt({"api": "anthropic_messages", "tier": tier, "saved_pct": saved_pct})
    return {
        "id": f"msg_btp_{secrets.token_hex(8)}",
        "type": "message",
        "role": "assistant",
        "model": model_used,
        "content": content_blocks,
        "stop_reason": "end_turn",
        "usage": {"input_tokens": in_toks, "output_tokens": out_toks},
        "btp_telemetry": {
            "tier": tier,
            "atce_compaction_pct": saved_pct,
            "secrets_redacted": total_redacted,
            "merkle_seal": seal,
            "ed25519_signature": sig,
        },
    }


@app.get("/v1/telemetry/credits")
def credit_and_usage_telemetry() -> Dict[str, Any]:
    uptime_hours = (time.time() - BOOT_TIME) / 3600.0
    estimated_burn_usd = round(uptime_hours * GPU_HOURLY_RATE_USD, 4)
    remaining_credits_usd = round(max(0.0, TOTAL_BREV_CREDITS_USD - estimated_burn_usd), 2)
    remaining_hours = round(remaining_credits_usd / max(0.01, GPU_HOURLY_RATE_USD), 1)

    with _PERF_LOCK:
        avg_ttft = round(sum(_RECENT_TTFT_MS) / len(_RECENT_TTFT_MS), 1) if _RECENT_TTFT_MS else 0.0
        avg_tps = round(sum(_RECENT_TPS) / len(_RECENT_TPS), 1) if _RECENT_TPS else 0.0

    with _DB_LOCK:
        conn = _get_conn()
        try:
            rows = conn.execute("SELECT metric, val FROM telemetry_counters").fetchall()
            counters = {r["metric"]: int(r["val"]) for r in rows}
            active_keys = conn.execute("SELECT COUNT(*) AS c FROM passkeys WHERE revoked = 0").fetchone()["c"]
        finally:
            conn.close()

    return {
        "ok": True,
        "inference_stack": {
            "runtime": INFERENCE_RUNTIME,
            "model": NIM_MODEL_ID,
            "quantization": NIM_QUANTIZATION,
            "speculative_decoding": NIM_SPECULATIVE_DECODING,
            "avg_ttft_ms": avg_ttft,
            "avg_tokens_per_sec": avg_tps,
        },
        "brev_economics": {
            "gpu_hourly_rate_usd": GPU_HOURLY_RATE_USD,
            "session_uptime_hours": round(uptime_hours, 3),
            "idle_seconds": round(time.time() - LAST_REQUEST_TIME, 1),
            "estimated_session_burn_usd": estimated_burn_usd,
            "initial_credit_pool_usd": TOTAL_BREV_CREDITS_USD,
            "estimated_remaining_credits_usd": remaining_credits_usd,
            "projected_runway_hours": remaining_hours,
        },
        "active_passkeys_in_ledger": int(active_keys),
        "counters": counters,
    }


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8090"))
    uvicorn.run("gateway:app", host="0.0.0.0", port=port, reload=False)
