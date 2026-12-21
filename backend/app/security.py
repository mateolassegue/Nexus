"""Sécurité : bcrypt, JWT HttpOnly, chiffrement Fernet des clés API, RBAC strict."""

import base64
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import AuditLog, User

settings = get_settings()

ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    """Hash sécurisé bcrypt."""
    salt = bcrypt.gensalt(rounds=10)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Vérification constant-time bcrypt."""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except Exception:
        return False


def _get_fernet() -> Fernet:
    if settings.encryption_key:
        try:
            return Fernet(settings.encryption_key.encode("utf-8"))
        except Exception:
            pass
    # Dérivation déterministe depuis SECRET_KEY pour le mode démo local
    digest = hashlib.sha256(settings.secret_key.encode("utf-8")).digest()
    key = base64.urlsafe_b64encode(digest)
    return Fernet(key)


def encrypt_secret(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return _get_fernet().encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_secret(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    try:
        return _get_fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return None


def mask_secret(token_encrypted: Optional[str]) -> Optional[str]:
    raw = decrypt_secret(token_encrypted)
    if not raw:
        return None
    if len(raw) <= 8:
        return "••••••••"
    return f"{raw[:4]}••••••{raw[-4:]}"


def create_access_token(user: User) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    payload = {
        "sub": user.id,
        "email": user.email,
        "role": user.role,
        "tenant_id": user.tenant_id,
        "exp": expire,
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expirée. Veuillez vous reconnecter.",
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Jeton d'authentification invalide.",
        )


def extract_token_from_request(request: Request) -> Optional[str]:
    """Lit le JWT depuis le cookie HttpOnly (prioritaire) ou Authorization Bearer."""
    cookie_token = request.cookies.get(settings.cookie_name)
    if cookie_token:
        return cookie_token
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return None


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = extract_token_from_request(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentification requise.",
        )
    payload = decode_token(token)
    user_id = payload.get("sub")
    user = db.query(User).filter(User.id == user_id, User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Compte introuvable ou désactivé.",
        )
    return user


def require_platform_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin_plateforme":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès réservé à l'administrateur plateforme.",
        )
    return user


def resolve_effective_tenant_id(user: User, requested_tenant_id: Optional[str] = None) -> str:
    """Garantit l'isolation stricte multi-tenant.

    - `entreprise_user` : toujours verrouillé sur son propre `tenant_id`.
      Toute tentative d'accéder à un autre `tenant_id` renvoie HTTP 403.
    - `admin_plateforme` : peut cibler une entreprise spécifique via `requested_tenant_id`.
    """
    if user.role == "admin_plateforme":
        if requested_tenant_id:
            return requested_tenant_id
        if user.tenant_id:
            return user.tenant_id
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Veuillez sélectionner une entreprise (tenant_id).",
        )

    if not user.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Aucune entreprise associée à ce compte.",
        )

    if requested_tenant_id and requested_tenant_id != user.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès refusé : cloisonnement multi-entreprises actif.",
        )
    return user.tenant_id


def assert_tenant_access(user: User, resource_tenant_id: str) -> None:
    """Vérifie que l'utilisateur a le droit d'accéder à une ressource d'un tenant."""
    if user.role == "admin_plateforme":
        return
    if user.tenant_id != resource_tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès refusé : cette ressource appartient à une autre entreprise.",
        )


def log_audit(
    db: Session,
    actor_email: str,
    action: str,
    resource_type: str,
    resource_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    status_code: int = 200,
    latency_ms: Optional[int] = None,
    detail: str = "",
) -> None:
    """Enregistre uniquement des métadonnées techniques (jamais de prompt brut)."""
    entry = AuditLog(
        tenant_id=tenant_id,
        actor_email=actor_email,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        status_code=status_code,
        latency_ms=latency_ms,
        detail=detail[:255],
    )
    db.add(entry)
    db.commit()
