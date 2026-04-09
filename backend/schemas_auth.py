from pydantic import BaseModel, Field


class BinanceLoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class ExnessLoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)
    server: str = Field(min_length=1)


class LoginResponse(BaseModel):
    ok: bool = True
    system: str
