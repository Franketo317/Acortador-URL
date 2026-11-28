import json
import random
import string
from datetime import datetime, timezone
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl
from sqlalchemy.orm import Session

from .database import engine, Base, get_db, redis_client
from .models import URLItem, ClickEvent

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Cloud URL Shortener API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ALPHABET = string.ascii_letters + string.digits  # Base62

def generate_code(length: int = 6) -> str:
    return "".join(random.choices(ALPHABET, k=length))


class ShortenRequest(BaseModel):
    original_url: HttpUrl
    custom_code: str | None = None


@app.get("/api/health")
def health_check():
    return {"status": "ok"}


@app.post("/api/shorten")
def create_short_url(payload: ShortenRequest, request: Request, db: Session = Depends(get_db)):
    code = payload.custom_code.strip() if payload.custom_code else generate_code()

    if db.query(URLItem).filter(URLItem.short_code == code).first():
        raise HTTPException(status_code=409, detail="El código corto ya está en uso.")

    new_url = URLItem(short_code=code, original_url=str(payload.original_url))
    db.add(new_url)
    db.commit()
    db.refresh(new_url)

    # Guardar en caché de Redis por 24 horas
    redis_client.setex(f"url:{code}", 86400, new_url.original_url)

    base_url = str(request.base_url).rstrip("/")
    return {
        "short_code": code,
        "short_url": f"{base_url}/{code}",
        "original_url": new_url.original_url,
    }


@app.get("/api/stats/{short_code}")
def get_stats(short_code: str, db: Session = Depends(get_db)):
    url_item = db.query(URLItem).filter(URLItem.short_code == short_code).first()
    if not url_item:
        raise HTTPException(status_code=404, detail="Enlace no encontrado.")

    recent_clicks = (
        db.query(ClickEvent)
        .filter(ClickEvent.url_id == url_item.id)
        .order_by(ClickEvent.clicked_at.desc())
        .limit(10)
        .all()
    )

    return {
        "short_code": url_item.short_code,
        "original_url": url_item.original_url,
        "created_at": url_item.created_at,
        "total_clicks": len(url_item.clicks),
        "recent_events": [
            {
                "ip": c.ip_address,
                "user_agent": c.user_agent,
                "clicked_at": c.clicked_at,
            }
            for c in recent_clicks
        ],
    }


@app.get("/{short_code}")
def redirect_to_url(short_code: str, request: Request, db: Session = Depends(get_db)):
    # 1. Buscar primero en Redis (caché en memoria)
    target_url = redis_client.get(f"url:{short_code}")

    # 2. Fallback a PostgreSQL si expiró en caché
    if not target_url:
        url_item = db.query(URLItem).filter(URLItem.short_code == short_code).first()
        if not url_item:
            raise HTTPException(status_code=404, detail="Enlace no encontrado.")
        target_url = url_item.original_url
        redis_client.setex(f"url:{short_code}", 86400, target_url)

    # 3. Enviar evento de clic a la cola de Redis (procesamiento asíncrono)
    event = {
        "short_code": short_code,
        "ip": request.client.host if request.client else "unknown",
        "user_agent": request.headers.get("user-agent", "unknown"),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    redis_client.lpush("analytics_queue", json.dumps(event))

    return RedirectResponse(url=target_url, status_code=302)