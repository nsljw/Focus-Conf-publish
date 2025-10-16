import asyncio
import traceback
from datetime import datetime

import gspread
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
    CallbackQuery
)
from oauth2client.service_account import ServiceAccountCredentials
from redis.asyncio import Redis

from conf import settings
from questions import Questions


# === ПОДКЛЮЧЕНИЕ GOOGLE SHEETS ===
class GoogleSheetManager:
    def __init__(self):
        self.sheet = None
        self.sheet_register = None
        self.sheet_statistic = None
        self._connect()

    def _connect(self):
        try:
            scope = [
                'https://spreadsheets.google.com/feeds',
                'https://www.googleapis.com/auth/drive'
            ]
            creds = ServiceAccountCredentials.from_json_keyfile_name(
                "focus-conf.json", scope
            )
            gs_client = gspread.authorize(creds)
            self.sheet = gs_client.open(settings.SPREADSHEET_NAME)
            self.sheet_register = self.sheet.worksheet("Регистрация")
            self.sheet_statistic = self.sheet.worksheet("Статистика")
            print("✅ Google Sheets подключены успешно")
        except Exception as e:
            print(f"❌ Ошибка при подключении к таблице: {e}")

    def log_stage_click(self, stage_name: str) -> int:
        """Логирование кликов по стадиям"""
        if not self.sheet_statistic:
            print("⚠️ Таблица статистики не подключена.")
            return 0

        try:
            data = self.sheet_statistic.get_all_values()

            for i, row in enumerate(data[1:], start=2):
                if len(row) >= 1 and row[0] == stage_name:
                    current_count = int(row[1]) if len(row) > 1 and row[1].isdigit() else 0
                    new_value = current_count + 1
                    self.sheet_statistic.update_cell(i, 2, new_value)
                    return new_value

            self.sheet_statistic.append_row([stage_name, 1])
            return 1
        except Exception as e:
            print(f"⚠️ Ошибка логирования: {e}")
            return 0

    def save_registration(self, user_data: dict, payment_link: str) -> bool:
        """Сохранение всех данных регистрации одним запросом"""
        if not self.sheet_register:
            return False

        try:
            date = datetime.now().strftime("%d.%m.%Y %H:%M")
            username = f"@{user_data.get('username', 'Нет username')}"

            row = [
                date,
                user_data.get('name', ''),
                user_data.get('age', ''),
                user_data.get('phone', ''),
                username,
                user_data.get('city', ''),
                user_data.get('church', ''),
                user_data.get('info_source', ''),
                payment_link
            ]

            self.sheet_register.append_row(row)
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
    """Пересылка скриншота оплаты в группу"""
    try:
        forwarded_msg = await bot.forward_message(
            chat_id=GROUP_CHAT_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id
        )

        user_info = format_user_info(user_data)
        await bot.send_message(
            chat_id=GROUP_CHAT_ID,
            text=user_info,
            reply_to_message_id=forwarded_msg.message_id
        )

        chat_id_str = str(GROUP_CHAT_ID)[4:] if str(GROUP_CHAT_ID).startswith("-100") else str(abs(GROUP_CHAT_ID))
        payment_link = f"https://t.me/c/{chat_id_str}/{forwarded_msg.message_id}"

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

        gs_manager.log_stage_click("Кнопка /start")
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
        gs_manager.log_stage_click("Начать регистрацию")

        # Сохраняем username для последующего использования
        await state.update_data(username=message.from_user.username or "")

        await message.answer(Questions.q1, reply_markup=ReplyKeyboardRemove())
        await state.set_state(QuestionsState.waiting_name)

    @dp.message(QuestionsState.waiting_name)
    async def save_name(message: Message, state: FSMContext):
        gs_manager.log_stage_click("ФИО")
        await state.update_data(name=message.text.strip())
        await message.answer(Questions.q2)
        await state.set_state(QuestionsState.waiting_age)

    @dp.message(QuestionsState.waiting_age)
    async def save_age(message: Message, state: FSMContext):
        gs_manager.log_stage_click("Возраст")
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
        gs_manager.log_stage_click("Отправка профиля")
        await state.update_data(phone=message.contact.phone_number)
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
        gs_manager.log_stage_click("Город")
        await state.update_data(city=message.text.strip())
        await message.answer(Questions.q5)
        await state.set_state(QuestionsState.waiting_church)

    @dp.message(QuestionsState.waiting_church)
    async def save_church(message: Message, state: FSMContext):
        gs_manager.log_stage_click("Название церкви")
        church = message.text.strip()
        if church == "1":
            church = "Не является членом церкви"

        await state.update_data(church=church)
        await message.answer(Questions.q6)
        await state.set_state(QuestionsState.waiting_info)

    @dp.message(QuestionsState.waiting_info)
    async def save_info(message: Message, state: FSMContext):
        gs_manager.log_stage_click("Источник информации")
        await state.update_data(info_source=message.text.strip())

        await message.answer(Questions.payment_info)
        await state.set_state(QuestionsState.waiting_payment)

    @dp.message(QuestionsState.waiting_payment, F.photo | F.document)
    async def save_payment(message: Message, state: FSMContext, bot: Bot):
        gs_manager.log_stage_click("Скрин")

        user_data = await state.get_data()

        payment_link = await forward_payment_to_group(bot, message, user_data)

        success = gs_manager.save_registration(user_data, payment_link)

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
    while True:
        try:
            bot, dp = await create_dispatcher()
            await register_handlers(dp)

            print("🤖 Бот запущен!")
            await dp.start_polling(bot)
        except Exception as e:
            print(f"❌ Произошла ошибка: {e}")
            traceback.print_exc()
            print("🔄 Перезапуск через 5 секунд...")
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())