import asyncio
import signal
import logging
import time
import json
from datetime import datetime
from typing import Optional, Callable

import gspread_asyncio
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import (
    Message, ReplyKeyboardMarkup, KeyboardButton,
    ReplyKeyboardRemove, CallbackQuery, BufferedInputFile, InlineKeyboardMarkup, InlineKeyboardButton
)
from google.oauth2.service_account import Credentials
from redis.asyncio import Redis

import conf
from conf import settings
from database import db, promo_gen
from questions import Questions

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# === КОНСТАНТЫ ===
ANTI_SPAM_INTERVAL = 3
GROUP_CHAT_ID = -1003137445184
GOOGLE_SCOPES = [
    'https://spreadsheets.google.com/feeds',
    'https://www.googleapis.com/auth/drive'
]


# === GOOGLE SHEETS MANAGER ===
class GoogleSheetManager:
    """Менеджер для работы с Google Sheets асинхронно"""

    __slots__ = ('agcm', 'agc', 'sheet', 'sheet_register', 'sheet_statistic')

    def __init__(self):
        self.agcm = None
        self.agc = None
        self.sheet = None
        self.sheet_register = None
        self.sheet_statistic = None

    @staticmethod
    def _get_creds() -> Credentials:
        """Получение credentials для gspread"""
        return Credentials.from_service_account_file(
            "focus-conf.json",
            scopes=GOOGLE_SCOPES
        )

    async def connect(self) -> None:
        """Асинхронное подключение к Google Sheets"""
        try:
            self.agcm = gspread_asyncio.AsyncioGspreadClientManager(self._get_creds)
            self.agc = await self.agcm.authorize()
            self.sheet = await self.agc.open(settings.SPREADSHEET_NAME)

            # Параллельное получение листов
            self.sheet_register, self.sheet_statistic = await asyncio.gather(
                self.sheet.worksheet("Регистрация"),
                self.sheet.worksheet("Статистика")
            )
            logger.info("✅ Google Sheets подключены успешно")
        except Exception as e:
            logger.error(f"❌ Ошибка подключения к Google Sheets: {e}")
            raise

    async def log_stage_click(self, stage_name: str) -> int:
        """Логирование кликов по стадиям с оптимизацией"""
        if not self.sheet_statistic:
            logger.warning("⚠️ Таблица статистики не подключена")
            return 0

        try:
            data = await self.sheet_statistic.get_all_values()

            # Поиск существующей записи
            for i, row in enumerate(data[1:], start=2):
                if row and row[0] == stage_name:
                    current_count = int(row[1]) if len(row) > 1 and row[1].isdigit() else 0
                    new_value = current_count + 1
                    await self.sheet_statistic.update_cell(i, 2, new_value)
                    return new_value

            # Добавление новой записи
            await self.sheet_statistic.append_row([stage_name, 1])
            return 1
        except Exception as e:
            logger.error(f"⚠️ Ошибка логирования стадии {stage_name}: {e}")
            return 0

    async def save_registration(self, user_data: dict, payment_link: str) -> bool:
        """Сохранение регистрации с форматированием"""
        if not self.sheet_register:
            logger.error("Таблица регистрации не подключена")
            return False

        try:
            row = [
                datetime.now().strftime("%d.%m.%Y %H:%M"),
                user_data.get('name', ''),
                user_data.get('age', ''),
                user_data.get('phone', ''),
                f"@{user_data.get('username', 'Нет username')}",
                user_data.get('city', ''),
                user_data.get('church', ''),
                user_data.get('info_source', ''),
                payment_link
            ]

            # Параллельное выполнение
            all_values, _ = await asyncio.gather(
                self.sheet_register.get_all_values(),
                self.sheet_register.append_row(row)
            )

            last_row = len(all_values) + 1

            # Форматирование для "Не является членом церкви"
            if row[6] == "Не является членом церкви":
                asyncio.create_task(self._format_red_text(last_row))

            logger.info(f"✅ Регистрация сохранена: {row[4]}")
            return True
        except Exception as e:
            logger.error(f"⚠️ Ошибка сохранения регистрации: {e}")
            return False

    async def _format_red_text(self, row: int) -> None:
        """Форматирование ячейки красным цветом"""
        try:
            await self.sheet_register.format(f"G{row}", {
                "textFormat": {
                    "foregroundColor": {"red": 1.0, "green": 0.0, "blue": 0.0}
                }
            })
        except Exception as e:
            logger.error(f"Ошибка форматирования ячейки G{row}: {e}")


