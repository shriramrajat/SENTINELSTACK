from datetime import datetime, timedelta, timezone
from typing import Optional, Any, Union
from jose import jwt
import bcrypt
from sentinelstack.config import settings

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """
    Check if the plain password matches the hashed password.
    Direct bcrypt usage avoids passlib's overhead and bugs.
    """
    if not hashed_password or not plain_password:
        return False
    try:
        # bcrypt.checkpw requires bytes and rejects >72 byte inputs on newer bcrypt versions
        return bcrypt.checkpw(
            plain_password.encode('utf-8'),
            hashed_password.encode('utf-8'),
        )
    except ValueError:
        return False

def get_password_hash(password: str) -> str:
    """
    Hash a password using bcrypt.
    Returns a string for database storage.
    """
    # Generate salt and hash
    # bcrypt.hashpw returns bytes like b'$2b$12$...'
    pwd_bytes = password.encode('utf-8')
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(pwd_bytes, salt)
    return hashed.decode('utf-8')

def create_access_token(subject: Union[str, Any], role: str, tier: str, expires_delta: Optional[timedelta] = None) -> str:
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    
    # Minimal JWT payload
    to_encode = {
        "sub": str(subject), 
        "role": role, 
        "tier": tier,
        "exp": expire,
        "iat": datetime.now(timezone.utc)
    }
    
    # We use python-jose which handles the encoding details
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt