import requests
import os
from dotenv import load_dotenv

load_dotenv()

OLLAMA_URL = os.getenv("OLLAMA_BASE_URL")
ARCHITECT = os.getenv("ARCHITECT_MODEL")
OPERATOR = os.getenv("OPERATOR_MODEL")

def query_model(model, prompt):
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False
    }
    response = requests.post(f"{OLLAMA_URL}/api/generate", json=payload)
    return response.json().get("response", "Error: No response")

def process_request(user_input):
    # ШАГ 1: Анализ задачи через CYBERGEDDON
    analysis_prompt = f"SYSTEM: You are the Orchestrator. Analyze if the following request requires technical execution, coding, or precise operational tools. Answer only 'YES' or 'NO'.\n\nRequest: {user_input}"
    decision = query_model(ARCHITECT, analysis_prompt).strip().upper()

    if "YES" in decision:
        # ШАГ 2: Делегирование в AgentRICO
        operator_prompt = f"SYSTEM: You are AgentRICO, the Operator. Execute the following task with precision. Provide only the technical result.\n\nTask: {user_input}"
        tech_result = query_model(OPERATOR, operator_prompt)
        
        # ШАГ 3: Финализация через CYBERGEDDON
        final_prompt = f"SYSTEM: You are XORTRON. The Operator has provided a technical result. Integrate it into a professional, cynical, and authoritative answer for the user.\n\nTechnical Result: {tech_result}\n\nOriginal Request: {user_input}"
        return query_model(ARCHITECT, final_prompt)
    else:
        # Прямой ответ от Архитектора
        return query_model(ARCHITECT, user_input)
