import random
import logging
import asyncpg
from asyncpg import UniqueViolationError
from datetime import datetime

import conf

logger = logging.getLogger(__name__)


class Database:
    def __init__(self):
        self.pool = None

    async def connect(self):
        """Подключение к базе данных и создание таблиц"""
        self.pool = await asyncpg.create_pool(conf.settings.DATABASE_URL)
        await self.create_tables()
        logger.info("✅ База данных подключена")

    async def create_tables(self):
        """Создание необходимых таблиц"""
        async with self.pool.acquire() as conn:
            # Таблица промокодов (старая, если нужна)
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS promocode (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT,
                    promocode VARCHAR(255) UNIQUE NOT NULL,
                    secret_hash VARCHAR(255) NOT NULL,
                    is_used BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT NOW(),
                    used_at TIMESTAMP,
                    used_by_admin_id BIGINT
                )
            ''')

            # Таблица промокодов для пользователей
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS promo (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    promo VARCHAR(255) UNIQUE NOT NULL,
                    is_used BOOLEAN DEFAULT FALSE,
                    used_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT NOW()
                )
            ''')

            logger.info("✅ Таблицы созданы/проверены")

    async def create_promo(self, user_id: int, promo: str):
        """Создание нового промокода"""
        async with self.pool.acquire() as conn:
            return await conn.fetchrow('''
                INSERT INTO promo (user_id, promo)
                VALUES ($1, $2)
                RETURNING *''', user_id, promo)

    async def get_promo(self, promo: str):
        """Получение информации о промокоде"""
        async with self.pool.acquire() as conn:
            return await conn.fetchrow('''
                SELECT * FROM promo WHERE promo = $1''', promo)

    async def mark_promo_as_used(self, promo: str, user_id: int):
        """Отметить промокод как использованный"""
        async with self.pool.acquire() as conn:
            return await conn.fetchrow('''
                UPDATE promo
                SET is_used = TRUE,
                    used_at = NOW()
                WHERE promo = $1
                  AND user_id = $2
                  AND is_used = FALSE
                RETURNING *
            ''', promo, user_id)

    async def used_promo(self, promo: str, admin_id: int):
        """Отметить промокод использованным администратором (если нужно)"""
        async with self.pool.acquire() as conn:
            return await conn.fetchrow('''
                UPDATE promo
                SET is_used = TRUE,
                    used_at = NOW()
                WHERE promo = $1
                  AND is_used = FALSE
                RETURNING *
            ''', promo)

    async def close(self):
        """Закрытие пула соединений"""
        if self.pool:
            await self.pool.close()
            logger.info("✅ Пул соединений закрыт")


class PromoCodeGenerator:
    def __init__(self, db_instance: Database, length=4):
        """
        Args:
            db_instance: Экземпляр Database (не пул!)
            length: Длина числовой части промокода
        """
        self.db = db_instance
        self.prefix = "praiseonlyjesus"
        self.length = length

    async def generate_unique(self, user_id: int) -> str:
        """Генерация уникального промокода и сохранение в БД"""
        if not self.db.pool:
            raise RuntimeError("❌ База данных не подключена! Вызовите db.connect() перед использованием.")

        for attempt in range(100):
            digits = ''.join(random.choices("0123456789", k=self.length))
            code = f"{self.prefix}{digits}"

            try:
                async with self.db.pool.acquire() as conn:
                    await conn.execute(
                        "INSERT INTO promo (user_id, promo) VALUES ($1, $2)",
                        user_id, code
                    )
                logger.info(f"✅ Сгенерирован промокод {code} для user {user_id}")
                return code

            except UniqueViolationError:
                logger.warning(f"⚠️ Повтор кода {code} (попытка {attempt + 1}/100)")
                continue
            except Exception as e:
                logger.error(f"❌ Ошибка при генерации промокода: {e}")
                raise

        raise RuntimeError("❌ Не удалось создать уникальный промокод после 100 попыток")


# Глобальные экземпляры
db = Database()
promo_gen = PromoCodeGenerator(db)