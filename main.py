import asyncio
import signal
import traceback
from aiogram import types
from datetime import datetime

import gspread_asyncio
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import (
    Message,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
    CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
)
from google.oauth2.service_account import Credentials
from redis.asyncio import Redis

from conf import settings
from questions import Questions


# === ПОДКЛЮЧЕНИЕ GOOGLE SHEETS (ASYNC) ===
class GoogleSheetManager:
    def __init__(self):
        self.agcm = None
        self.agc = None
        self.sheet = None
        self.sheet_register = None
        self.sheet_statistic = None

    def _get_creds(self):
        """Получение credentials для gspread_asyncio"""
        scopes = [
            'https://spreadsheets.google.com/feeds',
            'https://www.googleapis.com/auth/drive'
        ]
        creds = Credentials.from_service_account_file(
            "focus-conf.json",
            scopes=scopes
        )
        return creds

    async def connect(self):
        """Асинхронное подключение к Google Sheets"""
        try:
            self.agcm = gspread_asyncio.AsyncioGspreadClientManager(self._get_creds)
            self.agc = await self.agcm.authorize()
            self.sheet = await self.agc.open(settings.SPREADSHEET_NAME)
            self.sheet_register = await self.sheet.worksheet("Регистрация")
            self.sheet_statistic = await self.sheet.worksheet("Статистика")
            print("✅ Google Sheets подключены успешно (async)")
        except Exception as e:
            print(f"❌ Ошибка при подключении к таблице: {e}")

    async def log_stage_click(self, stage_name: str) -> int:
        """Логирование кликов по стадиям"""
        if not self.sheet_statistic:
            print("⚠️ Таблица статистики не подключена.")
            return 0

        try:
            data = await self.sheet_statistic.get_all_values()

            for i, row in enumerate(data[1:], start=2):
                if len(row) >= 1 and row[0] == stage_name:
                    current_count = int(row[1]) if len(row) > 1 and row[1].isdigit() else 0
                    new_value = current_count + 1
                    await self.sheet_statistic.update_cell(i, 2, new_value)
                    return new_value

            await self.sheet_statistic.append_row([stage_name, 1])
            return 1
        except Exception as e:
            print(f"⚠️ Ошибка логирования: {e}")
            return 0

    async def save_registration(self, user_data: dict, payment_link: str) -> bool:
        if not self.sheet_register:
            return False

        try:
            date = datetime.now().strftime("%d.%m.%Y %H:%M")
            username = f"@{user_data.get('username', 'Нет username')}"
            church = user_data.get('church', '')

            row = [
                date,
                user_data.get('name', ''),
                user_data.get('age', ''),
                user_data.get('phone', ''),
                username,
                user_data.get('city', ''),
                church,
                user_data.get('info_source', ''),
                payment_link
            ]

            # Запускаем параллельно получение данных и добавление строки
            all_values_task = asyncio.create_task(self.sheet_register.get_all_values())
            append_task = asyncio.create_task(self.sheet_register.append_row(row))

            all_values, _ = await asyncio.gather(all_values_task, append_task)
            last_row = len(all_values) + 1

            # Форматирование запускаем асинхронно, не дожидаясь
            if church == "Не является членом церкви":
                asyncio.create_task(self.sheet_register.format(f"G{last_row}", {
                    "textFormat": {
                        "foregroundColor": {
                            "red": 1.0,
                            "green": 0.0,
                            "blue": 0.0
                        }
                    }
                }))

            print(f"✅ Регистрация сохранена: {username}")
            return True
        except Exception as e:
            print(f"⚠️ Ошибка при сохранении регистрации: {e}")
            return False


# === СОСТОЯНИЯ ===
class QuestionsState(StatesGroup):
    waiting_name = State()
    waiting_age = State()
    waiting_contact = State()
    waiting_city = State()
    waiting_church = State()
    waiting_info = State()
    waiting_payment = State()


# === ИНИЦИАЛИЗАЦИЯ ===
ANTI_SPAM_INTERVAL = 3
GROUP_CHAT_ID = -1003137445184

redis = Redis(
    host=settings.REDIS_HOST,
    port=settings.REDIS_PORT,
    password=settings.REDIS_PASSWORD,
    db=settings.REDIS_DB,
    decode_responses=True
)

gs_manager = GoogleSheetManager()


