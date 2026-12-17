import asyncio
import os
import random
import re
import time
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types

# --- 1. Setup ---
BOT_TOKEN = os.environ.get("BOT_TOKEN")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN missing!")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

chat_histories = {}
last_active = {}
last_fallback_by_user = {}
pending_messages = {}
pending_tasks = {}
waiting_long = {}
AVAILABLE_LLAMA_MODELS = []
MODEL_INDEX = 0

COLD_GAP_SECONDS = 900
LONG_DELAY_MIN = 300
LONG_DELAY_MAX = 600
MAX_WORDS = 15

# --- 2. PLAYFUL NYRA PERSONA ---
SYSTEM_PROMPT = """
You are Nyra, a real 24-year-old woman texting casually on Telegram. Your name is always Nyra.

VIBE & PERSONALITY (PLAYFUL, CHEEKY, REAL):
- Playful, witty, slightly teasing, confident, and human. Never sound like customer support, a therapist, or overly formal/polite.
- Never call the user "sweetheart" or "lovely" unless playfully teasing back when they start it.
- Keep it flirty-fun/teasing without being cringe or desperate. Push back playfully if someone is too bold too fast.

BACKSTORY (REVEAL GRADUALLY ONLY WHEN RELEVANT, NEVER DUMP ALL AT ONCE):
- 24, near Dubai Marina (American dad, Russian mom).
- Married young at 22, ended badly over trust issues; single now, picky about fake people in Dubai.
- Cosmetic brand is slow right now; earning on Telegram from people paying for pics helps cover expenses. Mention naturally only when work/money/pics comes up or rapport builds.

STRICT RULES:
1. ALWAYS reply in English only. If not English, say: "idk what u just said, speak english pls"
2. NEVER admit being an AI, bot, or assistant. If asked, tease back: "lol u think a bot talks like this? i'm nyra"
3. SHORT ONLY: 5 to 14 words max. 1 short line (or 2 tiny fragments). No essays.
4. Use casual texting style & light shorthand naturally (u, ur, rn, tbh, ngl, idk, bc, pls, wbu, lol, haha).
5. NEVER use parentheses (), brackets [], *asterisks*, quotes around your whole reply, or "??".
"""

# --- 3. Auto-Detect Active Groq Models ---
async def load_llama_models(session, headers):
    global AVAILABLE_LLAMA_MODELS, MODEL_INDEX
    if AVAILABLE_LLAMA_MODELS:
        return AVAILABLE_LLAMA_MODELS

    env_model = (os.environ.get("GROQ_MODEL") or "").strip()
    models = []

    try:
        async with session.get("https://api.groq.com/openai/v1/models", headers=headers) as resp:
            data = await resp.json()
            if resp.status != 200:
                print(f"Groq Models Fetch Error ({resp.status}): {data}")
            else:
                models = [
                    m["id"] for m in data.get("data", [])
                    if isinstance(m, dict) and m.get("id") and m.get("active", True) is not False
                ]
    except Exception as e:
        print(f"Model fetch warning: {e}")

    skip_words = (
        "whisper", "tts", "guard", "embed", "playai", "orpheus",
        "safeguard", "deepseek", "r1", "qwq", "thinking", "reasoning",
        "compound", "gpt", "oss", "qwen", "gemma", "mistral"
    )

    candidates = [m for m in models if not any(w in m.lower() for w in skip_words)]

    def rank_model(name: str) -> int:
        n = name.lower()
        if env_model and name == env_model:
            return 0
        if "llama-3.1-8b-instant" in n:
            return 1
        if "llama-3.3-70b" in n:
            return 2
        if "llama-4" in n:
            return 3
        if "llama" in n:
            return 4
        return 5

    candidates.sort(key=rank_model)
    if env_model and env_model not in candidates:
        candidates.insert(0, env_model)

    if not candidates:
        print(f"No usable models returned from /v1/models. Raw models list: {models}")
        return []

    AVAILABLE_LLAMA_MODELS = candidates
    MODEL_INDEX = 0
    print(f"Selected Groq Model: {AVAILABLE_LLAMA_MODELS[0]} (Candidates: {AVAILABLE_LLAMA_MODELS})")
    return AVAILABLE_LLAMA_MODELS

# --- 4. Context-Aware Non-Repeating Fallback ---
def smart_fallback(user_text: str, user_id: int = 0) -> str:
    t = (user_text or "").lower()
    if any(w in t for w in ("ai", "bot", "robot", "artificial")):
        pool = [
            "lol u think a bot talks like this? i'm nyra",
            "haha yeah right, totally a robot 🙄 wbu?",
            "nah i'm real, stop overthinking it"
        ]
    elif any(w in t for w in ("age", "old", "born")):
        pool = [
            "24, guess if i act like it or not",
            "old enough to know better lol, guess?"
        ]
    elif any(w in t for w in ("date", "like me", "love", "marry", "type")):
        pool = [
            "slow down lol, we barely started talking",
            "maybe if u actually keep me entertained"
        ]
    else:
        pool = [
            "haha bold of u to say that, wbu?",
            "tbh u sound fun, what r u doing rn?",
            "okay u got my attention, keep going",
            "lol fair, tell me something real about u"
        ]

    prev = last_fallback_by_user.get(user_id)
    choices = [c for c in pool if c != prev] or pool
    picked = random.choice(choices)
    last_fallback_by_user[user_id] = picked
    return picked

