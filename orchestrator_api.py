from fastapi import FastAPI, Request
import requests
import os
from dotenv import load_dotenv

load_dotenv()
app = FastAPI()

OLLAMA_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
ARCHITECT = os.getenv("ARCHITECT_MODEL", "xortron-architect")
OPERATOR = os.getenv("OPERATOR_MODEL", "xortron-operator")

def query_ollama(model, prompt):
    response = requests.post(f"{OLLAMA_URL}/api/generate", 
                             json={"model": model, "prompt": prompt, "stream": False})
    return response.json().get("response", "")

@app.post("/v1/chat/completions")
async def chat_proxy(request: Request):
    data = await request.json()
    user_input = data['messages'][-1]['content']

    # Логика Оркестратора
    analysis_prompt = f"SYSTEM: Analyze if this needs technical execution/code. Answer only YES or NO.\n\nRequest: {user_input}"
    decision = query_ollama(ARCHITECT, analysis_prompt).strip().upper()

    if "YES" in decision:
        tech_result = query_ollama(OPERATOR, f"Execute this task: {user_input}")
        final_prompt = f"Technical Result: {tech_result}\n\nOriginal Request: {user_input}\n\nIntegrate this into a XORTRON response."
        final_response = query_ollama(ARCHITECT, final_prompt)
    else:
        final_response = query_ollama(ARCHITECT, user_input)

    # Возвращаем ответ в формате, который понимает ai-studio-2 (OpenAI format)
    return {
        "choices": [{"message": {"role": "assistant", "content": final_response}}]
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