# === СОСТОЯНИЯ FSM ===
class RegistrationStates(StatesGroup):
    """Состояния для процесса регистрации"""
    name = State()
    age = State()
    contact = State()
    city = State()
    church = State()
    info_source = State()
    payment = State()


# === УТИЛИТЫ ===
class SpamChecker:
    """Проверка антиспама через Redis"""

    def __init__(self, redis_client: Redis):
        self.redis = redis_client

    async def is_spam(self, user_id: int, action: str) -> bool:
        """Проверка, является ли действие спамом"""
        key = f"{action}_lock:{user_id}"

        if await self.redis.exists(key):
            return True

        await self.redis.set(key, 1, ex=ANTI_SPAM_INTERVAL)
        return False


def format_user_info(user_data: dict) -> str:
    """Форматирование информации о пользователе"""
    return (
        f"👤 ФИО: {user_data.get('name', '—')}\n"
        f"🎂 Возраст: {user_data.get('age', '—')}\n"
        f"📞 Телефон: {user_data.get('phone', '—')}\n"
        f"💬 Telegram: @{user_data.get('username', '—')}\n"
        f"🏙 Город: {user_data.get('city', '—')}\n"
        f"⛪️ Церковь: {user_data.get('church', '—')}\n"
        f"ℹ️ Источник: {user_data.get('info_source', '—')}"
    )


async def forward_payment_to_group(
        bot: Bot,
        message: Message,
        user_data: dict
) -> str:
    """Пересылка платежа в группу с созданием ссылки"""
    try:
        forwarded_msg = await bot.forward_message(
            chat_id=GROUP_CHAT_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id
        )

        chat_id_str = str(GROUP_CHAT_ID).removeprefix("-100")
        payment_link = f"https://t.me/c/{chat_id_str}/{forwarded_msg.message_id}"

        # ИСПРАВЛЕНО: Передаём реальный user_id
        user_id = message.from_user.id
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text="🎁 Выдать Купон",
                callback_data=f"get_coupon:{user_id}"
            )]
        ])

        # Отправка информации о пользователе
        asyncio.create_task(bot.send_message(
            chat_id=GROUP_CHAT_ID,
            text=format_user_info(user_data),
            reply_to_message_id=forwarded_msg.message_id,
            reply_markup=kb
        ))

        logger.info(f"📎 Создана ссылка на оплату: {payment_link}")
        return payment_link

    except Exception as e:
        logger.error(f"⚠️ Ошибка пересылки в группу: {e}")
        return "Ошибка пересылки"


