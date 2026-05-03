# Vera-Plus — magicpin AI Challenge Submission

## Approach

**Model**: `claude-sonnet-4-20250514` at `temperature=0` (deterministic).

**Core architecture**: 4-context fusion prompt with trigger-kind routing.

Every call to `compose()` builds a structured prompt that injects all four context layers simultaneously (category voice + peer stats, merchant performance + signals + offers, trigger payload, optional customer). The LLM is given explicit compulsion-lever instructions and anti-pattern penalties, then asked to return structured JSON.

### What differentiates this bot

1. **Specificity-first composition** — the prompt forces the LLM to anchor on verifiable data: actual CTR numbers vs peer benchmark, digest source citations (JIDA p.14, DCI circular), named competitor distances and offers, review counts and deltas. Generic framing is explicitly penalised in the system prompt.

2. **Trigger-kind dispatch** — each trigger kind gets a context-appropriate framing in the prompt. A `research_digest` trigger surfaces the clinical source and patient-segment relevance; a `perf_dip` trigger names the exact drop metric and likely root cause; a `competitor_opened` trigger cites distance and pricing.

3. **Auto-reply detection** (`conversation_handlers.py`) — two-layer: (a) substring matching for common WA Business canned-reply patterns, (b) verbatim-equality check across last N merchant turns. On first auto-reply: one gentle human-probe attempt. On second: graceful exit. No more turns burned.

4. **Intent-transition routing** — the `ConversationState` tracks `mode: "qualify" | "action"`. When the merchant says yes/let's do it/proceed, mode flips to `"action"` and the next response skips qualification entirely, moving directly to the action step.

5. **Language detection per-turn** — checks merchant's `identity.languages` for `"hi"` preference, and also scans the incoming message for Hindi markers to switch code-mix dynamically within a conversation.

6. **Suppression + dedup** — suppression keys are stored in-memory per session; `/v1/tick` skips any trigger whose suppression key was already sent.

7. **Knowing when to stop** — three signals trigger a graceful exit: explicit "not interested" language, auto-reply loop (3× identical), or 3 consecutive unanswered nudges.

---

## File structure

```
bot.py                   — FastAPI server (all 5 endpoints)
conversation_handlers.py — ConversationState + respond() for multi-turn
craft_submission.py      — Generates submission.jsonl from dataset
generate_submission.py   — LLM-powered generation (needs ANTHROPIC_API_KEY)
submission.jsonl         — 30 pre-composed test-pair messages
```

---

## Tradeoffs

- **Single-pass composition** (no retrieval loop): The digest items are injected directly into the prompt rather than embedded/retrieved. This is fast (<5s per call) and sufficient given the small corpus size, but a RAG layer would help as the digest grows.
- **Temperature=0**: Deterministic output, consistent scoring. Small cost in variety — acceptable given the judge rewards reliability.
- **In-memory state**: Appropriate for the 60-minute test window. A production system would use Redis with TTL.
- **30-second budget**: The bot returns `{"actions": []}` from `/v1/tick` if context isn't loaded, rather than blocking. Each compose call targets <10s latency with Sonnet.

---

## What would help most (additional context)

1. **Merchant's last 7 days of raw conversation** (not just last 2 turns) — would unlock better anti-repetition and sequence planning.
2. **Google Business Profile live data** — actual search impressions, photo view counts, and Q&A items. Currently inferred from `views` and `signals`.
3. **Offer acceptance rates** — which service+price combinations actually converted vs. which were ignored. Would sharpen the offer catalog ranking.
4. **Customer opt-in recency** — knowing whether a lapsed customer recently re-engaged the merchant (via app) vs. went fully dark changes the winback tone significantly.

---

## Local run

```bash
pip install fastapi uvicorn httpx
export ANTHROPIC_API_KEY=sk-ant-...
uvicorn bot:app --host 0.0.0.0 --port 8080

# In another terminal:
export BOT_URL=http://localhost:8080
python judge_simulator.py
```
