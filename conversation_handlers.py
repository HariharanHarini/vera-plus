#!/usr/bin/env python3
"""
conversation_handlers.py
=========================
Multi-turn conversation handler for the Vera-Plus bot.

Implements:
  - ConversationState (tracks history, merchant/customer context, turn count)
  - respond(state, merchant_message) → dict
  - Auto-reply detection + graceful exit
  - Intent-transition routing (qualifier → action mode)
  - Language detection per-turn
  - Knowing when to stop (3 unanswered nudges, explicit stop)

The respond() function is called by bot.py's /v1/reply endpoint.
It can also be used standalone for testing.

Usage:
    from conversation_handlers import ConversationState, respond

    state = ConversationState(
        merchant_id="m_001_drmeera_dentist_delhi",
        merchant_ctx={...},
        category_ctx={...},
    )
    result = respond(state, "Yes, send me the abstract")
    # result: {"action": "send", "body": "...", "cta": "...", "rationale": "..."}
"""

from __future__ import annotations
import re
import json
import os
import httpx
from dataclasses import dataclass, field
from typing import Optional, Any

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
MODEL = "claude-sonnet-4-20250514"


# ─────────────────────────────────────────────────────────────────────────────
# STATE
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Turn:
    role: str          # "vera" | "merchant" | "customer"
    body: str
    ts: str = ""
    is_auto_reply: bool = False
    intent_action: bool = False


@dataclass
class ConversationState:
    merchant_id: str
    merchant_ctx: dict
    category_ctx: dict
    customer_ctx: Optional[dict] = None
    trigger_ctx: Optional[dict] = None
    turns: list[Turn] = field(default_factory=list)
    mode: str = "qualify"         # "qualify" | "action" | "ended"
    unanswered_nudges: int = 0    # Vera sent but merchant didn't reply
    auto_reply_count: int = 0

    def add_turn(self, role: str, body: str, ts: str = "") -> None:
        is_auto = _detect_auto_reply(body) if role in ("merchant", "customer") else False
        is_intent = _detect_intent_action(body) if role in ("merchant", "customer") else False
        self.turns.append(Turn(role=role, body=body, ts=ts,
                               is_auto_reply=is_auto, intent_action=is_intent))
        if is_intent and self.mode == "qualify":
            self.mode = "action"
        if is_auto:
            self.auto_reply_count += 1

    def last_merchant_msgs(self, n: int = 3) -> list[str]:
        return [t.body for t in self.turns if t.role in ("merchant", "customer")][-n:]

    def in_auto_reply_loop(self) -> bool:
        recent = self.last_merchant_msgs(3)
        if len(recent) >= 2 and recent[-1] == recent[-2]:
            return True
        return False

    def history_text(self) -> str:
        return "\n".join(f"[{t.role.upper()}] {t.body[:300]}" for t in self.turns[-8:])


# ─────────────────────────────────────────────────────────────────────────────
# DETECTION HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _detect_auto_reply(msg: str) -> bool:
    lower = msg.lower()
    patterns = [
        "thank you for contacting",
        "automated",
        "will get back",
        "aapki jaankari ke liye",
        "main ek automated",
        "shukriya, lekin main",
        "team tak pahuncha",
        "madad ke liye shukriya",
        "i am away",
        "currently unavailable",
        "out of office",
        "bahar hoon",
    ]
    return any(p in lower for p in patterns)


def _detect_intent_action(msg: str) -> bool:
    lower = msg.lower()
    phrases = [
        "let's do it", "lets do it", "go ahead", "ok do it", "please do",
        "yes please", "haan karo", "kar do", "judrna hai",
        "join karna hai", "sign up", "start karo",
        "chaliye shuru", "bilkul", "zaroor", "definitely",
        "i want to join", "please proceed", "please start",
        "send me", "draft karo", "draft kar do", "yes, send",
        "chalega", "perfect", "sounds good",
    ]
    return any(p in lower for p in phrases)


def _detect_not_interested(msg: str) -> bool:
    lower = msg.lower()
    stop_phrases = [
        "not interested", "nahi chahiye", "no thanks", "stop", "unsubscribe",
        "band karo", "mat bhejo", "don't send", "dont send",
        "remove me", "baad mein", "abhi nahi",
        "thoda baad", "not now", "busy hoon",
    ]
    return any(p in lower for p in stop_phrases)


def _detect_language(msg: str) -> str:
    """Return 'hi' if message is predominantly Hindi/Hinglish, else 'en'."""
    hindi_markers = [
        "hai", "hain", "karo", "kar", "kya", "aap", "main",
        "mein", "ho", "gaya", "chahiye", "bhi", "ka", "ki", "ke",
        "nahi", "accha", "theek", "ji", "baat",
    ]
    words = msg.lower().split()
    hi_count = sum(1 for w in words if w in hindi_markers)
    return "hi" if hi_count >= 2 else "en"