# === ОБРАБОТЧИКИ ===
def create_router(
        spam_checker: SpamChecker,
        gs_manager: GoogleSheetManager
) -> Router:
    """Создание роутера с обработчиками"""
    router = Router()

    async def process_start(
            user_id: int,
            username: Optional[str],
            send_func: Callable,
            state: FSMContext
    ) -> None:
        """Общая логика команды /start"""
        if await spam_checker.is_spam(user_id, "start"):
            await send_func(
                f"⏱ Подождите {ANTI_SPAM_INTERVAL} секунды перед повторным запуском."
            )
            return

        asyncio.create_task(gs_manager.log_stage_click("Кнопка /start"))
        await state.clear()

        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="Начать регистрацию")]],
            resize_keyboard=True,
            one_time_keyboard=True
        )

        await send_func(Questions.welcome_mess, reply_markup=kb)

    @router.callback_query(F.data.startswith("get_coupon:"))
    async def get_coupon(callback: CallbackQuery, bot: Bot):
        """Выдача купона пользователю через ЛС"""
        try:
            # Извлекаем user_id из callback_data
            user_id = int(callback.data.split(":")[1])

            # Генерируем уникальный промокод
            promo = await promo_gen.generate_unique(user_id)

            # Отправляем купон пользователю в ЛС
            try:
                await bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"✅ <b>Твоя регистрация подтверждена!</b>\n\n"
                        "Спасибо, что присоединился к конференции FOCUS 🔥\n\n"
                        f"🎉 Держи свой промокод для участия в игровом автомате возле кофейни на конференции: \n<code>{promo}</code>\n\n"
                        f"🎰 Используй его 8 декабря — и получи шанс выиграть бесплатный кофе ☕\n\n"
                        f"Мы рады, что ты с нами!\n"
                        f"До встречи на FOCUS 🙌"
                    ),
                    parse_mode=ParseMode.HTML
                )

                # Подтверждение в группе
                await callback.answer("✅ Купон отправлен пользователю!", show_alert=True)

                # Убираем кнопку после выдачи
                await callback.message.edit_reply_markup(reply_markup=None)

                logger.info(f"✅ Купон {promo} выдан пользователю {user_id}")

            except Exception as send_error:
                # Если пользователь заблокировал бота
                await callback.answer(
                    "⚠️ Не удалось отправить купон. Пользователь заблокировал бота.",
                    show_alert=True
                )
                logger.error(f"❌ Ошибка отправки купона пользователю {user_id}: {send_error}")

        except Exception as e:
            await callback.answer("❌ Ошибка при выдаче купона", show_alert=True)
            logger.error(f"❌ Ошибка в get_coupon: {e}", exc_info=True)

    @router.message(CommandStart())
    async def start_command(message: Message, state: FSMContext):
        await process_start(
            message.from_user.id,
            message.from_user.username,
            message.answer,
            state
        )

    @router.callback_query(F.data == "/start")
    async def start_callback(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

        await process_start(
            callback.from_user.id,
            callback.from_user.username,
            callback.message.answer,
            state
        )

    @router.message(F.text == "Начать регистрацию")
    async def start_registration(message: Message, state: FSMContext):
        asyncio.create_task(gs_manager.log_stage_click("Начать регистрацию"))

        await state.update_data(username=message.from_user.username or "")
        await message.answer(Questions.q1, reply_markup=ReplyKeyboardRemove())
        await state.set_state(RegistrationStates.name)

    @router.message(RegistrationStates.name)
    async def process_name(message: Message, state: FSMContext):
        asyncio.create_task(gs_manager.log_stage_click("ФИО"))

        await state.update_data(name=message.text.strip())
        await message.answer(Questions.q2)
        await state.set_state(RegistrationStates.age)

    @router.message(RegistrationStates.age)
    async def process_age(message: Message, state: FSMContext):
        asyncio.create_task(gs_manager.log_stage_click("Возраст"))

        await state.update_data(age=message.text.strip())

        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(
                text="📱 Поделиться контактом",
                request_contact=True
            )]],
            resize_keyboard=True,
            one_time_keyboard=True
        )

        await message.answer(Questions.q3, reply_markup=kb)
        await state.set_state(RegistrationStates.contact)

    @router.message(RegistrationStates.contact, F.contact)
    async def process_contact(message: Message, state: FSMContext):
        asyncio.create_task(gs_manager.log_stage_click("Отправка профиля"))

        phone = message.contact.phone_number
        if not phone.startswith("+"):
            phone = f"+{phone}"

        await state.update_data(phone=phone)
        await message.answer(Questions.q4, reply_markup=ReplyKeyboardRemove())
        await state.set_state(RegistrationStates.city)

    @router.message(RegistrationStates.contact)
    async def contact_not_shared(message: Message):
        await message.answer(
            "⚠️ Нажмите кнопку <b>«📱 Поделиться контактом»</b> для продолжения."
        )

    @router.message(RegistrationStates.city)
    async def process_city(message: Message, state: FSMContext):
        asyncio.create_task(gs_manager.log_stage_click("Город"))

        await state.update_data(city=message.text.strip())
        await message.answer(Questions.q5)
        await state.set_state(RegistrationStates.church)

    @router.message(RegistrationStates.church)
    async def process_church(message: Message, state: FSMContext):
        asyncio.create_task(gs_manager.log_stage_click("Название церкви"))

        church = "Не является членом церкви" if message.text.strip() == "1" else message.text.strip()
        await state.update_data(church=church)
        await message.answer(Questions.q6)
        await state.set_state(RegistrationStates.info_source)

    @router.message(RegistrationStates.info_source)
    async def process_info_source(message: Message, state: FSMContext):
        asyncio.create_task(gs_manager.log_stage_click("Источник информации"))

        await state.update_data(info_source=message.text.strip())
        await message.answer(Questions.payment_info)
        await state.set_state(RegistrationStates.payment)

    @router.message(RegistrationStates.payment, F.photo | F.document)
    async def process_payment(message: Message, state: FSMContext, bot: Bot):
        """Обработка платежа"""
        # Параллельное выполнение
        log_task = asyncio.create_task(gs_manager.log_stage_click("Скрин"))
        data_task = asyncio.create_task(state.get_data())

        await log_task
        user_data = await data_task

        user_data['user_id'] = message.from_user.id
        user_data['username'] = message.from_user.username or "Нет username"

        payment_link = await forward_payment_to_group(bot, message, user_data)
        success = await gs_manager.save_registration(user_data, payment_link)

        response = Questions.end_info if success else (
            "✅ Регистрация получена!\n\n"
            "⚠️ Возможны проблемы с сохранением в таблицу."
        )

        await message.answer(response)
        await state.clear()

    @router.message(RegistrationStates.payment)
    async def payment_invalid_format(message: Message):
        await message.answer(
            "⚠️ Пришлите <b>скриншот или документ</b> подтверждения оплаты."
        )

    return router


