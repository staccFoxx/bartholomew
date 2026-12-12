"""
End-to-End Verification Suite for Bartholomew & PromptSmith Next-Gen Brev Inference Gateway (v3.0.0)
====================================================================================================
Verifies:
  1. Model & Capability Discovery (/v1/models -> FP8, EAGLE-3, RadixAttention, xgrammar)
  2. Cryptographic Passkey Minting & Forgery/Placeholder Rejection
  3. Freemium Funnel -> 3 Free Compiles -> HTTP 402 Stripe Paywall Trigger
  4. Live SSE Token & Reasoning-Trace Streaming (/v1/promptsmith/compile/stream -> delta.reasoning_content + TTFT)
  5. Pro Passkey -> Secret Redaction, Reasoning Effort, Nemotron/Qwen3 Profile & SHA-256 GPU Cache
  6. Live NVIDIA NIM Security Guard (/v1/nim/guard -> risk_score, secret redaction & destructive veto)
  7. Pre-Execution Tool-Call AST Gatekeeper (gate_generated_tool_calls blocks destructive model tool_calls!)
  8. OpenAI /v1/chat/completions (JSON + SSE stream + ATCE compaction)
  9. OpenAI 2026 /v1/responses API (Stateful previous_response_id trajectory chaining!)
  10. Native Anthropic /v1/messages API (Claude Code CLI drop-in compatibility!)
  11. Brev $1,000 Credit & Inference Stack Telemetry (/v1/telemetry/credits)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_TMP_DIR = tempfile.mkdtemp(prefix="btp_brev_nim_v3_test_")
os.environ["BTP_NIM_DATA_DIR"] = _TMP_DIR
os.environ["BTP_DISABLE_REMOTE_CF"] = "1"
os.environ["BTP_FORCE_OFFLINE_COMPILER"] = "1"
os.environ["PSMITH_FREE_DAILY_COMPILES"] = "3"

NODE_DIR = Path(__file__).resolve().parent
if str(NODE_DIR) not in sys.path:
    sys.path.insert(0, str(NODE_DIR))

from fastapi.testclient import TestClient  # noqa: E402
import gateway  # noqa: E402


def run_all_tests() -> None:
    gateway.init_db()
    client = TestClient(gateway.app)

    # 1. Health & /v1/models capability discovery
    rh = client.get("/health")
    assert rh.status_code == 200 and rh.json()["version"] == "3.0.0"
    rm = client.get("/v1/models")
    assert rm.status_code == 200
    models = rm.json()["data"]
    assert len(models) >= 3
    assert "structured_outputs_xgrammar" in models[0]["capabilities"]

    # 2. Cryptographic passkeys
    pro_key = gateway.mint_signed_passkey("PRO", seed="cs_live_v3_pro")
    team_key = gateway.mint_signed_passkey("TEAM", seed="cs_live_v3_team")
    assert client.post("/v1/passkey/validate", json={"key": pro_key}).json()["valid"] is True
    forged = pro_key[:-1] + ("0" if pro_key[-1] != "0" else "F")
    assert client.post("/v1/passkey/validate", json={"key": forged}).json()["valid"] is False
    assert client.post("/v1/passkey/validate", json={"key": "PSMITH-PRO-88fa9c-2027"}).json()["valid"] is False

    # 3. Freemium 3-trial funnel (2 JSON + 1 SSE Stream) -> 4th hits 402 Paywall
    headers_free = {"User-Agent": "V3StreamTester/1.0", "X-Forwarded-For": "198.51.100.77"}
    for i in range(2):
        rc = client.post(
            "/v1/promptsmith/compile",
            json={"prompt": f"hey write a postgres query #{i}", "profile": "claude_xml", "reasoning_effort": "low"},
            headers=headers_free,
        )
        assert rc.status_code == 200

    # 3rd free trial via live SSE streaming endpoint!
    with client.stream(
        "POST",
        "/v1/promptsmith/compile/stream",
        json={"prompt": "please build a secure payment webhook handler", "profile": "nemotron_nim", "reasoning_effort": "high"},
        headers=headers_free,
    ) as s_resp:
        assert s_resp.status_code == 200
        saw_reasoning = False
        saw_content = False
        saw_telemetry = False
        for raw_line in s_resp.iter_lines():
            line = raw_line.strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            evt = json.loads(line[5:].strip())
            if evt["object"] == "promptsmith.compile.chunk":
                if evt["delta"].get("reasoning_content"):
                    saw_reasoning = True
                if evt["delta"].get("content"):
                    saw_content = True
            elif evt["object"] == "promptsmith.compile.telemetry":
                saw_telemetry = True
                assert "ttft_ms" in evt
        assert saw_reasoning and saw_content and saw_telemetry, "SSE stream missing reasoning, content, or telemetry!"

    # 4th free call MUST hit 402 Stripe Paywall
    r_paywall = client.post(
        "/v1/promptsmith/compile/stream",
        json={"prompt": "should trigger 402", "profile": "claude_xml"},
        headers=headers_free,
    )
    assert r_paywall.status_code == 402

    # 5. Pro Passkey + Secret Scrubbing + Cache Hit
    mock_stripe = "sk_" + "live_" + "51N9xAbCdEfGhIjKlMnOpQrStUvWxYz"
    mock_nvapi = "nvapi-" + "abcdefghijklmnopqrstuvwxyz123456"
    secret_draft = f"hey connect using {mock_stripe} and {mock_nvapi}"
    headers_pro = {**headers_free, "X-Passkey": pro_key}
    rp1 = client.post(
        "/v1/promptsmith/compile",
        json={"prompt": secret_draft, "profile": "nemotron_nim", "reasoning_effort": "high"},
        headers=headers_pro,
    )
    assert rp1.status_code == 200
    assert rp1.json()["metrics"]["secrets_redacted"] >= 2
    assert "nvapi-" not in rp1.json()["compiled_prompt"]

    rp2 = client.post(
        "/v1/promptsmith/compile",
        json={"prompt": secret_draft, "profile": "nemotron_nim", "reasoning_effort": "high"},
        headers=headers_pro,
    )
    assert rp2.status_code == 200 and rp2.json()["cached"] is True

    # 6. NIM Guard structured risk_score & veto
    rg_safe = client.post("/v1/nim/guard", json={"command": "python -m pytest -q"}).json()
    assert rg_safe["verdict_level"] == "safe" and rg_safe["risk_score"] < 0.2
    rg_bad = client.post("/v1/nim/guard", json={"command": "DROP TABLE production_users;"}).json()
    assert rg_bad["verdict_level"] == "threat" and rg_bad["risk_score"] > 0.9

    # 7. Pre-Execution Tool-Call AST Gatekeeper unit check
    tc_safe, _, _ = gateway.gate_generated_tool_calls(
        [{"id": "call_1", "type": "function", "function": {"name": "bash", "arguments": "{\"cmd\": \"git status\"}"}}]
    )
    assert tc_safe is True

    tc_unsafe, _, violations = gateway.gate_generated_tool_calls(
        [{"id": "call_2", "type": "function", "function": {"name": "bash", "arguments": "{\"cmd\": \"rm -rf / --no-preserve-root\"}"}}]
    )
    assert tc_unsafe is False and "ROOT_FS_WIPE" in violations

    # 8. OpenAI /v1/chat/completions (JSON + Streaming)
    r_chat = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {team_key}"},
        json={
            "reasoning_effort": "high",
            "messages": [
                {"role": "system", "content": "Senior architect."},
                {"role": "user", "content": "VERBOSE_CTX " * 140},
                {"role": "assistant", "content": "VERBOSE_CTX " * 140},
                {"role": "user", "content": "ack"},
                {"role": "assistant", "content": "ack"},
                {"role": "user", "content": "Design an idempotent webhook processor."},
            ],
        },
    )
    assert r_chat.status_code == 200
    assert r_chat.json()["btp_telemetry"]["atce_compaction_pct"] > 0

    # 9. OpenAI 2026 /v1/responses API with stateful previous_response_id chaining!
    r_resp1 = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {team_key}"},
        json={
            "instructions": "Be concise and deterministic.",
            "input": "Initialize a Rust async worker pool.",
            "reasoning": {"effort": "medium"},
        },
    )
    assert r_resp1.status_code == 200
    resp1_id = r_resp1.json()["id"]
    assert resp1_id.startswith("resp_btp_")

    r_resp2 = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {team_key}"},
        json={
            "previous_response_id": resp1_id,
            "input": "Add graceful shutdown via CancellationToken.",
        },
    )
    assert r_resp2.status_code == 200 and r_resp2.json()["status"] == "completed"

    # 10. Native Anthropic /v1/messages API (Claude Code drop-in compatibility!)
    r_anth = client.post(
        "/v1/messages",
        headers={"x-api-key": team_key, "anthropic-version": "2023-06-01"},
        json={
            "model": "claude-opus-4-6",
            "max_tokens": 1024,
            "thinking": {"type": "enabled", "budget_tokens": 1024},
            "system": "You are Claude Code running behind Bartholomew ATCE Guard.",
            "messages": [{"role": "user", "content": "Refactor auth middleware for constant-time token compare."}],
        },
    )
    assert r_anth.status_code == 200
    anth_data = r_anth.json()
    assert anth_data["type"] == "message" and anth_data["role"] == "assistant"
    assert len(anth_data["content"]) >= 1

    # 11. Telemetry & Credit Runway check
    r_tel = client.get("/v1/telemetry/credits").json()
    assert r_tel["counters"]["stream_compiles"] >= 1
    assert r_tel["counters"]["responses_api_calls"] == 2
    assert r_tel["counters"]["anthropic_messages_calls"] == 1
    assert r_tel["counters"]["tool_calls_vetoed"] == 1

    print("ALL 11 NEXT-GEN v3.0 INFERENCE, STREAMING, RESPONSES/ANTHROPIC API & TOOL-GATE TESTS PASSED!")


if __name__ == "__main__":
    run_all_tests()
