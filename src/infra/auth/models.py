from pydantic import BaseModel


class UserRecord(BaseModel):
    id: str
    username: str
    password_hash: str
    display_name: str
    roles: list[str] = []
    created_at: str
    updated_at: str


class PublicUser(BaseModel):
    id: str
    username: str
    display_name: str
    roles: list[str] = []


class AuthTokenBundle(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: PublicUser
