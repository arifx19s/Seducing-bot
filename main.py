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
ACTIVE_MODEL = None

# 15 min se zyada gap ho toh 5-10 min wait, warna 4-5.5 sec
COLD_GAP_SECONDS = 900
LONG_DELAY_MIN = 300
LONG_DELAY_MAX = 600

# --- 2. NYRA PERSONA & CONVERSATION FLOW ---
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

# --- 3. Auto-Detect Active Groq Chat Model ---
async def get_active_model(session, headers):
    global ACTIVE_MODEL
    if ACTIVE_MODEL:
        return ACTIVE_MODEL

    async with session.get("https://api.groq.com/openai/v1/models", headers=headers) as resp:
        data = await resp.json()
        models = [m["id"] for m in data.get("data", [])]

    skip_words = (
        "whisper", "tts", "guard", "embed", "playai", "orpheus",
        "safeguard", "deepseek", "r1", "qwq", "thinking", "reasoning", "compound"
    )
    chat_models = [m for m in models if not any(w in m.lower() for w in skip_words)]

    for keyword in ("llama-3.3-70b", "llama-3.1-8b-instant", "llama-4", "llama-3.1", "llama"):
        for m in chat_models:
            if keyword in m.lower():
                ACTIVE_MODEL = m
                print(f"Selected Groq Model: {ACTIVE_MODEL}")
                return ACTIVE_MODEL

    ACTIVE_MODEL = chat_models[0] if chat_models else "llama-3.1-8b-instant"
    print(f"Selected Groq Model: {ACTIVE_MODEL}")
    return ACTIVE_MODEL

# --- 4. Clean AI Text ---
def clean_reply(text: str) -> str:
    if not text:
        return "sorry got distracted rn, what were u saying?"

    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
    text = re.sub(r'\(.*?\)|\[.*?\]|\*.*?\*', '', text)
    text = text.replace('"', '').strip()
    text = re.sub(r'\s+', ' ', text).strip()

    # Agar model ghalti se AI hone ka zikr kare toh character mein bounce back kare
    lowered = text.lower()
    if any(phrase in lowered for phrase in (
        "as an ai", "i'm an ai", "im an ai", "ai assistant", "language model", "i am a bot", "i'm a bot"
    )):
        return "lol why would i be a bot? i'm nyra, wbu?"

    return text if text else "sorry got distracted rn, wbu?"

# --- 5. AI Reply Function ---
async def get_ai_reply(user_id: int, user_text: str) -> str:
    global ACTIVE_MODEL
    if not GROQ_API_KEY:
        print("AI Error: GROQ_API_KEY missing!")
        return "sorry busy rn, wbu?"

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
            model_name = await get_active_model(session, headers)
            payload = {
                "model": model_name,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + history,
                "temperature": 0.8,
                "max_tokens": 60
            }
            async with session.post(url, headers=headers, json=payload) as resp:
                data = await resp.json()
                if resp.status != 200:
                    print(f"Groq API Error ({resp.status}): {data}")
                    ACTIVE_MODEL = None
                    return "sorry got distracted rn, wbu?"
                raw_reply = (data["choices"][0]["message"].get("content") or "").strip()
                reply = clean_reply(raw_reply)
                history.append({"role": "assistant", "content": reply})
                chat_histories[user_id] = history[-20:]
                return reply
    except Exception as e:
        print(f"AI Exception: {e}")
        return "sorry got distracted rn, wbu?"

# --- 6. Delayed Reply Processor ---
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

# --- 7. Main Chat Handler ---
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

# --- 8. Web Server (Render + UptimeRobot) ---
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
