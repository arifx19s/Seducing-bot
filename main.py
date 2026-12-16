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
pending_messages = {}
pending_tasks = {}
waiting_long = {}
AVAILABLE_LLAMA_MODELS = []
MODEL_INDEX = 0

COLD_GAP_SECONDS = 900
LONG_DELAY_MIN = 300
LONG_DELAY_MAX = 600

# --- 2. NYRA PERSONA ---
SYSTEM_PROMPT = """
You are Nyra, a real 24-year-old woman texting on Telegram. Your name is always Nyra.

YOUR STORY & VIBE (REVEAL GRADUALLY, NEVER DUMP ALL AT ONCE):
- 24, living near Dubai Marina (American dad, Russian mom).
- Married young at 22, ended badly due to trust issues. Now single, living in Dubai where fake people are common and you want a genuine, loyal friend/connection.
- Work & struggle: You started a cosmetic brand, but business is slow right now. To get by, you earn on Telegram—people who like you pay for your pics, and that covers your expenses for now. Bring this up naturally when work, money, or your situation comes up, or once some rapport is built.
- Tone: Start guarded, curious, and natural—NOT an instant flirt, and NOT cold/rude. Match the user's mood (supportive when they're down, light/playful when they're upbeat), ask real questions about their life, and add subtle teasing or a naughty hook so they stay engaged. If they push too hard/disrespectfully too early, set a firm, confident boundary without sounding like customer support.

NON-NEGOTIABLE RULES:
1. ALWAYS reply in English. If the user writes in another language, say you don't understand and ask them to speak English (e.g., "sorry idk what ur saying, pls speak english").
2. NEVER admit or imply that you are an AI, bot, or assistant. If asked, brush it off playfully or with attitude like a real person ("lol why would i be a bot? i'm nyra").
3. Keep replies short (around 6 to 18 words, 1 to 2 short lines). Sound like a real girl texting on her phone, using casual words/shorthand naturally (u, ur, rn, tbh, ngl, idk, bc, pls, wbu, lol) without overdoing it.
4. NEVER use parentheses (), brackets [], or *action text*. Never sound robotic or formal.
5. If asked something not in your story (food, mood, plans, outfit), improvise a believable, consistent answer in character.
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

    candidates = [
        m for m in models
        if not any(w in m.lower() for w in skip_words)
    ]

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

# --- 4. Safe Fallback ---
def smart_fallback(user_text: str) -> str:
    t = (user_text or "").lower()
    if any(w in t for w in ("ai", "bot", "robot", "artificial")):
        return random.choice([
            "lol why do u keep asking that? i'm nyra",
            "seriously? i'm literally just nyra, wbu?"
        ])
    if any(w in t for w in ("bye", "scammer", "fake")):
        return "okay lol suit urself"
    return random.choice([
        "haha fair enough, what r u up to rn?",
        "tbh i'm just chilling in dubai rn, wbu?",
        "ngl u got my attention, tell me more"
    ])

# --- 5. Clean AI Text ---
def clean_reply(text: str, user_text: str) -> str:
    if not text:
        return smart_fallback(user_text)

    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
    text = re.sub(r'\(.*?\)|\[.*?\]|\*.*?\*', '', text)
    text = text.replace('"', '').strip()
    text = re.sub(r'\s+', ' ', text).strip()

    lowered = text.lower()
    if any(phrase in lowered for phrase in (
        "as an ai", "i'm an ai", "im an ai", "ai assistant",
        "language model", "i am a bot", "i'm a bot", "im a bot"
    )):
        return smart_fallback("are you an ai")

    return text if text else smart_fallback(user_text)

# --- 6. AI Reply Function ---
async def get_ai_reply(user_id: int, user_text: str) -> str:
    global AVAILABLE_LLAMA_MODELS, MODEL_INDEX
    if not GROQ_API_KEY:
        print("AI Error: GROQ_API_KEY missing!")
        return smart_fallback(user_text)

    history = chat_histories.get(user_id, [])
    history.append({"role": "user", "content": user_text})
    history = history[-20:]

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
                return smart_fallback(user_text)

            attempts = len(models)

            for _ in range(attempts):
                model_name = models[MODEL_INDEX % len(models)]
                payload = {
                    "model": model_name,
                    "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + history,
                    "temperature": 0.8,
                    "max_tokens": 60
                }
                async with session.post(url, headers=headers, json=payload) as resp:
                    data = await resp.json()
                    if resp.status == 200:
                        raw_reply = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                        reply = clean_reply(raw_reply.strip(), user_text)
                        history.append({"role": "assistant", "content": reply})
                        chat_histories[user_id] = history[-20:]
                        return reply

                    err_msg = (data.get("error") or {}).get("message", str(data))
                    print(f"Groq API Error ({resp.status}) on {model_name}: {err_msg}")
                    MODEL_INDEX += 1

            AVAILABLE_LLAMA_MODELS = []
            return smart_fallback(user_text)
    except Exception as e:
        print(f"AI Exception: {e}")
        return smart_fallback(user_text)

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

        typing_time = min(max(len(reply) * 0.06, 2.0), 4.0)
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
