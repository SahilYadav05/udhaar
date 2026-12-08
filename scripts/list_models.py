"""List the Gemini models your API key can use (model ids change often).

python scripts/list_models.py
"""

from google import genai

from udhaar.config import get_settings


def main() -> None:
    client = genai.Client(api_key=get_settings().gemini_api_key)
    for model in client.models.list():
        actions = getattr(model, "supported_actions", None) or []
        if "generateContent" in actions:
            print(model.name.removeprefix("models/"))


if __name__ == "__main__":
    main()
