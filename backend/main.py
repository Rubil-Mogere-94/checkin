import os
import sys
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

# Hosts start this file in two ways: "uvicorn backend.main:app" from the
# repository root, and "uvicorn main:app" from inside the backend folder.
# The second way leaves the repository root off sys.path, so add it. The
# absolute imports below then work in both cases.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from backend import models, schemas  # noqa: E402
from backend.database import SessionLocal, engine, get_db  # noqa: E402
from backend.routers import auth, chat, checkin, locations, users  # noqa: E402
from backend.routers.auth import get_password_hash  # noqa: E402

models.Base.metadata.create_all(bind=engine)

SECRET_KEY = os.environ.get("SECRET_KEY", "checkin_secret_key_change_in_production")

raw_origins = os.environ.get(
    "ALLOWED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000,https://checkin.vercel.app",
)
ALLOWED_ORIGINS = [o.strip() for o in raw_origins.split(",") if o.strip()]

# Accounts that are created when they are missing, so a fresh database can be used
# immediately. Change these passwords before any real deployment.
DEFAULT_USERS = [
    ("admin@checkin.com", "password123", "admin"),
    ("employee@checkin.com", "password123", "employee"),
]

DEFAULT_LOCATIONS = [
    ("Westlands HQ", "WH"),
    ("Upper Hill Office", "UH"),
    ("Mombasa Hub", "MH"),
    ("Kisumu Office", "KO"),
]


def ensure_schema() -> None:
    """Add columns that were introduced after the database file was first created."""
    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("users")}
    if "branch" not in columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE users ADD COLUMN branch VARCHAR"))


def seed_data() -> None:
    """Create the default accounts and branches when the database has none."""
    db = SessionLocal()
    try:
        for email, password, role in DEFAULT_USERS:
            exists = db.query(models.User).filter(models.User.email == email).first()
            if not exists:
                db.add(
                    models.User(
                        email=email,
                        hashed_password=get_password_hash(password),
                        role=role,
                    )
                )
        if db.query(models.Location).count() == 0:
            for name, branch_id in DEFAULT_LOCATIONS:
                db.add(models.Location(name=name, branch_id=branch_id))
        db.commit()
    finally:
        db.close()


ensure_schema()
seed_data()

app = FastAPI(
    title="CheckIn QR API",
    version="2.0.0",
    description="Backend for CheckIn — QR-based attendance system with role-based access control.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(checkin.router)
app.include_router(users.router)
app.include_router(locations.router)
app.include_router(chat.router)


@app.get("/")
def root():
    return {"message": "CheckIn QR API is running", "version": "2.0.0"}


@app.get("/api/health", response_model=schemas.HealthResponse, tags=["health"])
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_status = "connected"
    except Exception:
        db_status = "error"

    return schemas.HealthResponse(
        status="ok",
        database=db_status,
        version="2.0.0",
    )


@app.post("/api/qr/token", response_model=schemas.QRTokenResponse, tags=["qr"])
def generate_qr_token(payload: schemas.QRTokenRequest):
    """Generate an opaque, signed, expiring QR token for an employee check-in pass.
    The payload is never personal data — it is a JWT validated server-side.
    """
    if not payload.email:
        raise HTTPException(status_code=400, detail="An employee email is required")

    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=5)

    token = jwt.encode(
        {
            "sub": payload.email.strip().lower(),
            "iat": int(now.timestamp()),
            "exp": expire,
            "lat": payload.latitude,
            "lng": payload.longitude,
            "ver": 2,
        },
        SECRET_KEY,
        algorithm="HS256",
    )

    base_url = os.environ.get("QR_BASE_URL") or os.environ.get(
        "REACT_APP_QR_BASE_URL", "https://checkin.vercel.app"
    )
    qr_url = f"{base_url.rstrip('/')}/admin/dashboard/{token}"

    return schemas.QRTokenResponse(token=token, qr_url=qr_url, expires_at=expire)


@app.post("/api/qr/validate", response_model=schemas.QRValidateResponse, tags=["qr"])
def validate_qr_token(payload: schemas.QRValidateRequest):
    """Validate an opaque QR token and return the embedded employee email,
    coordinates, and expiry. Used by the admin scanner to log check-ins.
    """
    try:
        claims = jwt.decode(payload.token, SECRET_KEY, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="QR token has expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid QR token")

    email = claims.get("sub")
    if not email:
        raise HTTPException(status_code=401, detail="QR token missing employee identity")

    return schemas.QRValidateResponse(
        email=email,
        latitude=claims.get("lat"),
        longitude=claims.get("lng"),
        exp=claims.get("exp"),
    )
