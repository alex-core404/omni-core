from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.database import get_db
from app.models.user import User
from app.models.contact import Contact
from app.schemas.user import UserCreate, UserResponse
from passlib.context import CryptContext
from jose import JWTError, jwt 
from datetime import datetime, timedelta, timezone
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import os

router = APIRouter(prefix="/auth", tags=["auth"])

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = os.getenv("ALGORITHM")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES"))

def hash_password(password: str) -> str:
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

@router.post("/register", response_model=UserResponse)
async def register(user: UserCreate, db: Session = Depends(get_db)):
    if not user.password or len(user.password) < 6:
        raise HTTPException(status_code=400, detail="Пароль минимум 6 символов")
    existing_user = db.query(User).filter(User.email == user.email).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")
    new_user = User(
        email=user.email,
        hashed_password=hash_password(user.password)
    )    
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    ai_contact = Contact(
        owner_email=new_user.email,
        contact_email="ai-bot@omni"
    )
    db.add(ai_contact)
    db.commit()
    
    return new_user

@router.post("/login")
async def login(user: UserCreate, db: Session = Depends(get_db)):
    db_user = db.query(User).filter(User.email == user.email).first()
    if not db_user or not verify_password(user.password, db_user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_access_token({"sub": db_user.email})
    return {"access_token": token, "token_type": "bearer", "email": db_user.email, "username": db_user.username}

security = HTTPBearer()

def get_session_claims(credentials: HTTPAuthorizationCredentials = Depends(security)):
    try:
        claims = jwt.decode(
            credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM],
            options={"require_sub": True, "require_exp": True},
        )
    except JWTError as error:
        raise HTTPException(status_code=401, detail="Invalid token") from error
    if not claims["sub"]:
        raise HTTPException(status_code=401, detail="Invalid token")
    return claims


def get_current_user(claims: dict = Depends(get_session_claims)):
    return claims["sub"]

@router.post("/set-username")
async def set_username(username: str, current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    if len(username) <4 or len(username) > 20:
        raise HTTPException(status_code=400, detail="Логин от 4 до 20 символов")
    existing = db.query(User).filter(User.username == username).first()
    if existing and existing.email != current_user:
        raise HTTPException(status_code=400, detail="Логин уже занят")
    user = db.query(User).filter(User.email == current_user).first()
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    user.username = username
    db.commit()
    return {"status": "ok", "username": username}

@router.get("/user/{username}")
async def get_user_by_username(username: str, current_user = Depends(get_current_user), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == username).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return {"email": user.email, "username": user.username}

@router.get("/me")
async def get_me(current_user: str = Depends(get_current_user), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == current_user).first()
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    return {"email": user.email, "username": user.username}    
     


    
