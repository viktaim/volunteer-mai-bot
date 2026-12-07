import hashlib
import hmac
import json
import os
import time
from urllib.parse import parse_qsl


ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "123456789").split(",")
    if value.strip()
}


def verify_telegram_init_data(
    init_data: str, bot_token: str, max_age_seconds: int = 86_400
) -> dict | None:
    pairs = parse_qsl(init_data, keep_blank_values=True)
    if not pairs or len({key for key, _ in pairs}) != len(pairs):
        return None

    data = dict(pairs)
    received_hash = data.pop("hash", None)
    if not received_hash:
        return None

    check_string = "\n".join(
        f"{key}={value}" for key, value in sorted(data.items())
    )
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode(), hashlib.sha256
    ).digest()
    expected_hash = hmac.new(
        secret_key, check_string.encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(received_hash, expected_hash):
        return None

    try:
        auth_date = int(data["auth_date"])
        user = json.loads(data["user"])
    except (KeyError, ValueError, json.JSONDecodeError):
        return None

    age = int(time.time()) - auth_date
    if age < -300 or age > max_age_seconds:
        return None
    if not isinstance(user, dict) or type(user.get("id")) is not int:
        return None
    return user