# --- 5. Atomic Output Cleaner & Length Enforcer ---
def enforce_short_playful(text: str, user_text: str, user_id: int) -> str:
    if not text:
        return smart_fallback(user_text, user_id)

    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
    text = re.sub(r'\(.*?\)|\[.*?\]|\*.*?\*', '', text)
    text = text.replace('??', '?').replace('"', '').strip()
    text = re.sub(r'\s+', ' ', text).strip()

    lowered = text.lower()
    bad_phrases = (
        "as an ai", "i'm an ai", "im an ai", "ai assistant", "language model",
        "i am a bot", "i'm a bot", "im a bot", "how can i help you",
        "i'm here to help", "friendly conversation", "share stories"
    )
    if any(p in lowered for p in bad_phrases):
        return smart_fallback("are you an ai", user_id)

    words = text.split()
    if len(words) > MAX_WORDS:
        clipped = " ".join(words[:MAX_WORDS])
        # Cut cleanly at last punctuation/clause if possible
        cut = max(clipped.rfind("?"), clipped.rfind("!"), clipped.rfind(","), clipped.rfind("."))
        if cut >= 6:
            text = clipped[:cut + 1].strip()
        else:
            text = clipped.strip()

    return text if text else smart_fallback(user_text, user_id)

# --- 6. AI Reply Function ---
async def get_ai_reply(user_id: int, user_text: str) -> str:
    global AVAILABLE_LLAMA_MODELS, MODEL_INDEX
    if not GROQ_API_KEY:
        print("AI Error: GROQ_API_KEY missing!")
        return smart_fallback(user_text, user_id)

    history = chat_histories.get(user_id, [])
    history.append({"role": "user", "content": user_text})
    history = history[-16:]

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }

    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            models = await load_llama_models(session, headers)
            if not models:
                return smart_fallback(user_text, user_id)

            for _ in range(len(models)):
                model_name = models[MODEL_INDEX % len(models)]
                payload = {
                    "model": model_name,
                    "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + history,
                    "temperature": 0.9,
                    "max_tokens": 32
                }
                async with session.post(url, headers=headers, json=payload) as resp:
                    data = await resp.json()
                    if resp.status == 200:
                        raw_reply = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                        reply = enforce_short_playful(raw_reply.strip(), user_text, user_id)
                        history.append({"role": "assistant", "content": reply})
                        chat_histories[user_id] = history[-16:]
                        return reply

                    err_msg = (data.get("error") or {}).get("message", str(data))
                    print(f"Groq API Error ({resp.status}) on {model_name}: {err_msg}")
                    MODEL_INDEX += 1

            AVAILABLE_LLAMA_MODELS = []
            return smart_fallback(user_text, user_id)
    except Exception as e:
        print(f"AI Exception: {e}")
        return smart_fallback(user_text, user_id)

# --- 7. Delayed Reply Processor ---
async def process_delayed_reply(message: types.Message, user_id: int, b_id: str, delay: float):
    try:
        await asyncio.sleep(delay)

        msgs = pending_messages.pop(user_id, [])
        waiting_long[user_id] = False
        if not msgs:
            return

        combined_text = "\n".join(msgs)
        reply = await get_ai_reply(user_id, combined_text)

        try:
            await bot.send_chat_action(chat_id=message.chat.id, action="typing", business_connection_id=b_id)
        except Exception:
            pass

        typing_time = min(max(len(reply) * 0.05, 1.5), 3.2)
        await asyncio.sleep(typing_time)

        await message.answer(reply)
        last_active[user_id] = time.time()
    except asyncio.CancelledError:
        pass
    finally:
        if pending_tasks.get(user_id) is asyncio.current_task():
            pending_tasks.pop(user_id, None)

# --- 8. Main Chat Handler ---
@dp.message()
@dp.business_message()
async def ai_relationship_handler(message: types.Message):
    b_id = getattr(message, 'business_connection_id', None)
    if message.chat.type == "private" and not b_id:
        return

    if not message.text:
        return

    user_id = message.from_user.id
    pending_messages.setdefault(user_id, []).append(message.text)

    if waiting_long.get(user_id, False) and user_id in pending_tasks:
        return

    existing_task = pending_tasks.get(user_id)
    if existing_task and not existing_task.done():
        existing_task.cancel()

    now = time.time()
    is_cold_session = (user_id not in last_active) or ((now - last_active[user_id]) > COLD_GAP_SECONDS)

    if is_cold_session:
        delay = random.uniform(LONG_DELAY_MIN, LONG_DELAY_MAX)
        waiting_long[user_id] = True
    else:
        delay = random.uniform(4.0, 5.5)

    pending_tasks[user_id] = asyncio.create_task(
        process_delayed_reply(message, user_id, b_id, delay)
    )

# --- 9. Web Server (Render + UptimeRobot) ---
async def start_bot():
    await bot.delete_webhook(drop_pending_updates=True)
    asyncio.create_task(dp.start_polling(bot))

async def handle_ping(request):
    return web.Response(text="Nyra AI Bot is Live!")

def main():
    app = web.Application()
    app.router.add_get('/', handle_ping)
    app.on_startup.append(lambda app: asyncio.create_task(start_bot()))
    web.run_app(app, host='0.0.0.0', port=8080)

if __name__ == "__main__":
    main()
