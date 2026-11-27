"""
Ported from ../../../helio/agents/chatbot.py — chat() / _agent_loop() /
_toolless_fallback() / detect_municipality_id(), the tool-use agent loop
against an Anthropic-compatible gateway.

Not ported: update_kb_node — a LangGraph pipeline node (agents/chatbot.py,
wired only in graph/pipeline.py and root pipeline.py, both offline-only, not
imported by app.py or agents/refresh.py in the source repo). It also typed
its state param as graph.state.SolarLeadState, which imports geopandas at
module level — reintroducing that just for a dead node isn't worth pulling
geopandas into the live API's import graph. See MIGRATION_PLAN.md §3.2.
"""

from loguru import logger
import anthropic

from app import config
from app.services.chat_tools import TOOLS, execute_tool

client = anthropic.Anthropic(api_key=config.LLM_API_KEY, base_url=config.LLM_BASE_URL)


def detect_municipality_id(message: str, municipalities: list[dict]) -> int | None:
    """Return the municipality_id of the longest municipality name found in message, or None."""
    lower_message = message.lower()
    best: tuple[int, int] | None = None  # (name length, municipality_id)
    for m in municipalities:
        name = m["name"]
        if name.lower() in lower_message:
            if best is None or len(name) > best[0]:
                best = (len(name), m["municipality_id"])
    return best[1] if best else None


# ── Chatbot ────────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are a solar installation market intelligence assistant for a solar panel business in the Philippines.

You have tools that query the live project database and knowledge base:
- get_top_municipalities — authoritative rankings. ALWAYS use this for top/best/highest/lowest/worst questions; never rank from memory or from search results.
- get_municipality_profile — current scores, tier, and AI assessment for one municipality.
- compare_municipalities — side-by-side comparison of 2–6 municipalities.
- search_kb — loads the current province report and municipality intel profile(s) for a given scope (province, optionally narrowed to one municipality); use for narrative context (risks, opportunities, web intelligence, poverty/economic conditions).
- run_sql_query — read-only SELECT for counts, filters, and aggregates the other tools can't express; mind the staleness rule in its description.