# === ИНИЦИАЛИЗАЦИЯ ===
async def create_bot_and_dispatcher() -> tuple[Bot, Dispatcher]:
    """Создание бота и диспетчера"""
    redis_client = Redis(
        host=settings.REDIS_HOST,
        port=settings.REDIS_PORT,
        password=settings.REDIS_PASSWORD,
        db=settings.REDIS_DB,
        decode_responses=True
    )

    storage = RedisStorage(redis=redis_client)
    bot = Bot(
        token=settings.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML)
    )
    dp = Dispatcher(storage=storage)

    return bot, dp


async def setup_shutdown_handler(dp: Dispatcher, bot: Bot, redis: Redis) -> None:
    """Настройка корректного завершения работы"""
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    polling_task = asyncio.create_task(dp.start_polling(bot))
    stop_task = asyncio.create_task(stop_event.wait())

    done, pending = await asyncio.wait(
        [polling_task, stop_task],
        return_when=asyncio.FIRST_COMPLETED
    )

    # Отмена незавершенных задач
    for task in pending:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    logger.info("🛑 Завершение работы...")
    await bot.session.close()
    await redis.aclose()


# === ГЛАВНАЯ ФУНКЦИЯ ===
async def main():
    """Главный цикл работы бота"""
    gs_manager = GoogleSheetManager()
    await gs_manager.connect()

    # Подключаем БД
    await db.connect()

    bot, dp = await create_bot_and_dispatcher()
    redis = dp.storage.redis

    spam_checker = SpamChecker(redis)
    router = create_router(spam_checker, gs_manager)
    dp.include_router(router)

    logger.info("🤖 Бот запущен!")

    try:
        await setup_shutdown_handler(dp, bot, redis)
    except Exception as e:
        logger.error(f"❌ Критическая ошибка: {e}", exc_info=True)
        raise

if __name__ == "__main__":
    while True:
        try:
            asyncio.run(main())
        except KeyboardInterrupt:
            logger.info("👋 Бот остановлен пользователем")
            break
        except Exception as e:
            logger.critical(f"💥 Фатальная ошибка: {e}", exc_info=True)
            logger.info("♻️ Перезапуск через 5 секунд...")
            time.sleep(5)