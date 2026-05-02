# schemas.py
# API 傳進來的 JSON 長什麼樣子
from pydantic import BaseModel, EmailStr

class SessionCreate(BaseModel):
    user_name: str
    email: EmailStr