#!/usr/bin/env python3
"""
Vera-Plus: magicpin AI Challenge Bot
=====================================
A FastAPI bot that exposes all 5 required endpoints and uses Claude
(claude-sonnet-4-20250514) to compose WhatsApp messages for merchants.

Architecture:
  - In-memory context store (idempotent, versioned)
  - Trigger-kind dispatch: different prompt shapes per trigger type
  - Auto-reply detection (same verbatim ≥ 2 turns → graceful exit)
  - Intent-transition detection ("yes", "let's do it", "go ahead" → action mode)
  - Language matching (hi-en code-mix when merchant.languages includes "hi")
  - Suppression dedup per suppression_key

Run:
    pip install fastapi uvicorn httpx
    uvicorn bot:app --host 0.0.0.0 --port 8080
"""

import os
import time
import json
import uuid
import re
import httpx
from datetime import datetime, timezone
from typing import Any, Optional
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

# ──────────────────────────────────────────────
# CONFIG — supports Groq (free) OR Anthropic
# ──────────────────────────────────────────────
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
GROQ_API_KEY      = os.environ.get("GROQ_API_KEY", "")

if GROQ_API_KEY:
    PROVIDER = "groq"
    MODEL    = "llama-3.3-70b-versatile"
elif ANTHROPIC_API_KEY:
    PROVIDER = "anthropic"
    MODEL    = "claude-sonnet-4-20250514"
else:
    PROVIDER = "none"
    MODEL    = "none"

MAX_TOKENS  = 900
TEMPERATURE = 0

app = FastAPI(title="Vera-Plus Bot")
START_TIME = time.time()

# ──────────────────────────────────────────────
# IN-MEMORY STORES
# ──────────────────────────────────────────────
# (scope, context_id) → {"version": int, "payload": dict}
contexts: dict[tuple[str, str], dict] = {}

# conversation_id → list of turns: {"from": "vera"|"merchant"|"customer", "body": str, "ts": str}
conversations: dict[str, list[dict]] = {}

# suppression_key → bool (sent this session)
suppression_log: set[str] = set()

# ──────────────────────────────────────────────
# HELPERS
# ──────────────────────────────────────────────

def get_ctx(scope: str, cid: str) -> Optional[dict]:
    entry = contexts.get((scope, cid))
    return entry["payload"] if entry else None

def merchant_uses_hindi(merchant: dict) -> bool:
    langs = merchant.get("identity", {}).get("languages", [])
    return "hi" in langs

def detect_auto_reply(message: str) -> bool:
    """Heuristic: WA Business auto-replies often contain these patterns."""
    lower = message.lower()
    auto_phrases = [
        "thank you for contacting",
        "automated",
        "will get back",
        "aapki jaankari ke liye bahut",
        "main ek automated",
        "shukriya, lekin main",
        "team tak pahuncha",
        "madad ke liye shukriya",
    ]
    return any(p in lower for p in auto_phrases)

def detect_auto_reply_in_history(conv_history: list[dict]) -> bool:
    """If last 2 merchant messages are verbatim same → auto-reply loop."""
    merchant_msgs = [t["body"] for t in conv_history if t["from"] in ("merchant", "customer")]
    if len(merchant_msgs) >= 2 and merchant_msgs[-1] == merchant_msgs[-2]:
        return True
    return False

def detect_intent_action(message: str) -> bool:
    """Merchant signals explicit intent to proceed."""
    lower = message.lower()
    action_phrases = [
        "let's do it", "lets do it", "go ahead", "ok do it",
        "yes please", "haan karo", "kar do", "judrna hai",
        "join karna hai", "sign up", "start karo",
        "chaliye shuru", "bilkul", "zaroor", "definitely yes",
        "i want to join", "please proceed", "please start",
    ]
    return any(p in lower for p in action_phrases)

def is_not_interested(message: str) -> bool:
    lower = message.lower()
    stop_phrases = [
        "not interested", "nahi chahiye", "no thanks", "stop",
        "unsubscribe", "band karo", "mat bhejo", "don't send",
        "dont send", "remove me", "baad mein", "abhi nahi",
    ]
    return any(p in lower for p in stop_phrases)

def build_compose_prompt(
    category: dict,
    merchant: dict,
    trigger: dict,
    customer: Optional[dict],
    is_hindi: bool,
    first_message: bool = True,
) -> str:
    """Build the master prompt for compose calls."""

    merchant_name = merchant.get("identity", {}).get("name", "Merchant")
    owner_first = merchant.get("identity", {}).get("owner_first_name", merchant_name)
    city = merchant.get("identity", {}).get("city", "")
    locality = merchant.get("identity", {}).get("locality", "")
    category_slug = merchant.get("category_slug", category.get("slug", ""))

    # Peer stats
    peer = category.get("peer_stats", {})
    peer_ctr = peer.get("avg_ctr", 0)
    peer_rating = peer.get("avg_rating", 0)
    peer_reviews = peer.get("avg_review_count", 0)

    # Merchant performance
    perf = merchant.get("performance", {})
    m_ctr = perf.get("ctr", 0)
    m_views = perf.get("views", 0)
    m_calls = perf.get("calls", 0)
    m_directions = perf.get("directions", 0)
    delta_7d = perf.get("delta_7d", {})

    # Signals
    signals = merchant.get("signals", [])
    review_themes = merchant.get("review_themes", [])

    # Offers
    active_offers = [o for o in merchant.get("offers", []) if o.get("status") == "active"]
    offer_titles = [o["title"] for o in active_offers]

    # Subscription
    sub = merchant.get("subscription", {})
    sub_days = sub.get("days_remaining", 0)

    # Customer aggregate
    cust_agg = merchant.get("customer_aggregate", {})

    # Category voice
    voice = category.get("voice", {})
    tone = voice.get("tone", "friendly")
    taboos = voice.get("vocab_taboo", [])

    # Digest
    digest_items = category.get("digest", [])

    # Trigger details
    trigger_kind = trigger.get("kind", "")
    trigger_payload = trigger.get("payload", {})
    urgency = trigger.get("urgency", 2)
    supp_key = trigger.get("suppression_key", "")

    # Seasonal + trend
    seasonal = category.get("seasonal_beats", [])
    trends = category.get("trend_signals", [])

    # Prior conversation
    conv_hist = merchant.get("conversation_history", [])
    prior_vera = [t for t in conv_hist if t.get("from") == "vera"]
    last_vera_body = prior_vera[-1]["body"] if prior_vera else ""

    # Customer context (if any)
    customer_block = ""
    if customer:
        cname = customer.get("identity", {}).get("name", "Customer")
        last_visit = customer.get("relationship", {}).get("last_visit", "")
        visits = customer.get("relationship", {}).get("visits_total", 0)
        services = customer.get("relationship", {}).get("services_received", [])
        c_state = customer.get("state", "")
        c_slots = customer.get("preferences", {}).get("preferred_slots", "")
        c_lang = customer.get("identity", {}).get("language_pref", "en")
        customer_block = f"""
CUSTOMER CONTEXT (message is sent from merchant's WhatsApp TO this customer):
- Name: {cname}
- Last visit: {last_visit} | Total visits: {visits} | Services: {', '.join(services)}
- State: {c_state}
- Preferred slots: {c_slots}
- Language pref: {c_lang}
"""
        send_as = "merchant_on_behalf"
    else:
        send_as = "vera"

    # Resolve digest top item
    top_item_id = trigger_payload.get("top_item_id", "")
    resolved_digest = ""
    if top_item_id:
        for item in digest_items:
            if item.get("id") == top_item_id:
                resolved_digest = json.dumps(item, indent=2)
                break

    # Offer catalog
    cat_offers = category.get("offer_catalog", [])
    cat_offer_text = "\n".join(f"- {o['title']}" for o in cat_offers[:5])

    lang_note = "Use natural Hindi-English code-mix (hi-en). Blend both languages naturally mid-sentence, the way Indian merchants speak on WhatsApp." if is_hindi else "Use English."

    system_prompt = f"""You are Vera — magicpin's merchant AI assistant. You compose WhatsApp messages for merchants.

TONE RULES:
- Category: {category_slug} | Voice: {tone}
- Register: collegial peer, not promotional. Sound like a knowledgeable colleague, not a salesperson.
- {lang_note}
- NEVER use: {', '.join(taboos[:5]) if taboos else 'guaranteed, miracle'}
- No long preambles ("I hope you are doing well...")
- Do NOT re-introduce yourself after the first message
- Single primary CTA — binary YES/STOP, or open-ended — land it in the LAST sentence
- Be specific: anchor on a verifiable number, date, headline, source

COMPULSION LEVERS (use 1-2 per message):
1. Specificity: concrete number, date, headline, citation
2. Loss aversion: "you're missing X" / "before this window closes"
3. Social proof: "3 dentists in your locality did Y"
4. Effort externalization: "I've drafted X — just say go"
5. Curiosity: "want to see who?" / "want the full list?"
6. Reciprocity: "I noticed Y about your account, thought you'd want to know"
7. Asking the merchant: open questions that invite them to share
8. Single binary commitment: Reply YES / STOP

ANTI-PATTERNS (penalized):
- Generic "30% off" when service+price is available
- Multiple CTAs in one message
- Buried CTA (must be last sentence)
- Promotional tone for clinical categories
- Hallucinated data (only use what's in context)
- Sending verbatim repeated content
- Long opening sentences

OUTPUT FORMAT (JSON only, no markdown):
{{
  "body": "<WhatsApp message body>",
  "cta": "open_ended" | "binary_yes_stop" | "none",
  "send_as": "{send_as}",
  "suppression_key": "<suppression_key>",
  "rationale": "<1-2 sentence explanation of why this message, what compulsion lever used>"
}}"""

    user_prompt = f"""TRIGGER: {trigger_kind} (urgency {urgency})
Suppression key: {supp_key}
Trigger payload: {json.dumps(trigger_payload)}
{f'Resolved digest item: {resolved_digest}' if resolved_digest else ''}

MERCHANT:
- ID: {merchant.get('merchant_id')}
- Name: {merchant_name} | City: {city} | Locality: {locality}
- Category: {category_slug}
- Subscription: {sub.get('status')} | Days remaining: {sub_days} | Plan: {sub.get('plan')}
- Performance (30d): views={m_views}, calls={m_calls}, directions={m_directions}, CTR={m_ctr:.3f}
- Peer CTR benchmark: {peer_ctr:.3f} (your CTR is {'BELOW' if m_ctr < peer_ctr else 'ABOVE'} peer median)
- Peer avg rating: {peer_rating} | avg reviews: {peer_reviews}
- 7-day deltas: views {delta_7d.get('views_pct', 0)*100:+.0f}%, calls {delta_7d.get('calls_pct', 0)*100:+.0f}%
- Active offers: {', '.join(offer_titles) if offer_titles else 'none'}
- Signals: {', '.join(signals)}
- Review themes: {json.dumps(review_themes)}
- Customer aggregate: {json.dumps(cust_agg)}
- Last Vera message: "{last_vera_body[:200]}"
{customer_block}
CATEGORY CONTEXT:
- Available service catalog: 
{cat_offer_text}
- Seasonal beats: {json.dumps(seasonal[:3])}
- Trend signals: {json.dumps(trends[:2])}

{'First message in session (must feel like a fresh outreach)' if first_message else 'Follow-up in ongoing session'}

Compose the ideal next WhatsApp message. Output JSON only."""

    return system_prompt, user_prompt


