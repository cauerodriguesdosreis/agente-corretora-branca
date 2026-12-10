import hashlib
import hmac
import os
import time

import httpx

segredo = os.environ["YCLOUD_WEBHOOK_SECRET"]
corpo = b'{"teste": true}'
t = str(int(time.time()))
s = hmac.new(segredo.encode(), t.encode() + b"." + corpo, hashlib.sha256).hexdigest()

resposta = httpx.post(
    "http://localhost:8000/webhook/ycloud",
    content=corpo,
    headers={"Content-Type": "application/json", "YCloud-Signature": f"t={t},s={s}"},
)
print(resposta.status_code)