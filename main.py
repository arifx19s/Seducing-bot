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

    # Pehle non-skipped chat models (llama ya koi bhi active text model jo skip_words mein na ho)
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

if not models:
                return smart_fallback(user_text)