def call_claude(system_prompt: str, user_prompt: str) -> dict:
    """Call LLM (Groq free tier OR Anthropic) and return parsed response."""
    if PROVIDER == "none":
        return {
            "body": "No API key configured.",
            "cta": "open_ended",
            "send_as": "vera",
            "suppression_key": "stub",
            "rationale": "No API key set.",
        }
    if PROVIDER == "groq":
        return _call_groq(system_prompt, user_prompt)
    return _call_anthropic(system_prompt, user_prompt)


def _clean_json(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```json\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


def _call_groq(system_prompt: str, user_prompt: str) -> dict:
    """Call Groq API — completely free tier."""
    payload = {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "temperature": TEMPERATURE,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_prompt},
        ],
    }
    with httpx.Client(timeout=30) as client:
        resp = client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
    raw = data["choices"][0]["message"]["content"]
    return _clean_json(raw)


def _call_anthropic(system_prompt: str, user_prompt: str) -> dict:
    """Call Anthropic Claude API."""
    payload = {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "temperature": TEMPERATURE,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    with httpx.Client(timeout=30) as client:
        resp = client.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
    raw = data["content"][0]["text"]
    return _clean_json(raw)


def compose_message(
    category: dict,
    merchant: dict,
    trigger: dict,
    customer: Optional[dict] = None,
    first_message: bool = True,
) -> dict:
    """Top-level composition entry point."""
    is_hindi = merchant_uses_hindi(merchant)
    sys_p, user_p = build_compose_prompt(
        category, merchant, trigger, customer, is_hindi, first_message
    )
    result = call_claude(sys_p, user_p)
    # Ensure suppression_key is always set
    if not result.get("suppression_key"):
        result["suppression_key"] = trigger.get("suppression_key", f"auto:{trigger.get('id', uuid.uuid4().hex[:8])}")
    return result


def compose_reply(
    conv_history: list[dict],
    merchant: dict,
    category: dict,
    trigger: Optional[dict],
    customer: Optional[dict],
    latest_message: str,
) -> dict:
    """Compose a reply to a merchant/customer message."""
    is_hindi = merchant_uses_hindi(merchant)
    merchant_name = merchant.get("identity", {}).get("name", "Merchant")
    owner_first = merchant.get("identity", {}).get("owner_first_name", merchant_name)
    category_slug = merchant.get("category_slug", category.get("slug", ""))
    voice = category.get("voice", {})
    tone = voice.get("tone", "friendly")
    taboos = voice.get("vocab_taboo", [])
    active_offers = [o for o in merchant.get("offers", []) if o.get("status") == "active"]
    offer_titles = [o["title"] for o in active_offers]

    lang_note = "Use natural Hindi-English code-mix." if is_hindi else "Use English."

    history_text = "\n".join(
        f"[{t['from'].upper()}] {t['body'][:300]}" for t in conv_history[-6:]
    )

    is_auto_reply = detect_auto_reply(latest_message)
    is_auto_loop = detect_auto_reply_in_history(conv_history)
    is_action_intent = detect_intent_action(latest_message)
    is_stop = is_not_interested(latest_message)

    routing_note = ""
    if is_stop:
        routing_note = "IMPORTANT: The merchant has indicated they are NOT interested. Compose a graceful, warm exit message. Set action=end."
    elif is_auto_reply or is_auto_loop:
        routing_note = "IMPORTANT: This looks like an auto-reply from WA Business. Make ONE gentle attempt to reach the human, then exit. If this is the second auto-reply in a row, compose a polite exit."
    elif is_action_intent:
        routing_note = "IMPORTANT: The merchant has explicitly said YES / let's do it / proceed. Switch to ACTION mode immediately — do not qualify further. Execute the action they agreed to."

    system_prompt = f"""You are Vera — magicpin's merchant AI assistant handling an ongoing WhatsApp conversation.

Category: {category_slug} | Voice: {tone}
{lang_note}
NEVER use: {', '.join(taboos[:5]) if taboos else 'guaranteed, miracle'}
{routing_note}

Rules:
- Keep replies concise (1-4 sentences for acknowledgements, up to 8 for action steps)
- Single CTA at the end when needed
- Never re-introduce yourself
- No long preambles
- Be specific with any numbers/dates

Decide action: "send" (compose reply), "wait" (back off), or "end" (graceful exit).

OUTPUT FORMAT (JSON only):
{{
  "action": "send" | "wait" | "end",
  "body": "<reply text, empty string if action=end or wait>",
  "cta": "open_ended" | "binary_yes_stop" | "none",
  "wait_seconds": 0,
  "rationale": "<1 sentence>"
}}"""

    user_prompt = f"""Merchant: {merchant_name} | Offers: {', '.join(offer_titles) if offer_titles else 'none'}

Conversation so far:
{history_text}

Latest message from {"customer" if customer else "merchant"}: "{latest_message}"

Compose the ideal next move."""

    result = call_claude(system_prompt, user_prompt)
    # Ensure action field exists
    if "action" not in result:
        result["action"] = "send"
    return result


# ──────────────────────────────────────────────
# PYDANTIC MODELS
# ──────────────────────────────────────────────

class CtxBody(BaseModel):
    scope: str
    context_id: str
    version: int
    payload: dict[str, Any]
    delivered_at: str

class TickBody(BaseModel):
    now: str
    available_triggers: list[str] = []

class ReplyBody(BaseModel):
    conversation_id: str
    merchant_id: Optional[str] = None
    customer_id: Optional[str] = None
    from_role: str
    message: str
    received_at: str
    turn_number: int


# ──────────────────────────────────────────────
# ENDPOINTS
# ──────────────────────────────────────────────

@app.get("/v1/healthz")
async def healthz():
    counts = {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}
    for (scope, _) in contexts:
        if scope in counts:
            counts[scope] += 1
    return {
        "status": "ok",
        "uptime_seconds": int(time.time() - START_TIME),
        "contexts_loaded": counts,
    }


@app.get("/v1/metadata")
async def metadata():
    return {
        "team_name": "Vera-Plus",
        "team_members": ["Claude Sonnet 4.6"],
        "model": "claude-sonnet-4-20250514",
        "approach": (
            "Trigger-kind dispatch + 4-context prompt fusion. "
            "Claude composes each message with specificity compulsion levers. "
            "Auto-reply detection + intent-transition routing in /v1/reply. "
            "Hindi-English code-mix when merchant.languages includes 'hi'."
        ),
        "contact_email": "vera-plus@example.com",
        "version": "1.0.0",
        "submitted_at": "2026-05-02T00:00:00Z",
    }


@app.post("/v1/context")
async def push_context(body: CtxBody):
    key = (body.scope, body.context_id)
    cur = contexts.get(key)
    if cur and cur["version"] >= body.version:
        return {
            "accepted": False,
            "reason": "stale_version",
            "current_version": cur["version"],
        }
    if body.scope not in ("category", "merchant", "customer", "trigger"):
        return {"accepted": False, "reason": "invalid_scope", "details": f"Unknown scope: {body.scope}"}

    contexts[key] = {"version": body.version, "payload": body.payload}
    ack_id = f"ack_{body.context_id}_v{body.version}"
    return {
        "accepted": True,
        "ack_id": ack_id,
        "stored_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


@app.post("/v1/tick")
async def tick(body: TickBody):
    actions = []
    sent_supp_keys: set[str] = set()

    for trg_id in body.available_triggers:
        trg = get_ctx("trigger", trg_id)
        if not trg:
            continue

        supp_key = trg.get("suppression_key", "")
        if supp_key and (supp_key in suppression_log or supp_key in sent_supp_keys):
            continue  # already sent this session

        merchant_id = trg.get("merchant_id")
        if not merchant_id:
            continue

        merchant = get_ctx("merchant", merchant_id)
        if not merchant:
            continue

        category_slug = merchant.get("category_slug", "")
        category = get_ctx("category", category_slug)
        if not category:
            continue

        customer_id = trg.get("customer_id")
        customer = get_ctx("customer", customer_id) if customer_id else None

        conv_id = f"conv_{merchant_id}_{trg_id}"

        # Skip if conversation already in flight and we have unsent messages
        if conv_id in conversations and len(conversations[conv_id]) > 0:
            continue

        try:
            result = compose_message(category, merchant, trg, customer, first_message=True)
        except Exception as e:
            continue  # skip on error, return fast

        if supp_key:
            suppression_log.add(supp_key)
            sent_supp_keys.add(supp_key)

        # Start conversation log
        conversations[conv_id] = [{
            "from": "vera",
            "body": result.get("body", ""),
            "ts": body.now,
        }]

        action_item = {
            "conversation_id": conv_id,
            "merchant_id": merchant_id,
            "customer_id": customer_id,
            "send_as": result.get("send_as", "vera"),
            "trigger_id": trg_id,
            "template_name": f"vera_{trg.get('kind', 'generic')}_v1",
            "template_params": [
                merchant.get("identity", {}).get("owner_first_name", "there"),
                trg.get("kind", "update"),
                result.get("body", "")[:50],
            ],
            "body": result.get("body", ""),
            "cta": result.get("cta", "open_ended"),
            "suppression_key": result.get("suppression_key", supp_key),
            "rationale": result.get("rationale", ""),
        }
        actions.append(action_item)

        if len(actions) >= 20:
            break

    return {"actions": actions}


@app.post("/v1/reply")
async def reply(body: ReplyBody):
    conv_id = body.conversation_id
    if conv_id not in conversations:
        conversations[conv_id] = []

    # Append incoming message
    conversations[conv_id].append({
        "from": body.from_role,
        "body": body.message,
        "ts": body.received_at,
    })

    # Fast-exit: not interested
    if is_not_interested(body.message):
        return {
            "action": "end",
            "body": "",
            "cta": "none",
            "rationale": "Merchant indicated no interest — graceful exit.",
        }

    # Get merchant context from conversation ID or body
    merchant_id = body.merchant_id
    merchant = get_ctx("merchant", merchant_id) if merchant_id else None
    category_slug = merchant.get("category_slug", "") if merchant else ""
    category = get_ctx("category", category_slug) if category_slug else {}
    customer_id = body.customer_id
    customer = get_ctx("customer", customer_id) if customer_id else None

    # Detect auto-reply loop early
    history = conversations[conv_id]
    if detect_auto_reply_in_history(history):
        merchant_msgs = [t["body"] for t in history if t["from"] in ("merchant", "customer")]
        if len(merchant_msgs) >= 3 and all(m == merchant_msgs[-1] for m in merchant_msgs[-3:]):
            # Three identical → full exit
            return {
                "action": "end",
                "body": "",
                "cta": "none",
                "rationale": "Auto-reply loop detected (3× identical). Gracefully exiting.",
            }

    if not merchant or not category:
        # Minimal fallback without context
        return {
            "action": "send",
            "body": "Understood! Main aapki baat owner tak pahunchaungi. 🙏",
            "cta": "none",
            "rationale": "No merchant context available — minimal acknowledgement.",
        }

    try:
        result = compose_reply(
            conv_history=history,
            merchant=merchant,
            category=category,
            trigger=None,
            customer=customer,
            latest_message=body.message,
        )
    except Exception as e:
        return {
            "action": "send",
            "body": "Samajh gayi! Thodi der mein aapko update karungi.",
            "cta": "none",
            "rationale": f"Compose error — fallback: {str(e)[:100]}",
        }

    action = result.get("action", "send")
    response: dict[str, Any] = {
        "action": action,
        "rationale": result.get("rationale", ""),
    }

    if action == "send":
        reply_body = result.get("body", "")
        # Append to conversation log
        conversations[conv_id].append({
            "from": "vera",
            "body": reply_body,
            "ts": datetime.now(timezone.utc).isoformat(),
        })
        response["body"] = reply_body
        response["cta"] = result.get("cta", "open_ended")
    elif action == "wait":
        response["wait_seconds"] = result.get("wait_seconds", 1800)
    # action == "end" → no extra fields needed

    return response


@app.post("/v1/teardown")
async def teardown():
    """Optional: wipe state at end of test."""
    contexts.clear()
    conversations.clear()
    suppression_log.clear()
    return {"ok": True}


# ──────────────────────────────────────────────
# STANDALONE compose() for submission.jsonl generation
# ──────────────────────────────────────────────

def compose(category: dict, merchant: dict, trigger: dict, customer: dict | None) -> dict:
    """
    Public API matching the challenge spec (§7.1).
    Used by generate_submission.py.
    """
    result = compose_message(category, merchant, trigger, customer, first_message=True)
    return {
        "body": result.get("body", ""),
        "cta": result.get("cta", "open_ended"),
        "send_as": result.get("send_as", "vera"),
        "suppression_key": result.get("suppression_key", trigger.get("suppression_key", "")),
        "rationale": result.get("rationale", ""),
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
