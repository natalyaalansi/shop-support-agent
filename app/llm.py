import os
import requests
from dotenv import load_dotenv

load_dotenv()

BASE_URL = os.environ["LLM_BASE_URL"]
MODEL = os.environ["LLM_MODEL"]


def chat(messages, tools=None):
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": False,
        "think": False,
    }

    if tools:
        payload["tools"] = tools

    response = requests.post(
        f"{BASE_URL}/api/chat",
        json=payload,
        timeout=120,
    )
    response.raise_for_status()

    return response.json()