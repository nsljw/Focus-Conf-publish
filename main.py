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
    ReplyKeyboardRemove, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
)
from oauth2client.service_account import ServiceAccountCredentials
from redis.asyncio import Redis

from conf import settings
from questions import Questions

# === ПОДКЛЮЧЕНИЕ GOOGLE SHEETS ===
try:
    scope = ['https://spreadsheets.google.com/feeds', 'https://www.googleapis.com/auth/drive']
    creds = ServiceAccountCredentials.from_json_keyfile_name("focus-conf.json", scope)
    gs_client = gspread.authorize(creds)
    sheet = gs_client.open(settings.SPREADSHEET_NAME)
except Exception as e:
    print("Ошибка при подключении к таблице:", e)
    sheet = None

if sheet:
    sheet_register = sheet.worksheet("Регистрация")
    sheet_statistic = sheet.worksheet("Статистика")
else:
    sheet_register = sheet_statistic = None


# ==== СОСТОЯНИЯ ====
class QuestionsState(StatesGroup):
    waiting_name = State()
    waiting_age = State()
    waiting_contact = State()
    waiting_city = State()
    waiting_church = State()
    waiting_info = State()
    waiting_payment = State()


ANTI_SPAM_INTER = 3

redis = Redis(
    host=settings.REDIS_HOST,
    port=settings.REDIS_PORT,
    password=settings.REDIS_PASSWORD,
    db=settings.REDIS_DB,
    decode_responses=True
)


# === НАСТРОЙКА REDIS STORAGE ===
async def create_dispatcher():
    storage = RedisStorage(redis=redis)

    default_prop = DefaultBotProperties(parse_mode=ParseMode.HTML)
    bot = Bot(token=settings.BOT_TOKEN, default=default_prop)
    dp = Dispatcher(storage=storage)
    return bot, dp


def log_stage_click(stage_name: str):
    """Логирование кликов по стадиям"""
    if not sheet_statistic:
        print("⚠️ Таблица статистики не подключена.")
        return 0

    data = sheet_statistic.get_all_values()
    stage_col = 1
    count_col = 2

    for i, row in enumerate(data[1:], start=2):
        if len(row) >= 1 and row[0] == stage_name:
            try:
                current_count = int(row[1]) if len(row) > 1 and row[1].isdigit() else 0
            except ValueError:
                current_count = 0
            new_value = current_count + 1
            sheet_statistic.update_cell(i, count_col, new_value)
            return new_value

    sheet_statistic.append_row([stage_name, 1])
    return 1