async def create_dispatcher():
    """Создание бота и диспетчера"""
    storage = RedisStorage(redis=redis)
    default_prop = DefaultBotProperties(parse_mode=ParseMode.HTML)
    bot = Bot(token=settings.BOT_TOKEN, default=default_prop)
    dp = Dispatcher(storage=storage)
    return bot, dp


async def check_spam(user_id: int, action: str) -> bool:
    """Проверка анти-спама"""
    key = f"{action}_lock:{user_id}"

    if await redis.exists(key):
        return True

    await redis.set(key, 1, ex=ANTI_SPAM_INTERVAL)
    return False


def format_user_info(user_data: dict) -> str:
    """Форматирование информации о пользователе"""
    return (
        f"👤 ФИО: {user_data.get('name', '—')}\n"
        f"🎂 Возраст: {user_data.get('age', '—')}\n"
        f"📞 Телефон: {user_data.get('phone', '—')}\n"
        f"💬 Telegram: @{user_data.get('username', '—')}\n"
        f"🏙 Город проживания: {user_data.get('city', '—')}\n"
        f"⛪️ Церковь: {user_data.get('church', '—')}\n"
        f"ℹ️ Источник информации: {user_data.get('info_source', '—')}"
    )


async def forward_payment_to_group(bot: Bot, message: Message, user_data: dict) -> str:
    try:
        # Пересылаем сообщение
        forwarded_msg = await bot.forward_message(
            chat_id=GROUP_CHAT_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id
        )

        # Параллельно формируем текст и отправляем
        user_info = format_user_info(user_data)
        chat_id_str = str(GROUP_CHAT_ID)[4:] if str(GROUP_CHAT_ID).startswith("-100") else str(abs(GROUP_CHAT_ID))
        payment_link = f"https://t.me/c/{chat_id_str}/{forwarded_msg.message_id}"

        # Отправляем информацию (не ждем завершения для ускорения)
        asyncio.create_task(bot.send_message(
            chat_id=GROUP_CHAT_ID,
            text=user_info,
            reply_to_message_id=forwarded_msg.message_id
        ))

        print(f"📎 Создана ссылка: {payment_link}")
        return payment_link
    except Exception as e:
        print(f"⚠️ Ошибка при пересылке в группу: {e}")
        return "Ошибка пересылки"


