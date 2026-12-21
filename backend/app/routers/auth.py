"""Authentification sécurisée : bcrypt + JWT dans cookie HttpOnly."""

from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import Tenant, User
from app.schemas import LoginRequest, TenantMini, UserOut
from app.security import (
    create_access_token,
    get_current_user,
    log_audit,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["Authentification"])
settings = get_settings()


def _serialize_user(user: User, db: Session) -> UserOut:
    tenant_mini = None
    if user.tenant_id:
        t = db.query(Tenant).filter(Tenant.id == user.tenant_id).first()
        if t:
            tenant_mini = TenantMini(
                id=t.id,
                name=t.name,
                slug=t.slug,
                industry=t.industry,
                accent_color=t.accent_color,
                nas_status=t.nas_status,
                qdrant_collection=t.qdrant_collection,
                embedding_model=t.embedding_model,
            )
    return UserOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        tenant_id=user.tenant_id,
        tenant=tenant_mini,
        last_login_at=user.last_login_at,
    )


@router.post("/login", response_model=UserOut, summary="Connexion par email/mot de passe (JWT HttpOnly)")
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email, User.is_active.is_(True)).first()
    if not user or not verify_password(payload.password, user.password_hash):
        log_audit(
            db,
            actor_email=email,
            action="LOGIN_FAILED",
            resource_type="auth",
            status_code=401,
            detail="Identifiants invalides",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email ou mot de passe incorrect.",
        )

    user.last_login_at = datetime.now(timezone.utc)
    db.commit()

    token = create_access_token(user)
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.access_token_expire_minutes * 60,
        path="/",
    )

    log_audit(
        db,
        actor_email=user.email,
        action="LOGIN_SUCCESS",
        resource_type="auth",
        resource_id=user.id,
        tenant_id=user.tenant_id,
        status_code=200,
        detail=f"Connexion rôle {user.role}",
    )
    return _serialize_user(user, db)


@router.post("/logout", summary="Déconnexion (suppression du cookie HttpOnly)")
def logout(response: Response):
    response.delete_cookie(key=settings.cookie_name, path="/")
    return {"message": "Déconnexion effectuée."}


@router.get("/me", response_model=UserOut, summary="Profil de l'utilisateur connecté")
def me(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _serialize_user(current_user, db)
