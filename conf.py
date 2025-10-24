import os
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str = os.getenv("DATABASE_URL")

    BOT_TOKEN: str = os.getenv("BOT_TOKEN")
    BOT_USERNAME: str = os.getenv("BOT_USERNAME")
    ADMIN_BOT_TOKEN: str = os.getenv("ADMIN_BOT_TOKEN")
    ADMIN_BOT_USERNAME: str = os.getenv('ADMIN_BOT_USERNAME')

    REDIS_HOST: str = os.getenv("REDIS_HOST")
    REDIS_PORT: int = os.getenv("REDIS_PORT")
    REDIS_PASSWORD: str = os.getenv("REDIS_PASSWORD")
    DECODE_RESPONSES: bool = os.getenv("DECODE_RESPONSE")
    REDIS_DB: int = os.getenv("REDIS_DB")

    CREDIT_CARD: str = os.getenv("CREDIT_CARD")

    SPREADSHEET_NAME: str = os.getenv("SPREADSHEET_NAME")

    class Config:
        env_file = '.env'
        extra = 'allow'


settings = Settings()