# === ОБРАБОТЧИКИ ===
async def register_handlers(dp: Dispatcher):
    async def process_start(user_id: int, send_func, state: FSMContext):
        """
        Общая логика /start — вызывается и при команде, и при callback.
        send_func — функция для отправки сообщений (message.answer или callback.message.answer)
        """
        key = f"start_lock:{user_id}"

        if await redis.exists(key):
            await send_func(
                "⏱ Ваше нетерпение не ускорит процесс начала, "
                "а только нагрузит бота — хватит спамить /start! 😤\n\n"
                "⚠ Важно!\n📍 Старт обрабатывается лишь раз в 3 секунды️"
            )
            return

        await redis.set(key, 1, ex=ANTI_SPAM_INTER)
        log_stage_click("Кнопка /start")
        await state.clear()

        inline_kb = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="Начать регистрацию")]
            ], resize_keyboard=True, one_time_keyboard=True
        )

        await send_func(
            Questions.welcome_mess,
            reply_markup=inline_kb
        )

    # 🔹 1. Команда /start
    @dp.message(CommandStart())
    async def start_command(message: Message, state: FSMContext):
        await process_start(
            user_id=message.from_user.id,
            send_func=message.answer,
            state=state
        )

    @dp.callback_query(F.data == "/start")
    async def start_callback(callback: CallbackQuery, state: FSMContext):
        await callback.answer()  # закрывает "загрузка..."
        # Чистим inline-кнопки, если нужно
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except:
            pass
        await process_start(
            user_id=callback.from_user.id,
            send_func=callback.message.answer,
            state=state
        )

    @dp.message(F.text == "Начать регистрацию")
    async def ask_name(message: Message, state: FSMContext):
        log_stage_click("Начать регистрацию")

        if sheet_register:
            try:
                date = datetime.now().strftime("%d.%m.%Y %H:%M")
                username = f"@{message.from_user.username}" if message.from_user.username else "Нет username"
                sheet_register.append_row([date, "", "", "", username, "", "", "", ""])

                last_row = len(sheet_register.get_all_values())
                await state.update_data(row_number=last_row)
                print(f"✅ Создана строка {last_row} для пользователя {username}")
            except Exception as e:
                print(f"⚠️ Ошибка при создании строки: {e}")

        await message.answer(Questions.q1, reply_markup=ReplyKeyboardRemove())
        await state.set_state(QuestionsState.waiting_name)

    @dp.message(QuestionsState.waiting_name)
    async def save_name(message: Message, state: FSMContext):
        name = message.text.strip()
        log_stage_click("ФИО")

        data = await state.get_data()
        row_number = data.get('row_number')

        if sheet_register and row_number:
            try:
                sheet_register.update_cell(row_number, 2, name)  # Колонка B
                print(f"✅ Имя '{name}' добавлено в строку {row_number}")
            except Exception as e:
                print(f"⚠️ Ошибка при добавлении имени: {e}")

        await message.answer(Questions.q2)
        await state.set_state(QuestionsState.waiting_age)

    @dp.message(QuestionsState.waiting_age)
    async def save_age(message: Message, state: FSMContext):
        age = message.text.strip()

        log_stage_click("Возраст")
        data = await state.get_data()
        row_number = data.get('row_number')

        if sheet_register and row_number:
            try:
                sheet_register.update_cell(row_number, 3, age)  # Колонка C
                print(f"✅ Возраст '{age}' добавлен в строку {row_number}")
            except Exception as e:
                print(f"⚠️ Ошибка при добавлении возраста: {e}")

        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Поделиться контактом", request_contact=True)]],
            resize_keyboard=True,
            one_time_keyboard=True
        )

        await message.answer(Questions.q3, reply_markup=kb)
        await state.set_state(QuestionsState.waiting_contact)

    @dp.message(QuestionsState.waiting_contact, F.contact)
    async def save_contact(message: Message, state: FSMContext):
        phone = message.contact.phone_number

        data = await state.get_data()
        row_number = data.get('row_number')

        log_stage_click("Отправка профиля")

        if sheet_register and row_number:
            try:
                sheet_register.update_cell(row_number, 4, phone)
                print(f"✅ Телефон '{phone}' добавлен в строку {row_number}")
            except Exception as e:
                print(f"⚠️ Ошибка при добавлении телефона: {e}")

        await message.answer(Questions.q4, reply_markup=ReplyKeyboardRemove())
        await state.set_state(QuestionsState.waiting_city)

    @dp.message(QuestionsState.waiting_contact)
    async def contact_not_shared(message: Message, state: FSMContext):
        await message.answer(
            "⚠️ Пожалуйста, нажми на кнопку <b>«📱 Поделиться контактом»</b> ниже, "
            "чтобы мы могли связаться с тобой!"
        )

    @dp.message(QuestionsState.waiting_city)
    async def save_city(message: Message, state: FSMContext):
        city = message.text.strip()

        data = await state.get_data()
        row_number = data.get('row_number')

        log_stage_click("Город")

        if sheet_register and row_number:
            try:
                sheet_register.update_cell(row_number, 6, city)
                print(f"✅ Город '{city}' добавлен в строку {row_number}")
            except Exception as e:
                print(f"⚠️ Ошибка при добавлении города: {e}")

        await message.answer(Questions.q5)
        await state.set_state(QuestionsState.waiting_church)

    @dp.message(QuestionsState.waiting_church)
    async def save_church(message: Message, state: FSMContext):
        church = message.text.strip()
        if church == "1":
            church = "Не является членом церкви"

        data = await state.get_data()
        row_number = data.get('row_number')

        log_stage_click("Название церкви")

        if sheet_register and row_number:
            try:
                sheet_register.update_cell(row_number, 7, church)
                print(f"✅ Церковь '{church}' добавлена в строку {row_number}")
            except Exception as e:
                print(f"⚠️ Ошибка при добавлении церкви: {e}")

        await message.answer(Questions.q6)
        await state.set_state(QuestionsState.waiting_info)

    @dp.message(QuestionsState.waiting_info)
    async def save_info(message: Message, state: FSMContext):
        info_source = message.text.strip()

        data = await state.get_data()
        row_number = data.get('row_number')

        log_stage_click("Источник информации")

        if sheet_register and row_number:
            try:
                sheet_register.update_cell(row_number, 8, info_source)  # Колонка H
                print(f"✅ Источник '{info_source}' добавлен в строку {row_number}")
            except Exception as e:
                print(f"⚠️ Ошибка при добавлении источника: {e}")

        await message.answer(Questions.payment_info)
        await state.set_state(QuestionsState.waiting_payment)

    @dp.message(QuestionsState.waiting_payment, F.photo | F.document)
    async def save_payment(message: Message, state: FSMContext, bot: Bot):
        # Определяем тип файла
        if message.photo:
            log_stage_click("Скрин")
            file_type = "фото"
        elif message.document:
            file_type = "документ"
        else:
            return

        data = await state.get_data()
        row_number = data.get('row_number')

        # Получаем данные пользователя из таблицы
        user_info = ""
        if sheet_register and row_number:
            try:
                row_data = sheet_register.row_values(row_number)
                name = row_data[1] if len(row_data) > 1 else "—"
                age = row_data[2] if len(row_data) > 2 else "—"
                phone = row_data[3] if len(row_data) > 3 else "—"
                username = row_data[4] if len(row_data) > 4 else "—"
                city = row_data[5] if len(row_data) > 5 else "—"
                church = row_data[6] if len(row_data) > 6 else "—"
                info_source = row_data[7] if len(row_data) > 7 else "—"

                user_info = (
                    f"👤 ФИО: {name}\n"
                    f"🎂 Возраст: {age}\n"
                    f"📞 Телефон: {phone}\n"
                    f"💬 Telegram: {username}\n"
                    f"🏙 Город проживания: {city}\n"
                    f"⛪️ Церковь: {church}\n"
                    f"ℹ️ Источник информации: {info_source}"
                )
            except Exception as e:
                print(f"⚠️ Ошибка при получении данных пользователя: {e}")
                user_info = "Ошибка получения данных"

        # === Пересылка скриншотов/документов ===
        GROUP_CHAT_ID = -1003137445184
        try:
            forwarded_msg = await bot.forward_message(
                chat_id=GROUP_CHAT_ID,
                from_chat_id=message.chat.id,
                message_id=message.message_id
            )

            # Отправляем информацию о пользователе как ответ на пересланное сообщение
            if user_info:
                await bot.send_message(
                    chat_id=GROUP_CHAT_ID,
                    text=user_info,
                    reply_to_message_id=forwarded_msg.message_id
                )

            # Формат: https://t.me/c/{chat_id без -100}/{message_id}
            if str(GROUP_CHAT_ID).startswith("-100"):
                chat_id_str = str(GROUP_CHAT_ID)[4:]
            else:
                chat_id_str = str(abs(GROUP_CHAT_ID))

            payment_link = f"https://t.me/c/{chat_id_str}/{forwarded_msg.message_id}"
            print(f"📎 Создана ссылка: {payment_link}")

        except Exception as e:
            print(f"⚠️ Ошибка при пересылке {file_type} в группу: {e}")
            payment_link = "Ошибка пересылки"

        if sheet_register and row_number:
            try:
                sheet_register.update_cell(row_number, 9, payment_link)
                print(f"✅ Ссылка на оплату добавлена в строку {row_number}")
            except Exception as e:
                print(f"⚠️ Ошибка при добавлении ссылки на оплату: {e}")

        await message.answer(Questions.end_info)
        await state.clear()

    @dp.message(QuestionsState.waiting_payment)
    async def payment_not_photo(message: Message, state: FSMContext):
        await message.answer(
            "⚠️ Пожалуйста, пришли <b>скриншот, фото или PDF-документ</b> подтверждения перевода!"
        )


async def main():
    while True:
        try:
            bot, dp = await create_dispatcher()
            await register_handlers(dp)

            print("🤖 Бот запущен!")
            await dp.start_polling(bot)
        except Exception as e:
            print("❌ Произошла ошибка, бот перезапустится через 5 секунд")
            traceback.print_exc()
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())