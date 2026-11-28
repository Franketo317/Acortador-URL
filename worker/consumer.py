import os
import json
import time
import redis
from sqlalchemy import create_engine, text

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://admin:secret123@db:5432/shortener")
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")

engine = create_engine(DATABASE_URL)
redis_client = redis.from_url(REDIS_URL, decode_responses=True)

print("Worker iniciado. Esperando eventos de clics en Redis...")

while True:
    try:
        # Espera bloqueante hasta recibir un evento en la cola
        item = redis_client.brpop("analytics_queue", timeout=5)
        if not item:
            continue

        _, raw_data = item
        event = json.loads(raw_data)

        with engine.begin() as conn:
            result = conn.execute(
                text("SELECT id FROM urls WHERE short_code = :code"),
                {"code": event["short_code"]},
            ).fetchone()

            if result:
                conn.execute(
                    text(
                        """
                        INSERT INTO click_events (url_id, ip_address, user_agent)
                        VALUES (:url_id, :ip, :ua)
                        """
                    ),
                    {
                        "url_id": result[0],
                        "ip": event["ip"],
                        "ua": event["user_agent"],
                    },
                )
                print(f"[OK] Clic registrado para /{event['short_code']}")

    except Exception as e:
        print(f"[ERROR] Fallo procesando evento: {e}")
        time.sleep(2)