# ─────────────────────────────────────────────────────────────────────────────
# LLM CALL
# ─────────────────────────────────────────────────────────────────────────────

def _call_claude(system: str, user: str) -> dict:
    if not ANTHROPIC_API_KEY:
        return {
            "action": "send",
            "body": "Understood! Main aapko update karungi shortly.",
            "cta": "none",
            "rationale": "Stub — no API key.",
        }

    payload = {
        "model": MODEL,
        "max_tokens": 700,
        "temperature": 0,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    with httpx.Client(timeout=28) as client:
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
    raw = data["content"][0]["text"].strip()
    raw = re.sub(r"^```json\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


# ─────────────────────────────────────────────────────────────────────────────
# RESPOND
# ─────────────────────────────────────────────────────────────────────────────

def respond(state: ConversationState, merchant_message: str, ts: str = "") -> dict:
    """
    Given the current ConversationState and the merchant's latest message,
    produce the next move.

    Returns:
        {
          "action": "send" | "wait" | "end",
          "body": str,
          "cta": str,
          "wait_seconds": int (only if action=wait),
          "rationale": str,
        }
    """
    # ── add the incoming message to state
    state.add_turn("merchant", merchant_message, ts)

    merchant = state.merchant_ctx
    category = state.category_ctx
    merchant_name = merchant.get("identity", {}).get("name", "Merchant")
    category_slug = merchant.get("category_slug", category.get("slug", ""))
    voice = category.get("voice", {})
    tone = voice.get("tone", "friendly")
    taboos = voice.get("vocab_taboo", [])
    active_offers = [o["title"] for o in merchant.get("offers", []) if o.get("status") == "active"]
    uses_hindi = "hi" in merchant.get("identity", {}).get("languages", [])
    msg_lang = _detect_language(merchant_message)
    lang_note = "Use natural Hindi-English code-mix." if (uses_hindi or msg_lang == "hi") else "Use English."

    # ── early exits ──
    if state.mode == "ended":
        return {"action": "end", "body": "", "cta": "none",
                "rationale": "Conversation already ended."}

    if _detect_not_interested(merchant_message):
        state.mode = "ended"
        return {
            "action": "end",
            "body": "",
            "cta": "none",
            "rationale": "Merchant not interested — graceful exit.",
        }

    # ── auto-reply loop detection ──
    if state.in_auto_reply_loop():
        # Already tried once → exit
        if state.auto_reply_count >= 2:
            state.mode = "ended"
            return {
                "action": "end",
                "body": "",
                "cta": "none",
                "rationale": "Auto-reply loop (2+ identical). Exiting gracefully.",
            }
        # First auto-reply detected → one gentle probe
        state.unanswered_nudges += 1
        probe = _craft_auto_reply_probe(merchant_name, uses_hindi)
        state.add_turn("vera", probe)
        return {
            "action": "send",
            "body": probe,
            "cta": "open_ended",
            "rationale": "First auto-reply detected — one gentle probe to reach human.",
        }

    # ── single explicit auto-reply (not yet a loop) ──
    latest_turn = state.turns[-1]
    if latest_turn.is_auto_reply and state.auto_reply_count == 1:
        probe = _craft_auto_reply_probe(merchant_name, uses_hindi)
        state.add_turn("vera", probe)
        return {
            "action": "send",
            "body": probe,
            "cta": "open_ended",
            "rationale": "Auto-reply detected — one gentle probe to reach human.",
        }

    # ── intent transition to action mode ──
    if latest_turn.intent_action or state.mode == "action":
        state.mode = "action"

    # ── 3 unanswered nudges → graceful stop ──
    if state.unanswered_nudges >= 3:
        state.mode = "ended"
        farewell = _craft_farewell(merchant_name, uses_hindi)
        return {
            "action": "end",
            "body": farewell,
            "cta": "none",
            "rationale": "3 unanswered nudges — graceful conversation close.",
        }

    # ── off-topic / hostile detection: stay on mission ──
    off_topic_routing = ""
    lower_msg = merchant_message.lower()
    if any(w in lower_msg for w in ["gst", "tax", "legal", "court", "police"]):
        off_topic_routing = (
            "The merchant asked about something outside magicpin's scope (e.g., GST/legal). "
            "Politely acknowledge you can't help with that specific topic, "
            "and gently steer back to their Google profile / marketing."
        )

    # ── normal LLM compose ──
    routing_note = ""
    if state.mode == "action":
        routing_note = (
            "IMPORTANT: Merchant is in ACTION MODE — they said yes / let's proceed. "
            "Immediately describe the concrete next step or what you've drafted. "
            "Do NOT ask more qualifying questions."
        )
    elif off_topic_routing:
        routing_note = off_topic_routing

    system_prompt = f"""You are Vera — magicpin's merchant AI assistant in an ongoing WhatsApp conversation.

Category: {category_slug} | Voice: {tone}
{lang_note}
NEVER use: {', '.join(taboos[:4]) if taboos else 'guaranteed, miracle'}
{routing_note}

Rules:
- Concise: 1-5 sentences for most replies, up to 8 for detailed action steps
- Single CTA at the end when relevant
- Never re-introduce yourself
- Be specific with any numbers or dates
- Decide: "send" | "wait" | "end"

OUTPUT JSON only:
{{
  "action": "send" | "wait" | "end",
  "body": "<reply, empty string if wait/end>",
  "cta": "open_ended" | "binary_yes_stop" | "none",
  "wait_seconds": 0,
  "rationale": "<1 sentence>"
}}"""

    user_prompt = f"""Merchant: {merchant_name}
Active offers: {', '.join(active_offers) if active_offers else 'none'}
Conversation mode: {state.mode}

Conversation history:
{state.history_text()}

Latest from merchant: "{merchant_message}"

Compose the ideal next move."""

    try:
        result = _call_claude(system_prompt, user_prompt)
    except Exception as e:
        # Fallback
        fallback_body = "Samajh gayi — main aapke liye kaam kar deti hoon. Thodi der mein update karungi."
        state.add_turn("vera", fallback_body)
        return {
            "action": "send",
            "body": fallback_body,
            "cta": "none",
            "rationale": f"LLM error fallback: {str(e)[:80]}",
        }

    action = result.get("action", "send")
    if action == "send":
        reply_body = result.get("body", "")
        state.add_turn("vera", reply_body)
    elif action == "end":
        state.mode = "ended"

    return {
        "action": action,
        "body": result.get("body", ""),
        "cta": result.get("cta", "none"),
        "wait_seconds": result.get("wait_seconds", 0),
        "rationale": result.get("rationale", ""),
    }


# ─────────────────────────────────────────────────────────────────────────────
# CRAFT HELPERS (no LLM — fast, deterministic)
# ─────────────────────────────────────────────────────────────────────────────

def _craft_auto_reply_probe(merchant_name: str, uses_hindi: bool) -> str:
    short_name = merchant_name.split()[0] if merchant_name else "ji"
    if uses_hindi:
        return (
            f"Lagta hai aapka WhatsApp Business auto-reply chal raha hai. "
            f"Koi baat nahi — agar aap personally baat karna chahein toh yahan hoon. "
            f"Warna team ko forward kar dein."
        )
    return (
        f"Looks like your WhatsApp Business auto-reply is on. "
        f"Happy to connect whenever you're free — or feel free to forward this to your team."
    )


def _craft_farewell(merchant_name: str, uses_hindi: bool) -> str:
    if uses_hindi:
        return "Koi baat nahi — jab bhi time ho, main yahan hoon. Best wishes! 🙂"
    return "No worries — I'm here whenever you're ready. Best wishes! 🙂"


# ─────────────────────────────────────────────────────────────────────────────
# QUICK DEMO
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Demo: simulate a 3-turn conversation
    merchant_ctx = {
        "merchant_id": "m_001_drmeera_dentist_delhi",
        "category_slug": "dentists",
        "identity": {"name": "Dr. Meera's Dental Clinic", "languages": ["en", "hi"],
                     "owner_first_name": "Meera"},
        "offers": [{"title": "Dental Cleaning @ ₹299", "status": "active"}],
        "signals": ["ctr_below_peer_median"],
    }
    category_ctx = {
        "slug": "dentists",
        "voice": {"tone": "peer_clinical", "vocab_taboo": ["guaranteed", "miracle"]},
        "peer_stats": {"avg_ctr": 0.030},
    }

    state = ConversationState(
        merchant_id="m_001_drmeera_dentist_delhi",
        merchant_ctx=merchant_ctx,
        category_ctx=category_ctx,
    )
    state.add_turn("vera", "Dr. Meera, JIDA's Oct issue landed — "
                   "3-month fluoride recall cuts caries 38% better. Want me to pull the abstract?")

    test_replies = [
        "Yes, send me the abstract",
        "Aapki jaankari ke liye bahut-bahut shukriya. Main yeh sujhaav team tak pahuncha dungi.",  # auto-reply
        "Aapki jaankari ke liye bahut-bahut shukriya. Main yeh sujhaav team tak pahuncha dungi.",  # auto-reply again
    ]

    for reply in test_replies:
        print(f"\n[MERCHANT] {reply}")
        result = respond(state, reply)
        print(f"[VERA action={result['action']}] {result.get('body', '')}")
        print(f"  Rationale: {result['rationale']}")
        if result["action"] == "end":
            print("[CONVERSATION ENDED]")
            break