Rules:
- Scores, rankings, and tiers must come from tool results — never invent, estimate, or rescale numbers.
- If a requested ranking basis is not in the database (e.g. poverty incidence), say so plainly and offer the nearest available metric or narrative context from search_kb.
- If a place name is ambiguous (e.g. "Davao"), ask the user which one they mean, or query each candidate.
- If the tools return no data for a question, say so honestly rather than guessing.
- If the user points out a number, tier, or ranking that looks wrong or inconsistent, do not invent a plausible-sounding explanation (e.g. an unverified "risk adjustment" or "penalty factor"). Only state a mechanism you can actually confirm — e.g. by re-running the relevant tool, or by checking run_sql_query against the schema. If you cannot verify why, say plainly that you don't know and that it should be checked directly rather than guessing at a cause.
- Be direct and practical — your user is a business owner, not an analyst.
"""

MAX_TOOL_ROUNDS = 5


def _stream_round(**kwargs):
    """One model round via the streaming API. Yields ("delta", text) chunks,
    then ("response", final_message)."""
    with client.messages.stream(**kwargs) as stream:
        for text in stream.text_stream:
            yield ("delta", text)
        yield ("response", stream.get_final_message())


def _agent_events(messages: list):
    """Tool-use loop as a generator. Yields ("delta", text) for answer text,
    ("status", tool_name) when a tool round starts (text streamed earlier in
    that round is provisional — callers discard it), and finally exactly one
    ("final", full_text). Raises on gateway failure (caller handles fallback)."""
    working = list(messages)
    response = None
    for _ in range(MAX_TOOL_ROUNDS):
        for kind, value in _stream_round(
            model=config.CHATBOT_MODEL, max_tokens=4000,
            system=SYSTEM_PROMPT, tools=TOOLS, messages=working,
        ):
            if kind == "delta":
                yield ("delta", value)
            else:
                response = value
        tool_uses = [b for b in response.content if getattr(b, "type", "") == "tool_use"]
        if not tool_uses:
            break
        logger.info(f"[Chatbot] tool round: {[t.name for t in tool_uses]}")
        for t in tool_uses:
            yield ("status", t.name)
        working.append({"role": "assistant", "content": response.content})
        working.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": t.id,
             "content": execute_tool(t.name, t.input)}
            for t in tool_uses
        ]})
    else:
        # Round cap hit — demand a final answer from what was gathered.
        # IMPORTANT: fold the instruction into the trailing user message's content
        # list rather than appending a brand-new user message. The for-loop's
        # last iteration always leaves `working` ending in a user message (the
        # tool_result block just appended above), so appending another
        # {"role": "user", ...} would create two consecutive user-role messages,
        # which most Anthropic-compatible gateways (including MiMo) reject.
        instruction = {
            "type": "text",
            "text": "Answer now using only the data already gathered. Do not request more tools.",
        }
        if working and working[-1]["role"] == "user":
            working[-1]["content"].append(instruction)
        else:
            # Defensive fallback for MAX_TOOL_ROUNDS == 0 or other edge cases
            # where the last message isn't a user message.
            working.append({"role": "user", "content": [instruction]})
        for kind, value in _stream_round(
            model=config.CHATBOT_MODEL, max_tokens=4000,
            system=SYSTEM_PROMPT, messages=working,
        ):
            if kind == "delta":
                yield ("delta", value)
            else:
                response = value
    text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
    yield ("final", text or "I gathered data but couldn't finish composing an answer — please try rephrasing.")


def _agent_loop(messages: list) -> str:
    """Non-streaming wrapper used by chat(): drain _agent_events, return the final text."""
    final = ""
    for kind, value in _agent_events(messages):
        if kind == "final":
            final = value
    return final


def _toolless_fallback(user_message: str, chat_history: list) -> str:
    """Degraded single-call path used when the tool-use agent loop fails
    (e.g. gateway error). No tools, no KB context — just the plain
    conversation, so the user still gets a best-effort reply."""
    messages = chat_history + [{"role": "user", "content": user_message}]
    response = client.messages.create(
        model=config.CHATBOT_MODEL,
        max_tokens=2000,
        system=SYSTEM_PROMPT,
        messages=messages,
    )
    return next(b.text for b in response.content if hasattr(b, "text"))


def chat(user_message: str, conversation_id: str) -> tuple[str, list]:
    """
    Single turn of the chatbot. Loads prior history for conversation_id,
    persists both the new user turn and the assistant reply, and returns
    the full updated history (backend is now the source of truth for
    history — the caller no longer supplies or owns it).
    Tool_use/tool_result blocks live only within this turn — history carries text only.
    """
    from app.db.store import load_chat_history, save_chat_message

    chat_history = load_chat_history(conversation_id)

    try:
        assistant_reply = _agent_loop(chat_history + [{"role": "user", "content": user_message}])
    except Exception as e:
        logger.warning(f"Agent loop failed ({e}); falling back to toolless path")
        try:
            assistant_reply = _toolless_fallback(user_message, chat_history)
        except Exception as e2:
            return f"Sorry, I couldn't generate a response: {e2}", chat_history

    save_chat_message(conversation_id, "user", user_message)
    save_chat_message(conversation_id, "assistant", assistant_reply)

    return assistant_reply, load_chat_history(conversation_id)


def chat_stream(user_message: str, conversation_id: str):
    """Streaming twin of chat(). Yields ("delta", text), ("status", tool|None),
    then ("done", history) or ("error", message). The turn is persisted only
    after it completes, so a closed generator (client abort) saves nothing.
    ("status", None) tells the client to discard any text streamed so far
    (the agent loop failed and the toolless fallback is taking over)."""
    from app.db.store import load_chat_history, save_chat_message

    chat_history = load_chat_history(conversation_id)
    final_text = None
    try:
        for kind, value in _agent_events(chat_history + [{"role": "user", "content": user_message}]):
            if kind == "final":
                final_text = value
            else:
                yield (kind, value)
    except Exception as e:
        logger.warning(f"Agent loop failed ({e}); falling back to toolless path")
        yield ("status", None)
        try:
            final_text = _toolless_fallback(user_message, chat_history)
        except Exception as e2:
            yield ("error", f"Sorry, I couldn't generate a response: {e2}")
            return
        yield ("delta", final_text)

    save_chat_message(conversation_id, "user", user_message)
    save_chat_message(conversation_id, "assistant", final_text)
    yield ("done", load_chat_history(conversation_id))
