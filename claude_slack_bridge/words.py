"""Korean on a Korean computer, English everywhere else."""
import os


def system_lang() -> str:
    locale = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return "ko" if locale.split(".")[0].lower().startswith("ko") else "en"


_LANG = system_lang()


def say(korean: str, english: str) -> str:
    return korean if _LANG == "ko" else english
