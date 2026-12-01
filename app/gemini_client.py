# app/gemini_client.py
"""
Cliente opcional Google Gemini API para turbinar o Motor Inteligente de Aprendizado
de Novos Sites (Site Learner) e classificação semântica de eventos ambíguos.
Inclui governança de tokens e estimativa de custos (USD/BRL) no padrão Monitor_Servicos.
"""
import time
import json
import requests
from datetime import datetime
from typing import Dict, Any, Optional

from app.database import get_conn, get_all_settings, get_secret, set_secret, mask_secret
from app.log_manager import get_logger

logger = get_logger("GeminiAI")

PRICING_PER_MILLION = {
    "gemini-2.5-flash": {"input": 0.075, "output": 0.30},
    "gemini-2.5-flash-lite": {"input": 0.0375, "output": 0.15},
    "gemini-2.5-pro": {"input": 1.25, "output": 5.00},
}
USD_TO_BRL = 5.80


def get_gemini_key() -> str:
    return get_secret("gemini_api_key", env_var="GEMINI_API_KEY")


def set_gemini_key(key: str) -> None:
    set_secret("gemini_api_key", key)


def is_gemini_available() -> bool:
    settings = get_all_settings()
    return bool(settings.get("gemini_enabled", True) and get_gemini_key())


def _log_usage(
    operator: str,
    module: str,
    target: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    latency_ms: int,
    status: str,
    error_detail: str = "",
) -> None:
    prices = PRICING_PER_MILLION.get(model, PRICING_PER_MILLION["gemini-2.5-flash"])
    cost_usd = (prompt_tokens / 1_000_000) * prices["input"] + (completion_tokens / 1_000_000) * prices["output"]
    cost_brl = cost_usd * USD_TO_BRL
    try:
        with get_conn() as conn:
            conn.execute(
                """INSERT INTO ai_usage_audit
                   (timestamp, operator, module, target, model_used, prompt_tokens, completion_tokens,
                    total_tokens, cost_usd, cost_brl, latency_ms, status, error_detail)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    operator, module, target, model,
                    prompt_tokens, completion_tokens, prompt_tokens + completion_tokens,
                    round(cost_usd, 6), round(cost_brl, 6), latency_ms, status, error_detail[:400],
                ),
            )
    except Exception:
        pass


def call_gemini_json(
    prompt: str,
    module: str = "SiteLearner",
    target: str = "",
    operator: str = "system",
    timeout: int = 35,
) -> Optional[Dict[str, Any]]:
    """Chama Gemini solicitando resposta estritamente em JSON estruturado."""
    api_key = get_gemini_key()
    settings = get_all_settings()
    if not api_key or not settings.get("gemini_enabled", True):
        return None

    model = settings.get("gemini_model", "gemini-2.5-flash") or "gemini-2.5-flash"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    t0 = time.time()
    try:
        resp = requests.post(url, json=payload, timeout=timeout)
        latency_ms = int((time.time() - t0) * 1000)
        if resp.status_code != 200:
            err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            _log_usage(operator, module, target, model, 0, 0, latency_ms, "error", err)
            logger.warning(f"Gemini retornou erro ({module}): {err}")
            return None

        data = resp.json()
        usage = data.get("usageMetadata", {})
        p_tok = int(usage.get("promptTokenCount", 0))
        c_tok = int(usage.get("candidatesTokenCount", 0))
        _log_usage(operator, module, target, model, p_tok, c_tok, latency_ms, "ok")

        text = data["candidates"][0]["content"]["parts"][0]["text"]
        text = text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        return json.loads(text)
    except Exception as exc:
        latency_ms = int((time.time() - t0) * 1000)
        _log_usage(operator, module, target, model, 0, 0, latency_ms, "error", str(exc))
        logger.warning(f"Falha ao consultar Gemini ({module}): {exc}")
        return None


def test_gemini_connection(api_key_override: Optional[str] = None, model_override: Optional[str] = None) -> Dict[str, Any]:
    key = (api_key_override or "").strip()
    if not key or key.startswith("****"):
        key = get_gemini_key()
    if not key:
        return {"success": False, "error": "Nenhuma chave Gemini API configurada."}

    model = model_override or get_all_settings().get("gemini_model", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    t0 = time.time()
    try:
        resp = requests.post(
            url,
            json={"contents": [{"parts": [{"text": 'Responda apenas {"ok": true}'}]}]},
            timeout=15,
        )
        ms = int((time.time() - t0) * 1000)
        if resp.status_code == 200:
            return {"success": True, "latency_ms": ms, "message": f"Conexão Gemini ({model}) validada em {ms}ms!"}
        return {"success": False, "error": f"HTTP {resp.status_code}: {resp.text[:180]}"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def get_ai_usage_summary() -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            """SELECT COUNT(*) as calls,
                      COALESCE(SUM(total_tokens), 0) as tokens,
                      COALESCE(SUM(cost_usd), 0.0) as cost_usd,
                      COALESCE(SUM(cost_brl), 0.0) as cost_brl
               FROM ai_usage_audit
               WHERE strftime('%Y-%m', timestamp) = strftime('%Y-%m', 'now')"""
        ).fetchone()
        return {
            "configured": bool(get_gemini_key()),
            "api_key_masked": mask_secret(get_gemini_key()),
            "monthly_calls": int(row["calls"] or 0),
            "monthly_tokens": int(row["tokens"] or 0),
            "monthly_cost_usd": round(float(row["cost_usd"] or 0.0), 4),
            "monthly_cost_brl": round(float(row["cost_brl"] or 0.0), 2),
        }