# === ОБРАБОТЧИКИ ===
async def register_handlers(dp: Dispatcher):
    async def process_start(user_id: int, username: str, send_func, state: FSMContext):
        """Общая логика /start"""
        if await check_spam(user_id, "start"):
            await send_func(
                "⏱ Пожалуйста, подождите немного перед повторным запуском.\n\n"
                f"⚠️ Команда /start доступна раз в {ANTI_SPAM_INTERVAL} секунды."
            )
            return

        await asyncio.create_task(gs_manager.log_stage_click("Кнопка /start"))
        await state.clear()

        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="Начать регистрацию")]],
            resize_keyboard=True,
            one_time_keyboard=True
        )

        await send_func(Questions.welcome_mess, reply_markup=kb)

    @dp.message(CommandStart())
    async def start_command(message: Message, state: FSMContext):
        await process_start(
            user_id=message.from_user.id,
            username=message.from_user.username,
            send_func=message.answer,
            state=state
        )

    @dp.callback_query(F.data == "/start")
    async def start_callback(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except:
            pass
        await process_start(
            user_id=callback.from_user.id,
            username=callback.from_user.username,
            send_func=callback.message.answer,
            state=state
        )

    @dp.message(F.text == "Начать регистрацию")
    async def ask_name(message: Message, state: FSMContext):
        await asyncio.create_task(gs_manager.log_stage_click("Начать регистрацию"))

        # Сохраняем username для последующего использования
        await state.update_data(username=message.from_user.username or "")

        await message.answer(Questions.q1, reply_markup=ReplyKeyboardRemove())
        await state.set_state(QuestionsState.waiting_name)

    @dp.message(QuestionsState.waiting_name)
    async def save_name(message: Message, state: FSMContext):
        await asyncio.create_task(gs_manager.log_stage_click("ФИО"))
        await state.update_data(name=message.text.strip())
        await message.answer(Questions.q2)
        await state.set_state(QuestionsState.waiting_age)

    @dp.message(QuestionsState.waiting_age)
    async def save_age(message: Message, state: FSMContext):
        await asyncio.create_task(gs_manager.log_stage_click("Возраст"))
        await state.update_data(age=message.text.strip())

        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Поделиться контактом", request_contact=True)]],
            resize_keyboard=True,
            one_time_keyboard=True
        )

        await message.answer(Questions.q3, reply_markup=kb)
        await state.set_state(QuestionsState.waiting_contact)

    @dp.message(QuestionsState.waiting_contact, F.contact)
    async def save_contact(message: Message, state: FSMContext):
        await asyncio.create_task(gs_manager.log_stage_click("Отправка профиля"))
        phone_number = message.contact.phone_number
        if not phone_number.startswith("+"):
            phone_number = f"+{phone_number}"
        await state.update_data(phone=phone_number)
        await message.answer(Questions.q4, reply_markup=ReplyKeyboardRemove())
        await state.set_state(QuestionsState.waiting_city)

    @dp.message(QuestionsState.waiting_contact)
    async def contact_not_shared(message: Message):
        await message.answer(
            "⚠️ Пожалуйста, нажми на кнопку <b>«📱 Поделиться контактом»</b> ниже, "
            "чтобы мы могли связаться с тобой!"
        )

    @dp.message(QuestionsState.waiting_city)
    async def save_city(message: Message, state: FSMContext):
        await asyncio.create_task(gs_manager.log_stage_click("Город"))
        await state.update_data(city=message.text.strip())
        await message.answer(Questions.q5)
        await state.set_state(QuestionsState.waiting_church)

    @dp.message(QuestionsState.waiting_church)
    async def save_church(message: Message, state: FSMContext):
        await asyncio.create_task(gs_manager.log_stage_click("Название церкви"))
        church = message.text.strip()
        if church == "1":
            church = "Не является членом церкви"

        await state.update_data(church=church)
        await message.answer(Questions.q6)
        await state.set_state(QuestionsState.waiting_info)

    @dp.message(QuestionsState.waiting_info)
    async def save_info(message: Message, state: FSMContext):
        await asyncio.create_task(gs_manager.log_stage_click("Источник информации"))
        await state.update_data(info_source=message.text.strip())

        await message.answer(Questions.payment_info)
        await state.set_state(QuestionsState.waiting_payment)

    @dp.callback_query(F.data == "show_card")
    async def show_card_number(callback: types.CallbackQuery):
        # Send card number in monospace format (easy to select and copy)
        CARD_NUMBER=5614682101055400
        await callback.message.answer(
            f"`{CARD_NUMBER}`\n\n_Нажмите на номер карты, чтобы скопировать_",
            parse_mode="Markdown"
        )
        await callback.answer("Номер карты отправлен ниже 👇")

    @dp.message(QuestionsState.waiting_payment, F.photo | F.document)
    async def save_payment(message: Message, state: FSMContext, bot: Bot):
        log_task = asyncio.create_task(gs_manager.log_stage_click("Скрин"))
        data_task = asyncio.create_task(state.get_data())

        await log_task
        user_data = await data_task

        payment_link = await forward_payment_to_group(bot, message, user_data)
        success = await gs_manager.save_registration(user_data, payment_link)

        if success:
            await message.answer(Questions.end_info)
        else:
            await message.answer(
                "✅ Регистрация получена!\n\n"
                "⚠️ Возможны проблемы с сохранением в таблицу, "
                "но ваша заявка сохранена в системе."
            )

        await state.clear()

    @dp.message(QuestionsState.waiting_payment)
    async def payment_not_photo(message: Message):
        await message.answer(
            "⚠️ Пожалуйста, пришли <b>скриншот, фото или PDF-документ</b> "
            "подтверждения перевода!"
        )


async def main():
    """Основной цикл работы бота"""
    await gs_manager.connect()

    while True:
        try:
            bot, dp = await create_dispatcher()
            await register_handlers(dp)

            print("🤖 Бот запущен!")

            # Правильное завершение при SIGTERM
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

            # Отменяем незавершенные задачи
            for task in pending:
                task.cancel()

            print("🛑 Завершение работы...")
            await bot.session.close()
            await redis.close()
            break

        except Exception as e:
            print("❌ Ошибка, перезапуск через 5 секунд")
            traceback.print_exc()
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())